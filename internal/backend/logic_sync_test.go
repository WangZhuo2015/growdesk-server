package backend

import (
	"encoding/json"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func logicSyncCommand(t *testing.T, h *reviewBoundariesPG, fx *reviewTenantFixture, command Object) Object {
	t.Helper()
	body := Object{"commands": []any{command}}
	raw, err := jsonBytes(body)
	if err != nil {
		t.Fatal(err)
	}
	var decoded Object
	if err = decodeJSON(raw, &decoded); err != nil {
		t.Fatal(err)
	}
	req := httptest.NewRequest("POST", "/api/v1/sync/commands", strings.NewReader(string(raw)))
	if err = h.server.Contract.ByID["executeSyncCommands"].Validate(req, nil, decoded); err != nil {
		t.Fatalf("sync command did not satisfy its route contract: %v", err)
	}
	result, err := h.server.executeNativeSyncCommands(t.Context(), &Request{
		HTTP: req, Principal: Principal{UserID: fx.userID}, Body: decoded, RawBody: raw,
	})
	if err != nil {
		t.Fatal(err)
	}
	data := obj(obj(result.Body)["data"])
	items, ok := data["results"].([]Object)
	if !ok || len(items) != 1 {
		t.Fatalf("unexpected sync response: %#v", result.Body)
	}
	return items[0]
}

func makeLogicSyncCommand(fx *reviewTenantFixture, kind, operation, entityID string, baseVersion any, payload Object) Object {
	return Object{
		"commandId": newID(), "familyId": fx.familyID, "babyId": fx.babyID,
		"entityType": kind, "entityId": entityID, "operation": operation,
		"baseVersion": baseVersion, "clientCreatedAt": "2026-07-03T12:00:00Z", "payload": payload,
	}
}

func TestLogicSyncAliasesAndVersionPreconditions(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	entityID := newID()
	startedAt := "2026-07-03T20:00:00Z"
	created := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", "create", entityID, nil, Object{
		"sleepType": "nap", "startedAt": startedAt, "endedAt": "2026-07-03T21:00:00Z",
	}))
	if text(created["status"]) != "applied" {
		t.Fatalf("sleep create failed: %#v", created)
	}

	cleared := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", "update", entityID, "1", Object{"endTime": nil}))
	if text(cleared["status"]) != "applied" {
		t.Fatalf("sleep end alias clear failed: %#v", cleared)
	}
	var endedAtNull bool
	if err := h.serverDB.QueryRow(t.Context(), `SELECT ended_at IS NULL FROM sleep_records WHERE id=$1 AND family_id=$2 AND baby_id=$3`, entityID, fx.familyID, fx.babyID).Scan(&endedAtNull); err != nil {
		t.Fatal(err)
	}
	if !endedAtNull {
		t.Fatal("endTime:null returned success without clearing ended_at")
	}

	conflict := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", "update", entityID, "2", Object{
		"endTime": nil, "endedAt": "2026-07-03T22:00:00Z",
	}))
	if text(obj(conflict["error"])["code"]) != "SYNC_ALIAS_CONFLICT" {
		t.Fatalf("conflicting canonical and legacy values were accepted: %#v", conflict)
	}

	for _, test := range []struct {
		name      string
		operation string
		version   any
		payload   Object
	}{
		{"update null", "update", nil, Object{"notes": "test_missing_version"}},
		{"update zero", "update", "0", Object{"notes": "test_zero_version"}},
		{"delete null", "delete", nil, Object{}},
	} {
		t.Run(test.name, func(t *testing.T) {
			result := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", test.operation, entityID, test.version, test.payload))
			if text(obj(result["error"])["code"]) != "INVALID_BASE_VERSION" {
				t.Fatalf("missing/non-positive version was accepted: %#v", result)
			}
		})
	}

	deleted := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", "delete", entityID, "2", Object{}))
	if text(deleted["status"]) != "applied" {
		t.Fatalf("valid delete failed: %#v", deleted)
	}
	restored := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "sleep", "restore", entityID, nil, Object{}))
	if text(obj(restored["error"])["code"]) != "INVALID_BASE_VERSION" {
		t.Fatalf("restore without a positive baseVersion was accepted: %#v", restored)
	}

	createdWithZero := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "feeding", "create", newID(), "0", Object{
		"feedingType": "formula", "occurredAt": "2026-07-03T12:00:00Z",
	}))
	if text(createdWithZero["status"]) != "applied" {
		t.Fatalf("create with historical baseVersion=0 behavior changed: %#v", createdWithZero)
	}
}

