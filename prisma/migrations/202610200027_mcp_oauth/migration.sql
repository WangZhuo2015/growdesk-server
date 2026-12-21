CREATE TABLE "mcp_oauth_clients" (
    "client_id" TEXT NOT NULL,
    "client_name" VARCHAR(200) NOT NULL,
    "redirect_uris" TEXT[] NOT NULL,
    "token_endpoint_auth_method" VARCHAR(32) NOT NULL DEFAULT 'none',
    "client_secret_hash" CHAR(64),
    "scope" TEXT[] NOT NULL DEFAULT ARRAY['app:read', 'app:write', 'baby:read', 'baby:write']::TEXT[],
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT "mcp_oauth_clients_pkey" PRIMARY KEY ("client_id"),
    CONSTRAINT "mcp_oauth_clients_redirect_uris_check" CHECK (cardinality("redirect_uris") BETWEEN 1 AND 20),
    CONSTRAINT "mcp_oauth_clients_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    ),
    CONSTRAINT "mcp_oauth_clients_auth_method_check" CHECK (
        ("token_endpoint_auth_method" = 'none' AND "client_secret_hash" IS NULL)
        OR ("token_endpoint_auth_method" IN ('client_secret_post', 'client_secret_basic') AND "client_secret_hash" IS NOT NULL)
    )
);

CREATE TABLE "mcp_oauth_authorization_codes" (
    "code_hash" CHAR(64) NOT NULL,
    "client_id" TEXT NOT NULL,
    "user_id" TEXT NOT NULL,
    "session_id" TEXT NOT NULL,
    "family_id" TEXT NOT NULL,
    "baby_id" TEXT NOT NULL,
    "redirect_uri" TEXT NOT NULL,
    "code_challenge" CHAR(43) NOT NULL,
    "scope" TEXT[] NOT NULL,
    "resource" TEXT NOT NULL,
    "state" TEXT,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "used_at" TIMESTAMPTZ(3),
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT "mcp_oauth_authorization_codes_pkey" PRIMARY KEY ("code_hash"),
    CONSTRAINT "mcp_oauth_authorization_codes_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "users"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_session_id_fkey" FOREIGN KEY ("session_id") REFERENCES "device_sessions"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_family_id_fkey" FOREIGN KEY ("family_id") REFERENCES "families"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_family_id_baby_id_fkey" FOREIGN KEY ("family_id", "baby_id") REFERENCES "babies"("family_id", "id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    ),
    CONSTRAINT "mcp_oauth_authorization_codes_state_check" CHECK ("state" IS NULL OR length("state") <= 512)
);
CREATE INDEX "ix_mcp_oauth_codes_user_expires" ON "mcp_oauth_authorization_codes"("user_id", "expires_at");
CREATE INDEX "ix_mcp_oauth_codes_session_expires" ON "mcp_oauth_authorization_codes"("session_id", "expires_at");

CREATE TABLE "mcp_oauth_grants" (
    "id" UUID NOT NULL,
    "client_id" TEXT NOT NULL,
    "user_id" TEXT NOT NULL,
    "session_id" TEXT NOT NULL,
    "family_id" TEXT NOT NULL,
    "baby_id" TEXT NOT NULL,
    "scope" TEXT[] NOT NULL,
    "resource" TEXT NOT NULL,
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "revoked_at" TIMESTAMPTZ(3),
    CONSTRAINT "mcp_oauth_grants_pkey" PRIMARY KEY ("id"),
    CONSTRAINT "mcp_oauth_grants_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "users"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_session_id_fkey" FOREIGN KEY ("session_id") REFERENCES "device_sessions"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_family_id_fkey" FOREIGN KEY ("family_id") REFERENCES "families"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_family_id_baby_id_fkey" FOREIGN KEY ("family_id", "baby_id") REFERENCES "babies"("family_id", "id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    )
);
CREATE INDEX "ix_mcp_oauth_grants_user_live" ON "mcp_oauth_grants"("user_id", "revoked_at", "expires_at");
CREATE INDEX "ix_mcp_oauth_grants_session_live" ON "mcp_oauth_grants"("session_id", "revoked_at", "expires_at");
CREATE INDEX "ix_mcp_oauth_grants_baby_live" ON "mcp_oauth_grants"("family_id", "baby_id", "revoked_at");

CREATE TABLE "mcp_oauth_refresh_credentials" (
    "token_hash" CHAR(64) NOT NULL,
    "grant_id" UUID NOT NULL,
    "client_id" TEXT NOT NULL,
    "parent_token_hash" CHAR(64),
    "replaced_by_hash" CHAR(64),
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "used_at" TIMESTAMPTZ(3),
    "revoked_at" TIMESTAMPTZ(3),
    CONSTRAINT "mcp_oauth_refresh_credentials_pkey" PRIMARY KEY ("token_hash"),
    CONSTRAINT "mcp_oauth_refresh_credentials_grant_id_fkey" FOREIGN KEY ("grant_id") REFERENCES "mcp_oauth_grants"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_refresh_credentials_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX "ix_mcp_oauth_refresh_grant_live" ON "mcp_oauth_refresh_credentials"("grant_id", "revoked_at", "expires_at");
