import { Type, type Static } from "@sinclair/typebox";
import { UuidString } from "./common.js";
import type { RouteDefinition } from "./routes.js";

const McpBridgeMethodSchema = Type.Union([
  Type.Literal("GET"),
  Type.Literal("HEAD"),
  Type.Literal("POST"),
  Type.Literal("PUT"),
  Type.Literal("PATCH"),
  Type.Literal("DELETE"),
  Type.Literal("BATCH"),
]);

const McpForwardHeadersSchema = Type.Object(
  {
    "Idempotency-Key": Type.Optional(Type.String({ minLength: 1, maxLength: 200 })),
    "idempotency-key": Type.Optional(Type.String({ minLength: 1, maxLength: 200 })),
    "If-Match": Type.Optional(Type.String({ maxLength: 256 })),
    "if-match": Type.Optional(Type.String({ maxLength: 256 })),
    "X-Request-ID": Type.Optional(Type.String({ maxLength: 128 })),
    "x-request-id": Type.Optional(Type.String({ maxLength: 128 })),
  },
  { additionalProperties: false },
);

export const McpAtomicRecordRequestSchema = Type.Object(
  {
    method: Type.Union([Type.Literal("POST"), Type.Literal("PUT")]),
    path: Type.String({ minLength: 1, maxLength: 2048 }),
    body: Type.Optional(Type.Record(Type.String(), Type.Any())),
    headers: Type.Optional(McpForwardHeadersSchema),
  },
  { additionalProperties: false },
);
export type McpAtomicRecordRequest = Static<typeof McpAtomicRecordRequestSchema>;

const McpBridgeRequestSchema = Type.Object(
  {
    method: McpBridgeMethodSchema,
    path: Type.String({ minLength: 1, maxLength: 2048 }),
    body: Type.Optional(Type.Record(Type.String(), Type.Any())),
    headers: Type.Optional(McpForwardHeadersSchema),
  },
  { additionalProperties: false },
);

const McpJsonResponseSchema = Type.Record(Type.String(), Type.Any());
const McpErrorSchema = Type.Object(
  {
    error: Type.Object({
      code: Type.String(),
      message: Type.String(),
      requestId: Type.String(),
      details: Type.Optional(Type.Any()),
    }),
  },
);

const McpBridgeRouteResponseSchema = Type.Union([McpJsonResponseSchema, Type.Array(Type.Any())]);

export const McpMemberPrincipalSchema = Type.Object({
  familyId: UuidString,
  familyRole: Type.String(),
  babyRole: Type.String(),
  relation: Type.String(),
});

export const McpClientPrincipalSchema = Type.Object({
  clientId: Type.String(),
  clientName: Type.String(),
});

export const McpBabyPrincipalSchema = Type.Object({
  id: UuidString,
  familyId: UuidString,
  nickname: Type.String(),
  name: Type.String(),
  gender: Type.String(),
  birthDate: Type.String({ format: "date" }),
});

export const McpUserPrincipalSchema = Type.Object(
  {
    userId: UuidString,
    username: Type.String(),
    displayName: Type.String(),
    babyId: UuidString,
    member: McpMemberPrincipalSchema,
    client: McpClientPrincipalSchema,
    clientId: Type.String(),
    clientName: Type.String(),
    sourceAgent: Type.String(),
    scopes: Type.Array(Type.String()),
    relation: Type.String(),
    role: Type.String(),
    baby: McpBabyPrincipalSchema,
    userAgent: Type.Optional(Type.String()),
    ip: Type.Optional(Type.String()),
  },
  { additionalProperties: false },
);

const McpPrincipalResponseSchema = Type.Object(
  { data: McpUserPrincipalSchema },
  { additionalProperties: false },
);

export const MCP_BRIDGE_ROUTE_DEFINITIONS: RouteDefinition[] = [
  {
    method: "POST",
    path: "/api/v1/mcp/bridge",
    operationId: "bridgeMcpDomainRequest",
    summary: "Dispatch one allowlisted domain request using an MCP grant",
    tags: ["MCP"],
    implementationStatus: "READY",
    body: McpBridgeRequestSchema,
    responses: {
      200: McpBridgeRouteResponseSchema,
      201: McpBridgeRouteResponseSchema,
      202: McpBridgeRouteResponseSchema,
      400: McpErrorSchema,
      401: McpErrorSchema,
      403: McpErrorSchema,
      404: McpErrorSchema,
      409: McpErrorSchema,
      413: McpErrorSchema,
      422: McpErrorSchema,
      429: McpErrorSchema,
      503: McpErrorSchema,
    },
  },
  {
    method: "GET",
    path: "/api/v1/mcp/principal",
    operationId: "getMcpPrincipal",
    summary: "Read the verified user, baby, membership, client, and scopes for an MCP grant",
    tags: ["MCP"],
    implementationStatus: "READY",
    responses: {
      200: McpPrincipalResponseSchema,
      401: McpErrorSchema,
      403: McpErrorSchema,
    },
  },
];
