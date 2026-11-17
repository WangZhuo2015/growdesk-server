package backend

import (
	"context"
	"encoding/hex"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

type passportConnectionTestHarness struct {
	server       *httptest.Server
	ready        chan *passportConnectionSession
	readErrors   chan error
	writeTrigger chan struct{}
	writeResults chan error
}

func newPassportConnectionTestHarness(t *testing.T, parent context.Context, expiresAt time.Time, pingInterval time.Duration, readMessages bool, readTimeouts ...time.Duration) *passportConnectionTestHarness {
	t.Helper()
	harness := &passportConnectionTestHarness{
		ready:        make(chan *passportConnectionSession, 1),
		readErrors:   make(chan error, 1),
		writeTrigger: make(chan struct{}, 1),
		writeResults: make(chan error, 1),
	}
	if parent == nil {
		parent = context.Background()
	}
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	harness.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		ctx := withPassportConnectionID(parent, "test-passport-connection-0123456789abcdef")
		session := newPassportConnectionSession(ctx, conn, expiresAt)
		if err := session.startPing(pingInterval, readTimeouts...); err != nil {
			harness.readErrors <- err
			return
		}
		harness.ready <- session
		if !readMessages {
			<-harness.writeTrigger
			harness.writeResults <- session.sendJSON(Object{"type": "test"})
			<-session.ctx.Done()
			return
		}
		for {
			_, _, err := conn.ReadMessage()
			if err != nil {
				if session.closeReason() == "" {
					reason, code := passportWebSocketCloseInfo(err)
					if reason == "peer_normal_close" || reason == "peer_going_away" || reason == "peer_close" {
						session.finish(code, reason)
					} else {
						session.terminate(websocket.CloseGoingAway, reason, reason)
					}
				}
				harness.readErrors <- err
				return
			}
			if err := session.noteRX(); err != nil {
				session.terminate(websocket.CloseGoingAway, "read_error", "read_error")
				harness.readErrors <- err
				return
			}
		}
	}))
	t.Cleanup(harness.server.Close)
	return harness
}

func (harness *passportConnectionTestHarness) dial(t *testing.T) *websocket.Conn {
	t.Helper()
	url := "ws" + strings.TrimPrefix(harness.server.URL, "http")
	conn, _, err := websocket.DefaultDialer.Dial(url, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return conn
}

func TestPassportConnectionTokenExpirySendsClassifiableClose(t *testing.T) {
	expiresAt := time.Now().Add(600 * time.Millisecond)
	harness := newPassportConnectionTestHarness(t, context.Background(), expiresAt, 10*time.Second, true)
	client := harness.dial(t)
	session := <-harness.ready
	if err := client.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	for range 5 {
		time.Sleep(100 * time.Millisecond)
		if err := client.WriteMessage(websocket.TextMessage, []byte(`{"type":"activity"}`)); err != nil {
			t.Fatalf("could not send ordinary activity before token expiry: %v", err)
		}
	}
	_, _, err := client.ReadMessage()
	var closeErr *websocket.CloseError
	if !errors.As(err, &closeErr) {
		t.Fatalf("expected a WebSocket close frame, got %v", err)
	}
	if closeErr.Code != websocket.ClosePolicyViolation || closeErr.Text != "token_expired" {
		t.Fatalf("unexpected token-expiry close: code=%d reason=%q", closeErr.Code, closeErr.Text)
	}
	diagnostic := classifyStreamInterruption(err, true)
	if diagnostic.websocketCloseReason != "peer_close" || diagnostic.websocketCloseCode != websocket.ClosePolicyViolation {
		t.Fatalf("peer close was incorrectly attributed to a local expiry: %#v", diagnostic)
	}
	deadline := time.Now().Add(time.Second)
	snapshot := session.snapshot()
	for snapshot.lastTXAt.IsZero() && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
		snapshot = session.snapshot()
	}
	if snapshot.closeReason != "token_expired" || snapshot.closedAt.IsZero() || snapshot.closedAt.Before(snapshot.openedAt) || snapshot.lastTXAt.IsZero() {
		t.Fatalf("token expiry lifecycle was not recorded: %#v", snapshot)
	}
	if snapshot.closedAt.Sub(expiresAt) > 300*time.Millisecond {
		t.Fatalf("ordinary activity extended the authenticated token lifetime: close=%s expires=%s", snapshot.closedAt, expiresAt)
	}
}

func TestPassportConnectionPeerCannotForgeLocalTokenExpiry(t *testing.T) {
	harness := newPassportConnectionTestHarness(t, context.Background(), time.Now().Add(time.Minute), time.Hour, true)
	client := harness.dial(t)
	session := <-harness.ready
	if err := client.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.ClosePolicyViolation, "token_expired"), time.Now().Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-harness.readErrors:
		diagnostic := classifyStreamInterruption(err, true)
		if diagnostic.websocketCloseReason != "peer_close" || diagnostic.websocketCloseCode != websocket.ClosePolicyViolation {
			t.Fatalf("peer forged token-expiry stream diagnostic: %#v", diagnostic)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("peer close was not processed")
	}
	if snapshot := session.snapshot(); snapshot.closeReason != "peer_close" || snapshot.closeCode != websocket.ClosePolicyViolation {
		t.Fatalf("peer forged local lifecycle cause: %#v", snapshot)
	}
}

