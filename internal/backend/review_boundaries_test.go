package backend

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestUpgradeHeaderKeepsOrdinaryRequestBudget(t *testing.T) {
	contract, err := LoadContract()
	if err != nil {
		t.Fatal(err)
	}
	server := &Server{Contract: contract, Config: Config{RequestTimeout: time.Second}, slots: make(chan struct{}, 1),
		Handlers: map[string]Handler{}, Public: map[string]bool{}, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	server.Register("getHealthLive", true, func(ctx context.Context, _ *Request) (Result, error) {
		if _, ok := ctx.Deadline(); !ok {
			t.Fatal("ordinary request lost its deadline")
		}
		return Result{Stream: func(w http.ResponseWriter) error {
			if len(server.slots) != 1 {
				t.Fatal("ordinary stream released its slot early")
			}
			w.WriteHeader(200)
			return nil
		}}, nil
	})
	request := httptest.NewRequest("GET", "/health/live", nil)
	request.Header.Set("Connection", "Upgrade")
	request.Header.Set("Upgrade", "websocket")
	response := httptest.NewRecorder()
	server.ServeHTTP(response, request)
	if response.Code != 200 || len(server.slots) != 0 {
		t.Fatalf("unexpected response or leaked slot: %d", response.Code)
	}
}

func TestPrivateTaskPushPayload(t *testing.T) {
	for _, platform := range []string{"web", "ios"} {
		payload := nativeTaskPushPayload(platform, "test_notification")
		alert := payload
		if platform == "ios" {
			alert = obj(obj(payload["aps"])["alert"])
		}
		data := obj(payload["data"])
		if alert["body"] != "有新的助手结果，请打开应用查看" || alert["title"] != "任务已更新" || len(data) != 1 || data["runId"] != "test_notification" {
			t.Fatalf("%s push must use generic copy and a run reference", platform)
		}
	}
}

func TestMcpDefaultDoseBoundaries(t *testing.T) {
	if dose, ok := mcpDefaultDose(Object{}); !ok || dose != "1" {
		t.Fatal("missing default dose")
	}
	for _, v := range []any{nil, false, Object{}, []any{1}, 0, -1, math.NaN(), math.Inf(1), "NaN", "Infinity", "1e400", json.Number("0.000001"), "10000000", "0x1p1"} {
		if _, ok := mcpDefaultDose(Object{"defaultDose": v}); ok {
			t.Errorf("accepted invalid dose %v", v)
		}
	}
	for _, v := range []any{json.Number("0.00001"), 1.25, "9999999.99999"} {
		if dose, ok := mcpDefaultDose(Object{"defaultDose": v}); !ok || dose != text(v) {
			t.Errorf("changed valid dose %v", v)
		}
	}
}