func TestLogicSyncDateDefaultsUseFamilyTimezone(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	h.reviewExec(t, `UPDATE families SET timezone='Asia/Shanghai' WHERE id=$1`, fx.familyID)
	var zone string
	if err := h.serverDB.QueryRow(t.Context(), `SELECT timezone FROM families WHERE id=$1`, fx.familyID).Scan(&zone); err != nil || zone != "Asia/Shanghai" {
		t.Fatalf("family timezone was not visible to the application pool: zone=%q err=%v", zone, err)
	}
	location, err := time.LoadLocation(zone)
	if err != nil {
		t.Fatal(err)
	}
	probe, err := syncPayload("food", "create", Object{"occurredAt": "2026-07-03T16:30:00Z"}, "2026-07-03T12:00:00Z", location)
	if err != nil || probe["recordDate"] != "2026-07-04" {
		t.Fatalf("event-time fallback did not use the family location: payload=%#v err=%v", probe, err)
	}

	foodID := newID()
	food := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "foodLog", "create", foodID, nil, Object{
		"mealType": "lunch", "occurredAt": "2026-07-03T16:30:00Z",
	}))
	if text(food["status"]) != "applied" {
		t.Fatalf("food create failed: %#v", food)
	}
	var foodDate string
	if err := h.serverDB.QueryRow(t.Context(), `SELECT record_date::text FROM food_records WHERE id=$1 AND family_id=$2 AND baby_id=$3`, foodID, fx.familyID, fx.babyID).Scan(&foodDate); err != nil {
		t.Fatal(err)
	}
	if foodDate != "2026-07-04" {
		t.Fatalf("food date used submission day instead of event day in family timezone: %s", foodDate)
	}

	explicitFoodID := newID()
	explicitFood := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "foodLog", "create", explicitFoodID, nil, Object{
		"recordDate": "2026-07-01", "occurredAt": "2026-07-03T16:30:00Z", "mealType": "lunch",
	}))
	if text(explicitFood["status"]) != "applied" {
		t.Fatalf("explicit food date create failed: %#v", explicitFood)
	}
	if err := h.serverDB.QueryRow(t.Context(), `SELECT record_date::text FROM food_records WHERE id=$1`, explicitFoodID).Scan(&foodDate); err != nil {
		t.Fatal(err)
	}
	if foodDate != "2026-07-01" {
		t.Fatalf("explicit recordDate was replaced by occurredAt: %s", foodDate)
	}

	growthID := newID()
	growth := logicSyncCommand(t, h, fx, makeLogicSyncCommand(fx, "growthMeasurement", "create", growthID, nil, Object{
		"weightKg": "9.40", "occurredAt": "2026-07-03T16:30:00Z",
	}))
	if text(growth["status"]) != "applied" {
		t.Fatalf("growth create failed: %#v", growth)
	}
	var measurementDate string
	if err := h.serverDB.QueryRow(t.Context(), `SELECT measurement_date::text FROM growth_measurements WHERE id=$1 AND family_id=$2 AND baby_id=$3`, growthID, fx.familyID, fx.babyID).Scan(&measurementDate); err != nil {
		t.Fatal(err)
	}
	if measurementDate != "2026-07-04" {
		t.Fatalf("growth date used UTC submission day instead of event day in family timezone: %s", measurementDate)
	}

	createdAtID := newID()
	createdAtCommand := makeLogicSyncCommand(fx, "growthMeasurement", "create", createdAtID, nil, Object{"weightKg": "9.50"})
	createdAtCommand["clientCreatedAt"] = "2026-07-03T16:30:00Z"
	createdAt := logicSyncCommand(t, h, fx, createdAtCommand)
	if text(createdAt["status"]) != "applied" {
		t.Fatalf("growth fallback create failed: %#v", createdAt)
	}
	if err := h.serverDB.QueryRow(t.Context(), `SELECT measurement_date::text FROM growth_measurements WHERE id=$1`, createdAtID).Scan(&measurementDate); err != nil {
		t.Fatal(err)
	}
	if measurementDate != "2026-07-04" {
		t.Fatalf("growth fallback date did not use family-local clientCreatedAt: %s", measurementDate)
	}
}