func TestPassportConnectionTokenExpiryCancelsBeforeWaitingForWriter(t *testing.T) {
	expiresAt := time.Now().Add(200 * time.Millisecond)
	harness := newPassportConnectionTestHarness(t, context.Background(), expiresAt, time.Hour, true)
	client := harness.dial(t)
	session := <-harness.ready

	session.writer.mu.Lock()
	writerLocked := true
	defer func() {
		if writerLocked {
			session.writer.mu.Unlock()
		}
	}()
	select {
	case <-session.ctx.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("token expiry did not cancel the session while the writer lock was held")
	}
	if reason := session.closeReason(); reason != "token_expired" {
		t.Fatalf("close reason = %q while waiting for writer lock, want token_expired", reason)
	}

	session.writer.mu.Unlock()
	writerLocked = false
	if err := client.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	_, _, err := client.ReadMessage()
	var closeErr *websocket.CloseError
	if !errors.As(err, &closeErr) || closeErr.Code != websocket.ClosePolicyViolation || closeErr.Text != "token_expired" {
		t.Fatalf("expected token-expiry close after writer unlock, got %#v (%v)", closeErr, err)
	}
}

func TestPassportConnectionServerContextSendsCloseBeforeClosing(t *testing.T) {
	parent, cancel := context.WithCancel(context.Background())
	harness := newPassportConnectionTestHarness(t, parent, time.Now().Add(time.Hour), time.Hour, true)
	client := harness.dial(t)
	<-harness.ready
	if err := client.SetReadDeadline(time.Now().Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	cancel()
	_, _, err := client.ReadMessage()
	var closeErr *websocket.CloseError
	if !errors.As(err, &closeErr) || closeErr.Code != websocket.CloseGoingAway || closeErr.Text != "context_ended" {
		t.Fatalf("expected server context close frame, got %#v (%v)", closeErr, err)
	}
}

func TestPassportConnectionPingPongRefreshesReadActivity(t *testing.T) {
	harness := newPassportConnectionTestHarness(t, context.Background(), time.Now().Add(time.Minute), 15*time.Millisecond, true)
	client := harness.dial(t)
	session := <-harness.ready
	pings := make(chan struct{}, 4)
	client.SetPingHandler(func(payload string) error {
		select {
		case pings <- struct{}{}:
		default:
		}
		return client.WriteControl(websocket.PongMessage, []byte(payload), time.Now().Add(time.Second))
	})
	readDone := make(chan error, 1)
	go func() {
		for {
			if _, _, err := client.ReadMessage(); err != nil {
				readDone <- err
				return
			}
		}
	}()
	for range 2 {
		select {
		case <-pings:
		case err := <-readDone:
			t.Fatalf("connection ended before receiving ping: %v", err)
		case <-time.After(time.Second):
			t.Fatal("server did not send a bounded protocol ping")
		}
	}
	deadline := time.Now().Add(time.Second)
	for session.snapshot().lastRXAt.IsZero() && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if session.snapshot().lastRXAt.IsZero() {
		t.Fatal("server did not record the matching Pong as received activity")
	}
	deadline = time.Now().Add(time.Second)
	for session.snapshot().lastTXAt.IsZero() && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if session.snapshot().lastTXAt.IsZero() {
		t.Fatal("server did not record protocol pings as transmitted activity")
	}
	_ = client.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""), time.Now().Add(time.Second))
}

func TestPassportConnectionOrdinaryMessagesRefreshReadDeadline(t *testing.T) {
	const readTimeout = 400 * time.Millisecond
	harness := newPassportConnectionTestHarness(t, context.Background(), time.Now().Add(time.Minute), time.Hour, true, readTimeout)
	client := harness.dial(t)
	session := <-harness.ready
	previousRX := time.Time{}
	for range 4 {
		time.Sleep(150 * time.Millisecond)
		if err := client.WriteMessage(websocket.TextMessage, []byte(`{"type":"activity"}`)); err != nil {
			t.Fatalf("connection ended despite periodic ordinary messages: %v", err)
		}
		deadline := time.Now().Add(time.Second)
		for !session.snapshot().lastRXAt.After(previousRX) && time.Now().Before(deadline) {
			time.Sleep(time.Millisecond)
		}
		currentRX := session.snapshot().lastRXAt
		if !currentRX.After(previousRX) {
			t.Fatal("ordinary message was not recorded as received activity")
		}
		previousRX = currentRX
	}
	_ = client.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""), time.Now().Add(time.Second))
}

