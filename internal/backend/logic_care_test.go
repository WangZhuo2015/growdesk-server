package backend

import (
	"context"
	"net/http/httptest"
	"testing"
	"time"
)

func TestLogicCareRecordDecimalPrecision(t *testing.T) {
	for _, raw := range []string{"0", "0.000", "1.23000", "000000001.00200", "9999999.999"} {
		if !validRecordDecimal(raw, 3) {
			t.Fatalf("rejected valid amount %q", raw)
		}
	}
	for _, raw := range []string{"-1", "-0.001", "10000000", "1.0001", "1.", ".5", "1e-5", ""} {
		if validRecordDecimal(raw, 3) {
			t.Fatalf("accepted invalid amount %q", raw)
		}
	}
	if validRecordDecimal("1.01", 1) || !validRecordDecimal("1.1000", 1) {
		t.Fatal("effective fractional precision or trailing-zero handling is incorrect")
	}
	if _, err := careValues(careSpecs[0], Object{"amountMl": "-1"}, false); err == nil {
		t.Fatal("accepted a negative feeding amount")
	}
	if _, err := careValues(careSpecs[0], Object{"amountMl": "1.23000"}, false); err != nil {
		t.Fatalf("rejected a lossless feeding amount: %v", err)
	}
	if _, err := careValues(nutritionRecordSpecs[1], Object{"dose": "0.25"}, false); err != nil {
		t.Fatalf("rejected a valid fractional supplement dose: %v", err)
	}
	if _, err := careValues(nutritionRecordSpecs[1], Object{"dose": "1.000006"}, false); err == nil {
		t.Fatal("accepted a supplement dose that the database would round")
	}
}

func TestLogicCareLegacyFeedingTypes(t *testing.T) {
	for legacy, canonical := range map[string]string{
		"breast_left":        "breast",
		"breast_right":       "breast",
		"breast_both":        "breast",
		"bottle_breast_milk": "bottle",
		"bottle_formula":     "formula",
	} {
		entity := careEntity(careSpecs[0], Object{"feeding_type": legacy, "amount_ml": "120.000"})
		if got := careDTO(careSpecs[0], entity)["feedingType"]; got != canonical {
			t.Fatalf("%s projected as %v, want %s", legacy, got, canonical)
		}
	}
}

func TestLogicCareMedicationReplaySummary(t *testing.T) {
	body := Object{"acknowledgeActualAdministration": true, "weightKg": 12.5}
	options, err := readMedicationSafetyOptions(body)
	if err != nil {
		t.Fatal(err)
	}
	stored := medicationSafetyInputSummary(body, options)
	if !medicationSafetyInputsMatch(stored, body) {
		t.Fatal("identical medication safety inputs did not match")
	}
	if medicationSafetyInputsMatch(stored, Object{"acknowledgeActualAdministration": true, "weightKg": 13.0}) {
		t.Fatal("a changed caregiver-verified weight reused the saved check")
	}
	if medicationSafetyInputsMatch(stored, Object{"weightKg": 12.5}) {
		t.Fatal("omitting the prior confirmation reused the saved check")
	}
	original := Object{"medicineName": "test_medicine", "doseAmount": 1.25, "doseUnit": "mL", "administeredAt": "2026-12-11T10:00:00.000Z"}
	current := Object{"medicineName": "test_medicine", "doseAmount": "1.250", "doseUnit": "mL", "administeredAt": "2026-12-11T10:00:00Z"}
	if !sameMedicationSafetyBasis(original, current) {
		t.Fatal("equivalent persisted dose representations changed the safety basis")
	}
	current["doseAmount"] = "2.000"
	if sameMedicationSafetyBasis(original, current) {
		t.Fatal("old warnings remained bound to a corrected dose")
	}
}

