package backend

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

const familyRecordNotificationKind = "family_record_notification"

// Only committed care events can construct this input. It retains a versioned,
// human-readable snapshot rather than raw record rows, with no actor session/lease.
type familyRecordEvent struct {
	ActorID         string                      `json:"actorId"`
	Kind            string                      `json:"kind"`
	RecordID        string                      `json:"recordId"`
	Operation       string                      `json:"operation"`
	Version         int64                       `json:"version"`
	EventKey        string                      `json:"eventKey"`
	ContentSnapshot *familyNotificationSnapshot `json:"contentSnapshot,omitempty"`
}

func familyRecordKind(kind string) bool {
	switch kind {
	case "feeding", "sleep", "diaper", "food", "supplement", "growth":
		return true
	}
	return false
}

func familyRecordEventKey(input nativeTaskInput) string {
	event := input.FamilyRecord
	if event == nil {
		return ""
	}
	raw := strings.Join([]string{input.FamilyID, input.BabyID, event.Kind, event.RecordID, strconv.FormatInt(event.Version, 10), event.Operation}, "/")
	digest := sha256.Sum256([]byte(raw))
	return "family_record:" + hex.EncodeToString(digest[:])
}

func familyStableID(identity string) string {
	digest := sha256.Sum256([]byte("growdesk-family-notification-v1/" + identity))
	digest[6], digest[8] = digest[6]&0x0f|0x50, digest[8]&0x3f|0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", digest[:4], digest[4:6], digest[6:8], digest[8:10], digest[10:16])
}

func validFamilyRecordInput(input nativeTaskInput) bool {
	event := input.FamilyRecord
	if input.Version != 1 || event == nil || !actionUUID.MatchString(input.FamilyID) || !actionUUID.MatchString(input.BabyID) || !actionUUID.MatchString(event.ActorID) || !actionUUID.MatchString(event.RecordID) || !familyRecordKind(event.Kind) || event.Version < 1 {
		return false
	}
	if event.ContentSnapshot != nil && !validFamilyNotificationSnapshot(event.ContentSnapshot) {
		return false
	}
	switch event.Operation {
	case "create", "update", "delete", "restore":
	default:
		return false
	}
	return event.EventKey == familyRecordEventKey(input)
}

// Called only after the domain's receipt replay path, within its existing family
// transaction. No recipient/user lock or external delivery is taken here.
func enqueueFamilyRecordNotification(ctx context.Context, tx pgx.Tx, actor string, scope Scope, kind, record, operation string, version int64) error {
	if !familyRecordKind(kind) {
		return nil
	}
	input := nativeTaskInput{Version: 1, FamilyID: scope.FamilyID, BabyID: scope.BabyID,
		FamilyRecord: &familyRecordEvent{ActorID: actor, Kind: kind, RecordID: record, Operation: operation, Version: version}}
	input.FamilyRecord.EventKey = familyRecordEventKey(input)
	if !validFamilyRecordInput(input) {
		return errors.New("invalid committed family record event")
	}
	snapshot, err := familyNotificationSnapshotFromRecord(ctx, tx, actor, scope, *input.FamilyRecord, true)
	if err != nil {
		return err
	}
	input.FamilyRecord.ContentSnapshot = &snapshot
	if !validFamilyRecordInput(input) {
		return errors.New("invalid committed family notification snapshot")
	}
	return enqueueFamilyTask(ctx, tx, familyStableID("event/"+input.FamilyRecord.EventKey), familyRecordNotificationKind, "family:"+scope.FamilyID, input, time.Now().UTC())
}

func enqueueFamilyTask(ctx context.Context, tx pgx.Tx, id, kind, owner string, input nativeTaskInput, due time.Time) error {
	raw, err := jsonText(Object{"__native": input})
	if err != nil {
		return err
	}
	if _, err = tx.Exec(ctx, `INSERT INTO task_executions(id,kind,owner_scope,status,attempt,max_attempts,created_at,updated_at)
		VALUES($1,$2,$3,'queued',0,3,NOW(),NOW()) ON CONFLICT(id) DO NOTHING`, id, kind, owner); err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO task_outbox(id,type,aggregate_id,payload_version,payload,phase_key,dispatch_state,next_dispatch_at,created_at)
		VALUES($1,$2,$3,1,$4::jsonb,'native-initial','active',$5,NOW()) ON CONFLICT(id) DO NOTHING`, familyStableID("outbox/"+id), kind, id, raw, due)
	return err
}

// Callers hold UserSyncState before any Family/Task/entity lock. Only public
// notification/preference DTOs are accepted, never a whole device/credential row.
func publishNotificationUserChange(ctx context.Context, tx pgx.Tx, user, kind, id string, version int64, payload Object) error {
	raw, err := jsonText(payload)
	if err != nil {
		return err
	}
	var cursor int64
	if err = tx.QueryRow(ctx, `UPDATE user_sync_states SET cursor=cursor+1,updated_at=NOW()
		WHERE user_id=$1 AND cursor<9223372036854775807 RETURNING cursor`, user).Scan(&cursor); err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO user_changes(user_id,cursor,entity_type,entity_id,version,op,payload,schema_version,created_at)
		VALUES($1,$2,$3,$4,$5,'upsert',$6::jsonb,1,NOW())`, user, cursor, kind, id, version, raw)
	return err
}
