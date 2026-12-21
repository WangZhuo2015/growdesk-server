//go:build linux && !race

package backend

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"strings"
	"testing"
	"time"
)

func TestPassportTTSStageDiagnosticsObserveInstalledLocalPipeline(t *testing.T) {
	requireLocalPassportTTSAcceptance(t)
	config := localPassportTTSSherpaTestConfig(t)
	config.timeout = 20 * time.Second
	config.tempParent = t.TempDir()
	var logs bytes.Buffer
	s := &Server{Log: slog.New(slog.NewJSONHandler(&logs, nil))}
	ctx := s.withPassportTTSStageLogging(withPassportConnectionID(context.Background(), "test_connection"), "local-sherpa")
	pcm, err := synthesizeLocalPassportTTS(ctx, config, "这是隔离的语音测试。")
	if err != nil || !validLocalPassportTTSPCM(pcm) || passportPCMPeak(pcm) == 0 {
		t.Fatalf("installed pipeline produced invalid speech: bytes=%d err=%v", len(pcm), err)
	}
	decoder := json.NewDecoder(&logs)
	for _, expected := range []string{"sherpa", "ffmpeg"} {
		var event Object
		if err := decoder.Decode(&event); err != nil {
			t.Fatal(err)
		}
		if event["phase"] != expected || event["code"] != "PROCESS_EXITED" || event["connectionId"] != "test_connection" || event["outputBytes"].(float64) <= 0 || event["elapsedMs"].(float64) <= 0 {
			t.Fatalf("missing actual stage evidence: %#v", event)
		}
		for _, forbidden := range []string{"这是隔离", "Authorization", "Bearer", "/srv/", "/tmp/"} {
			raw, _ := json.Marshal(event)
			if strings.Contains(string(raw), forbidden) {
				t.Fatal("local pipeline diagnostic exposed input or execution details")
			}
		}
	}
	var extra Object
	if err := decoder.Decode(&extra); err != io.EOF {
		t.Fatalf("unexpected stage diagnostic: %#v err=%v", extra, err)
	}
	assertLocalPassportTTSTempParentEmpty(t, config.tempParent)
}