func logicSupplementProductRequest(fx *reviewTenantFixture, body Object) *Request {
	return &Request{
		HTTP:      httptest.NewRequest("POST", "/api/v1/families/"+fx.familyID+"/nutrition/supplement-products", nil),
		Principal: Principal{UserID: fx.userID}, Params: map[string]string{"familyId": fx.familyID}, Body: body,
	}
}

func logicSupplementRecordRequest(fx *reviewTenantFixture, productID string) *Request {
	return &Request{
		HTTP:      httptest.NewRequest("POST", "/api/v1/babies/"+fx.babyID+"/supplement-records", nil),
		Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID},
		Body: Object{"supplementName": "test_supplement", "productId": productID, "occurredAt": "2026-07-04T01:00:00Z", "dose": "1.25"},
	}
}

func TestLogicSyncSupplementProductOwnershipAndPrecision(t *testing.T) {
	for _, raw := range []string{"0", "-1", "1.000006", "10000000"} {
		if _, err := catalogDecimal(raw); err == nil {
			t.Fatalf("accepted non-positive or lossy DECIMAL(12,5) value %q", raw)
		}
	}
	for _, raw := range []string{"0.00001", "1.0000000", "9999999.99999"} {
		if _, err := catalogDecimal(raw); err != nil {
			t.Fatalf("rejected valid positive DECIMAL(12,5) value %q: %v", raw, err)
		}
	}

	h := newReviewBoundariesPG(t)
	local := newLogicTenant(t, h)
	other := newLogicTenant(t, h)

	_, invalidProductErr := h.server.mutateSupplementProduct(t.Context(), logicSupplementProductRequest(local, Object{
		"name": "test_invalid_dose", "unitName": "mg", "defaultDose": "1.000006",
	}), "create")
	if invalidProductErr == nil {
		t.Fatal("supplement product accepted a defaultDose that PostgreSQL would round")
	}

	localProduct := newID()
	otherProduct := newID()
	deletedProduct := newID()
	h.reviewExec(t, `INSERT INTO supplement_products(id,family_id,name,unit_name,default_dose,updated_at)
		VALUES($1,$2,'test_local_product','mg',1,now()),($3,$4,'test_other_product','mg',1,now()),($5,$2,'test_deleted_product','mg',1,now())`,
		localProduct, local.familyID, otherProduct, other.familyID, deletedProduct)
	h.reviewExec(t, `UPDATE supplement_products SET deleted_at=now(),is_active=false,is_archived=true WHERE id=$1`, deletedProduct)

	for _, productID := range []string{otherProduct, deletedProduct} {
		_, err := h.server.mutateNutritionRecord(t.Context(), logicSupplementRecordRequest(local, productID), nutritionRecordSpecs[1], "create")
		if err == nil || normalizedError(err).Code != "SUPPLEMENT_PRODUCT_NOT_FOUND" {
			t.Fatalf("accepted out-of-family/deleted supplement product %q: %v", productID, err)
		}
	}
	syncRecord := logicSyncCommand(t, h, local, makeLogicSyncCommand(local, "supplementRecord", "create", newID(), nil, Object{
		"supplementName": "test_supplement", "productId": otherProduct, "occurredAt": "2026-07-04T01:00:00Z", "dose": "1.25",
	}))
	if text(obj(syncRecord["error"])["code"]) != "SUPPLEMENT_PRODUCT_NOT_FOUND" {
		t.Fatalf("sync command accepted an out-of-family supplement product: %#v", syncRecord)
	}
	validResult, err := h.server.mutateNutritionRecord(t.Context(), logicSupplementRecordRequest(local, localProduct), nutritionRecordSpecs[1], "create")
	if err != nil || validResult.Status != 201 {
		t.Fatalf("valid same-family supplement product was rejected: result=%#v err=%v", validResult, err)
	}
	var count int
	if err := h.serverDB.QueryRow(t.Context(), `SELECT count(*) FROM supplement_records WHERE family_id=$1 AND baby_id=$2`, local.familyID, local.babyID).Scan(&count); err != nil {
		t.Fatal(err)
	}
	if count != 1 {
		t.Fatalf("invalid product commands wrote records: count=%d", count)
	}
}

