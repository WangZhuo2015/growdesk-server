package backend

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"
	"testing"
	"time"
)

func TestPassportTTSStageDiagnosticsKeepTypedEvidenceWithoutInputOrRawErrors(t *testing.T) {
	var logs bytes.Buffer
	s := &Server{Log: slog.New(slog.NewJSONHandler(&logs, nil))}
	ctx := s.withPassportTTSStageLogging(context.Background(), "local-sherpa")
	observer, ok := ctx.Value(passportTTSStageObserverKey{}).(passportTTSStageObserver)
	if !ok {
		t.Fatal("stage observer not installed")
	}
	observer("sherpa", 20*time.Second, 0, passportTTSFailure("TTS_PROVIDER_TIMEOUT", "test_private_reply_and_key", true))
	observer("ffmpeg", 12*time.Millisecond, 4800, nil)
	observer("sherpa", time.Millisecond, 0, errors.New("test_private_raw_error"))
	if strings.Contains(logs.String(), "test_private") {
		t.Fatal("stage diagnostic exposed untrusted details")
	}
	decoder := json.NewDecoder(&logs)
	for i, expected := range []struct {
		stage, code     string
		elapsed, output int
	}{
		{"sherpa", "TTS_PROVIDER_TIMEOUT", 20000, 0},
		{"ffmpeg", "PROCESS_EXITED", 12, 4800},
		{"sherpa", "TTS_PROVIDER_FAILED", 1, 0},
	} {
		var row map[string]any
		if err := decoder.Decode(&row); err != nil {
			t.Fatal(err)
		}
		if row["msg"] != "passport synthesis stage" || row["phase"] != expected.stage || row["code"] != expected.code || row["elapsedMs"] != float64(expected.elapsed) || row["outputBytes"] != float64(expected.output) {
			t.Fatalf("stage %d evidence differs: %#v", i, row)
		}
	}
}

func TestPassportTTSStageObserverIsScopedToTurnContext(t *testing.T) {
	parent := context.Background()
	ctx := (&Server{}).withPassportTTSStageLogging(parent, "local-sherpa")
	if ctx != parent {
		t.Fatal("nil logger changed turn context")
	}
	var first, second bytes.Buffer
	s1 := &Server{Log: slog.New(slog.NewJSONHandler(&first, nil))}
	s2 := &Server{Log: slog.New(slog.NewJSONHandler(&second, nil))}
	if s1.withPassportTTSStageLogging(parent, "openai-compatible") != parent {
		t.Fatal("local process observer was installed for a remote provider")
	}
	c1 := s1.withPassportTTSStageLogging(parent, "local-sherpa")
	c2 := s2.withPassportTTSStageLogging(parent, "local-espeak")
	c1.Value(passportTTSStageObserverKey{}).(passportTTSStageObserver)("sherpa", time.Millisecond, 100, nil)
	if second.Len() != 0 || !strings.Contains(first.String(), "local-sherpa") || parent.Value(passportTTSStageObserverKey{}) != nil {
		t.Fatal("stage observer escaped its connection context")
	}
	c2.Value(passportTTSStageObserverKey{}).(passportTTSStageObserver)("espeak", time.Millisecond, 50, nil)
	if strings.Contains(second.String(), "local-sherpa") || !strings.Contains(second.String(), "local-espeak") {
		t.Fatal("stage observer mixed provider evidence")
	}
}
