package backend

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestLogicMcpProductInputs(t *testing.T) {
	for _, raw := range []any{false, Object{"a": -1.0}, Object{"a": Object{"amount": "5"}}, Object{"a": Object{"amount": 1.0, "unit": 2.0}}, Object{"vitamin_d": 1.0, "vitaminD": 2.0}} {
		if _, ok := normalizeMcpNutrients(raw); ok {
			t.Fatalf("accepted invalid nutrients %v", raw)
		}
	}
	for _, args := range []Object{{"name": "a", "defaultdose": 1.0}, {"name": "a", "unitName": true}, {"name": "a", "nutrients": nil}, {"name": 42}, {"name": "a", "brand": strings.Repeat("测", 101)}} {
		if validMcpProductArgs(args) {
			t.Fatalf("accepted invalid args %v", args)
		}
	}
	if !validMcpProductArgs(Object{"name": strings.Repeat("测", 100)}) {
		t.Fatal("counted bytes as characters")
	}
	for _, dose := range []string{"1.111111", "9999999.9999900001", "1.5e-5"} {
		if _, ok := mcpDefaultDose(Object{"defaultDose": json.Number(dose)}); ok {
			t.Fatalf("rounded %s", dose)
		}
	}
	if _, ok := mcpDefaultDose(Object{"defaultDose": json.Number("1e-5")}); !ok {
		t.Fatal("exact decimal rejected")
	}
	if _, err := mcpChildHeaders(Object{"Idempotency-Key": "  "}, ""); err == nil {
		t.Fatal("blank key accepted")
	}
}

func newLogicTenant(t *testing.T, h *reviewBoundariesPG) *reviewTenantFixture {
	t.Helper()
	fx := newReviewTenantFixture(t, h.controlDB)
	t.Cleanup(func() {
		// Receipts intentionally outlive the family in the production schema.
		if _, err := h.controlDB.Exec(context.Background(), `DELETE FROM idempotency_receipts WHERE actor_id=$1 AND scope_id=$2`, fx.userID, fx.familyID); err != nil {
			t.Error(err)
		}
	})
	return fx
}