func logicScheduleRequest(fx *reviewTenantFixture, body Object) *Request {
	return &Request{
		HTTP:      httptest.NewRequest("PUT", "/api/v1/babies/"+fx.babyID+"/supplement-schedules", nil),
		Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID}, Body: body,
	}
}

func TestLogicSyncSupplementScheduleUsesFamilyLocalDay(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	h.reviewExec(t, `UPDATE families SET timezone='Asia/Shanghai' WHERE id=$1`, fx.familyID)
	productID := newID()
	h.reviewExec(t, `INSERT INTO supplement_products(id,family_id,name,unit_name,default_dose) VALUES($1,$2,'test_daily_product','mg',1)`, productID, fx.familyID)

	if _, err := h.server.upsertSupplementSchedule(t.Context(), logicScheduleRequest(fx, Object{"productId": productID, "targetDose": "1.000006"})); err == nil {
		t.Fatal("schedule accepted a lossy targetDose")
	}
	created, err := h.server.upsertSupplementSchedule(t.Context(), logicScheduleRequest(fx, Object{"productId": productID, "targetDose": "1.0000000"}))
	if err != nil {
		t.Fatal(err)
	}
	schedule := obj(obj(created.Body)["data"])
	if text(schedule["id"]) == "" {
		t.Fatalf("schedule create response missing id: %#v", created.Body)
	}
	scheduleID := text(schedule["id"])

	h.reviewExec(t, `INSERT INTO supplement_records(id,family_id,baby_id,supplement_name,product_id,occurred_at,updated_at)
		VALUES($1,$2,$3,'test_dose',$4,'2026-07-03T16:30:00Z',now())`, newID(), fx.familyID, fx.babyID, productID)
	listRequest := &Request{
		HTTP:      httptest.NewRequest("GET", "/api/v1/babies/"+fx.babyID+"/supplement-schedules?date=2026-07-04", nil),
		Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID},
	}
	listed, err := h.server.listSupplementSchedules(t.Context(), listRequest)
	if err != nil {
		t.Fatal(err)
	}
	items, ok := obj(listed.Body)["data"].([]Object)
	if !ok || len(items) != 1 || items[0]["isCompletedToday"] != true {
		t.Fatalf("UTC-boundary check-in was not counted on the family-local date: %#v", listed.Body)
	}

	if _, err := h.serverDB.Exec(t.Context(), `INSERT INTO supplement_records(id,family_id,baby_id,supplement_name,product_id,occurred_at,updated_at)
		VALUES($1,$2,$3,'test_today',$4,$5,now())`, newID(), fx.familyID, fx.babyID, productID, time.Now().UTC()); err != nil {
		t.Fatal(err)
	}
	updated, err := h.server.upsertSupplementSchedule(t.Context(), logicScheduleRequest(fx, Object{
		"id": scheduleID, "productId": productID, "baseVersion": json.Number("1"), "notes": "test_edit_after_checkin",
	}))
	if err != nil {
		t.Fatal(err)
	}
	updatedSchedule := obj(obj(updated.Body)["data"])
	if updatedSchedule["isCompletedToday"] != true {
		t.Fatalf("schedule edit reset today's completed state: %#v", updatedSchedule)
	}
}
