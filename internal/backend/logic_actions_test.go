package backend

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

func expectLogicProviderFailure(t *testing.T, err error) {
	t.Helper()
	var failure *nativeProviderError
	if !errors.As(err, &failure) {
		t.Fatalf("expected provider failure, got %v", err)
	}
}

func TestLogicActionCompatibleStreamRejectsFailureAndTruncation(t *testing.T) {
	cases := []struct {
		name   string
		stream string
	}{
		{
			name: "error frame after partial text",
			stream: "data: {\"choices\":[{\"delta\":{\"content\":\"partial reply\"}}]}\n\n" +
				"data: {\"error\":{\"message\":\"test_provider_failure\"}}\n\n" +
				"data: [DONE]\n\n",
		},
		{
			name: "length finish reason",
			stream: "data: {\"choices\":[{\"delta\":{\"content\":\"partial reply\"},\"finish_reason\":\"length\"}]}\n\n" +
				"data: [DONE]\n\n",
		},
		{
			name: "truncated structured action",
			stream: "data: {\"choices\":[{\"delta\":{\"content\":\"{\\\"text\\\":\\\"reply\\\",\\\"actions\\\":\"}}]}\n\n" +
				"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\n" +
				"data: [DONE]\n\n",
		},
		{
			name: "tool call without arguments",
			stream: "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\n\n" +
				"data: [DONE]\n\n",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			result, err := readNativeAIStream(strings.NewReader(tc.stream), nil)
			expectLogicProviderFailure(t, err)
			if result.Text != "" || len(result.Actions) != 0 {
				t.Fatalf("failed stream returned a usable result: %#v", result)
			}
		})
	}
}

func TestLogicActionCompatibleNonStreamRejectsFailureAndKeepsActions(t *testing.T) {
	action := Object{"actionId": "123e4567-e89b-12d3-a456-426614174000", "entityType": "feeding", "operation": "create",
		"payload": Object{"feedingType": "formula", "occurredAt": "2026-12-12T12:00:00Z"}}
	for _, object := range []Object{
		{"error": Object{"message": "test_provider_failure"}, "choices": []any{Object{"message": Object{"content": "partial"}}}},
		{"choices": []any{Object{"finish_reason": "length", "message": Object{"content": "partial"}}}},
		{"choices": []any{Object{"finish_reason": "tool_calls", "message": Object{"content": "partial"}}}},
		{"choices": []any{Object{"finish_reason": "function_call", "message": Object{"content": "partial"}}}},
		{"choices": []any{Object{"finish_reason": "stop", "message": Object{"content": `{"text":"partial","actions":`}}}},
	} {
		_, err := parseNativeChatCompletion(object, "test_model", nil)
		expectLogicProviderFailure(t, err)
	}

	object := Object{"model": "test_model", "choices": []any{Object{
		"finish_reason": "tool_calls",
		"message":       Object{"tool_calls": []any{Object{"function": Object{"arguments": mustJSONText(t, Object{"actions": []any{action}})}}}},
	}}}
	result, err := parseNativeChatCompletion(object, "test_default", nil)
	if err != nil || len(result.Actions) != 1 || result.Actions[0].ActionID != text(action["actionId"]) {
		t.Fatalf("non-stream tool action was lost: result=%#v error=%v", result, err)
	}

	for _, raw := range []string{"[link](https://test.invalid)", "```text\n[example](https://test.invalid)\n```"} {
		plain, err := parseNativeAssistant(raw)
		if err != nil || plain.Text != raw {
			t.Fatalf("ordinary Markdown was rejected as structured JSON: text=%q error=%v", plain.Text, err)
		}
	}
	if _, err := parseNativeAssistant("```json\n{\"text\":\"truncated\""); err == nil {
		t.Fatal("truncated JSON code fence was accepted as ordinary text")
	}
	unlabeled, err := parseNativeAssistant("```\n{\"text\":\"complete\",\"actions\":[]}\n```")
	if err != nil || unlabeled.Text != "complete" {
		t.Fatalf("unlabeled JSON code fence lost its structured result: result=%#v error=%v", unlabeled, err)
	}
	if _, err := parseNativeAssistant("```\n{\"text\":\"truncated\",\"actions\":"); err == nil {
		t.Fatal("truncated unlabeled JSON code fence was accepted as ordinary text")
	}
}