func TestPassportConnectionReadErrorReleasesSession(t *testing.T) {
	harness := newPassportConnectionTestHarness(t, context.Background(), time.Now().Add(time.Minute), time.Hour, true)
	client := harness.dial(t)
	session := <-harness.ready
	if err := client.UnderlyingConn().Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-session.ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("read failure did not release the connection context")
	}
	if session.closeReason() == "" {
		t.Fatal("read failure did not record a bounded close reason")
	}
	select {
	case err := <-harness.readErrors:
		if err == nil {
			t.Fatal("expected a read error after abrupt peer close")
		}
	case <-time.After(time.Second):
		t.Fatal("server did not observe the peer read failure")
	}
}

func TestPassportConnectionSendErrorReleasesSession(t *testing.T) {
	harness := newPassportConnectionTestHarness(t, context.Background(), time.Now().Add(time.Minute), time.Hour, false)
	_ = harness.dial(t)
	session := <-harness.ready
	if err := session.conn.UnderlyingConn().Close(); err != nil {
		t.Fatal(err)
	}
	harness.writeTrigger <- struct{}{}
	select {
	case err := <-harness.writeResults:
		if err == nil {
			t.Fatal("expected a send error after peer transport close")
		}
	case <-time.After(time.Second):
		t.Fatal("server did not return from the failed write")
	}
	select {
	case <-session.ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("send failure did not cancel and close the connection")
	}
	if session.closeReason() != "write_failed" {
		t.Fatalf("send failure reason = %q, want write_failed", session.closeReason())
	}
}

func TestPassportConnectionIDCorrelatesVoiceLogsWithoutPII(t *testing.T) {
	const connectionID = "test-passport-connection-0123456789abcdef"
	const transcript = "test_private_transcript"
	const reply = "test_private_reply"
	const token = "test_private_token"
	var output strings.Builder
	server := &Server{Log: slog.New(slog.NewJSONHandler(&output, nil))}
	ctx := withPassportConnectionID(context.Background(), connectionID)
	if got := passportConnectionID(ctx); got != connectionID {
		t.Fatalf("connection ID = %q, want %q", got, connectionID)
	}
	if got := passportConnectionID(context.Background()); got != "" {
		t.Fatalf("legacy context unexpectedly has connection ID %q", got)
	}
	server.logPassportVoiceEvent(Object{"type": "asr.final", "text": transcript}, ctx)
	server.logPassportSpeechOutcome(&passportSpeechDiagnostic{
		phase: "complete", code: "", provider: "fixture", started: time.Now(),
	}, ctx)
	logged := output.String()
	if !strings.Contains(logged, connectionID) || strings.Count(logged, connectionID) != 2 {
		t.Fatalf("voice and speech logs were not correlated: %s", logged)
	}
	for _, secret := range []string{transcript, reply, token} {
		if strings.Contains(logged, secret) {
			t.Fatalf("diagnostic leaked private value %q: %s", secret, logged)
		}
	}
}

func TestNewPassportConnectionIDIsRandomNonPIIHex(t *testing.T) {
	first, err := newPassportConnectionID()
	if err != nil {
		t.Fatal("connection ID generation failed")
	}
	second, err := newPassportConnectionID()
	if err != nil {
		t.Fatal("connection ID generation failed")
	}
	if len(first) != 32 || first == second {
		t.Fatalf("connection IDs are not fresh 128-bit identifiers: %q %q", first, second)
	}
	if _, err := hex.DecodeString(first); err != nil {
		t.Fatalf("connection ID is not hex encoded: %q", first)
	}
}

func TestPassportRequestDiagnosticsAcceptOnlyHexProxyRequestID(t *testing.T) {
	const serverRequestID = "internal-request-id"
	const proxyRequestID = "A1b2C3d4E5f60718293A4b5c6D7e8F90"
	ctx := withPassportRequestDiagnostics(context.Background(), serverRequestID, proxyRequestID)
	attrs := passportRequestDiagnosticAttrs(ctx)
	if len(attrs) != 4 || attrs[0] != "requestId" || attrs[1] != serverRequestID || attrs[2] != "proxyRequestId" || attrs[3] != strings.ToLower(proxyRequestID) {
		t.Fatalf("unexpected validated request diagnostic attributes: %#v", attrs)
	}

	for _, invalid := range []string{
		"short",
		"0123456789abcdef0123456789abcdeg",
		"0123456789abcdef0123456789abcdef\nforged=true",
		"Bearer test_private_token",
	} {
		invalidCtx := withPassportRequestDiagnostics(context.Background(), serverRequestID, invalid)
		invalidAttrs := passportRequestDiagnosticAttrs(invalidCtx)
		if len(invalidAttrs) != 2 || invalidAttrs[0] != "requestId" || invalidAttrs[1] != serverRequestID {
			t.Fatalf("untrusted proxy request ID was retained in attributes: %#v", invalidAttrs)
		}
	}
}
