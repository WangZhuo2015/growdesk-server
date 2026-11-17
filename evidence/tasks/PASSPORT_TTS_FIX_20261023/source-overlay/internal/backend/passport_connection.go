package backend

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

const (
	passportConnectionPingInterval = 20 * time.Second
	// Several ping intervals are allowed so active older clients have time to
	// answer. Ordinary incoming frames refresh the same deadline.
	passportConnectionReadTimeout  = 2 * time.Minute
	passportConnectionWriteTimeout = 5 * time.Second
)

type passportConnectionContextKey struct{}
type passportRequestDiagnosticsContextKey struct{}

type passportRequestDiagnostics struct {
	requestID      string
	proxyRequestID string
}

func withPassportConnectionID(ctx context.Context, connectionID string) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, passportConnectionContextKey{}, connectionID)
}

// passportConnectionID returns a non-PII connection identifier, or an empty
// string for legacy callers that do not carry a Passport connection context.
func passportConnectionID(ctx context.Context) string {
	if ctx == nil {
		return ""
	}
	connectionID, _ := ctx.Value(passportConnectionContextKey{}).(string)
	return connectionID
}

func withPassportRequestDiagnostics(ctx context.Context, requestID, proxyRequestID string) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	if !validPassportProxyRequestID(proxyRequestID) {
		proxyRequestID = ""
	} else {
		proxyRequestID = strings.ToLower(proxyRequestID)
	}
	return context.WithValue(ctx, passportRequestDiagnosticsContextKey{}, passportRequestDiagnostics{
		requestID:      requestID,
		proxyRequestID: proxyRequestID,
	})
}

func passportRequestDiagnosticAttrs(ctx context.Context) []any {
	if ctx == nil {
		return nil
	}
	diagnostics, ok := ctx.Value(passportRequestDiagnosticsContextKey{}).(passportRequestDiagnostics)
	if !ok {
		return nil
	}
	attrs := make([]any, 0, 4)
	if diagnostics.requestID != "" {
		attrs = append(attrs, "requestId", diagnostics.requestID)
	}
	if diagnostics.proxyRequestID != "" {
		attrs = append(attrs, "proxyRequestId", diagnostics.proxyRequestID)
	}
	return attrs
}

func validPassportProxyRequestID(value string) bool {
	if len(value) != 32 {
		return false
	}
	for _, char := range value {
		if !((char >= '0' && char <= '9') || (char >= 'a' && char <= 'f') || (char >= 'A' && char <= 'F')) {
			return false
		}
	}
	return true
}

func newPassportConnectionID() (string, error) {
	var raw [16]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw[:]), nil
}

type passportConnectionSnapshot struct {
	openedAt    time.Time
	closedAt    time.Time
	lastRXAt    time.Time
	lastTXAt    time.Time
	closeCode   int
	closeReason string
}

func passportDiagnosticTime(value time.Time) string {
	if value.IsZero() {
		return ""
	}
	return value.UTC().Format(time.RFC3339Nano)
}

type passportConnectionSession struct {
	conn        *websocket.Conn
	ctx         context.Context
	cancel      context.CancelFunc
	writer      *passportConnectionWriter
	openedAt    time.Time
	closedCh    chan struct{}
	readTimeout time.Duration

	closeOnce sync.Once
	mu        sync.Mutex
	closedAt  time.Time
	lastRXAt  time.Time
	lastTXAt  time.Time
	closeCode int
	reason    string
}

func newPassportConnectionSession(parent context.Context, conn *websocket.Conn, expiresAt time.Time) *passportConnectionSession {
	if parent == nil {
		parent = context.Background()
	}
	ctx, cancel := context.WithCancel(parent)
	session := &passportConnectionSession{
		conn:        conn,
		ctx:         ctx,
		cancel:      cancel,
		openedAt:    time.Now(),
		closedCh:    make(chan struct{}),
		readTimeout: passportConnectionReadTimeout,
	}
	session.writer = &passportConnectionWriter{
		conn:      conn,
		noteTX:    session.noteTX,
		onFailure: session.writeFailed,
	}
	if !expiresAt.IsZero() {
		go func() {
			delay := time.Until(expiresAt)
			if delay < 0 {
				delay = 0
			}
			timer := time.NewTimer(delay)
			defer timer.Stop()
			select {
			case <-session.ctx.Done():
				return
			case <-timer.C:
				session.terminate(websocket.ClosePolicyViolation, "token_expired", "token_expired")
			}
		}()
	}
	go func() {
		select {
		case <-session.closedCh:
			return
		case <-parent.Done():
			session.terminate(websocket.CloseGoingAway, "context_ended", "context_ended")
		}
	}()
	return session
}

func (session *passportConnectionSession) startPing(interval time.Duration, readTimeouts ...time.Duration) error {
	if interval <= 0 {
		interval = passportConnectionPingInterval
	}
	if len(readTimeouts) > 0 && readTimeouts[0] > 0 {
		session.readTimeout = readTimeouts[0]
	}
	if err := session.conn.SetReadDeadline(time.Now().Add(session.readTimeout)); err != nil {
		session.terminate(websocket.CloseInternalServerErr, "server_error", "server_error")
		return err
	}
	session.conn.SetPongHandler(func(string) error {
		return session.noteRX()
	})
	session.conn.SetPingHandler(func(payload string) error {
		if err := session.noteRX(); err != nil {
			return err
		}
		return session.writer.writeControl(websocket.PongMessage, []byte(payload), "pong_write_failed", true)
	})
	session.conn.SetCloseHandler(func(code int, _ string) error {
		if err := session.noteRX(); err != nil {
			return err
		}
		return session.writer.writeControl(websocket.CloseMessage,
			websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""), "close_reply_failed", true)
	})
	go session.pingLoop(interval)
	return nil
}