func mustJSONText(t *testing.T, value any) string {
	t.Helper()
	raw, err := jsonText(value)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func TestLogicActionProposalAndCompletionSummariesUseRecordFields(t *testing.T) {
	contract, err := LoadContract()
	if err != nil {
		t.Fatal(err)
	}
	server := &Server{Contract: contract}
	action, err := server.normalizeNativeProposalAction(nativeAIAction{
		ActionID: "123e4567-e89b-12d3-a456-426614174000", EntityType: "feeding", Operation: "create",
		Summary: "模型声称已记录 999 ml",
		Payload: Object{"feedingType": "formula", "occurredAt": "2026-12-12T12:34:56Z", "amountMl": json.Number("120.5"),
			"userId": "test_untrusted_user", "babyId": "test_untrusted_baby", "unexpectedField": "discarded"},
	})
	if err != nil {
		t.Fatal(err)
	}
	if action.Summary == "模型声称已记录 999 ml" || !strings.Contains(action.Summary, "120.5 ml") || !strings.Contains(action.Summary, "2026-12-12T12:34:56Z") {
		t.Fatalf("proposal preview did not use canonical record fields: %q", action.Summary)
	}
	if _, exists := action.Payload["userId"]; exists {
		t.Fatal("proposal retained a model-supplied user id")
	}
	if _, exists := action.Payload["unexpectedField"]; exists {
		t.Fatal("proposal retained a field confirmation will discard")
	}
	if text(action.Payload["source"]) != "ai_chat" || text(action.Payload["sourceAgent"]) != "ai_chat" {
		t.Fatal("proposal does not show the server-selected source")
	}
	if _, err = server.normalizeNativeProposalAction(nativeAIAction{
		ActionID: "123e4567-e89b-12d3-a456-426614174001", EntityType: "feeding", Operation: "create",
		Payload: Object{"feedingType": "formula", "occurredAt": "2026-12-12T12:34:56Z", "amountMl": json.Number("1.00006")},
	}); err == nil {
		t.Fatal("proposal accepted an amount the feeding column would round")
	}

	summary := nativeFeedingSummary(Object{"feedingType": "formula", "occurredAt": "2026-12-12T12:34:56Z", "amountMl": "120.5"}, "已记录")
	if !strings.Contains(summary, "120.5 ml") || !strings.Contains(summary, "2026-12-12T12:34:56Z") || strings.Contains(summary, "999") {
		t.Fatalf("completion summary is not based on the persisted record: %q", summary)
	}
}

func seedLogicAwaitingRun(t *testing.T, h *reviewBoundariesPG, fx *reviewTenantFixture, kind, expiresAt string) string {
	t.Helper()
	runID, sessionID := newID(), newID()
	plan := Object{"planHash": "test_plan_hash", "actions": []any{Object{"actionId": "123e4567-e89b-12d3-a456-426614174000"}}, "expiresAt": expiresAt}
	result, err := jsonText(Object{"text": "待确认，尚未写入照护记录。", "proposedPlan": plan, "llm": Object{"model": "test_model"}})
	if err != nil {
		t.Fatal(err)
	}
	proposed, err := jsonText(plan)
	if err != nil {
		t.Fatal(err)
	}
	input := Object{"version": 1, "userId": fx.userID, "familyId": fx.familyID, "babyId": fx.babyID}
	outbox, err := jsonText(Object{"__native": input})
	if err != nil {
		t.Fatal(err)
	}
	h.reviewExec(t, `INSERT INTO ai_sessions(id,user_id,baby_id,title,context_type,created_at,updated_at)
		VALUES($1,$2,$3,'Test action','general',NOW(),NOW())`, sessionID, fx.userID, fx.babyID)
	h.reviewExec(t, `INSERT INTO task_executions(id,kind,owner_scope,status,attempt,max_attempts,fence_token,next_event_seq,result_ref,created_at,updated_at)
		VALUES($1,$2,$3,'awaiting_confirmation',1,3,1,0,$4::jsonb,NOW(),NOW())`, runID, kind, "user:"+fx.userID, result)
	h.reviewExec(t, `INSERT INTO task_outbox(id,type,aggregate_id,payload_version,payload,phase_key,dispatch_state,next_dispatch_at,created_at)
		VALUES($1,$2,$3,1,$4::jsonb,'native-initial','parked',NOW(),NOW())`, newID(), kind, runID, outbox)
	h.reviewExec(t, `INSERT INTO ai_runs(id,session_id,user_id,baby_id,last_event_seq,result_summary,proposed_plan,created_at,updated_at)
		VALUES($1,$2,$3,$4,0,'待确认，尚未写入照护记录。',$5::jsonb,NOW(),NOW())`, runID, sessionID, fx.userID, fx.babyID, proposed)
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		for _, cleanup := range []struct {
			query string
			id    string
		}{
			{`DELETE FROM agent_voice_logs WHERE id=$1`, runID},
			{`DELETE FROM ai_run_events WHERE run_id=$1`, runID},
			{`DELETE FROM ai_runs WHERE id=$1`, runID},
			{`DELETE FROM ai_sessions WHERE id=$1`, sessionID},
			{`DELETE FROM task_outbox WHERE aggregate_id=$1`, runID},
			{`DELETE FROM task_executions WHERE id=$1`, runID},
		} {
			if _, err := h.controlDB.Exec(ctx, cleanup.query, cleanup.id); err != nil {
				t.Error(err)
			}
		}
	})
	return runID
}

