package backend

import (
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestLogicVoiceConfirmationAtomicAndReplay(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	expires := iso(time.Now().Add(10 * time.Minute))
	runID := seedLogicAwaitingRun(t, h, fx, "voice_transcription", expires)
	id := newID()
	// Replay an existing proposal whose free-text preview was wrong.
	actions := []Object{{"actionId": id, "entityType": "feeding", "operation": "create", "summary": "已记录 999 ml", "payload": Object{
		"feedingType": "formula", "amountMl": "120.50", "occurredAt": "2026-02-01T10:00:00+08:00",
	}}}
	hash, err := canonicalNativeHash(actions)
	if err != nil {
		t.Fatal(err)
	}
	plan := Object{"actions": actions, "planHash": hash, "expiresAt": expires}
	h.reviewExec(t, "UPDATE ai_runs SET proposed_plan=$1::jsonb WHERE id=$2", plan, runID)
	h.reviewExec(t, "UPDATE task_executions SET result_ref=jsonb_set(result_ref,'{proposedPlan}',$1::jsonb) WHERE id=$2", plan, runID)
	req := &Request{HTTP: httptest.NewRequest("POST", "/", nil), Principal: Principal{UserID: fx.userID}, Params: map[string]string{"id": runID}, Body: Object{"planHash": hash, "actionIds": []any{id}}}
	// A missing voice log fails after the domain write, so the transaction
	// must also roll back both the feeding and the success events.
	if _, err := h.server.confirmNativeAIRun(t.Context(), req); err == nil || !strings.Contains(err.Error(), "voice log") {
		t.Fatalf("expected voice log failure: %v", err)
	}
	var count int
	if err := h.controlDB.QueryRow(t.Context(), `SELECT (SELECT count(*) FROM feeding_records WHERE id=$1)
        +(SELECT count(*) FROM ai_run_events WHERE run_id=$2)+(SELECT count(*) FROM family_changes WHERE family_id=$3)`, id, runID, fx.familyID).Scan(&count); err != nil || count != 0 {
		t.Fatalf("failed confirmation leaked %d effects: %v", count, err)
	}
	h.reviewExec(t, `INSERT INTO agent_voice_logs(id,user_id,family_id,baby_id,prompt,reply,is_async,is_fast_path,acknowledged,created_at)
        VALUES($1,$2,$3,$4,'test_voice','test_pending',true,false,false,NOW())`, runID, fx.userID, fx.familyID, fx.babyID)
	for range 2 {
		result, err := h.server.confirmNativeAIRun(t.Context(), req)
		data := obj(obj(result.Body)["data"])
		if err != nil || data["status"] != "succeeded" || integer(data["appliedActionCount"]) != 1 {
			t.Fatalf("confirm: %v %v", data, err)
		}
	}
	var reply, summary, taskSummary string
	var events, changes int
	err = h.controlDB.QueryRow(t.Context(), `SELECT v.reply,r.result_summary,t.result_ref->>'resultSummary',
        (SELECT count(*) FROM ai_run_events WHERE run_id=r.id AND event_type='run_succeeded'),
        (SELECT count(*) FROM family_changes WHERE family_id=$2)
        FROM ai_runs r JOIN task_executions t ON t.id=r.id JOIN agent_voice_logs v ON v.id=r.id
        JOIN feeding_records f ON f.id=t.result_ref->>'feedingId' AND f.family_id=$2 AND f.baby_id=$3
        WHERE r.id=$1 AND t.status='succeeded' AND f.amount_ml=120.5 AND f.occurred_at='2026-02-01 02:00:00Z'`, runID, fx.familyID, fx.babyID).Scan(&reply, &summary, &taskSummary, &events, &changes)
	if err != nil || events != 1 || changes != 1 || reply != summary || taskSummary != summary || strings.Contains(summary, "999") || !strings.Contains(summary, "120.5 ml") || !strings.Contains(summary, "02:00:00") {
		t.Fatalf("reply=%q summary=%q task=%q events=%d changes=%d err=%v", reply, summary, taskSummary, events, changes, err)
	}
}
