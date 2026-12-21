package backend

import (
	"context"
	"errors"
	"math"

	"github.com/jackc/pgx/v5"
)

// Call after locking the family. Multi-entity writes allocate one position per
// projection in the same transaction, so a reader can resume between them.
func appendFamilyChange(ctx context.Context, tx pgx.Tx, familyID, kind string, data Object) error {
	version := integer(data["version"])
	// Food plan versions are bigint. Its DTO carries the exact string even
	// after the legacy integer index in family_changes reaches its limit.
	if kind == "food_plan" {
		version = min(version, math.MaxInt32)
	}
	if version < 1 || version > math.MaxInt32 {
		return apiError(409, "CONCURRENCY_CONFLICT", "Change version exceeds sync range")
	}
	op := "upsert"
	if boolean(data["deleted"]) {
		op = "delete"
	}
	raw, err := jsonText(data)
	if err != nil {
		return err
	}
	var cursor int64
	err = tx.QueryRow(ctx, `UPDATE family_sync_states SET cursor=cursor+1,updated_at=NOW()
		WHERE family_id=$1 AND cursor<9223372036854775807 RETURNING cursor`, familyID).Scan(&cursor)
	if errors.Is(err, pgx.ErrNoRows) {
		return apiError(409, "CONCURRENCY_CONFLICT", "Family cursor unavailable or exhausted")
	}
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO family_changes(family_id,cursor,entity_type,entity_id,version,op,payload)
		VALUES($1,$2,$3,$4,$5,$6,$7::jsonb)`, familyID, cursor, kind, data["id"], version, op, raw)
	return err
}
