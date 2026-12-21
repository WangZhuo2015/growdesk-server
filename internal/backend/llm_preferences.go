package backend

import (
	"context"
)

func rejectUnknownLlmPreferenceFields(body Object) error {
	allowed := map[string]struct{}{
		"feature": {}, "source": {}, "profileId": {}, "modelId": {}, "reasoningEffort": {},
	}
	for field := range body {
		if _, ok := allowed[field]; !ok {
			return apiError(400, "INVALID_LLM_PREFERENCE", "Only AI preference selection fields are accepted")
		}
	}
	if body["reasoningEffort"] == "max" && text(body["feature"]) != "chat" && text(body["feature"]) != "voice" {
		return apiError(400, "INVALID_LLM_PREFERENCE", "Max reasoning effort is only supported for chat and voice")
	}
	return nil
}

func (s *Server) registerLlmPreferences() {
	s.Register("getWebAiPreferences", false, s.getLlmPreferences)
	s.Register("upsertWebAiPreference", false, s.upsertLlmPreference)
}

func (s *Server) getLlmPreferences(ctx context.Context, r *Request) (Result, error) {
	rows, err := many(ctx, s.DB, `SELECT jsonb_build_object(
		'feature', feature, 'source', source, 'profileId', profile_id, 'modelId', model_id
	) || CASE WHEN reasoning_effort IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('reasoningEffort', reasoning_effort) END
	FROM llm_preferences WHERE user_id=$1 ORDER BY feature ASC`, r.Principal.UserID)
	if err != nil {
		return Result{}, err
	}
	preferences := make([]Object, 0, len(rows))
	preferences = append(preferences, rows...)
	return ok(Object{"preferences": preferences})
}

func (s *Server) upsertLlmPreference(ctx context.Context, r *Request) (Result, error) {
	effort, supplied := r.Body["reasoningEffort"]
	// Only the strict two-field request can bypass model selection permissions.
	effortOnly := supplied && len(r.Body) == 2 && r.Body["feature"] == "chat"
	if !effortOnly && !isSystemAdmin(r.Principal.Username) {
		return Result{}, apiError(403, "FORBIDDEN", "Model settings are restricted to the designated account")
	}
	source, profile, model := text(r.Body["source"]), text(r.Body["profileId"]), text(r.Body["modelId"])
	if effortOnly {
		// Defaults apply only on insert. An effort update must never replace
		// a saved selection, including one changed by a concurrent request.
		source, profile, model = "api", "openai-official", "gpt-6.2-sol"
	}
	row, err := one(ctx, s.DB, `INSERT INTO llm_preferences(user_id,feature,source,profile_id,model_id,reasoning_effort)
		VALUES($1,$2,$3,$4,$5,$6)
		ON CONFLICT(user_id,feature) DO UPDATE SET
			source=CASE WHEN $8::boolean THEN llm_preferences.source ELSE EXCLUDED.source END,
			profile_id=CASE WHEN $8::boolean THEN llm_preferences.profile_id ELSE EXCLUDED.profile_id END,
			model_id=CASE WHEN $8::boolean THEN llm_preferences.model_id ELSE EXCLUDED.model_id END,
			reasoning_effort=CASE WHEN $7::boolean THEN EXCLUDED.reasoning_effort ELSE llm_preferences.reasoning_effort END,
			updated_at=CURRENT_TIMESTAMP
		RETURNING jsonb_build_object(
			'feature',feature,'source',source,'profileId',profile_id,'modelId',model_id
		) || CASE WHEN reasoning_effort IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('reasoningEffort', reasoning_effort) END`,
		r.Principal.UserID, text(r.Body["feature"]), source, profile, model, effort, supplied, effortOnly)
	if err != nil {
		return Result{}, err
	}
	return ok(row)
}
