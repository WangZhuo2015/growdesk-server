package backend

import (
	"net/http"
	"net/url"
	"strings"
	"testing"
)

const (
	mcpTestBabyID   = "a0000000-0000-4000-8000-000000000001"
	mcpTestFamilyID = "b0000000-0000-4000-8000-000000000001"
)

func TestMCPBridgeContractsAndRegistration(t *testing.T) {
	contract, err := LoadContract()
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"bridgeMcpDomainRequest", "getMcpPrincipal"} {
		if contract.ByID[id] == nil {
			t.Fatalf("MCP route %q is missing from the runtime contract", id)
		}
	}
	server := &Server{Contract: contract, Handlers: map[string]Handler{}, Public: map[string]bool{}}
	server.registerMcpBridge()
	for _, id := range []string{"bridgeMcpDomainRequest", "getMcpPrincipal"} {
		if server.Handlers[id] == nil || !server.Public[id] {
			t.Fatalf("%s must be a registered public transport route authenticated internally with an MCP grant", id)
		}
	}
}

func TestMCPBridgePathRejectsRemoteAndAmbiguousTargets(t *testing.T) {
	for _, raw := range []string{
		"https://example.invalid/api/v1/babies/" + mcpTestBabyID,
		"//example.invalid/api/v1/babies/" + mcpTestBabyID,
		"/api/v1/babies/%2fetc/records/feeding",
		"/api/v1/babies/" + mcpTestBabyID + "/../families/" + mcpTestFamilyID,
		"/api/v1/babies/" + mcpTestBabyID + "\\records\\feeding",
		"/api/v1/babies/" + mcpTestBabyID + "?userId=test_user",
		"/api/v1/babies/" + mcpTestBabyID + "?broken=%zz",
	} {
		if _, err := parseMcpRequestTarget(raw); err == nil {
			t.Errorf("unsafe MCP target accepted: %q", raw)
		}
	}
	if _, err := parseMcpRequestTarget("/api/v1/babies/" + mcpTestBabyID + "/records/feeding?limit=10"); err != nil {
		t.Fatalf("valid API path rejected: %v", err)
	}
}

func TestMCPBridgeIdentityIsBoundToGrant(t *testing.T) {
	query := url.Values{}
	if err := requestIdentity(Object{"babyId": mcpTestBabyID, "familyId": mcpTestFamilyID}, query, mcpTestBabyID, mcpTestFamilyID); err != nil {
		t.Fatalf("matching body identity rejected: %v", err)
	}
	for _, tc := range []struct {
		name  string
		body  Object
		query url.Values
	}{
		{"wrong baby body", Object{"babyId": "c0000000-0000-4000-8000-000000000001"}, nil},
		{"wrong family body case-insensitive", Object{"FamilyID": "c0000000-0000-4000-8000-000000000001"}, nil},
		{"forged user body", Object{"userId": "test_user"}, nil},
		{"wrong baby query", nil, url.Values{"babyId": {"c0000000-0000-4000-8000-000000000001"}}},
		{"wrong family query", nil, url.Values{"familyId": {"c0000000-0000-4000-8000-000000000001"}}},
		{"forged client selector", nil, url.Values{"clientId": {"client_test"}}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if err := requestIdentity(tc.body, tc.query, mcpTestBabyID, mcpTestFamilyID); err == nil {
				t.Fatal("request identity was not rejected")
			}
		})
	}
}

func TestMCPBridgeAllowlistIsOperationAndMethodSpecific(t *testing.T) {
	contract, err := LoadContract()
	if err != nil {
		t.Fatal(err)
	}
	server := &Server{Contract: contract}
	for _, tc := range []struct {
		method, path string
		allowed      bool
	}{
		{http.MethodGet, "/api/v1/babies/" + mcpTestBabyID + "/records/feeding", true},
		{http.MethodPost, "/api/v1/babies/" + mcpTestBabyID + "/records/feeding", true},
		{http.MethodPatch, "/api/v1/babies/" + mcpTestBabyID + "/records/feeding/" + mcpTestFamilyID, false},
		{http.MethodGet, "/api/v1/families/" + mcpTestFamilyID + "/members", true},
		{http.MethodPost, "/api/v1/families/" + mcpTestFamilyID + "/members", false},
		{http.MethodPost, "/api/v1/auth/refresh", false},
		{http.MethodGet, "/api/v1/books", true},
		{http.MethodGet, "/api/v1/books/one", false},
		{http.MethodGet, "/api/v1/babies/" + mcpTestBabyID + "/medical/reports/" + mcpTestFamilyID, true},
		{http.MethodGet, "/api/v1/vaccines/schedule", true},
	} {
		route, _ := server.matchNativeRoute(tc.method, tc.path)
		got := route != nil && mcpOperationAllowed(route.OperationID, tc.method)
		if got != tc.allowed {
			operation := "<unmatched>"
			if route != nil {
				operation = route.OperationID
			}
			t.Errorf("%s %s matched %s; allowed=%v want %v", tc.method, tc.path, operation, got, tc.allowed)
		}
	}
	for _, operation := range []string{"createFeedingRecord", "createSleepRecord", "createDiaperRecord", "createFoodRecord", "createSupplementRecord"} {
		if kind, ok := mcpAtomicRecordKind(operation); !ok || kind == "" {
			t.Errorf("atomic create operation %s not supported", operation)
		}
	}
	for _, operation := range []string{"updateFeedingRecord", "deleteFeedingRecord", "createMedicalReport", "createSupplementProduct"} {
		if _, ok := mcpAtomicRecordKind(operation); ok {
			t.Errorf("non-batch operation %s was exposed in the atomic batch", operation)
		}
	}
}

