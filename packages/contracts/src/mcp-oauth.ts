import { Type, type Static } from "@sinclair/typebox";
import { ApiErrorEnvelopeSchema } from "./common.js";
import type { RouteDefinition } from "./routes.js";

export const McpOAuthClientAuthMethodSchema = Type.Union([
  Type.Literal("none"),
  Type.Literal("client_secret_post"),
  Type.Literal("client_secret_basic"),
]);
export type McpOAuthClientAuthMethod = Static<typeof McpOAuthClientAuthMethodSchema>;

export const McpOAuthServerMetadataSchema = Type.Object({
  issuer: Type.String(),
  authorization_endpoint: Type.String(),
  token_endpoint: Type.String(),
  revocation_endpoint: Type.String(),
  registration_endpoint: Type.String(),
  scopes_supported: Type.Array(Type.String()),
  response_types_supported: Type.Array(Type.String()),
  grant_types_supported: Type.Array(Type.String()),
  token_endpoint_auth_methods_supported: Type.Array(McpOAuthClientAuthMethodSchema),
  code_challenge_methods_supported: Type.Array(Type.String()),
}, { $id: "McpOAuthServerMetadata", additionalProperties: false });
export type McpOAuthServerMetadata = Static<typeof McpOAuthServerMetadataSchema>;

export const McpOAuthProtectedResourceMetadataSchema = Type.Object({
  resource: Type.String(),
  authorization_servers: Type.Array(Type.String()),
  scopes_supported: Type.Array(Type.String()),
  bearer_methods_supported: Type.Array(Type.String()),
}, { $id: "McpOAuthProtectedResourceMetadata", additionalProperties: false });

const OAuthRedirectUriSchema = Type.String({ minLength: 1, maxLength: 2048 });

export const McpOAuthClientRegistrationRequestSchema = Type.Object({
  client_name: Type.String({ minLength: 1, maxLength: 200 }),
  redirect_uris: Type.Array(OAuthRedirectUriSchema, { minItems: 1, maxItems: 20, uniqueItems: true }),
  token_endpoint_auth_method: Type.Optional(McpOAuthClientAuthMethodSchema),
  scope: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  grant_types: Type.Optional(Type.Array(Type.Union([Type.Literal("authorization_code"), Type.Literal("refresh_token")]), { minItems: 2, maxItems: 2, uniqueItems: true })),
  response_types: Type.Optional(Type.Array(Type.String(), { minItems: 1, maxItems: 1, uniqueItems: true })),
}, { $id: "McpOAuthClientRegistrationRequest", additionalProperties: false });
export type McpOAuthClientRegistrationRequest = Static<typeof McpOAuthClientRegistrationRequestSchema>;

export const McpOAuthClientSchema = Type.Object({
  client_id: Type.String({ minLength: 1, maxLength: 128 }),
  client_name: Type.String({ minLength: 1, maxLength: 200 }),
  redirect_uris: Type.Array(OAuthRedirectUriSchema, { minItems: 1, maxItems: 20 }),
  token_endpoint_auth_method: McpOAuthClientAuthMethodSchema,
  scope: Type.String({ minLength: 1, maxLength: 128 }),
  grant_types: Type.Array(Type.String()),
  response_types: Type.Array(Type.String()),
}, { $id: "McpOAuthClient", additionalProperties: false });
export type McpOAuthClient = Static<typeof McpOAuthClientSchema>;

export const McpOAuthRegisteredClientSchema = Type.Object({
  client_id: Type.String({ minLength: 1, maxLength: 128 }),
  client_name: Type.String({ minLength: 1, maxLength: 200 }),
  redirect_uris: Type.Array(OAuthRedirectUriSchema, { minItems: 1, maxItems: 20 }),
  token_endpoint_auth_method: McpOAuthClientAuthMethodSchema,
  scope: Type.String({ minLength: 1, maxLength: 128 }),
  grant_types: Type.Array(Type.String()),
  response_types: Type.Array(Type.String()),
  client_secret: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
}, { $id: "McpOAuthRegisteredClient", additionalProperties: false });

export const McpOAuthClientEnvelopeSchema = Type.Object({
  data: McpOAuthClientSchema,
}, { $id: "McpOAuthClientEnvelope", additionalProperties: false });

export const McpOAuthRegisteredClientEnvelopeSchema = Type.Object({
  data: McpOAuthRegisteredClientSchema,
}, { $id: "McpOAuthRegisteredClientEnvelope", additionalProperties: false });

