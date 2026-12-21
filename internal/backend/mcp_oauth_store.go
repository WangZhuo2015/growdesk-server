package backend

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"net/url"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/golang-jwt/jwt/v5"
	"github.com/jackc/pgx/v5"
)

const (
	mcpOAuthCodeTTL    = 5 * time.Minute
	mcpOAuthAccessTTL  = 10 * time.Minute
	mcpOAuthRefreshTTL = 30 * 24 * time.Hour
)

var mcpOAuthScopes = map[string]bool{
	"baby:read": true, "baby:write": true, "app:read": true, "app:write": true,
}

type mcpOAuthClientCredentials struct {
	clientID string
	method   string
	secret   string
}

func mcpOAuthError(status int, code, description string) Result {
	return Result{Status: status, Body: Object{"error": code, "error_description": description}}
}

func randomOAuthToken(byteCount int) (string, error) {
	buf := make([]byte, byteCount)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(buf), nil
}

func stringArray(value any) []string {
	switch items := value.(type) {
	case []string:
		return append([]string(nil), items...)
	case []any:
		result := make([]string, 0, len(items))
		for _, item := range items {
			if v, ok := item.(string); ok {
				result = append(result, v)
			}
		}
		return result
	default:
		return nil
	}
}

func normalizeMcpOAuthScopes(raw string) ([]string, error) {
	parts := strings.Fields(raw)
	if len(parts) == 0 || len(parts) > len(mcpOAuthScopes) {
		return nil, apiError(400, "INVALID_SCOPE", "At least one supported scope is required")
	}
	seen := make(map[string]bool, len(parts))
	for _, part := range parts {
		if !mcpOAuthScopes[part] || seen[part] {
			return nil, apiError(400, "INVALID_SCOPE", "Requested scope is unsupported")
		}
		seen[part] = true
	}
	result := make([]string, 0, len(seen))
	for scope := range seen {
		result = append(result, scope)
	}
	sort.Strings(result)
	return result, nil
}

func mcpscopeText(scopes []string) string { return strings.Join(scopes, " ") }

func scopeSet(scopes []string) map[string]bool {
	result := make(map[string]bool, len(scopes))
	for _, scope := range scopes {
		result[scope] = true
	}
	return result
}

func scopeSubset(candidate, granted []string) bool {
	allowed := scopeSet(granted)
	for _, scope := range candidate {
		if !allowed[scope] {
			return false
		}
	}
	return true
}

func scopeSetsEqual(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	return scopeSubset(a, b) && scopeSubset(b, a)
}

func validMcpRedirectURI(raw string) bool {
	if raw == "" || len(raw) > 2048 || strings.ContainsAny(raw, "\r\n\x00") {
		return false
	}
	u, err := url.Parse(raw)
	if err != nil || u.Scheme == "" || u.Fragment != "" || u.User != nil {
		return false
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme == "https" {
		return u.Host != ""
	}
	if scheme == "http" {
		host := strings.ToLower(u.Hostname())
		return host == "localhost" || host == "127.0.0.1" || host == "::1"
	}
	// Native app redirects may use a registered private-use URI scheme.
	if scheme == "" || scheme == "javascript" || scheme == "data" || scheme == "file" || scheme == "urn" {
		return false
	}
	return u.Opaque != "" || u.Host != "" || u.Path != ""
}

func validOAuthClientMetadata(body Object) (string, []string, string, []string, []string, []string, error) {
	name := strings.TrimSpace(text(body["client_name"]))
	if name == "" || utf8.RuneCountInString(name) > 200 || strings.ContainsAny(name, "\r\n\x00") {
		return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "client_name must contain 1 to 200 characters")
	}
	redirects := stringArray(body["redirect_uris"])
	if len(redirects) == 0 || len(redirects) > 20 {
		return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "One to twenty redirect_uris are required")
	}
	seenRedirects := map[string]bool{}
	for _, redirect := range redirects {
		if !validMcpRedirectURI(redirect) || seenRedirects[redirect] {
			return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "Every redirect_uri must be a unique absolute URI without a fragment")
		}
		seenRedirects[redirect] = true
	}
	method := strings.TrimSpace(text(body["token_endpoint_auth_method"]))
	if method == "" {
		method = "none"
	}
	if method != "none" && method != "client_secret_post" && method != "client_secret_basic" {
		return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "token_endpoint_auth_method is unsupported")
	}
	registeredScopes := allowedMcpScopeList()
	if raw := text(body["scope"]); raw != "" {
		var scopeErr error
		registeredScopes, scopeErr = normalizeMcpOAuthScopes(raw)
		if scopeErr != nil {
			return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "scope contains unsupported scopes")
		}
	}
	grantTypes := []string{"authorization_code", "refresh_token"}
	if raw, exists := body["grant_types"]; exists {
		requestedGrantTypes := stringArray(raw)
		if len(requestedGrantTypes) != 2 {
			return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "grant_types is unsupported")
		}
		grantSet := map[string]bool{}
		for _, grantType := range requestedGrantTypes {
			if grantType != "authorization_code" && grantType != "refresh_token" || grantSet[grantType] {
				return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "grant_types is unsupported")
			}
			grantSet[grantType] = true
		}
		if !grantSet["authorization_code"] || !grantSet["refresh_token"] {
			return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "authorization_code and refresh_token grants are both required")
		}
	}
	responseTypes := []string{"code"}
	if raw, exists := body["response_types"]; exists {
		responseTypes = stringArray(raw)
		if len(responseTypes) != 1 || responseTypes[0] != "code" {
			return "", nil, "", nil, nil, nil, apiError(400, "INVALID_CLIENT_METADATA", "Only the code response type is supported")
		}
	}
	return name, redirects, method, registeredScopes, grantTypes, responseTypes, nil
}

