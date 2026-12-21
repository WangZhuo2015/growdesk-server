-- Nullable so existing clients and existing preferences retain their behavior.
ALTER TABLE "llm_preferences" ADD COLUMN "reasoning_effort" VARCHAR(16);
ALTER TABLE "llm_preferences" ADD CONSTRAINT "llm_preferences_reasoning_effort_check"
    CHECK ("reasoning_effort" IS NULL OR ("reasoning_effort" IN ('low', 'medium', 'high', 'xhigh', 'max')
        AND ("reasoning_effort" <> 'max' OR "feature" IN ('chat', 'voice'))));
