package backend

import (
	"context"

	"github.com/jackc/pgx/v5"
)

// A replay returns the previous result without publishing another change.
func (s *Server) clinicalTransaction(ctx context.Context, r *Request, apply func(pgx.Tx, Scope) (Result, bool, error)) (result Result, err error) {
	defer func() { err = legacyQueryFailure(err) }()
	scope, err := medicalScope(ctx, s.DB, r.Principal.UserID, r.Params["babyId"], true)
	if err != nil { return Result{}, err }
	tx, err := s.DB.Begin(ctx)
	if err != nil { return Result{}, err }
	defer rollback(tx)
	_, err = lockFamily(ctx, tx, scope.FamilyID)
	if err != nil { return Result{}, err }
	current, err := medicalScope(ctx, tx, r.Principal.UserID, scope.BabyID, true)
	if err != nil { return Result{}, err }
	if current.FamilyID != scope.FamilyID { return Result{}, apiError(403, "BABY_SCOPE_MISMATCH", "Baby scope changed") }
	result, changed, err := apply(tx, current)
	if err != nil { return Result{}, err }
	if changed {
		data := obj(obj(result.Body)["data"])
		kind := "vaccine"
		if _, selection := data["selected"]; selection {
			kind = "vaccine_selection"
		} else if boolean(data["deleted"]) {
			var version int64
			if err = tx.QueryRow(ctx, `SELECT version FROM vaccine_records WHERE family_id=$1 AND baby_id=$2 AND id=$3`,
				current.FamilyID, current.BabyID, data["id"]).Scan(&version); err != nil { return Result{}, err }
			data = Object{"id":data["id"], "babyId":current.BabyID, "version":version, "deleted":true}
		} else if !wantsVaccineLedger(r) {
			// The legacy transport aliases appointments to actual dates.
			row, readErr := readVaccineRecord(ctx, tx, current, text(data["id"]), false)
			if readErr != nil { return Result{}, readErr }
			data = vaccineRecordDTO(row, true)
		}
		if err = appendFamilyChange(ctx, tx, current.FamilyID, kind, data); err != nil { return Result{}, err }
	}
	if err = tx.Commit(ctx); err != nil { return Result{}, err }
	return result, nil
}