func TestLogicActionExpiredConfirmationIsReaped(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	runID := seedLogicAwaitingRun(t, h, fx, "ai_chat_run", time.Now().Add(-time.Minute).UTC().Format(time.RFC3339Nano))
	legacyTenant := newLogicTenant(t, h)
	legacyID := seedLogicAwaitingRun(t, h, legacyTenant, "legacy_confirmable_task", time.Now().Add(-time.Minute).UTC().Format(time.RFC3339Nano))
	changed, err := h.server.ReconcileNativeTasks(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if changed < 1 {
		t.Fatal("expired confirmation was not reaped")
	}
	var status, code, dispatch string
	var summary string
	var draftPresent bool
	if err = h.controlDB.QueryRow(t.Context(), `SELECT t.status,t.error_details->>'code',o.dispatch_state,r.result_summary,r.proposed_plan IS NOT NULL
		FROM task_executions t JOIN task_outbox o ON o.aggregate_id=t.id JOIN ai_runs r ON r.id=t.id WHERE t.id=$1`, runID).
		Scan(&status, &code, &dispatch, &summary, &draftPresent); err != nil {
		t.Fatal(err)
	}
	if status != "failed" || code != "CONFIRMATION_EXPIRED" || dispatch != "closed" || !draftPresent || !strings.Contains(summary, "草稿已保留") {
		t.Fatalf("expired run was not finalized with its draft retained: status=%q code=%q dispatch=%q summary=%q draft=%t", status, code, dispatch, summary, draftPresent)
	}
	var active int
	if err = h.controlDB.QueryRow(t.Context(), `SELECT count(*) FROM task_executions WHERE owner_scope=$1 AND status IN ('queued','running','cancelling','awaiting_confirmation')`, "user:"+fx.userID).Scan(&active); err != nil {
		t.Fatal(err)
	}
	if active != 0 {
		t.Fatalf("expired task still consumes quota: %d", active)
	}
	var legacyStatus string
	if err = h.controlDB.QueryRow(t.Context(), `SELECT status FROM task_executions WHERE id=$1`, legacyID).Scan(&legacyStatus); err != nil {
		t.Fatal(err)
	}
	if legacyStatus != "awaiting_confirmation" {
		t.Fatalf("expiration sweep changed a non-native task: status=%q", legacyStatus)
	}
}

func TestLogicActionVoiceCancelRetryUpdatesOneLog(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	runID := seedLogicAwaitingRun(t, h, fx, "voice_transcription", time.Now().Add(10*time.Minute).UTC().Format(time.RFC3339Nano))
	h.reviewExec(t, `INSERT INTO agent_voice_logs(id,user_id,family_id,baby_id,prompt,reply,is_async,is_fast_path,acknowledged,created_at)
		VALUES($1,$2,$3,$4,'test first transcript','test pending reply',true,false,false,NOW())`, runID, fx.userID, fx.familyID, fx.babyID)

	tx, err := h.server.DB.Begin(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if err = cancelTaskTx(t.Context(), tx, runID); err != nil {
		rollback(tx)
		t.Fatal(err)
	}
	if err = tx.Commit(t.Context()); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GROWDESK_AI_PROVIDER", "fixture")
	t.Setenv("GROWDESK_AI_FIXTURE_TEXT", "test retry fixture")
	t.Setenv("GROWDESK_AI_FIXTURE_RESPONSE", "")
	request := &Request{Params: map[string]string{"id": runID}, Principal: Principal{UserID: fx.userID}}
	result, err := h.server.retryNativeAIRun(t.Context(), request)
	if err != nil || result.Status != 202 {
		t.Fatalf("cancelled voice run was not retryable: result=%#v error=%v", result, err)
	}

	input := nativeTaskInput{Version: 1, UserID: fx.userID, FamilyID: fx.familyID, BabyID: fx.babyID}
	retryTx, err := h.server.DB.Begin(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if err = upsertNativeVoiceLog(t.Context(), retryTx, nativeTaskLease{ID: runID}, input, "test retry transcript", "test latest voice result"); err != nil {
		rollback(retryTx)
		t.Fatalf("retry collided with the first attempt's log: %v", err)
	}
	if err = retryTx.Commit(t.Context()); err != nil {
		t.Fatal(err)
	}
	var count int
	var prompt, reply string
	if err = h.controlDB.QueryRow(t.Context(), `SELECT count(*),max(prompt),max(reply) FROM agent_voice_logs WHERE id=$1`, runID).Scan(&count, &prompt, &reply); err != nil {
		t.Fatal(err)
	}
	if count != 1 || prompt != "test retry transcript" || reply != "test latest voice result" {
		t.Fatalf("voice log did not converge to the retry result: count=%d prompt=%q reply=%q", count, prompt, reply)
	}
	var status, summary string
	if err = h.controlDB.QueryRow(t.Context(), `SELECT t.status,r.result_summary FROM task_executions t JOIN ai_runs r ON r.id=t.id WHERE t.id=$1`, runID).Scan(&status, &summary); err != nil {
		t.Fatal(err)
	}
	if status != "queued" || !strings.Contains(summary, "正在重试") {
		t.Fatalf("retry status is misleading: status=%q summary=%q", status, summary)
	}
}
