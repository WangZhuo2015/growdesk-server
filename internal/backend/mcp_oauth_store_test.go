package backend

import (
	"encoding/base64"
	"net/http/httptest"
	"net/url"
	"reflect"
	"testing"
)

func TestMcpOAuthMetadataDefaultsAndScopesAreBounded(t *testing.T) {
	body := Object{
		"client_name":   "test_mcp_client",
		"redirect_uris": []any{"https://client.invalid.test/callback"},
	}
	name, redirects, method, scopes, grants, responses, err := validOAuthClientMetadata(body)
	if err != nil {
		t.Fatal(err)
	}
	if name != "test_mcp_client" || method != "none" || !reflect.DeepEqual(redirects, []string{"https://client.invalid.test/callback"}) {
		t.Fatalf("unexpected normalized metadata: name=%q method=%q redirects=%v", name, method, redirects)
	}
	if !reflect.DeepEqual(scopes, []string{"app:read", "app:write", "baby:read", "baby:write"}) || !reflect.DeepEqual(grants, []string{"authorization_code", "refresh_token"}) || !reflect.DeepEqual(responses, []string{"code"}) {
		t.Fatalf("unexpected defaults: scopes=%v grants=%v responses=%v", scopes, grants, responses)
	}

	body["scope"] = "baby:write stranger:admin"
	if _, _, _, _, _, _, err = validOAuthClientMetadata(body); err == nil {
		t.Fatal("unsupported registered scope was accepted")
	}
	body["scope"] = "baby:read baby:read"
	if _, _, _, _, _, _, err = validOAuthClientMetadata(body); err == nil {
		t.Fatal("duplicate registered scope was accepted")
	}
	body["scope"] = "baby:read"
	body["grant_types"] = []any{"authorization_code"}
	if _, _, _, _, _, _, err = validOAuthClientMetadata(body); err == nil {
		t.Fatal("client metadata that omits the always-issued refresh grant was accepted")
	}
}

func TestMcpOAuthClientAuthMethodShapes(t *testing.T) {
	request := func(body Object, authorization string) *Request {
		httpRequest := httptest.NewRequest("POST", "/oauth/token", nil)
		if authorization != "" {
			httpRequest.Header.Set("Authorization", authorization)
		}
		return &Request{HTTP: httpRequest, Body: body}
	}

	post, err := parseMcpOAuthClientCredentials(request(Object{
		"client_id": "test_client_post", "client_auth_method": "client_secret_post", "client_secret": "test-secret",
	}, ""))
	if err != nil || post.clientID != "test_client_post" || post.method != "client_secret_post" || post.secret != "test-secret" {
		t.Fatalf("post credentials not parsed: %+v err=%v", post, err)
	}

	basicID := "test client:one"
	basicSecret := "secret+value:two"
	encoded := url.QueryEscape(basicID) + ":" + url.QueryEscape(basicSecret)
	basic := request(Object{"client_auth_method": "client_secret_basic"}, "Basic "+base64.StdEncoding.EncodeToString([]byte(encoded)))
	got, err := parseMcpOAuthClientCredentials(basic)
	if err != nil || got.clientID != basicID || got.method != "client_secret_basic" || got.secret != basicSecret {
		t.Fatalf("basic credentials not parsed: %+v err=%v", got, err)
	}

	if _, err = parseMcpOAuthClientCredentials(request(Object{"client_id": "test_client", "client_auth_method": "none", "client_secret": "test-secret"}, "")); err == nil {
		t.Fatal("public client was allowed to supply a secret")
	}
	if _, err = parseMcpOAuthClientCredentials(request(Object{"client_id": "test_client", "client_auth_method": "client_secret_post", "client_secret": "test-secret"}, "Basic dGVzdF9jbGllbnQ6c2VjcmV0")); err == nil {
		t.Fatal("mixed Basic and post credentials were accepted")
	}
}

func TestMcpOAuthClientDTONeverExposesStoredSecretHash(t *testing.T) {
	row := Object{
		"client_id":                  "test_client",
		"client_name":                "test_mcp_client",
		"redirect_uris":              []any{"https://client.invalid.test/callback"},
		"token_endpoint_auth_method": "client_secret_post",
		"client_secret_hash":         "test_hash_must_not_leak",
		"scope":                      []any{"baby:read"},
	}
	public := mcpOAuthClientDTO(row, false, "")
	if _, ok := public["client_secret_hash"]; ok {
		t.Fatal("stored secret hash leaked in public client metadata")
	}
	if _, ok := public["client_secret"]; ok {
		t.Fatal("client secret appeared outside registration")
	}
	registered := mcpOAuthClientDTO(row, true, "test_once_only_secret")
	if registered["client_secret"] != "test_once_only_secret" || registered["scope"] != "baby:read" {
		t.Fatalf("registration response did not carry the one-time secret/scope: %#v", registered)
	}
}

func TestMcpOAuthPKCES256AndURIValidation(t *testing.T) {
	verifier := "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
	if !validCodeVerifier(verifier) || pkceS256(verifier) != "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM" {
		t.Fatal("PKCE S256 verifier does not match the RFC 7636 vector")
	}
	if !validCodeChallenge(pkceS256(verifier)) || validCodeChallenge("bad") {
		t.Fatal("code challenge validation did not enforce base64url S256 length")
	}
	for _, valid := range []string{"https://client.invalid.test/callback", "http://localhost:4422/callback", "com.example.app:/oauth2redirect"} {
		if !validMcpRedirectURI(valid) {
			t.Errorf("valid redirect URI rejected: %q", valid)
		}
	}
	for _, invalid := range []string{"https://user:pass@client.invalid.test/callback", "https://client.invalid.test/callback#fragment", "http://example.com/callback", "javascript:alert(1)"} {
		if validMcpRedirectURI(invalid) {
			t.Errorf("unsafe redirect URI accepted: %q", invalid)
		}
	}
}