func mcpOAuthInvalidGrantForScopeFailure(err error, code, description string) (Result, error) {
	var api *APIError
	if !errors.As(err, &api) || (api.Status != 401 && api.Status != 403) {
		return Result{}, err
	}
	return mcpOAuthError(400, code, description), nil
}

func mcpOAuthClientDTO(row Object, includeSecret bool, secret string) Object {
	redirects := stringArray(row["redirect_uris"])
	grantTypes := []string{"authorization_code", "refresh_token"}
	responseTypes := []string{"code"}
	dto := Object{
		"client_id":                  text(row["client_id"]),
		"client_name":                text(row["client_name"]),
		"redirect_uris":              redirects,
		"token_endpoint_auth_method": text(row["token_endpoint_auth_method"]),
		"scope":                      mcpscopeText(storedMcpScopes(row["scope"])),
		"grant_types":                grantTypes,
		"response_types":             responseTypes,
	}
	if includeSecret && secret != "" {
		dto["client_secret"] = secret
	}
	return dto
}

func (s *Server) registerMcpOAuthClient(ctx context.Context, r *Request) (Result, error) {
	name, redirects, method, scopes, grantTypes, responseTypes, err := validOAuthClientMetadata(r.Body)
	if err != nil {
		return Result{}, err
	}
	clientID, err := randomOAuthToken(32)
	if err != nil {
		return Result{}, err
	}
	secret := ""
	secretHash := any(nil)
	if method != "none" {
		secret, err = randomOAuthToken(32)
		if err != nil {
			return Result{}, err
		}
		secretHash = hashText(secret)
	}
	row, err := one(ctx, s.DB, `INSERT INTO mcp_oauth_clients
		(client_id,client_name,redirect_uris,token_endpoint_auth_method,client_secret_hash,scope,created_at)
		VALUES($1,$2,$3,$4,$5,$6,NOW()) RETURNING to_jsonb(mcp_oauth_clients)`,
		clientID, name, redirects, method, secretHash, scopes)
	if err != nil {
		return Result{}, err
	}
	dto := mcpOAuthClientDTO(row, true, secret)
	dto["grant_types"], dto["response_types"] = grantTypes, responseTypes
	return created(dto)
}

func (s *Server) getMcpOAuthClient(ctx context.Context, r *Request) (Result, error) {
	row, err := one(ctx, s.DB, `SELECT to_jsonb(c) FROM mcp_oauth_clients c WHERE c.client_id=$1`, r.Params["clientId"])
	if errors.Is(err, pgx.ErrNoRows) {
		return Result{}, apiError(404, "MCP_OAUTH_CLIENT_NOT_FOUND", "OAuth client was not found")
	}
	if err != nil {
		return Result{}, err
	}
	return ok(mcpOAuthClientDTO(row, false, ""))
}

func validCodeChallenge(raw string) bool {
	if len(raw) != 43 {
		return false
	}
	for _, char := range raw {
		if !(char >= 'A' && char <= 'Z' || char >= 'a' && char <= 'z' || char >= '0' && char <= '9' || char == '_' || char == '-') {
			return false
		}
	}
	return true
}

func validCodeVerifier(raw string) bool {
	if len(raw) < 43 || len(raw) > 128 {
		return false
	}
	for _, char := range raw {
		if !(char >= 'A' && char <= 'Z' || char >= 'a' && char <= 'z' || char >= '0' && char <= '9' || strings.ContainsRune("-._~", char)) {
			return false
		}
	}
	return true
}

func pkceS256(verifier string) string {
	digest := sha256.Sum256([]byte(verifier))
	return base64.RawURLEncoding.EncodeToString(digest[:])
}

