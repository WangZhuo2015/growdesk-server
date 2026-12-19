package backend

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestFamilyNotificationCompatibilityIntegration(t *testing.T) {
	h := newPassportConfirmationPG(t)
	s := h.server
	s.Config = Config{JWTSecret: randomHex(32), RequestTimeout: 10 * time.Second, MaxBodyBytes: 4096}
	s.Log = slog.Default()
	s.slots = make(chan struct{}, 2)
	s.hashSlots = make(chan struct{}, 2)
	s.Handlers = make(map[string]Handler)
	s.Public = make(map[string]bool)
	s.registerAuth()
	s.registerCare()
	s.registerNotifications()

	ctx := t.Context()
	fx := newPassportConfirmationFixture(t, s.DB)
	if _, err := s.DB.Exec(ctx, `INSERT INTO user_sync_states(user_id,epoch,cursor,updated_at)
		VALUES($1,$2,0,NOW()) ON CONFLICT(user_id) DO NOTHING`, fx.userID, newID()); err != nil {
		t.Fatal("failed to prepare test user sync state")
	}
	t.Cleanup(func() {
		cleanupCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if _, err := s.DB.Exec(cleanupCtx, `DELETE FROM task_outbox WHERE aggregate_id IN
			(SELECT id FROM task_executions WHERE owner_scope=$1 AND kind='family_record_notification')`, "family:"+fx.familyID); err != nil {
			t.Error("failed to clean up family notification outbox tasks")
		}
		if _, err := s.DB.Exec(cleanupCtx, `DELETE FROM task_executions WHERE owner_scope=$1 AND kind='family_record_notification'`, "family:"+fx.familyID); err != nil {
			t.Error("failed to clean up family notification tasks")
		}
	})

	tokens, err := s.createSession(ctx, s.DB, fx.userID, "test_notification_device", "")
	if err != nil {
		t.Fatal("failed to create test session")
	}
	request := func(method, path, token string, body Object) (int, Object) {
		t.Helper()
		var raw []byte
		if body != nil {
			var marshalErr error
			raw, marshalErr = json.Marshal(body)
			if marshalErr != nil {
				t.Fatal("request encoding failed")
			}
		}
		req := httptest.NewRequest(method, path, bytes.NewReader(raw))
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		w := httptest.NewRecorder()
		s.ServeHTTP(w, req)
		var result Object
		if err := json.Unmarshal(w.Body.Bytes(), &result); err != nil {
			t.Fatalf("%s %s returned invalid JSON", method, path)
		}
		return w.Code, result
	}
	assertPreference := func(result Object, babyID, timeZone string, enabled bool, quietStart, quietEnd string) {
		t.Helper()
		pref := obj(result["data"])
		if pref == nil || text(pref["babyId"]) != babyID || text(pref["timeZone"]) != timeZone {
			t.Fatalf("unexpected notification preference scope or timezone")
		}
		if obj(pref["kinds"])["family_record"] != enabled {
			t.Fatalf("unexpected family_record notification setting")
		}
		if quietStart == "" {
			if pref["quietHours"] != nil {
				t.Fatalf("expected no quiet hours")
			}
			return
		}
		quiet := obj(pref["quietHours"])
		if text(quiet["start"]) != quietStart || text(quiet["end"]) != quietEnd {
			t.Fatalf("unexpected quiet hours")
		}
	}

	const preferencePath = "/api/v1/me/notification-preferences"
	unauthorizedGetStatus, unauthorizedGet := request(http.MethodGet, preferencePath, "", nil)
	if unauthorizedGetStatus != http.StatusUnauthorized || text(obj(unauthorizedGet["error"])["code"]) != "UNAUTHORIZED" {
		t.Fatal("notification preference GET must require authentication")
	}
	preferenceBody := Object{
		"babyId": fx.babyID, "timeZone": "UTC",
		"kinds":      Object{"family_record": false},
		"quietHours": Object{"start": "22:15", "end": "06:45"},
	}
	unauthorizedPutStatus, unauthorizedPut := request(http.MethodPut, preferencePath, "", preferenceBody)
	if unauthorizedPutStatus != http.StatusUnauthorized || text(obj(unauthorizedPut["error"])["code"]) != "UNAUTHORIZED" {
		t.Fatal("notification preference PUT must require authentication")
	}

	var familyTimeZone string
	if err := s.DB.QueryRow(ctx, `SELECT timezone FROM families WHERE id=$1`, fx.familyID).Scan(&familyTimeZone); err != nil {
		t.Fatal("failed to read test family timezone")
	}
	babyPath := preferencePath + "?babyId=" + fx.babyID
	status, result := request(http.MethodGet, babyPath, tokens.AccessToken, nil)
	if status != http.StatusOK {
		t.Fatalf("default notification preference GET returned status %d", status)
	}
	assertPreference(result, fx.babyID, familyTimeZone, true, "", "")

	status, result = request(http.MethodPut, preferencePath, tokens.AccessToken, preferenceBody)
	if status != http.StatusOK {
		t.Fatalf("notification preference PUT returned status %d", status)
	}
	assertPreference(result, fx.babyID, "UTC", false, "22:15", "06:45")
	status, result = request(http.MethodGet, babyPath, tokens.AccessToken, nil)
	if status != http.StatusOK {
		t.Fatalf("updated notification preference GET returned status %d", status)
	}
	assertPreference(result, fx.babyID, "UTC", false, "22:15", "06:45")

	createPath := "/api/v1/babies/" + fx.babyID + "/records/feeding"
	status, result = request(http.MethodPost, createPath, tokens.AccessToken, Object{
		"feedingType": "formula", "occurredAt": time.Now().UTC().Format(time.RFC3339), "amountMl": "120",
	})
	if status != http.StatusCreated {
		t.Fatalf("real feeding record creation returned status %d", status)
	}
	recordID := text(obj(result["data"])["id"])
	if recordID == "" {
		t.Fatal("feeding record creation returned no record id")
	}
	var compatibleTasks int
	if err := s.DB.QueryRow(ctx, `SELECT count(*) FROM task_executions t
		JOIN task_outbox o ON o.aggregate_id=t.id
		WHERE t.kind='family_record_notification' AND t.owner_scope=$1
		AND o.type='family_record_notification' AND o.phase_key='native-initial'
		AND o.dispatch_state='active'
		AND t.status='queued' AND o.payload->'__native'->'familyRecord'->'contentSnapshot'->>'body' <> ''
		AND o.payload->'__native'->'familyRecord'->>'recordId'=$2`, "family:"+fx.familyID, recordID).Scan(&compatibleTasks); err != nil {
		t.Fatal("failed to inspect compatibility notification task")
	}
	if compatibleTasks != 1 {
		t.Fatalf("expected one queued compatibility notification task for the real record, found %d", compatibleTasks)
	}
}