func (session *passportConnectionSession) pingLoop(interval time.Duration) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-session.ctx.Done():
			return
		case <-ticker.C:
			if err := session.writer.writeControl(websocket.PingMessage, nil, "ping_write_failed", true); err != nil {
				return
			}
		}
	}
}

func (session *passportConnectionSession) sendJSON(value any) error {
	return session.writer.writeJSON(value)
}

func (session *passportConnectionSession) sendBinary(value []byte) error {
	return session.writer.writeMessage(websocket.BinaryMessage, value, "write_failed")
}

func (session *passportConnectionSession) noteRX() error {
	session.mu.Lock()
	session.lastRXAt = time.Now()
	session.mu.Unlock()
	return session.conn.SetReadDeadline(time.Now().Add(session.readTimeout))
}

func (session *passportConnectionSession) noteTX() {
	session.mu.Lock()
	session.lastTXAt = time.Now()
	session.mu.Unlock()
}

func (session *passportConnectionSession) writeFailed(reason string) {
	session.terminate(websocket.CloseInternalServerErr, reason, reason)
}

func (session *passportConnectionSession) terminate(code int, closeText, reason string) {
	session.closeOnce.Do(func() {
		session.setClosed(code, reason)
		session.cancel()
		_ = session.writer.writeClose(code, closeText)
		_ = session.conn.Close()
	})
}

// finish handles a peer close or a read failure. The default Gorilla close
// handler is replaced above, so a received close has already been answered.
func (session *passportConnectionSession) finish(code int, reason string) {
	session.closeOnce.Do(func() {
		session.setClosed(code, reason)
		session.cancel()
		_ = session.conn.Close()
	})
}

func (session *passportConnectionSession) closeIfOpen() {
	session.terminate(websocket.CloseInternalServerErr, "server_error", "server_error")
}

func (session *passportConnectionSession) setClosed(code int, reason string) {
	session.mu.Lock()
	session.closeCode = code
	session.reason = safePassportConnectionReason(reason)
	session.closedAt = time.Now()
	session.mu.Unlock()
	close(session.closedCh)
}

func (session *passportConnectionSession) closeReason() string {
	session.mu.Lock()
	defer session.mu.Unlock()
	return session.reason
}

func (session *passportConnectionSession) snapshot() passportConnectionSnapshot {
	session.mu.Lock()
	defer session.mu.Unlock()
	return passportConnectionSnapshot{
		openedAt:    session.openedAt,
		closedAt:    session.closedAt,
		lastRXAt:    session.lastRXAt,
		lastTXAt:    session.lastTXAt,
		closeCode:   session.closeCode,
		closeReason: session.reason,
	}
}

func safePassportConnectionReason(reason string) string {
	switch reason {
	case "token_expired", "context_ended", "peer_normal_close", "peer_going_away",
		"peer_close", "read_timeout", "read_limit", "read_error", "connection_reset",
		"connection_aborted", "broken_pipe", "closed", "websocket_protocol",
		"write_failed", "ping_write_failed", "pong_write_failed", "close_reply_failed",
		"server_error":
		return reason
	default:
		return "read_error"
	}
}

type passportConnectionWriter struct {
	conn      *websocket.Conn
	mu        sync.Mutex
	noteTX    func()
	onFailure func(string)
}

func (writer *passportConnectionWriter) writeJSON(value any) error {
	writer.mu.Lock()
	err := writer.conn.SetWriteDeadline(time.Now().Add(passportConnectionWriteTimeout))
	if err == nil {
		err = writer.conn.WriteJSON(value)
	}
	writer.mu.Unlock()
	if err != nil {
		writer.onFailure("write_failed")
		return err
	}
	writer.noteTX()
	return nil
}

func (writer *passportConnectionWriter) writeMessage(messageType int, payload []byte, failureReason string) error {
	writer.mu.Lock()
	err := writer.conn.SetWriteDeadline(time.Now().Add(passportConnectionWriteTimeout))
	if err == nil {
		err = writer.conn.WriteMessage(messageType, payload)
	}
	writer.mu.Unlock()
	if err != nil {
		writer.onFailure(failureReason)
		return err
	}
	writer.noteTX()
	return nil
}

func (writer *passportConnectionWriter) writeControl(messageType int, payload []byte, failureReason string, notify bool) error {
	writer.mu.Lock()
	deadline := time.Now().Add(passportConnectionWriteTimeout)
	err := writer.conn.WriteControl(messageType, payload, deadline)
	writer.mu.Unlock()
	if err != nil {
		if notify {
			writer.onFailure(failureReason)
		}
		return err
	}
	writer.noteTX()
	return nil
}

func (writer *passportConnectionWriter) writeClose(code int, reason string) error {
	return writer.writeControl(websocket.CloseMessage, websocket.FormatCloseMessage(code, reason), "", false)
}
