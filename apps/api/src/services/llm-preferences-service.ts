import type pg from "pg";
import type { LlmPreferenceSelection, LlmPreferenceUpdate } from "@growdesk/contracts";

type Database = Pick<pg.Pool, "query">;

interface LlmPreferenceRow {
  feature: LlmPreferenceSelection["feature"];
  source: LlmPreferenceSelection["source"];
  profile_id: string;
  model_id: string;
  reasoning_effort: LlmPreferenceSelection["reasoningEffort"];
}

function selection(row: LlmPreferenceRow): LlmPreferenceSelection {
  return {
    feature: row.feature,
    source: row.source,
    profileId: row.profile_id,
    modelId: row.model_id,
    ...(row.reasoning_effort == null ? {} : { reasoningEffort: row.reasoning_effort }),
  };
}

/** Stores only per-user catalogue selections; credentials and provider URLs stay server-side. */
export class LlmPreferencesService {
  constructor(private readonly pool: Database) {}

  async list(userId: string): Promise<{ data: { preferences: LlmPreferenceSelection[] } }> {
    const result = await this.pool.query<LlmPreferenceRow>(
      `SELECT feature, source, profile_id, model_id, reasoning_effort
       FROM llm_preferences
       WHERE user_id = $1
       ORDER BY feature ASC`,
      [userId],
    );
    return { data: { preferences: result.rows.map(selection) } };
  }

  async upsert(
    userId: string,
    value: LlmPreferenceUpdate,
  ): Promise<{ data: LlmPreferenceSelection }> {
    if (!("source" in value)) {
      const result = await this.pool.query<LlmPreferenceRow>(
        `INSERT INTO llm_preferences (user_id, feature, source, profile_id, model_id, reasoning_effort)
         VALUES ($1, 'chat', 'api', 'openai-official', 'gpt-6.2-sol', $2)
         ON CONFLICT (user_id, feature) DO UPDATE SET
           reasoning_effort = EXCLUDED.reasoning_effort,
           updated_at = CURRENT_TIMESTAMP
         RETURNING feature, source, profile_id, model_id, reasoning_effort`,
        [userId, value.reasoningEffort],
      );
      return { data: selection(result.rows[0]!) };
    }
    const result = await this.pool.query<LlmPreferenceRow>(
      `INSERT INTO llm_preferences (user_id, feature, source, profile_id, model_id, reasoning_effort)
       VALUES ($1, $2, $3, $4, $5, $6)
       ON CONFLICT (user_id, feature) DO UPDATE SET
         source = EXCLUDED.source,
         profile_id = EXCLUDED.profile_id,
         model_id = EXCLUDED.model_id,
         reasoning_effort = CASE WHEN $7::boolean THEN EXCLUDED.reasoning_effort ELSE llm_preferences.reasoning_effort END,
         updated_at = CURRENT_TIMESTAMP
       RETURNING feature, source, profile_id, model_id, reasoning_effort`,
      [userId, value.feature, value.source, value.profileId, value.modelId, value.reasoningEffort, value.reasoningEffort !== undefined],
    );
    return { data: selection(result.rows[0]!) };
  }
}