func (s *Server) authorizeMcpOAuth(ctx context.Context, r *Request) (Result, error) {
	clientID := strings.TrimSpace(text(r.Body["clientId"]))
	redirectURI := text(r.Body["redirectUri"])
	babyID := strings.TrimSpace(text(r.Body["babyId"]))
	resource := text(r.Body["resource"])
	challenge := text(r.Body["codeChallenge"])
	scopes, err := normalizeMcpOAuthScopes(text(r.Body["scope"]))
	if err != nil {
		return Result{}, err
	}
	if clientID == "" || babyID == "" || !validCodeChallenge(challenge) || text(r.Body["codeChallengeMethod"]) != "S256" {
		return Result{}, apiError(400, "INVALID_OAUTH_REQUEST", "Client, baby, and S256 PKCE challenge are required")
	}
	if resource != s.mcpResourceAudience() {
		return Result{}, apiError(400, "INVALID_RESOURCE", "OAuth resource must match the MCP endpoint")
	}
	if !validMcpRedirectURI(redirectURI) {
		return Result{}, apiError(400, "INVALID_REDIRECT_URI", "redirectUri is invalid")
	}
	state := text(r.Body["state"])
	if len(state) > 512 || strings.ContainsAny(state, "\r\n\x00") {
		return Result{}, apiError(400, "INVALID_OAUTH_REQUEST", "state is invalid")
	}
	client, err := one(ctx, s.DB, `SELECT to_jsonb(c) FROM mcp_oauth_clients c WHERE c.client_id=$1`, clientID)
	if errors.Is(err, pgx.ErrNoRows) {
		return Result{}, apiError(400, "INVALID_CLIENT", "OAuth client was not registered")
	}
	if err != nil {
		return Result{}, err
	}
	if !containsString(stringArray(client["redirect_uris"]), redirectURI) {
		return Result{}, apiError(400, "INVALID_REDIRECT_URI", "redirectUri does not match the registered client URI")
	}
	if !scopeSubset(scopes, storedMcpScopes(client["scope"])) {
		return Result{}, apiError(400, "INVALID_SCOPE", "Requested scope exceeds the registered client scope")
	}
	write := scopesContainWrite(scopes)
	preliminary, err := babyScope(ctx, s.DB, r.Principal.UserID, babyID, write)
	if err != nil {
		return Result{}, err
	}
	if r.Principal.SessionID == "" {
		return Result{}, apiError(401, "UNAUTHORIZED", "A live first-party session is required")
	}
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	if err = lockUser(ctx, tx, r.Principal.UserID); err != nil {
		return Result{}, err
	}
	if _, err = lockFamily(ctx, tx, preliminary.FamilyID); err != nil {
		return Result{}, err
	}
	if err = lockMcpOAuthSession(ctx, tx, r.Principal.UserID, r.Principal.SessionID); err != nil {
		return Result{}, err
	}
	current, err := babyScope(ctx, tx, r.Principal.UserID, babyID, write)
	if err != nil {
		return Result{}, err
	}
	if current.FamilyID != preliminary.FamilyID {
		return Result{}, apiError(403, "BABY_SCOPE_MISMATCH", "Baby family changed during authorization")
	}
	code, err := randomOAuthToken(32)
	if err != nil {
		return Result{}, err
	}
	stateValue := any(nil)
	if state != "" {
		stateValue = state
	}
	_, err = tx.Exec(ctx, `INSERT INTO mcp_oauth_authorization_codes
		(code_hash,client_id,user_id,session_id,family_id,baby_id,redirect_uri,code_challenge,scope,resource,state,expires_at,created_at)
		VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,clock_timestamp()+($12 * INTERVAL '1 second'),clock_timestamp())`,
		hashText(code), clientID, r.Principal.UserID, r.Principal.SessionID, current.FamilyID, babyID,
		redirectURI, challenge, scopes, resource, stateValue, int64(mcpOAuthCodeTTL.Seconds()))
	if err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, err
	}
	data := Object{"code": code}
	if state != "" {
		data["state"] = state
	}
	return ok(data)
}

func containsString(items []string, wanted string) bool {
	for _, item := range items {
		if item == wanted {
			return true
		}
	}
	return false
}

func scopesContainWrite(scopes []string) bool {
	set := scopeSet(scopes)
	return set["baby:write"] || set["app:write"]
}

func lockMcpOAuthSession(ctx context.Context, tx pgx.Tx, userID, sessionID string) error {
	_, err := one(ctx, tx, `SELECT to_jsonb(d) FROM device_sessions d WHERE d.id=$1 AND d.user_id=$2 FOR UPDATE`, sessionID, userID)
	if errors.Is(err, pgx.ErrNoRows) {
		return apiError(401, "SESSION_REVOKED", "Session has expired or was revoked")
	}
	if err != nil {
		return err
	}
	var active bool
	err = tx.QueryRow(ctx, `SELECT EXISTS(
		SELECT 1 FROM device_sessions d JOIN users u ON u.id=d.user_id
		WHERE d.id=$1 AND d.user_id=$2 AND d.revoked_at IS NULL
		AND d.absolute_expires_at>clock_timestamp() AND u.deleted_at IS NULL
	)`, sessionID, userID).Scan(&active)
	if err != nil {
		return err
	}
	if !active {
		return apiError(401, "SESSION_REVOKED", "Session has expired or was revoked")
	}
	return nil
}