func TestLogicCareMedicationReceiptReplayPreservesAndBindsSafety(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	var spec careSpec
	for _, candidate := range careSpecs {
		if candidate.Kind == "medication" {
			spec = candidate
			break
		}
	}
	if spec.Kind != "medication" {
		t.Fatal("medication care spec is missing")
	}
	key := "test_medication_safety_" + newID()
	body := Object{"medicineName": medicationProducts[0].Name, "doseAmount": 2.0, "doseUnit": "mL", "administeredAt": iso(time.Now().UTC().Add(-time.Minute))}
	request := func(body Object) *Request {
		httpRequest := httptest.NewRequest("POST", "/", nil)
		httpRequest.Header.Set("Idempotency-Key", key)
		return &Request{Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID}, Body: body, HTTP: httpRequest}
	}
	if _, err := h.server.mutateCare(t.Context(), request(body), spec, "create"); err == nil || normalizedError(err).Code != "MEDICATION_SAFETY_CONFIRMATION_REQUIRED" {
		t.Fatalf("missing actual-administration confirmation did not require review: %v", err)
	}
	confirmedBody := copyObject(body)
	confirmedBody["acknowledgeActualAdministration"] = true
	first, err := h.server.mutateCare(t.Context(), request(confirmedBody), spec, "create")
	if err != nil {
		t.Fatal(err)
	}
	readWarnings := func(value any) medicationSafetyResult {
		t.Helper()
		raw, err := jsonBytes(value)
		if err != nil {
			t.Fatal(err)
		}
		var result medicationSafetyResult
		if err = decodeJSON(raw, &result); err != nil {
			t.Fatal(err)
		}
		return result
	}
	firstData := obj(first.Body)["data"].(Object)
	firstSafety := readWarnings(firstData["safety"])
	if len(firstSafety.Warnings) == 0 || len(firstSafety.Limitations) == 0 {
		t.Fatalf("confirmed record omitted its warning or limitations: %#v", firstSafety)
	}
	replayed, err := h.server.mutateCare(t.Context(), request(confirmedBody), spec, "create")
	if err != nil {
		t.Fatal(err)
	}
	replayData := obj(replayed.Body)["data"].(Object)
	replaySafety := readWarnings(replayData["safety"])
	if len(replaySafety.Warnings) != len(firstSafety.Warnings) || len(replaySafety.Limitations) != len(firstSafety.Limitations) {
		t.Fatalf("idempotent replay lost the saved safety result: %#v / %#v", firstSafety, replaySafety)
	}

	changedWeight := copyObject(confirmedBody)
	changedWeight["weightKg"] = 12.5
	if _, err = h.server.mutateCare(t.Context(), request(changedWeight), spec, "create"); err == nil || normalizedError(err).Code != "IDEMPOTENCY_KEY_REUSED" {
		t.Fatalf("same key accepted changed safety input: %v", err)
	}

	updateKey := "test_medication_update_" + newID()
	updateBody := Object{"baseVersion": "1", "doseAmount": 3.0, "acknowledgeActualAdministration": true}
	updateRequest := func(body Object) *Request {
		httpRequest := httptest.NewRequest("PATCH", "/", nil)
		httpRequest.Header.Set("Idempotency-Key", updateKey)
		return &Request{Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID, "id": text(firstData["id"])}, Body: body, HTTP: httpRequest}
	}
	updated, err := h.server.mutateCare(t.Context(), updateRequest(updateBody), spec, "update")
	if err != nil {
		t.Fatal(err)
	}
	changedUpdate := copyObject(updateBody)
	changedUpdate["weightKg"] = 12.5
	if _, err = h.server.mutateCare(t.Context(), updateRequest(changedUpdate), spec, "update"); err == nil || normalizedError(err).Code != "IDEMPOTENCY_KEY_REUSED" {
		t.Fatalf("update receipt accepted changed safety input: %v", err)
	}
	latest, err := h.server.mutateCare(t.Context(), request(confirmedBody), spec, "create")
	if err != nil {
		t.Fatal(err)
	}
	updateData := obj(updated.Body)["data"].(Object)
	if _, present := updateData["safety"]; !present {
		t.Fatal("update response omitted the newly checked safety result")
	}
	// Re-read the create replay after the correction; its old warning must not
	// be attached to the now-different dose.
	latestData := obj(latest.Body)["data"].(Object)
	if _, present := latestData["safety"]; present {
		t.Fatal("old safety warning was attached to the corrected administration")
	}
}

func TestLogicCareVaccineSelectionUsesCurrentAdministration(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	vaccineID, recordID, selectionID := newID(), newID(), newID()
	code := "test_care_" + vaccineID
	t.Cleanup(func() {
		if _, err := h.controlDB.Exec(context.Background(), "DELETE FROM vaccines WHERE id=$1", vaccineID); err != nil {
			t.Error(err)
		}
	})
	h.reviewExec(t, `INSERT INTO vaccines(id,vaccine_code,name,program_type) VALUES($1,$2,'Test Vaccine','test')`, vaccineID, code)
	h.reviewExec(t, `INSERT INTO vaccine_records(id,family_id,baby_id,caregiver_id,vaccine_code,vaccine_id,dose_number,
		record_status,administered_date,completed_date,is_completed,version,created_at,updated_at)
		VALUES($1,$2,$3,$4,$5,$6,1,'completed',DATE '9999-12-31',DATE '9999-12-31',TRUE,1,now(),now())`,
		recordID, fx.familyID, fx.babyID, fx.userID, code, vaccineID)
	h.reviewExec(t, `INSERT INTO vaccine_selections(id,family_id,baby_id,vaccine_id,dose_number,selected,completed,version,created_at,updated_at)
		VALUES($1,$2,$3,$4,1,TRUE,TRUE,1,now(),now())`, selectionID, fx.familyID, fx.babyID, vaccineID)

	request := &Request{Principal: Principal{UserID: fx.userID}, Params: map[string]string{"babyId": fx.babyID},
		Body: Object{"vaccineId": vaccineID, "doseNumber": 1, "selected": true}, HTTP: httptest.NewRequest("PUT", "/", nil)}
	written, err := h.server.upsertVaccineSelection(t.Context(), request)
	if err != nil {
		t.Fatal(err)
	}
	if data := obj(written.Body)["data"].(Object); boolean(data["completed"]) {
		t.Fatal("write response counted a future administration as completed")
	}

	listed, err := h.server.listVaccineSelections(t.Context(), &Request{Principal: Principal{UserID: fx.userID},
		Params: map[string]string{"babyId": fx.babyID}, HTTP: httptest.NewRequest("GET", "/", nil)})
	if err != nil {
		t.Fatal(err)
	}
	items := obj(listed.Body)["data"].([]Object)
	if len(items) != 1 || boolean(items[0]["completed"]) {
		t.Fatalf("list disagreed with write response: %#v", items)
	}

	snapshot, err := h.server.buildNativeSnapshot(t.Context(), nativeTaskInput{Version: 1, UserID: fx.userID, FamilyID: fx.familyID})
	if err != nil {
		t.Fatal(err)
	}
	for _, page := range snapshot.Pages {
		if page.EntityType != "vaccine_selection" {
			continue
		}
		for _, selection := range page.Data {
			if text(selection["id"]) == selectionID && boolean(selection["completed"]) {
				t.Fatal("snapshot exposed the stale completed column")
			}
		}
	}
}