export const McpOAuthAuthorizeRequestSchema = Type.Object({
  clientId: Type.String({ minLength: 1, maxLength: 128 }),
  redirectUri: OAuthRedirectUriSchema,
  scope: Type.String({ minLength: 1, maxLength: 128 }),
  codeChallenge: Type.String({ minLength: 43, maxLength: 43, pattern: "^[A-Za-z0-9_-]{43}$" }),
  codeChallengeMethod: Type.Literal("S256"),
  resource: Type.String({ minLength: 1, maxLength: 2048 }),
  babyId: Type.String({ minLength: 1, maxLength: 128 }),
  state: Type.Optional(Type.String({ maxLength: 512 })),
}, { $id: "McpOAuthAuthorizeRequest", additionalProperties: false });
export type McpOAuthAuthorizeRequest = Static<typeof McpOAuthAuthorizeRequestSchema>;

export const McpOAuthAuthorizeResponseSchema = Type.Object({
  data: Type.Object({
    code: Type.String({ minLength: 1, maxLength: 128 }),
    state: Type.Optional(Type.String({ maxLength: 512 })),
  }, { additionalProperties: false }),
}, { $id: "McpOAuthAuthorizeResponse", additionalProperties: false });

export const McpOAuthTokenRequestSchema = Type.Object({
  grant_type: Type.Union([Type.Literal("authorization_code"), Type.Literal("refresh_token")]),
  client_id: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  client_auth_method: Type.Optional(McpOAuthClientAuthMethodSchema),
  client_secret: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  code: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  redirect_uri: Type.Optional(OAuthRedirectUriSchema),
  code_verifier: Type.Optional(Type.String({ minLength: 43, maxLength: 128, pattern: "^[A-Za-z0-9._~-]{43,128}$" })),
  refresh_token: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  resource: Type.Optional(Type.String({ minLength: 1, maxLength: 2048, format: "uri" })),
  scope: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
}, { $id: "McpOAuthTokenRequest", additionalProperties: false });
export type McpOAuthTokenRequest = Static<typeof McpOAuthTokenRequestSchema>;

export const McpOAuthTokenResponseSchema = Type.Object({
  access_token: Type.String(),
  token_type: Type.Literal("Bearer"),
  expires_in: Type.Integer({ minimum: 1 }),
  refresh_token: Type.String(),
  scope: Type.String(),
}, { $id: "McpOAuthTokenResponse", additionalProperties: false });

export const McpOAuthRevokeRequestSchema = Type.Object({
  token: Type.String({ minLength: 1, maxLength: 4096 }),
  token_type_hint: Type.Optional(Type.Union([Type.Literal("access_token"), Type.Literal("refresh_token")])),
  client_id: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
  client_auth_method: Type.Optional(McpOAuthClientAuthMethodSchema),
  client_secret: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
}, { $id: "McpOAuthRevokeRequest", additionalProperties: false });
export type McpOAuthRevokeRequest = Static<typeof McpOAuthRevokeRequestSchema>;

export const McpOAuthProtocolErrorSchema = Type.Object({
  error: Type.String(),
  error_description: Type.Optional(Type.String()),
}, { $id: "McpOAuthProtocolError", additionalProperties: false });

export const MCP_OAUTH_ROUTE_DEFINITIONS: RouteDefinition[] = [
  {
    method: "POST",
    path: "/api/v1/mcp/oauth/register",
    operationId: "registerMcpOAuthClient",
    summary: "Register an OAuth client for MCP access",
    tags: ["OAuth"],
    implementationStatus: "READY",
    body: McpOAuthClientRegistrationRequestSchema,
    responses: { 201: McpOAuthRegisteredClientEnvelopeSchema, 400: ApiErrorEnvelopeSchema },
  },
  {
    method: "GET",
    path: "/api/v1/mcp/oauth/clients/{clientId}",
    operationId: "getMcpOAuthClient",
    summary: "Read public OAuth client registration metadata",
    tags: ["OAuth"],
    implementationStatus: "READY",
    params: Type.Object({ clientId: Type.String({ minLength: 1, maxLength: 128 }) }, { additionalProperties: false }),
    responses: { 200: McpOAuthClientEnvelopeSchema, 404: ApiErrorEnvelopeSchema },
  },
  {
    method: "POST",
    path: "/api/v1/mcp/oauth/authorize",
    operationId: "authorizeMcpOAuth",
    summary: "Authorize a public MCP OAuth client for a baby scope",
    tags: ["OAuth"],
    implementationStatus: "READY",
    body: McpOAuthAuthorizeRequestSchema,
    responses: {
      200: McpOAuthAuthorizeResponseSchema,
      400: ApiErrorEnvelopeSchema,
      401: ApiErrorEnvelopeSchema,
      403: ApiErrorEnvelopeSchema,
    },
  },
];