func lockMcpOAuthSessionForRevocation(ctx context.Context, tx pgx.Tx, userID, sessionID string) error {
	_, err := one(ctx, tx, `SELECT to_jsonb(d) FROM device_sessions d WHERE d.id=$1 AND d.user_id=$2 FOR UPDATE`, sessionID, userID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	return err
}

func parseMcpOAuthClientCredentials(r *Request) (mcpOAuthClientCredentials, error) {
	var result mcpOAuthClientCredentials
	if r == nil || r.Body == nil {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	bodyClientID := strings.TrimSpace(text(r.Body["client_id"]))
	bodyMethod := strings.TrimSpace(text(r.Body["client_auth_method"]))
	bodySecret := text(r.Body["client_secret"])
	if bodyMethod != "" && bodyMethod != "none" && bodyMethod != "client_secret_post" && bodyMethod != "client_secret_basic" {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}

	headerMethod, headerClientID, headerSecret := "", "", ""
	authorization := ""
	if r.HTTP != nil {
		authorization = strings.TrimSpace(r.HTTP.Header.Get("Authorization"))
	}
	if authorization != "" {
		if len(authorization) < 7 || !strings.EqualFold(authorization[:6], "Basic ") {
			return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
		decoded, err := base64.StdEncoding.DecodeString(strings.TrimSpace(authorization[6:]))
		if err != nil {
			return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
		user, pass, ok := strings.Cut(string(decoded), ":")
		if !ok || user == "" || pass == "" || bodySecret != "" {
			return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
		decodedUser, decodeUserErr := url.QueryUnescape(user)
		decodedPass, decodePassErr := url.QueryUnescape(pass)
		if decodeUserErr != nil || decodePassErr != nil || decodedUser == "" || decodedPass == "" {
			return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
		headerMethod, headerClientID, headerSecret = "client_secret_basic", decodedUser, decodedPass
	}
	if headerClientID != "" && bodyClientID != "" && headerClientID != bodyClientID {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	result.clientID = bodyClientID
	if result.clientID == "" {
		result.clientID = headerClientID
	}
	result.secret = bodySecret
	if headerMethod != "" {
		result.method, result.secret = headerMethod, headerSecret
	}
	if bodyMethod != "" {
		if headerMethod != "" && bodyMethod != headerMethod {
			return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
		result.method = bodyMethod
	}
	if result.method == "" {
		if result.secret != "" {
			result.method = "client_secret_post"
		} else {
			result.method = "none"
		}
	}
	if result.method == "none" && (result.secret != "" || headerMethod != "") {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	if result.method == "client_secret_post" && headerMethod != "" {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	if result.clientID == "" {
		return result, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	return result, nil
}

func authenticateMcpOAuthClient(ctx context.Context, q Querier, r *Request) (Object, mcpOAuthClientCredentials, error) {
	credentials, err := parseMcpOAuthClientCredentials(r)
	if err != nil {
		return nil, credentials, err
	}
	client, err := one(ctx, q, `SELECT to_jsonb(c) FROM mcp_oauth_clients c WHERE c.client_id=$1`, credentials.clientID)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, credentials, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	if err != nil {
		return nil, credentials, err
	}
	method := text(client["token_endpoint_auth_method"])
	if method != credentials.method {
		return nil, credentials, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
	}
	secretHash := text(client["client_secret_hash"])
	if method == "none" {
		if credentials.secret != "" || secretHash != "" {
			return nil, credentials, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
	} else {
		provided := hashText(credentials.secret)
		if credentials.secret == "" || len(secretHash) != len(provided) || subtle.ConstantTimeCompare([]byte(secretHash), []byte(provided)) != 1 {
			return nil, credentials, apiError(401, "INVALID_CLIENT", "OAuth client authentication failed")
		}
	}
	return client, credentials, nil
}

func storedMcpScopes(value any) []string {
	return stringArray(value)
}

func (s *Server) signMcpAccessToken(grant Object, scopes []string, expires time.Time) (string, error) {
	issued := time.Now().UTC()
	claims := jwt.MapClaims{
		"sub":       text(grant["user_id"]),
		"sid":       text(grant["session_id"]),
		"aud":       text(grant["resource"]),
		"iss":       s.oauthBaseURL(),
		"scope":     mcpscopeText(scopes),
		"typ":       "mcp_at+jwt",
		"grant_id":  text(grant["id"]),
		"client_id": text(grant["client_id"]),
		"baby_id":   text(grant["baby_id"]),
		"iat":       issued.Unix(),
		"exp":       expires.Unix(),
		"jti":       newID(),
	}
	return jwt.NewWithClaims(jwt.SigningMethodHS256, claims).SignedString([]byte(s.Config.JWTSecret))
}

func makeMcpTokenResponse(accessToken, refreshToken string, scopes []string, expires time.Duration) Object {
	return Object{
		"access_token":  accessToken,
		"token_type":    "Bearer",
		"expires_in":    int(expires.Seconds()),
		"refresh_token": refreshToken,
		"scope":         mcpscopeText(scopes),
	}
}

func checkMcpOAuthTime(row Object, key string) bool {
	deadline, err := asTime(row[key])
	return err == nil && deadline.After(time.Now())
}

func (s *Server) exchangeMcpOAuthToken(ctx context.Context, r *Request) (Result, error) {
	client, clientAuth, err := authenticateMcpOAuthClient(ctx, s.DB, r)
	if err != nil {
		if normalizedError(err).Status == 401 {
			return mcpOAuthError(401, "invalid_client", "Client authentication failed"), nil
		}
		return Result{}, err
	}
	switch text(r.Body["grant_type"]) {
	case "authorization_code":
		return s.exchangeMcpAuthorizationCode(ctx, r, client, clientAuth)
	case "refresh_token":
		return s.refreshMcpOAuthToken(ctx, r, client, clientAuth)
	default:
		return mcpOAuthError(400, "unsupported_grant_type", "Only authorization_code and refresh_token grants are supported"), nil
	}
}

func (s *Server) exchangeMcpAuthorizationCode(ctx context.Context, r *Request, client Object, clientAuth mcpOAuthClientCredentials) (Result, error) {
	code := text(r.Body["code"])
	redirectURI := text(r.Body["redirect_uri"])
	verifier := text(r.Body["code_verifier"])
	if code == "" || !validCodeVerifier(verifier) || !validMcpRedirectURI(redirectURI) {
		return mcpOAuthError(400, "invalid_grant", "Authorization code, redirect_uri, and PKCE verifier are required"), nil
	}
	pre, err := one(ctx, s.DB, `SELECT to_jsonb(c) FROM mcp_oauth_authorization_codes c WHERE c.code_hash=$1 AND c.client_id=$2`, hashText(code), clientAuth.clientID)
	if errors.Is(err, pgx.ErrNoRows) {
		return mcpOAuthError(400, "invalid_grant", "Authorization code is invalid or expired"), nil
	}
	if err != nil {
		return Result{}, err
	}
	if pre["used_at"] != nil || !checkMcpOAuthTime(pre, "expires_at") || text(pre["redirect_uri"]) != redirectURI || text(pre["resource"]) != s.mcpResourceAudience() || text(pre["code_challenge"]) != pkceS256(verifier) {
		return mcpOAuthError(400, "invalid_grant", "Authorization code is invalid or expired"), nil
	}
	if requested := text(r.Body["resource"]); requested != "" && requested != s.mcpResourceAudience() {
		return mcpOAuthError(400, "invalid_target", "Requested resource does not match the authorization code"), nil
	}
	scopes := storedMcpScopes(pre["scope"])
	if len(scopes) == 0 || !scopeSubset(scopes, allowedMcpScopeList()) {
		return mcpOAuthError(400, "invalid_grant", "Authorization grant is invalid"), nil
	}
	userID, sessionID, familyID, babyID := text(pre["user_id"]), text(pre["session_id"]), text(pre["family_id"]), text(pre["baby_id"])
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	if err = lockUser(ctx, tx, userID); err != nil {
		return mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Authorization session is no longer valid")
	}
	if _, err = lockFamily(ctx, tx, familyID); err != nil {
		return Result{}, err
	}
	if err = lockMcpOAuthSession(ctx, tx, userID, sessionID); err != nil {
		return mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Authorization session is no longer valid")
	}
	codeRow, err := one(ctx, tx, `SELECT to_jsonb(c) FROM mcp_oauth_authorization_codes c WHERE c.code_hash=$1 FOR UPDATE`, hashText(code))
	if errors.Is(err, pgx.ErrNoRows) {
		return mcpOAuthError(400, "invalid_grant", "Authorization code is invalid or expired"), nil
	}
	if err != nil {
		return Result{}, err
	}
	if text(codeRow["client_id"]) != clientAuth.clientID || text(codeRow["user_id"]) != userID || text(codeRow["session_id"]) != sessionID || text(codeRow["family_id"]) != familyID || text(codeRow["baby_id"]) != babyID || text(codeRow["redirect_uri"]) != redirectURI || text(codeRow["resource"]) != s.mcpResourceAudience() || text(codeRow["code_challenge"]) != pkceS256(verifier) || codeRow["used_at"] != nil || !checkMcpOAuthTime(codeRow, "expires_at") {
		return mcpOAuthError(400, "invalid_grant", "Authorization code is invalid or expired"), nil
	}
	currentScope, err := babyScope(ctx, tx, userID, babyID, scopesContainWrite(scopes))
	if err != nil {
		return mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Authorized baby is no longer available")
	}
	if currentScope.FamilyID != familyID {
		return mcpOAuthError(400, "invalid_grant", "Authorized baby is no longer available"), nil
	}
	grantID := newID()
	grantExpires := time.Now().UTC().Add(mcpOAuthRefreshTTL)
	grant, err := one(ctx, tx, `INSERT INTO mcp_oauth_grants
		(id,client_id,user_id,session_id,family_id,baby_id,scope,resource,created_at,expires_at)
		VALUES($1,$2,$3,$4,$5,$6,$7,$8,clock_timestamp(),$9) RETURNING to_jsonb(mcp_oauth_grants)`,
		grantID, clientAuth.clientID, userID, sessionID, familyID, babyID, scopes, s.mcpResourceAudience(), grantExpires)
	if err != nil {
		return Result{}, err
	}
	refreshToken, err := randomOAuthToken(32)
	if err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `INSERT INTO mcp_oauth_refresh_credentials(token_hash,grant_id,client_id,expires_at,created_at)
		VALUES($1,$2,$3,$4,clock_timestamp())`, hashText(refreshToken), grantID, clientAuth.clientID, grantExpires); err != nil {
		return Result{}, err
	}
	accessToken, err := s.signMcpAccessToken(grant, scopes, time.Now().UTC().Add(mcpOAuthAccessTTL))
	if err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_authorization_codes SET used_at=clock_timestamp() WHERE code_hash=$1`, hashText(code)); err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, err
	}
	return Result{Status: 200, Body: makeMcpTokenResponse(accessToken, refreshToken, scopes, mcpOAuthAccessTTL)}, nil
}

func allowedMcpScopeList() []string {
	return []string{"app:read", "app:write", "baby:read", "baby:write"}
}

func (s *Server) refreshMcpOAuthToken(ctx context.Context, r *Request, _ Object, clientAuth mcpOAuthClientCredentials) (Result, error) {
	rawToken := text(r.Body["refresh_token"])
	if rawToken == "" {
		return mcpOAuthError(400, "invalid_grant", "refresh_token is required"), nil
	}
	tokenHash := hashText(rawToken)
	pre, err := one(ctx, s.DB, `SELECT to_jsonb(g)||jsonb_build_object(
		'refresh_client_id',c.client_id,'refresh_expires_at',rc.expires_at,'refresh_used_at',rc.used_at,
		'refresh_revoked_at',rc.revoked_at,'refresh_replaced_by_hash',rc.replaced_by_hash,'refresh_parent_hash',rc.parent_token_hash)
		FROM mcp_oauth_refresh_credentials rc JOIN mcp_oauth_grants g ON g.id=rc.grant_id
		JOIN mcp_oauth_clients c ON c.client_id=rc.client_id WHERE rc.token_hash=$1`, tokenHash)
	if errors.Is(err, pgx.ErrNoRows) {
		return mcpOAuthError(400, "invalid_grant", "Refresh token is invalid or expired"), nil
	}
	if err != nil {
		return Result{}, err
	}
	if text(pre["client_id"]) != clientAuth.clientID || text(pre["refresh_client_id"]) != clientAuth.clientID {
		return mcpOAuthError(400, "invalid_grant", "Refresh token is invalid or expired"), nil
	}
	if text(pre["resource"]) != s.mcpResourceAudience() {
		return mcpOAuthError(400, "invalid_grant", "Refresh grant is for a different resource"), nil
	}
	if requested := text(r.Body["resource"]); requested != "" && requested != s.mcpResourceAudience() {
		return mcpOAuthError(400, "invalid_target", "Requested resource does not match the refresh token grant"), nil
	}
	userID, familyID, sessionID := text(pre["user_id"]), text(pre["family_id"]), text(pre["session_id"])
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	if err = lockUser(ctx, tx, userID); err != nil {
		return mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Refresh token is invalid or expired")
	}
	if _, err = lockFamily(ctx, tx, familyID); err != nil {
		return Result{}, err
	}
	if err = lockMcpOAuthSession(ctx, tx, userID, sessionID); err != nil {
		return mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Refresh token is invalid or expired")
	}
	grant, err := one(ctx, tx, `SELECT to_jsonb(g) FROM mcp_oauth_grants g WHERE g.id=$1 FOR UPDATE`, text(pre["id"]))
	if errors.Is(err, pgx.ErrNoRows) {
		return mcpOAuthError(400, "invalid_grant", "Refresh token is invalid or expired"), nil
	}
	if err != nil {
		return Result{}, err
	}
	if text(grant["resource"]) != s.mcpResourceAudience() {
		return mcpOAuthError(400, "invalid_grant", "Refresh grant is for a different resource"), nil
	}
	credential, err := one(ctx, tx, `SELECT to_jsonb(rc) FROM mcp_oauth_refresh_credentials rc WHERE rc.token_hash=$1 FOR UPDATE`, tokenHash)
	if err != nil {
		return Result{}, err
	}
	if credential["used_at"] != nil || credential["replaced_by_hash"] != nil {
		// A rotated refresh token was replayed. Revoke the grant as a family-serialized
		// replay response so the winning access token cannot outlive credential theft.
		_, err = tx.Exec(ctx, `UPDATE mcp_oauth_grants SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE id=$1`, grant["id"])
		if err == nil {
			_, err = tx.Exec(ctx, `UPDATE mcp_oauth_refresh_credentials SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE grant_id=$1`, grant["id"])
		}
		if err != nil {
			return Result{}, err
		}
		if err = tx.Commit(ctx); err != nil {
			return Result{}, err
		}
		return mcpOAuthError(400, "invalid_grant", "Refresh token reuse revoked the OAuth grant"), nil
	}
	if credential["revoked_at"] != nil || grant["revoked_at"] != nil || !checkMcpOAuthTime(credential, "expires_at") || !checkMcpOAuthTime(grant, "expires_at") || text(grant["user_id"]) != userID || text(grant["session_id"]) != sessionID || text(grant["family_id"]) != familyID || text(grant["client_id"]) != clientAuth.clientID {
		return mcpOAuthError(400, "invalid_grant", "Refresh token is invalid or expired"), nil
	}
	storedScopes := storedMcpScopes(grant["scope"])
	scopes := storedScopes
	if requested := text(r.Body["scope"]); requested != "" {
		scopes, err = normalizeMcpOAuthScopes(requested)
		if err != nil {
			return mcpOAuthError(400, "invalid_scope", "Requested scope is unsupported"), nil
		}
		if !scopeSubset(scopes, storedScopes) {
			return mcpOAuthError(400, "invalid_scope", "Refresh token scope cannot be expanded"), nil
		}
	}
	currentScope, err := babyScope(ctx, tx, userID, text(grant["baby_id"]), scopesContainWrite(scopes))
	if err != nil {
		if _, mapErr := mcpOAuthInvalidGrantForScopeFailure(err, "invalid_grant", "Authorized baby is no longer available"); mapErr != nil {
			return Result{}, mapErr
		}
		_, updateErr := tx.Exec(ctx, `UPDATE mcp_oauth_grants SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE id=$1`, grant["id"])
		if updateErr != nil {
			return Result{}, updateErr
		}
		if err = tx.Commit(ctx); err != nil {
			return Result{}, err
		}
		return mcpOAuthError(400, "invalid_grant", "Authorized baby is no longer available"), nil
	}
	if currentScope.FamilyID != familyID {
		_, updateErr := tx.Exec(ctx, `UPDATE mcp_oauth_grants SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE id=$1`, grant["id"])
		if updateErr != nil {
			return Result{}, updateErr
		}
		if err = tx.Commit(ctx); err != nil {
			return Result{}, err
		}
		return mcpOAuthError(400, "invalid_grant", "Authorized baby is no longer available"), nil
	}
	newRefresh, err := randomOAuthToken(32)
	if err != nil {
		return Result{}, err
	}
	newRefreshHash := hashText(newRefresh)
	expires := time.Now().UTC().Add(mcpOAuthRefreshTTL)
	if !scopeSetsEqual(scopes, storedScopes) {
		if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_grants SET scope=$2,expires_at=$3 WHERE id=$1`, grant["id"], scopes, expires); err != nil {
			return Result{}, err
		}
		grant["scope"] = scopes
	}
	if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_refresh_credentials SET used_at=clock_timestamp(),replaced_by_hash=$2 WHERE token_hash=$1`, tokenHash, newRefreshHash); err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `INSERT INTO mcp_oauth_refresh_credentials(token_hash,grant_id,client_id,parent_token_hash,expires_at,created_at)
		VALUES($1,$2,$3,$4,$5,clock_timestamp())`, newRefreshHash, grant["id"], clientAuth.clientID, tokenHash, expires); err != nil {
		return Result{}, err
	}
	if scopeSetsEqual(scopes, storedScopes) {
		if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_grants SET expires_at=$2 WHERE id=$1`, grant["id"], expires); err != nil {
			return Result{}, err
		}
		grant["expires_at"] = expires
	}
	accessToken, err := s.signMcpAccessToken(grant, scopes, time.Now().UTC().Add(mcpOAuthAccessTTL))
	if err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, err
	}
	return Result{Status: 200, Body: makeMcpTokenResponse(accessToken, newRefresh, scopes, mcpOAuthAccessTTL)}, nil
}

func (s *Server) revokeMcpOAuthToken(ctx context.Context, r *Request) (Result, error) {
	_, clientAuth, err := authenticateMcpOAuthClient(ctx, s.DB, r)
	if err != nil {
		if normalizedError(err).Status == 401 {
			return mcpOAuthError(401, "invalid_client", "Client authentication failed"), nil
		}
		return Result{}, err
	}
	rawToken := text(r.Body["token"])
	if rawToken == "" {
		return Result{Status: 200, Body: Object{"success": true}}, nil
	}
	var grantID string
	// token_type_hint is advisory. Always search both supported token classes
	// before reporting an unknown token as successfully revoked.
	{
		row, lookupErr := one(ctx, s.DB, `SELECT jsonb_build_object('grant_id',grant_id,'client_id',client_id)
			FROM mcp_oauth_refresh_credentials WHERE token_hash=$1`, hashText(rawToken))
		if lookupErr == nil && text(row["client_id"]) == clientAuth.clientID {
			grantID = text(row["grant_id"])
		} else if lookupErr != nil && !errors.Is(lookupErr, pgx.ErrNoRows) {
			return Result{}, lookupErr
		}
	}
	if grantID == "" {
		claims := jwt.MapClaims{}
		token, parseErr := jwt.ParseWithClaims(rawToken, claims, func(token *jwt.Token) (any, error) {
			return []byte(s.Config.JWTSecret), nil
		}, jwt.WithValidMethods([]string{"HS256"}), jwt.WithoutClaimsValidation())
		if parseErr == nil && token != nil && token.Valid && text(claims["aud"]) == s.mcpResourceAudience() && text(claims["iss"]) == s.oauthBaseURL() && text(claims["client_id"]) == clientAuth.clientID && text(claims["typ"]) == "mcp_at+jwt" {
			grantID = text(claims["grant_id"])
		}
	}
	if grantID == "" {
		return Result{Status: 200, Body: Object{"success": true}}, nil
	}
	pre, err := one(ctx, s.DB, `SELECT to_jsonb(g) FROM mcp_oauth_grants g WHERE g.id=$1 AND g.client_id=$2`, grantID, clientAuth.clientID)
	if errors.Is(err, pgx.ErrNoRows) {
		return Result{Status: 200, Body: Object{"success": true}}, nil
	}
	if err != nil {
		return Result{}, err
	}
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	if err = lockUser(ctx, tx, text(pre["user_id"])); err != nil {
		return Result{}, err
	}
	if _, err = lockFamily(ctx, tx, text(pre["family_id"])); err != nil {
		return Result{}, err
	}
	if err = lockMcpOAuthSessionForRevocation(ctx, tx, text(pre["user_id"]), text(pre["session_id"])); err != nil {
		return Result{}, err
	}
	grant, err := one(ctx, tx, `SELECT to_jsonb(g) FROM mcp_oauth_grants g WHERE g.id=$1 AND g.client_id=$2 FOR UPDATE`, grantID, clientAuth.clientID)
	if errors.Is(err, pgx.ErrNoRows) {
		return Result{Status: 200, Body: Object{"success": true}}, nil
	}
	if err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_grants SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE id=$1`, grant["id"]); err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `UPDATE mcp_oauth_refresh_credentials SET revoked_at=COALESCE(revoked_at,clock_timestamp()) WHERE grant_id=$1`, grant["id"]); err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, err
	}
	return Result{Status: 200, Body: Object{"success": true}}, nil
}

// revalidateMcpGrant is called at the endpoint and again after the family lock
// before a tool write. It treats token claims as a selector only; current grant,
// session and membership rows remain authoritative.
func revalidateMcpGrant(ctx context.Context, q Querier, auth *mcpAuthContext) error {
	if auth == nil || auth.principal.UserID == "" || auth.principal.SessionID == "" || auth.grantID == "" || auth.clientID == "" || auth.babyID == "" {
		return apiError(401, "INVALID_MCP_GRANT", "MCP grant is invalid or expired")
	}
	expires, err := auth.claims.GetExpirationTime()
	if err != nil || expires == nil || !time.Now().Before(expires.Time) {
		return apiError(401, "INVALID_MCP_GRANT", "MCP grant is invalid or expired")
	}
	claimScopes := make([]string, 0, len(auth.scopes))
	for scope, enabled := range auth.scopes {
		if enabled {
			claimScopes = append(claimScopes, scope)
		}
	}
	sort.Strings(claimScopes)
	resource := sOAuthAudienceFromClaims(auth.claims)
	if text(auth.claims["sub"]) != auth.principal.UserID || text(auth.claims["sid"]) != auth.principal.SessionID || text(auth.claims["grant_id"]) != auth.grantID || text(auth.claims["client_id"]) != auth.clientID || text(auth.claims["baby_id"]) != auth.babyID || text(auth.claims["typ"]) != "mcp_at+jwt" || text(auth.claims["iss"]) == "" || resource == "" {
		return apiError(401, "INVALID_MCP_GRANT", "MCP grant is invalid or expired")
	}
	row, err := one(ctx, q, `SELECT jsonb_build_object(
		'id',g.id,'client_id',g.client_id,'client_name',c.client_name,'user_id',g.user_id,'session_id',g.session_id,
		'family_id',g.family_id,'baby_id',g.baby_id,'resource',g.resource,'scope',to_jsonb(g.scope),
		'username',u.username,'device_label',d.device_label,'family_role',fm.role,'baby_role',bm.role)
		FROM mcp_oauth_grants g
		JOIN mcp_oauth_clients c ON c.client_id=g.client_id
		JOIN users u ON u.id=g.user_id AND u.deleted_at IS NULL
		JOIN device_sessions d ON d.id=g.session_id AND d.user_id=g.user_id AND d.revoked_at IS NULL AND d.absolute_expires_at>clock_timestamp()
		JOIN families f ON f.id=g.family_id AND f.deleted_at IS NULL
		JOIN babies b ON b.id=g.baby_id AND b.family_id=g.family_id AND b.deleted_at IS NULL
		JOIN family_members fm ON fm.family_id=g.family_id AND fm.user_id=g.user_id AND fm.status='active' AND fm.deleted_at IS NULL
		JOIN baby_members bm ON bm.family_id=g.family_id AND bm.baby_id=g.baby_id AND bm.user_id=g.user_id AND bm.status='active' AND bm.deleted_at IS NULL
		WHERE g.id=$1 AND g.user_id=$2 AND g.session_id=$3 AND g.client_id=$4 AND g.baby_id=$5
		AND g.resource=$6 AND g.revoked_at IS NULL AND g.expires_at>clock_timestamp()`,
		auth.grantID, auth.principal.UserID, auth.principal.SessionID, auth.clientID, auth.babyID, resource)
	if errors.Is(err, pgx.ErrNoRows) {
		return apiError(401, "MCP_GRANT_REVOKED", "MCP authorization is no longer active")
	}
	if err != nil {
		return err
	}
	storedScopes := storedMcpScopes(row["scope"])
	if !scopeSetsEqual(claimScopes, storedScopes) || !scopeSubset(claimScopes, allowedMcpScopeList()) {
		return apiError(401, "INVALID_MCP_GRANT", "MCP grant claims do not match the stored authorization")
	}
	if scopesContainWrite(storedScopes) && (text(row["family_role"]) == "viewer" || text(row["baby_role"]) == "viewer") {
		return apiError(403, "MCP_SCOPE_DENIED", "Current membership does not allow MCP write access")
	}
	auth.clientName = text(row["client_name"])
	auth.principal.Username = text(row["username"])
	auth.principal.DeviceLabel = text(row["device_label"])
	return nil
}

func sOAuthAudienceFromClaims(claims jwt.MapClaims) string {
	value := claims["aud"]
	if raw := text(value); raw != "" {
		return raw
	}
	if values, ok := value.([]any); ok && len(values) == 1 {
		return text(values[0])
	}
	if values, ok := value.([]string); ok && len(values) == 1 {
		return values[0]
	}
	return ""
}