func TestLogicCareRestoringPlannedVaccineKeepsTimelineHidden(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newLogicTenant(t, h)
	vaccineID, recordID := newID(), newID()
	code := "test_restore_" + vaccineID
	t.Cleanup(func() {
		if _, err := h.controlDB.Exec(context.Background(), "DELETE FROM vaccines WHERE id=$1", vaccineID); err != nil {
			t.Error(err)
		}
	})
	h.reviewExec(t, `INSERT INTO vaccines(id,vaccine_code,name,program_type) VALUES($1,$2,'Test Restore Vaccine','test')`, vaccineID, code)
	past := time.Now().UTC().AddDate(0, 0, -2).Format("2006-01-02")
	h.reviewExec(t, `INSERT INTO vaccine_records(id,family_id,baby_id,caregiver_id,vaccine_code,vaccine_id,dose_number,
		record_status,administered_date,completed_date,is_completed,version,created_at,updated_at)
		VALUES($1,$2,$3,$4,$5,$6,1,'completed',$7::date,$7::date,TRUE,1,now(),now())`,
		recordID, fx.familyID, fx.babyID, fx.userID, code, vaccineID, past)
	h.reviewExec(t, `INSERT INTO timeline_entries(id,family_id,baby_id,entity_type,entity_id,occurred_at,summary,details,version,created_at,updated_at)
		VALUES($1,$2,$3,'vaccine',$4,$5::date,'Test vaccine','{}'::jsonb,1,now(),now())`, newID(), fx.familyID, fx.babyID, recordID, past)

	plannedDate := time.Now().UTC().AddDate(0, 0, 7).Format("2006-01-02")
	_, err := h.server.updateVaccineRecord(t.Context(), &Request{Principal: Principal{UserID: fx.userID},
		Params: map[string]string{"babyId": fx.babyID, "id": recordID},
		Body:   Object{"baseVersion": "1", "recordStatus": "planned", "scheduledDate": plannedDate},
		HTTP:   httptest.NewRequest("PATCH", "/", nil)})
	if err != nil {
		t.Fatal(err)
	}

	deleted, err := h.server.deleteRecordWithSnapshot(t.Context(), &Request{Principal: Principal{UserID: fx.userID},
		Params: map[string]string{"babyId": fx.babyID, "entityType": "vaccine", "entityId": recordID},
		Body:   Object{"baseVersion": "2"}, HTTP: httptest.NewRequest("DELETE", "/", nil)})
	if err != nil {
		t.Fatal(err)
	}
	response := obj(deleted.Body)["data"].(Object)
	snapshotID := text(response["snapshotId"])
	if snapshotID == "" {
		t.Fatal("delete did not return a restorable snapshot")
	}
	if _, err = h.server.restoreRecordSnapshot(t.Context(), &Request{Principal: Principal{UserID: fx.userID},
		Params: map[string]string{"babyId": fx.babyID, "snapshotId": snapshotID}, Body: Object{},
		HTTP: httptest.NewRequest("POST", "/", nil)}); err != nil {
		t.Fatal(err)
	}
	var active int
	if err = h.controlDB.QueryRow(t.Context(), `SELECT count(*) FROM timeline_entries WHERE family_id=$1 AND baby_id=$2 AND entity_type='vaccine' AND entity_id=$3 AND deleted_at IS NULL`,
		fx.familyID, fx.babyID, recordID).Scan(&active); err != nil {
		t.Fatal(err)
	}
	if active != 0 {
		t.Fatal("restoring a planned vaccine reactivated its completed timeline projection")
	}
}
