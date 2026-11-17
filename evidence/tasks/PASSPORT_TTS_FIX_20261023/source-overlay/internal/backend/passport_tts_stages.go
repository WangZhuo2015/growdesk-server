package backend

import (
	"context"
	"io"
	"time"
)

type passportTTSStageObserverKey struct{}
type passportTTSStageObserver func(string, time.Duration, int64, error)

// Carry the observer with the turn, keeping simultaneous connections separate.
// Only fixed stage names, typed codes and numeric measurements reach logs.
func (s *Server) withPassportTTSStageLogging(ctx context.Context, provider string) context.Context {
	if s.Log == nil || (provider != "local-sherpa" && provider != "local-espeak") {
		return ctx
	}
	observer := passportTTSStageObserver(func(stage string, elapsed time.Duration, outputBytes int64, err error) {
		// This observes process exit; the caller still validates the WAV/PCM.
		// A successful process must not imply valid or complete speech output.
		code := "PROCESS_EXITED"
		if err != nil {
			code = safePassportVoiceCode(text(passportTTSErrorEvent("", err)["code"]))
		}
		attrs := []any{"phase", stage, "provider", provider, "code", code,
			"elapsedMs", elapsed.Milliseconds(), "outputBytes", outputBytes}
		if connectionID := passportConnectionID(ctx); connectionID != "" {
			attrs = append(attrs, "connectionId", connectionID)
		}
		s.Log.Info("passport synthesis stage", attrs...)
	})
	return context.WithValue(ctx, passportTTSStageObserverKey{}, observer)
}

func runObservedLocalPassportTTSStep(ctx context.Context, config localPassportTTSConfig, stage, executable string, argv []string, stdin io.Reader, stdout *localPassportTTSBoundedWriter, tempDir string) error {
	started := time.Now()
	err := runLocalPassportTTSStep(ctx, config, executable, argv, stdin, stdout, tempDir)
	if observer, ok := ctx.Value(passportTTSStageObserverKey{}).(passportTTSStageObserver); ok {
		observer(stage, time.Since(started), stdout.written, err)
	}
	return err
}