func TestMCPBridgeForwardsOnlySafeHeadersAndNamespacesReceipts(t *testing.T) {
	requestID := "request_test_123"
	headers, err := mcpChildHeaders(Object{"Idempotency-Key": "client-key", "X-Request-ID": "forged"}, requestID)
	if err != nil {
		t.Fatal(err)
	}
	if headers.Get("Idempotency-Key") != "client-key" || headers.Get("X-Request-ID") != requestID || headers.Get("Authorization") != "" {
		t.Fatalf("unexpected delegated headers: %#v", headers)
	}
	lowercase, err := mcpChildHeaders(Object{"idempotency-key": "lowercase-key", "if-match": "\"v1\""}, requestID)
	if err != nil {
		t.Fatalf("lowercase forwarded headers should be normalized: %v", err)
	}
	if lowercase.Get("Idempotency-Key") != "lowercase-key" || lowercase.Get("If-Match") != "\"v1\"" {
		t.Fatalf("lowercase headers were not normalized: %#v", lowercase)
	}
	if _, err := mcpChildHeaders(Object{"Authorization": "Bearer forged"}, requestID); err == nil {
		t.Fatal("authorization header forwarding must be rejected")
	}
	if _, err := mcpChildHeaders(Object{"Idempotency-Key": "one", "idempotency-key": "two"}, requestID); err == nil {
		t.Fatal("case-variant duplicate idempotency headers must be rejected")
	}
	first := &mcpAuthContext{clientID: "client_test", grantID: "grant_one"}
	second := &mcpAuthContext{clientID: "client_test", grantID: "grant_two"}
	if mcpScopedIdempotencyKey(first, "client-key") == mcpScopedIdempotencyKey(second, "client-key") {
		t.Fatal("receipt keys must not cross MCP grants")
	}
	third := &mcpAuthContext{clientID: "client_other", grantID: "grant_one"}
	if mcpScopedIdempotencyKey(first, "client-key") == mcpScopedIdempotencyKey(third, "client-key") {
		t.Fatal("receipt keys must not cross MCP clients")
	}
}

func TestMCPBridgeKeepsNestedRawBodyAndBatchOrder(t *testing.T) {
	raw := []byte(`{"method":"POST","path":"/api/v1/mcp/atomic-records","body":{"requests":[{"method":"POST","path":"/api/v1/babies/` + mcpTestBabyID + `/records/food","body":{"portion":9007199254740993}},{"method":"PUT","path":"/api/v1/babies/` + mcpTestBabyID + `/food-plan","body":{"baseVersion":"0","planData":{"day":1}},"headers":{"Idempotency-Key":"plan"}}]}}`)
	nested := mcpNestedBody(raw)
	if !strings.Contains(string(nested), "9007199254740993") {
		t.Fatalf("nested request body precision was lost: %s", nested)
	}
	items, err := mcpAtomicBatchItemRaw(raw)
	if err != nil || len(items) != 2 {
		t.Fatalf("batch request order or items were lost: count=%d error=%v", len(items), err)
	}
	var first mcpAtomicRequest
	var second mcpAtomicRequest
	if err = decodeJSON(items[0], &first); err != nil {
		t.Fatal(err)
	}
	if err = decodeJSON(items[1], &second); err != nil {
		t.Fatal(err)
	}
	if first.Method != http.MethodPost || second.Method != http.MethodPut || first.Path == second.Path {
		t.Fatalf("batch order changed: %#v %#v", first, second)
	}
}

func TestMCPBatchItemErrorPreservesStatusAndAddsIndex(t *testing.T) {
	err := mcpBatchItemError(1, apiError(409, "CONCURRENCY_CONFLICT", "test conflict"))
	api := normalizedError(err)
	if api.Status != 409 || api.Code != "CONCURRENCY_CONFLICT" || obj(api.Details)["batchIndex"] != 1 {
		t.Fatalf("batch error was not preserved: %#v", api)
	}
}
