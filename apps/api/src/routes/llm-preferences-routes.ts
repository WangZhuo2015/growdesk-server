import type { FastifyPluginAsync } from "fastify";
import { Value } from "@sinclair/typebox/value";
import type pg from "pg";
import {
  LLM_PREFERENCE_ROUTE_DEFINITIONS,
  LlmPreferenceUpdateSchema,
  type LlmPreferenceUpdate,
} from "@growdesk/contracts";
import { BadRequestError, DatabaseError } from "@growdesk/database";
import { isSystemAdmin } from "../system-role.js";
import { LlmPreferencesService } from "../services/llm-preferences-service.js";

function schema(operationId: string) {
  const route = LLM_PREFERENCE_ROUTE_DEFINITIONS.find(item => item.operationId === operationId)!;
  return {
    operationId,
    body: route.body,
    params: route.params,
    querystring: route.querystring,
    response: route.responses,
  };
}

export const llmPreferencesRoutes: FastifyPluginAsync<{ pool: pg.Pool }> = async (app, { pool }) => {
  const service = new LlmPreferencesService(pool);

  app.get("/api/v1/web/ai/preferences", {
    preHandler: [app.authenticate],
    schema: schema("getWebAiPreferences"),
  }, async request => service.list(request.principal!.userId));

  app.put<{ Body: LlmPreferenceUpdate }>("/api/v1/web/ai/preferences", {
    preHandler: [app.authenticate],
    // Fastify's shared AJV compiler removes additional properties by default.
    // Reject them before schema validation so this endpoint never accepts
    // caller-supplied ownership or provider credential/endpoint fields.
    preValidation: async request => {
      const body = request.body;
      if (!Value.Check(LlmPreferenceUpdateSchema, body)) {
        throw new BadRequestError("Invalid AI preference selection", "INVALID_LLM_PREFERENCE");
      }
      if (body.reasoningEffort === "max" && body.feature !== "chat" && body.feature !== "voice") {
        throw new BadRequestError("Max effort requires chat or voice", "INVALID_LLM_PREFERENCE");
      }
    },
    schema: schema("upsertWebAiPreference"),
  }, async request => {
    const principal = request.principal!;
    if ("source" in request.body && !isSystemAdmin(principal.username)) {
      throw new DatabaseError("This account cannot change AI preferences", "FORBIDDEN", 403);
    }
    return service.upsert(principal.userId, request.body);
  });
};