func logicMcpRequest(t *testing.T, h *reviewBoundariesPG, fx *reviewTenantFixture) func(Object) *Request {
	t.Helper()
	s := h.server
	s.Config = Config{PublicURL: "https://test.invalid", JWTSecret: strings.Repeat("test_", 8)}
	s.Handlers, s.Public = map[string]Handler{}, map[string]bool{}
	s.RegisterBusinessHandlers()
	client, session, grant := newID(), newID(), newID()
	h.reviewExec(t, `INSERT INTO user_sync_states(user_id,epoch,updated_at) VALUES($1,$2,now())`, fx.userID, newID())
	h.reviewExec(t, `INSERT INTO device_sessions(id,user_id,device_label,absolute_expires_at) VALUES($1,$2,'test_device',now()+interval '1 hour')`, session, fx.userID)
	h.reviewExec(t, `INSERT INTO mcp_oauth_clients(client_id,client_name,redirect_uris) VALUES($1,'test_client',ARRAY['https://test.invalid/callback'])`, client)
	t.Cleanup(func() {
		if _, err := h.controlDB.Exec(context.Background(), `DELETE FROM mcp_oauth_clients WHERE client_id=$1`, client); err != nil {
			t.Error(err)
		}
	})
	h.reviewExec(t, `INSERT INTO mcp_oauth_grants(id,client_id,user_id,session_id,family_id,baby_id,scope,resource,expires_at)
		VALUES($1,$2,$3,$4,$5,$6,ARRAY['baby:write'],$7,now()+interval '1 hour')`, grant, client, fx.userID, session, fx.familyID, fx.babyID, s.mcpResourceAudience())
	token, err := s.signMcpAccessToken(Object{"id": grant, "user_id": fx.userID, "session_id": session, "baby_id": fx.babyID, "client_id": client, "resource": s.mcpResourceAudience()}, []string{"baby:write"}, time.Now().Add(time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	return func(body Object) *Request {
		t.Helper()
		raw, err := jsonBytes(body)
		if err != nil {
			t.Fatal(err)
		}
		req := &Request{HTTP: httptest.NewRequest("POST", "/mcp", nil), RawBody: raw}
		if err = decodeJSON(raw, &req.Body); err != nil {
			t.Fatal(err)
		}
		req.HTTP.Header.Set("Authorization", "Bearer "+token)
		return req
	}
}

func TestLogicMcpUpdateAndReplay(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	request := logicMcpRequest(t, h, fx)
	call := func(id any, args Object, wantError bool) Object {
		t.Helper()
		r := request(Object{"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": Object{"name": "create_supplement_product", "arguments": args}})
		result, err := h.server.handleMcpRpc(t.Context(), r)
		if err != nil {
			t.Fatal(err)
		}
		res := obj(result.Body)
		if (res["error"] != nil) != wantError {
			t.Fatalf("unexpected RPC result: %v", res)
		}
		if wantError {
			return nil
		}
		var payload Object
		raw := text(obj(res["result"])["content"].([]Object)[0]["text"])
		if err := decodeJSON([]byte(raw), &payload); err != nil {
			t.Fatal(err)
		}
		return payload
	}
	call(nil, Object{"name": "test_product"}, true)
	call(1, Object{"name": "test_product", "unitName": "test_unit", "defaultDose": 2.5, "notes": "test_notes", "nutrients": Object{"iron": Object{"amount": 0.001, "unit": "mg"}}}, false)
	call(2, Object{"name": "test_product", "brand": "test_brand", "nutrients": Object{"iron": -1}}, true)
	patch := Object{"name": "test_product", "brand": "test_brand"}
	product := obj(call(2, patch, false)["product"])
	if product["defaultDose"] != "2.5" || product["unitName"] != "test_unit" || product["notes"] != "test_notes" || product["brand"] != "test_brand" || text(obj(obj(product["nutrients"])["iron"])["amount"]) != "0.001" || integer(product["version"]) != 2 {
		t.Fatal(product)
	}
	if !boolean(call(2, patch, false)["replayed"]) {
		t.Fatal("retry mutated product")
	}
	call(2, Object{"name": "test_product", "brand": "test_brand", "defaultDose": 1}, true)
	update := Object{"name": "test_product", "defaultDose": 0.25, "nutrients": Object{"iron": 0.002}, "notes": ""}
	product = obj(call(3, update, false)["product"])
	if product["defaultDose"] != "0.25" || product["notes"] != "" || product["brand"] != "test_brand" || text(obj(obj(product["nutrients"])["iron"])["amount"]) != "0.002" {
		t.Fatal(product)
	}
	h.reviewExec(t, `INSERT INTO supplement_products(id,family_id,name,unit_name) VALUES($1,$2,'test_product','test_unit')`, newID(), fx.familyID)
	call(4, patch, true)
	var changes int
	if err := h.controlDB.QueryRow(t.Context(), `SELECT count(*) FROM family_changes WHERE family_id=$1`, fx.familyID).Scan(&changes); err != nil || changes != 3 {
		t.Fatal(changes, err)
	}
}

func TestLogicMcpFeedAndSnapshot(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	req := logicMcpRequest(t, h, fx)
	ctx := t.Context()
	path := "/api/v1/babies/" + fx.babyID
	bridge := func(method, p, key string, body Object, want string) Object {
		t.Helper()
		headers := Object{}
		if key != "" {
			headers["Idempotency-Key"] = key
		}
		res, err := h.server.bridgeMcpDomainRequest(ctx, req(Object{"method": method, "path": p, "body": body, "headers": headers}))
		if want != "" {
			if err == nil || normalizedError(err).Code != want {
				t.Fatalf("expected %s, got %v", want, err)
			}
			return nil
		}
		if err != nil {
			t.Fatalf("%s %s: %v", method, p, err)
		}
		return obj(obj(res.Body)["data"])
	}
	bridge("POST", path+"/records/feeding", "", Object{"feedingType": "breast", "occurredAt": "2026-03-01T01:00:00Z"}, "IDEMPOTENCY_KEY_REQUIRED")
	bridge("POST", path+"/record-snapshots/restore", "", Object{}, "IDEMPOTENCY_KEY_REQUIRED")
	for range 2 {
		bridge("POST", "/api/v1/families/"+fx.familyID+"/nutrition/supplement-products", "test_product", Object{"name": "test_product", "unitName": "test_unit"}, "")
		bridge("POST", path+"/medical-reports", "test_medical", Object{"title": "test_report", "reportDate": "2026-02-01", "growthData": Object{"weightKg": "6.25"}}, "")
		bridge("POST", path+"/vaccines/records", "test_vaccine", Object{"vaccineCode": "test_vaccine", "scheduledDate": "2026-02-01", "recordStatus": "planned"}, "")
	}
	plan := bridge("PUT", path+"/food-plan", "test_plan", Object{"planData": Object{"breakfast": "test_food"}, "baseVersion": "0"}, "")
	deleted := bridge("DELETE", path+"/record-snapshots/food_plan/"+text(plan["id"]), "test_delete", Object{"baseVersion": "1"}, "")
	if text(deleted["version"]) != "2" {
		t.Fatal(deleted)
	}
	for range 2 {
		restored := bridge("POST", path+"/record-snapshots/"+text(deleted["snapshotId"])+"/restore", "test_restore", Object{}, "")
		if text(restored["version"]) != "3" {
			t.Fatal(restored)
		}
	}
	bridge("PUT", path+"/food-plan", "test_stale", Object{"planData": Object{}, "baseVersion": "1"}, "CONCURRENCY_CONFLICT")
	t.Setenv("SESSION_SECRET", strings.Repeat("test_", 8))
	cursor := ""
	for i, want := range []string{"supplement_product", "growth", "medical", "vaccine", "food_plan", "food_plan", "food_plan"} {
		r := &Request{HTTP: httptest.NewRequest("GET", "/?limit=1&cursor="+cursor, nil), Principal: Principal{UserID: fx.userID}}
		res, err := h.server.changeFeed(ctx, r, "family", fx.familyID)
		if err != nil {
			t.Fatal(err)
		}
		data := obj(res.Body)
		items := data["changes"].([]Object)
		if len(items) != 1 || items[0]["entityType"] != want || integer(items[0]["cursor"]) != int64(i+1) || data["hasMore"] != (i != 6) || data["highWater"] != "7" {
			t.Fatalf("page %d: %v", i, data)
		}
		item := items[0]
		if i != 0 && obj(item["payload"])["babyId"] != fx.babyID {
			t.Fatal(item)
		}
		if want == "vaccine" && obj(item["payload"])["administeredDate"] != nil {
			t.Fatal("appointment became an actual dose")
		}
		if i >= 4 && (integer(item["version"]) != int64(i-3) || (item["operation"] == "delete") != (i == 5)) {
			t.Fatal(item)
		}
		if i == 6 && obj(obj(item["payload"])["planData"])["breakfast"] != "test_food" {
			t.Fatal("restore did not include the restored document")
		}
		cursor = text(data["nextCursor"])
	}
	h.reviewExec(t, `UPDATE baby_food_plans SET version=9007199254740993 WHERE baby_id=$1`, fx.babyID)
	bridge("PUT", path+"/food-plan", "test_big", Object{"planData": Object{}, "baseVersion": "9007199254740993"}, "")
	largeDelete := bridge("DELETE", path+"/record-snapshots/food_plan/"+text(plan["id"]), "test_big_delete", Object{"baseVersion": "9007199254740994"}, "")
	bridge("POST", path+"/record-snapshots/"+text(largeDelete["snapshotId"])+"/restore", "test_big_restore", Object{}, "")
	r := &Request{HTTP: httptest.NewRequest("GET", "/?cursor="+cursor, nil), Principal: Principal{UserID: fx.userID}}
	res, err := h.server.changeFeed(ctx, r, "family", fx.familyID)
	if err != nil {
		t.Fatal(err)
	}
	items := obj(res.Body)["changes"].([]Object)
	if len(items) != 3 || items[0]["version"] != "9007199254740994" || items[1]["version"] != "9007199254740995" || items[2]["version"] != "9007199254740996" {
		t.Fatal(items)
	}
}

func TestLogicDailySleepLocalDay(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	insert := func(start string, end any) {
		h.reviewExec(t, `INSERT INTO sleep_records(id,family_id,baby_id,sleep_type,started_at,ended_at,night_waking_count,updated_at)
			VALUES($1,$2,$3,'night',$4,$5,2,now())`, newID(), fx.familyID, fx.babyID, start, end)
	}
	insert("2024-02-29T23:00:00+08:00", "2024-03-01T07:00:00+08:00")
	insert("2024-02-28T23:00:00+08:00", "2024-02-29T00:00:00+08:00")
	insert("2024-03-02T00:00:00+08:00", nil)
	segment := func(day string) Object {
		t.Helper()
		prompt, err := h.server.nativeDailySummaryPrompt(t.Context(), nativeTaskInput{UserID: fx.userID, FamilyID: fx.familyID, BabyID: fx.babyID, Version: 1, TargetDate: day})
		if err != nil {
			t.Fatal(err)
		}
		_, raw, _ := strings.Cut(prompt, "\n")
		var data Object
		if err := decodeJSON([]byte(raw), &data); err != nil {
			t.Fatal(err)
		}
		sleep := obj(data["records"])["sleep"].([]any)
		if len(sleep) != 1 {
			t.Fatal(day, sleep)
		}
		return obj(sleep[0])
	}
	first, second := segment("2024-02-29"), segment("2024-03-01")
	if first["endedAt"] != "2024-02-29T16:00:00.000Z" || second["startedAt"] != first["endedAt"] || first["id"] != second["id"] || second["nightWakingCount"] != nil || integer(first["nightWakingCount"]) != 2 {
		t.Fatal(first, second)
	}
	if open := segment("2024-03-02"); open["endedAt"] != nil {
		t.Fatal("invented end time")
	}
}

func TestLogicClinicalChangeRollback(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	ctx := t.Context()
	// Make the second cursor impossible after inserting the linked measurement.
	h.reviewExec(t, `UPDATE family_sync_states SET cursor=9223372036854775806 WHERE family_id=$1`, fx.familyID)
	r := syntheticNativeRequest(Principal{UserID: fx.userID}, Object{"title": "test_rollback", "reportDate": "2026-04-01", "growthData": Object{"weightKg": "6.25"}})
	r.Params["babyId"] = fx.babyID
	r.RawBody, _ = jsonBytes(r.Body)
	r.HTTP.Header.Set("Idempotency-Key", "test_rollback")
	_, err := h.server.mutateMedicalReport(ctx, r, "create")
	if err == nil || normalizedError(err).Code != "CONCURRENCY_CONFLICT" {
		t.Fatal(err)
	}
	var clean bool
	if err = h.controlDB.QueryRow(ctx, `SELECT cursor=9223372036854775806
		AND NOT EXISTS (SELECT FROM family_changes WHERE family_id=$1)
		AND NOT EXISTS (SELECT FROM growth_measurements WHERE family_id=$1)
		AND NOT EXISTS (SELECT FROM medical_reports WHERE family_id=$1)
		AND NOT EXISTS (SELECT FROM timeline_entries WHERE family_id=$1)
		AND NOT EXISTS (SELECT FROM idempotency_receipts WHERE scope_id=$1)
		FROM family_sync_states WHERE family_id=$1`, fx.familyID).Scan(&clean); err != nil || !clean {
		t.Fatal(clean, err)
	}
}

func TestLogicMcpBatchRollbackAndRetry(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx, other := newLogicTenant(t, h), newLogicTenant(t, h)
	request := logicMcpRequest(t, h, fx)
	path := "/api/v1/babies/" + fx.babyID
	productID := newID()
	h.reviewExec(t, "INSERT INTO supplement_products(id,family_id,name,unit_name) VALUES($1,$2,'test_product','test_unit')", productID, other.familyID)
	record := Object{"supplementName": "test_product", "productId": productID, "occurredAt": "2026-02-01T10:00:00Z", "dose": "0.25"}
	batch := Object{"method": "BATCH", "path": "/api/v1/mcp/atomic-records", "body": Object{"requests": []Object{
		{"method": "PUT", "path": path + "/food-plan", "body": Object{"baseVersion": "0", "planData": Object{"meal": "test_plan"}}, "headers": Object{"Idempotency-Key": "test_plan"}},
		{"method": "POST", "path": path + "/records/supplement", "body": record, "headers": Object{"Idempotency-Key": "test_record"}},
	}}}
	check := func(want int) {
		t.Helper()
		var plans, records, cursor, changes, receipts int
		err := h.controlDB.QueryRow(t.Context(), `SELECT (SELECT count(*) FROM baby_food_plans WHERE family_id=$1),
			(SELECT count(*) FROM supplement_records WHERE family_id=$1),cursor,
			(SELECT count(*) FROM family_changes WHERE family_id=$1),
			(SELECT count(*) FROM idempotency_receipts WHERE scope_id=$1)
			FROM family_sync_states WHERE family_id=$1`, fx.familyID).Scan(&plans, &records, &cursor, &changes, &receipts)
		if err != nil || plans != want || records != want || cursor != want*2 || changes != want*2 || receipts != want*2 {
			t.Fatalf("plans=%d records=%d cursor=%d changes=%d receipts=%d err=%v", plans, records, cursor, changes, receipts, err)
		}
	}
	if _, err := h.server.bridgeMcpDomainRequest(t.Context(), request(batch)); err == nil || normalizedError(err).Code != "SUPPLEMENT_PRODUCT_NOT_FOUND" || integer(obj(normalizedError(err).Details)["batchIndex"]) != 1 {
		t.Fatalf("expected rejection at the second item: %v", err)
	}
	check(0)
	delete(record, "productId")
	for range 2 {
		if _, err := h.server.bridgeMcpDomainRequest(t.Context(), request(batch)); err != nil {
			t.Fatal(err)
		}
		check(1)
	}
}

func TestLogicSnapshotRechecksProduct(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	for _, kind := range []string{"feeding", "supplement"} {
		id, product := newID(), newID()
		want := "SUPPLEMENT_PRODUCT_NOT_FOUND"
		if kind == "feeding" {
			want = "FORMULA_PRODUCT_NOT_FOUND"
			h.reviewExec(t, "INSERT INTO formula_products(id,family_id,brand,name,updated_at) VALUES($1,$2,'test_brand','test_product',now())", product, fx.familyID)
			h.reviewExec(t, "INSERT INTO feeding_records(id,family_id,baby_id,feeding_type,occurred_at,formula_product_id,updated_at) VALUES($1,$2,$3,'formula',now(),$4,now())", id, fx.familyID, fx.babyID, product)
		} else {
			h.reviewExec(t, "INSERT INTO supplement_products(id,family_id,name,unit_name) VALUES($1,$2,'test_product','test_unit')", product, fx.familyID)
			h.reviewExec(t, "INSERT INTO supplement_records(id,family_id,baby_id,supplement_name,occurred_at,product_id,updated_at) VALUES($1,$2,$3,'test_product',now(),$4,now())", id, fx.familyID, fx.babyID, product)
		}
		del, err := h.server.deleteRecordWithSnapshot(t.Context(), &Request{HTTP: httptest.NewRequest("DELETE", "/", nil), Principal: Principal{UserID: fx.userID}, Params: map[string]string{"entityId": id, "entityType": kind, "babyId": fx.babyID}})
		if err != nil {
			t.Fatal(err)
		}
		snapshot := text(obj(obj(del.Body)["data"])["snapshotId"])
		if kind == "feeding" {
			h.reviewExec(t, "UPDATE formula_products SET deleted_at=now() WHERE id=$1", product)
		} else {
			h.reviewExec(t, "UPDATE supplement_products SET deleted_at=now() WHERE id=$1", product)
		}
		_, err = h.server.restoreRecordSnapshot(t.Context(), &Request{HTTP: httptest.NewRequest("POST", "/", nil), Principal: Principal{UserID: fx.userID}, Params: map[string]string{"snapshotId": snapshot, "babyId": fx.babyID}})
		if err == nil || normalizedError(err).Code != want {
			t.Fatalf("%s restore should reject deleted product: %v", kind, err)
		}
		var restored bool
		if err := h.controlDB.QueryRow(t.Context(), "SELECT restored FROM record_snapshots WHERE id=$1", snapshot).Scan(&restored); err != nil || restored {
			t.Fatal(restored, err)
		}
	}
}
