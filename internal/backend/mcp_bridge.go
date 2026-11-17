package backend

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

const mcpAtomicBatchLimit = 20

type mcpAuthContextKey struct{}

func withMcpAuth(ctx context.Context, auth *mcpAuthContext) context.Context {
	return context.WithValue(ctx, mcpAuthContextKey{}, auth)
}

func mcpAuthFromContext(ctx context.Context) *mcpAuthContext {
	auth, _ := ctx.Value(mcpAuthContextKey{}).(*mcpAuthContext)
	return auth
}

func (s *Server) registerMcpBridge() {
	s.Register("bridgeMcpDomainRequest", true, s.bridgeMcpDomainRequest)
	s.Register("getMcpPrincipal", true, s.getMcpPrincipal)
}

var mcpReadableOperationIDs = map[string]bool{
	"getFamily": true, "listFamilyMembers": true, "getBaby": true, "listBabyMembers": true,
	"listFeedingRecords": true, "getFeedingRecord": true,
	"listSleepRecords": true, "getSleepRecord": true,
	"listDiaperRecords": true, "getDiaperRecord": true,
	"listFoodRecords": true, "getFoodRecord": true,
	"listSupplementRecords": true, "getSupplementRecord": true,
	"getTimeline":     true,
	"getGrowthRecord": true, "listGrowthMeasurements": true, "getGrowthMeasurement": true, "getGrowthChart": true,
	"listMedicalReports": true, "getMedicalReport": true,
	"getVaccineSchedule": true, "getVaccineCatalog": true, "listVaccineRecords": true,
	"listRecordSnapshots": true, "getRecordSnapshot": true,
	"listFormulaProducts": true, "listSupplementProducts": true,
	"listFoodLibraryItems": true, "getFoodGuidelines": true,
	"listMilestones": true, "listActivities": true, "listWarningSigns": true, "listBooks": true,
}

var mcpWritableOperationIDs = map[string]bool{
	"createFeedingRecord": true, "createSleepRecord": true, "createDiaperRecord": true,
	"createFoodRecord": true, "createSupplementRecord": true,
	"createGrowthMeasurement": true, "createMedicalReport": true, "createVaccineRecord": true,
	"saveFoodPlan": true, "deleteRecordWithSnapshot": true,
	"restoreRecordSnapshot": true, "restoreLatestRecordSnapshot": true,
	"createSupplementProduct": true,
}

func mcpOperationAllowed(operation string, method string) bool {
	if mcpReadableOperationIDs[operation] {
		return method == http.MethodGet || method == http.MethodHead
	}
	if mcpWritableOperationIDs[operation] {
		switch operation {
		case "createSupplementProduct":
			return method == http.MethodPost
		case "saveFoodPlan":
			return method == http.MethodPut
		case "deleteRecordWithSnapshot":
			return method == http.MethodDelete
		default:
			return method == http.MethodPost
		}
	}
	return false
}

func isMcpRecordCreate(operation string) bool {
	switch operation {
	case "createFeedingRecord", "createSleepRecord", "createDiaperRecord", "createFoodRecord", "createSupplementRecord":
		return true
	default:
		return false
	}
}

func requireMcpReadScope(auth *mcpAuthContext) error {
	if auth == nil || (!auth.scopes["baby:read"] && !auth.scopes["app:read"]) {
		return apiError(403, "MCP_SCOPE_DENIED", "MCP read scope is required")
	}
	return nil
}

func requireMcpWriteScope(auth *mcpAuthContext) error {
	if auth == nil || (!auth.scopes["baby:write"] && !auth.scopes["app:write"]) {
		return apiError(403, "MCP_SCOPE_DENIED", "MCP write scope is required")
	}
	return nil
}

func (s *Server) authenticatedMcpContext(ctx context.Context, r *http.Request) (context.Context, *mcpAuthContext, error) {
	auth, err := s.authenticateMcp(ctx, r)
	if err != nil {
		return ctx, nil, err
	}
	if err = revalidateMcpGrant(ctx, s.DB, auth); err != nil {
		return ctx, nil, err
	}
	return withMcpAuth(ctx, auth), auth, nil
}

func (s *Server) bridgeMcpDomainRequest(ctx context.Context, r *Request) (Result, error) {
	ctx, auth, err := s.authenticatedMcpContext(ctx, r.HTTP)
	if err != nil {
		return Result{}, err
	}
	if text(r.Body["method"]) == "BATCH" {
		if err = requireMcpWriteScope(auth); err != nil {
			return Result{}, err
		}
		if text(r.Body["path"]) != "/api/v1/mcp/atomic-records" {
			return Result{}, apiError(400, "INVALID_MCP_BATCH", "BATCH is only supported for atomic records")
		}
		if len(obj(r.Body["headers"])) != 0 {
			return Result{}, apiError(400, "INVALID_MCP_BATCH", "Atomic batch headers belong on each item")
		}
		return s.executeMcpAtomicBatch(ctx, r, auth)
	}
	method := text(r.Body["method"])
	if method == http.MethodGet || method == http.MethodHead {
		if err = requireMcpReadScope(auth); err != nil {
			return Result{}, err
		}
	} else if err = requireMcpWriteScope(auth); err != nil {
		return Result{}, err
	}
	child, route, params, body, err := s.prepareMcpDomainRequest(ctx, r, auth, method, text(r.Body["path"]), obj(r.Body["headers"]), mcpNestedBody(r.RawBody))
	if err != nil {
		return Result{}, err
	}
	if !mcpOperationAllowed(route.OperationID, method) {
		return Result{}, apiError(403, "MCP_OPERATION_FORBIDDEN", "This domain operation is not available to MCP")
	}
	if isMcpRecordCreate(route.OperationID) {
		body = copyObject(body)
		body["source"] = "mcp"
		body["sourceAgent"] = auth.clientName
	}
	if method == http.MethodGet || method == http.MethodHead {
		if len(body) != 0 {
			return Result{}, apiError(400, "INVALID_MCP_REQUEST", "Read domain requests cannot include a body")
		}
	}
	if err = s.validateMcpTargetScope(ctx, auth, route, params, child.URL, body); err != nil {
		return Result{}, err
	}
	if err = route.Validate(child, params, body); err != nil {
		return Result{}, err
	}
	if key := child.Header.Get("Idempotency-Key"); key != "" {
		child.Header.Set("Idempotency-Key", mcpScopedIdempotencyKey(auth, key))
	}
	req := &Request{HTTP: child, Route: route, Params: params, Body: body, RawBody: mcpNestedBody(r.RawBody), Principal: auth.principal, RequestID: r.RequestID}
	if route.OperationID == "createSupplementProduct" {
		if child.Header.Get("Idempotency-Key") == "" {
			return Result{}, apiError(400, "IDEMPOTENCY_KEY_REQUIRED", "MCP supplement product creation requires Idempotency-Key")
		}
		result, err := s.createMcpSupplementProduct(ctx, req)
		if err != nil {
			return Result{}, err
		}
		result.Headers = mcpSafeResponseHeaders(result.Headers)
		return result, nil
	}
	h := s.Handlers[route.OperationID]
	if h == nil {
		return Result{}, apiError(503, "GO_OPERATION_NOT_IMPLEMENTED", "Operation is not implemented in this Go build")
	}
	result, err := h(ctx, req)
	if err != nil {
		return Result{}, err
	}
	result.Headers = mcpSafeResponseHeaders(result.Headers)
	return result, nil
}

func (s *Server) createMcpSupplementProduct(ctx context.Context, r *Request) (Result, error) {
	auth := mcpAuthFromContext(ctx)
	if auth == nil {
		return Result{}, apiError(401, "UNAUTHORIZED", "MCP authentication is required")
	}
	key := r.HTTP.Header.Get("Idempotency-Key")
	if key == "" {
		return Result{}, apiError(400, "IDEMPOTENCY_KEY_REQUIRED", "MCP supplement product creation requires Idempotency-Key")
	}
	familyID := r.Params["familyId"]
	if familyID == "" {
		return Result{}, apiError(400, "INVALID_MCP_REQUEST", "Supplement product family is required")
	}
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	cursor, err := lockMcpMutationScope(ctx, tx, auth, auth.babyID, familyID)
	if err != nil {
		return Result{}, err
	}
	reqHash := sha256Hex(Object{"operation": "createSupplementProduct", "familyId": familyID, "body": r.Body})
	commandID := "mcp:createSupplementProduct:" + key
	receipt, err := one(ctx, tx, `SELECT to_jsonb(i) FROM idempotency_receipts i WHERE actor_id=$1 AND scope_id=$2 AND command_id=$3`, auth.principal.UserID, familyID, commandID)
	if err == nil {
		if strings.TrimSpace(text(receipt["request_hash"])) != reqHash {
			return Result{}, reusedKey(key)
		}
		product := obj(receipt["response_body"])
		if product == nil {
			return Result{}, apiError(500, "INVALID_RECEIPT", "Stored supplement receipt has no product")
		}
		if err = tx.Commit(ctx); err != nil {
			return Result{}, err
		}
		return Result{Status: 200, Body: envelope(product)}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return Result{}, err
	}
	if cursor == math.MaxInt64 {
		return Result{}, apiError(409, "CONCURRENCY_CONFLICT", "Family cursor range exhausted")
	}
	now := time.Now().UTC().Truncate(time.Millisecond)
	product, err := createSupplementProductTx(ctx, tx, familyID, r.Body, now)
	if err != nil {
		return Result{}, err
	}
	cursor++
	if _, err = tx.Exec(ctx, "UPDATE family_sync_states SET cursor=$2,updated_at=$3 WHERE family_id=$1", familyID, cursor, now); err != nil {
		return Result{}, err
	}
	bodyJSON, err := jsonText(product)
	if err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `INSERT INTO idempotency_receipts(actor_id,scope_id,command_id,request_hash,result_code,response_body,completed_at)
		VALUES($1,$2,$3,$4,201,$5::jsonb,$6)`, auth.principal.UserID, familyID, commandID, reqHash, bodyJSON, now); err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, err
	}
	return Result{Status: 201, Body: envelope(product)}, nil
}

func (s *Server) getMcpPrincipal(ctx context.Context, r *Request) (Result, error) {
	ctx, auth, err := s.authenticatedMcpContext(ctx, r.HTTP)
	if err != nil {
		return Result{}, err
	}
	if err = requireMcpReadScope(auth); err != nil {
		return Result{}, err
	}
	row, err := one(ctx, s.DB, `SELECT jsonb_build_object(
		'baby',to_jsonb(b),'displayName',u.display_name,'relation',fm.relation,
		'familyRole',fm.role,'babyRole',bm.role)
		FROM mcp_oauth_grants g
		JOIN babies b ON b.id=g.baby_id AND b.family_id=g.family_id AND b.deleted_at IS NULL
		JOIN users u ON u.id=g.user_id AND u.deleted_at IS NULL
		JOIN family_members fm ON fm.family_id=g.family_id AND fm.user_id=g.user_id AND fm.status='active' AND fm.deleted_at IS NULL
		JOIN baby_members bm ON bm.family_id=g.family_id AND bm.baby_id=g.baby_id AND bm.user_id=g.user_id AND bm.status='active' AND bm.deleted_at IS NULL
		WHERE g.id=$1 AND g.client_id=$2 AND g.user_id=$3 AND g.session_id=$4 AND g.baby_id=$5
		AND g.revoked_at IS NULL AND g.expires_at>clock_timestamp()`,
		auth.grantID, auth.clientID, auth.principal.UserID, auth.principal.SessionID, auth.babyID)
	if errors.Is(err, pgx.ErrNoRows) {
		return Result{}, apiError(401, "MCP_GRANT_REVOKED", "MCP authorization is no longer active")
	}
	if err != nil {
		return Result{}, err
	}
	baby := babyDTO(obj(row["baby"]))
	baby["nickname"] = baby["name"]
	displayName := text(row["displayName"])
	if displayName == "" {
		displayName = auth.principal.Username
	}
	scopes := make([]string, 0, len(auth.scopes))
	for scope, enabled := range auth.scopes {
		if enabled {
			scopes = append(scopes, scope)
		}
	}
	sort.Strings(scopes)
	member := Object{
		"familyId":   text(obj(row["baby"])["family_id"]),
		"familyRole": text(row["familyRole"]), "babyRole": text(row["babyRole"]),
		"relation": text(row["relation"]),
	}
	principal := Object{
		"userId": auth.principal.UserID, "username": auth.principal.Username, "displayName": displayName,
		"babyId": auth.babyID, "member": member,
		"client":   Object{"clientId": auth.clientID, "clientName": auth.clientName},
		"clientId": auth.clientID, "clientName": auth.clientName,
		"sourceAgent": auth.clientName, "scopes": scopes,
		"relation": text(row["relation"]), "role": text(row["babyRole"]), "baby": baby,
	}
	if userAgent := r.HTTP.Header.Get("User-Agent"); userAgent != "" {
		principal["userAgent"] = userAgent
	}
	if ip := remoteIP(r.HTTP.RemoteAddr); ip != "" {
		principal["ip"] = ip
	}
	return ok(principal)
}

func remoteIP(remote string) string {
	host, _, err := net.SplitHostPort(remote)
	if err == nil {
		return host
	}
	if net.ParseIP(remote) != nil {
		return remote
	}
	return ""
}

func mcpNestedBody(raw []byte) []byte {
	if len(raw) == 0 {
		return nil
	}
	var wrapper struct {
		Body json.RawMessage `json:"body"`
	}
	if decodeJSON(raw, &wrapper) != nil || len(wrapper.Body) == 0 || bytes.Equal(bytes.TrimSpace(wrapper.Body), []byte("null")) {
		return nil
	}
	return append([]byte(nil), wrapper.Body...)
}

func parseMcpRequestTarget(rawPath string) (*url.URL, error) {
	if rawPath == "" || len(rawPath) > 2048 || strings.ContainsAny(rawPath, "\\\x00\r\n#") || strings.Contains(strings.ToLower(rawPath), "%2f") || strings.Contains(strings.ToLower(rawPath), "%5c") {
		return nil, apiError(400, "INVALID_MCP_PATH", "MCP path must be an application API path")
	}
	u, err := url.ParseRequestURI(rawPath)
	if err != nil || !strings.HasPrefix(u.Path, "/api/v1/") || u.Host != "" || u.User != nil || u.Fragment != "" || u.Opaque != "" {
		return nil, apiError(400, "INVALID_MCP_PATH", "MCP path must be an application API path")
	}
	if strings.Contains(u.Path, "//") || strings.Contains(u.Path, "/./") || strings.Contains(u.Path, "/../") || strings.HasSuffix(u.Path, "/..") || strings.HasSuffix(u.Path, "/.") {
		return nil, apiError(400, "INVALID_MCP_PATH", "MCP path contains an invalid segment")
	}
	if _, err := url.ParseQuery(u.RawQuery); err != nil {
		return nil, apiError(400, "INVALID_MCP_PATH", "MCP path has an invalid query string")
	}
	for key := range u.Query() {
		lower := strings.ToLower(key)
		if lower == "user_id" || lower == "userid" || lower == "sessionid" || lower == "grantid" || lower == "clientid" {
			return nil, apiError(403, "MCP_IDENTITY_FORBIDDEN", "Identity selectors are not accepted from MCP requests")
		}
	}
	return u, nil
}

func mcpNestedObject(raw json.RawMessage) (Object, error) {
	if len(raw) == 0 || bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
		return nil, nil
	}
	var body Object
	if err := decodeJSON(raw, &body); err != nil || body == nil {
		return nil, invalid("MCP domain body must be a JSON object")
	}
	return body, nil
}

func mcpHeaderValue(headers Object, name string) (string, error) {
	var value string
	found := false
	for key, raw := range headers {
		if !strings.EqualFold(key, name) {
			continue
		}
		stringValue, ok := raw.(string)
		if !ok {
			return "", apiError(400, "INVALID_MCP_HEADERS", name+" must be a string")
		}
		if found {
			return "", apiError(400, "INVALID_MCP_HEADERS", "Duplicate forwarded header")
		}
		value, found = stringValue, true
	}
	return value, nil
}

func mcpScopedIdempotencyKey(auth *mcpAuthContext, key string) string {
	if auth == nil {
		return "mcp:" + hashText(key)
	}
	return "mcp:" + hashText(auth.clientID+"\x00"+auth.grantID+"\x00"+key)
}

func mcpChildHeaders(headers Object, requestID string) (http.Header, error) {
	allowed := map[string]bool{"idempotency-key": true, "if-match": true, "x-request-id": true}
	result := make(http.Header)
	seen := make(map[string]bool, len(headers))
	for key, raw := range headers {
		lower := strings.ToLower(key)
		if !allowed[lower] {
			return nil, apiError(400, "INVALID_MCP_HEADERS", "MCP cannot forward the "+key+" header")
		}
		value, ok := raw.(string)
		if !ok || strings.ContainsAny(value, "\r\n\x00") || len(value) > 256 {
			return nil, apiError(400, "INVALID_MCP_HEADERS", "Invalid forwarded header value")
		}
		if seen[lower] {
			return nil, apiError(400, "INVALID_MCP_HEADERS", "Duplicate forwarded header")
		}
		seen[lower] = true
		if lower == "idempotency-key" && (value == "" || len(value) > 200) {
			return nil, apiError(400, "INVALID_MCP_HEADERS", "Invalid Idempotency-Key")
		}
		if lower == "x-request-id" {
			continue // Caller-provided trace IDs are ignored.
		}
		canonical := http.CanonicalHeaderKey(key)
		result.Set(canonical, value)
	}
	if requestID != "" {
		result.Set("X-Request-ID", requestID)
	}
	return result, nil
}

func mcpSafeResponseHeaders(headers http.Header) http.Header {
	allowed := map[string]bool{"etag": true, "last-modified": true, "retry-after": true}
	result := make(http.Header)
	for key, values := range headers {
		if !allowed[strings.ToLower(key)] {
			continue
		}
		for _, value := range values {
			if !strings.ContainsAny(value, "\r\n\x00") {
				result.Add(http.CanonicalHeaderKey(key), value)
			}
		}
	}
	return result
}

func (s *Server) prepareMcpDomainRequest(ctx context.Context, parent *Request, auth *mcpAuthContext, method, rawPath string, headers Object, rawBody []byte) (*http.Request, *Route, map[string]string, Object, error) {
	if method != http.MethodGet && method != http.MethodHead && method != http.MethodPost && method != http.MethodPut && method != http.MethodPatch && method != http.MethodDelete {
		return nil, nil, nil, nil, apiError(400, "INVALID_MCP_METHOD", "Unsupported MCP domain method")
	}
	u, err := parseMcpRequestTarget(rawPath)
	if err != nil {
		return nil, nil, nil, nil, err
	}
	childHeaders, err := mcpChildHeaders(headers, parent.RequestID)
	if err != nil {
		return nil, nil, nil, nil, err
	}
	body, err := mcpNestedObject(rawBody)
	if err != nil {
		return nil, nil, nil, nil, err
	}
	if body == nil {
		body = obj(parent.Body["body"])
	}
	if body != nil {
		body = copyObject(body)
	}
	var bodyReader io.ReadCloser
	if rawBody != nil {
		bodyReader = io.NopCloser(bytes.NewReader(rawBody))
	}
	child := parent.HTTP.Clone(ctx)
	child.Method = method
	child.URL = u
	child.RequestURI = rawPath
	child.Host = ""
	child.Header = childHeaders
	child.Body = bodyReader
	child.ContentLength = int64(len(rawBody))
	if len(rawBody) > 0 {
		child.Header.Set("Content-Type", "application/json")
	}
	route, params := s.matchNativeRoute(method, u.Path)
	if route == nil {
		return nil, nil, nil, nil, apiError(404, "NOT_FOUND", "MCP domain route not found")
	}
	return child, route, params, body, nil
}

func requestIdentity(body Object, query url.Values, babyID, familyID string) error {
	if body != nil {
		for key, value := range body {
			lower := strings.ToLower(key)
			wanted := ""
			if lower == "babyid" {
				wanted = babyID
			} else if lower == "familyid" {
				wanted = familyID
			}
			if wanted != "" && text(value) != wanted {
				return apiError(403, "MCP_SCOPE_MISMATCH", "Request identity does not match the MCP grant")
			}
			if (lower == "babyid" || lower == "familyid") && wanted == "" {
				return apiError(403, "MCP_SCOPE_MISMATCH", "Request identity does not match the MCP grant")
			}
			if lower == "userid" || lower == "sessionid" || lower == "grantid" || lower == "clientid" || lower == "ownerid" {
				return apiError(403, "MCP_IDENTITY_FORBIDDEN", "User identity is derived from the validated MCP grant")
			}
		}
	}
	for key, values := range query {
		lower := strings.ToLower(key)
		if lower == "userid" || lower == "sessionid" || lower == "grantid" || lower == "clientid" {
			return apiError(403, "MCP_IDENTITY_FORBIDDEN", "Identity selectors are not accepted from MCP requests")
		}
		wanted := ""
		if lower == "babyid" {
			wanted = babyID
		} else if lower == "familyid" {
			wanted = familyID
		}
		if wanted != "" {
			for _, value := range values {
				if value != wanted {
					return apiError(403, "MCP_SCOPE_MISMATCH", "Request identity does not match the MCP grant")
				}
			}
		} else if lower == "babyid" || lower == "familyid" {
			return apiError(403, "MCP_SCOPE_MISMATCH", "Request identity does not match the MCP grant")
		}
	}
	return nil
}

func (s *Server) validateMcpTargetScope(ctx context.Context, auth *mcpAuthContext, route *Route, params map[string]string, targetURL *url.URL, body Object) error {
	scope, err := babyScope(ctx, s.DB, auth.principal.UserID, auth.babyID, false)
	if err != nil {
		return err
	}
	if auth.babyID == "" || scope.BabyID != auth.babyID {
		return apiError(403, "MCP_SCOPE_MISMATCH", "The MCP grant is not bound to an active baby")
	}
	pathBaby := params["babyId"]
	switch route.OperationID {
	case "getBaby", "listBabyMembers":
		pathBaby = params["id"]
	}
	if pathBaby != "" && pathBaby != auth.babyID {
		return apiError(403, "MCP_SCOPE_MISMATCH", "Baby path does not match the MCP grant")
	}
	pathFamily := params["familyId"]
	if route.OperationID == "getFamily" || route.OperationID == "listFamilyMembers" {
		pathFamily = params["id"]
	}
	if pathFamily != "" && pathFamily != scope.FamilyID {
		return apiError(403, "MCP_SCOPE_MISMATCH", "Family path does not match the MCP grant")
	}
	if err = requestIdentity(body, targetURL.Query(), auth.babyID, scope.FamilyID); err != nil {
		return err
	}
	query := targetURL.Query()
	if route.OperationID == "listBooks" || route.OperationID == "listFoodLibraryItems" {
		if query.Get("familyId") == "" {
			query.Set("familyId", scope.FamilyID)
			copyURL := *targetURL
			copyURL.RawQuery = query.Encode()
			*targetURL = copyURL
		}
	}
	return nil
}

func mcpAtomicBatchItemRaw(raw []byte) ([]json.RawMessage, error) {
	var wrapper struct {
		Body struct {
			Requests []json.RawMessage `json:"requests"`
		} `json:"body"`
	}
	if err := decodeJSON(raw, &wrapper); err != nil {
		return nil, invalid("Invalid atomic batch request")
	}
	return wrapper.Body.Requests, nil
}

type mcpAtomicRequest struct {
	Method  string          `json:"method"`
	Path    string          `json:"path"`
	Body    json.RawMessage `json:"body"`
	Headers Object          `json:"headers"`
}

type mcpPreparedBatchItem struct {
	method, path, kind, idempotencyKey string
	route                              *Route
	params                             map[string]string
	child                              *http.Request
	body                               Object
	command                            recordCommand
	plan                               bool
}

func (s *Server) executeMcpAtomicBatch(ctx context.Context, parent *Request, auth *mcpAuthContext) (Result, error) {
	rawItems, err := mcpAtomicBatchItemRaw(parent.RawBody)
	if err != nil {
		return Result{}, err
	}
	if len(rawItems) == 0 || len(rawItems) > mcpAtomicBatchLimit {
		return Result{}, apiError(400, "INVALID_MCP_BATCH", "Atomic batch must contain 1 to 20 requests")
	}
	scope, err := babyScope(ctx, s.DB, auth.principal.UserID, auth.babyID, true)
	if err != nil {
		return Result{}, err
	}
	prepared := make([]mcpPreparedBatchItem, 0, len(rawItems))
	keys := make(map[string]bool, len(rawItems))
	semantic := make([]any, 0, len(rawItems))
	planCount := 0
	for index, raw := range rawItems {
		var item mcpAtomicRequest
		if err := decodeJSON(raw, &item); err != nil {
			return Result{}, mcpBatchItemError(index, invalid("Invalid atomic batch item"))
		}
		if _, err := mcpNestedObject(item.Body); err != nil {
			return Result{}, mcpBatchItemError(index, err)
		}
		if len(item.Headers) == 0 {
			item.Headers = Object{}
		}
		child, route, params, body, err := s.prepareMcpDomainRequest(ctx, parent, auth, item.Method, item.Path, item.Headers, item.Body)
		if err != nil {
			return Result{}, mcpBatchItemError(index, err)
		}
		if err = s.validateMcpTargetScope(ctx, auth, route, params, child.URL, body); err != nil {
			return Result{}, mcpBatchItemError(index, err)
		}
		if err = route.Validate(child, params, body); err != nil {
			return Result{}, mcpBatchItemError(index, err)
		}
		key, err := mcpHeaderValue(item.Headers, "Idempotency-Key")
		if err != nil || key == "" || len(key) > 200 || strings.ContainsAny(key, "\r\n\x00") {
			if err == nil {
				err = apiError(400, "IDEMPOTENCY_KEY_REQUIRED", "Every atomic batch item requires a unique Idempotency-Key")
			}
			return Result{}, mcpBatchItemError(index, err)
		}
		if keys[key] {
			return Result{}, mcpBatchItemError(index, apiError(400, "DUPLICATE_IDEMPOTENCY_KEY", "Atomic batch item keys must be unique"))
		}
		keys[key] = true
		itemData := mcpPreparedBatchItem{method: item.Method, path: item.Path, idempotencyKey: key, route: route, params: params, child: child, body: body}
		if route.OperationID == "saveFoodPlan" && item.Method == http.MethodPut {
			planCount++
			if planCount > 1 {
				return Result{}, mcpBatchItemError(index, apiError(400, "INVALID_MCP_BATCH", "Atomic batch supports at most one food-plan update"))
			}
			itemData.kind, itemData.plan = "food-plan", true
		} else if item.Method == http.MethodPost {
			kind, allowed := mcpAtomicRecordKind(route.OperationID)
			if !allowed {
				return Result{}, mcpBatchItemError(index, apiError(403, "MCP_OPERATION_FORBIDDEN", "Only record creation and food-plan writes are supported in an atomic batch"))
			}
			itemData.kind = kind
			itemData.body = copyObject(body)
			itemData.body["source"] = "mcp"
			itemData.body["sourceAgent"] = auth.clientName
			itemData.child.Header.Set("Idempotency-Key", key)
			id := newID()
			hash, digest, err := mcpRecordHashes(kind, scope, id, itemData.body)
			if err != nil {
				return Result{}, mcpBatchItemError(index, err)
			}
			commandKey := mcpScopedIdempotencyKey(auth, key)
			command, err := s.prepareRecordCommand(auth.principal, scope, kind, id, "create", commandKey, hash, digest, 0, itemData.body, "mcp")
			if err != nil {
				return Result{}, mcpBatchItemError(index, err)
			}
			itemData.command = command
		} else {
			return Result{}, mcpBatchItemError(index, apiError(403, "MCP_OPERATION_FORBIDDEN", "Only record creation and food-plan writes are supported in an atomic batch"))
		}
		semantic = append(semantic, Object{"method": item.Method, "path": item.Path, "body": body, "idempotencyKey": key})
		prepared = append(prepared, itemData)
	}
	requestHash, err := snapshotHash(semantic)
	if err != nil {
		return Result{}, err
	}
	keyParts := make([]string, 0, len(prepared))
	for _, item := range prepared {
		keyParts = append(keyParts, item.idempotencyKey)
	}
	batchKey := "mcp-batch:" + hashText(strings.Join([]string{auth.clientID, auth.grantID, strings.Join(keyParts, "\x00")}, "\x00"))
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return Result{}, err
	}
	defer rollback(tx)
	if _, err = lockFamily(ctx, tx, scope.FamilyID); err != nil {
		return Result{}, err
	}
	if err = revalidateMcpGrant(ctx, tx, auth); err != nil {
		return Result{}, err
	}
	receipt, err := one(ctx, tx, `SELECT to_jsonb(i) FROM idempotency_receipts i WHERE actor_id=$1 AND scope_id=$2 AND command_id=$3`, auth.principal.UserID, scope.FamilyID, batchKey)
	if err == nil {
		if text(receipt["request_hash"]) != requestHash {
			return Result{}, reusedKey(batchKey)
		}
		response := obj(receipt["response_body"])
		if response == nil || obj(response["data"]) == nil {
			return Result{}, apiError(500, "INVALID_RECEIPT", "Stored atomic batch receipt is invalid")
		}
		if err = tx.Commit(ctx); err != nil {
			return Result{}, legacyQueryFailure(err)
		}
		return Result{Status: http.StatusOK, Body: response}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return Result{}, err
	}
	results := make([]Object, 0, len(prepared))
	for index, item := range prepared {
		if item.plan {
			plan, err := s.saveFoodPlanTx(ctx, tx, &Request{HTTP: item.child, Route: item.route, Params: item.params, Body: item.body, Principal: auth.principal, RequestID: parent.RequestID}, scope)
			if err != nil {
				return Result{}, mcpBatchItemError(index, err)
			}
			results = append(results, Object{"path": item.path, "kind": item.kind, "status": "applied", "result": plan, "version": plan["version"]})
			continue
		}
		outcome, err := s.executeRecordCommandTx(ctx, tx, &Request{HTTP: item.child, Route: item.route, Params: item.params, Body: item.body, Principal: auth.principal, RequestID: parent.RequestID}, item.command)
		if err != nil {
			return Result{}, mcpBatchItemError(index, err)
		}
		result := mcpRecordDTO(item.kind, outcome.Entity)
		status := "applied"
		if outcome.Replayed {
			status = "replayed"
		}
		results = append(results, Object{
			"path": item.path, "kind": item.kind, "status": status, "result": result,
			"version": strconv.FormatInt(outcome.Version, 10), "familyCursor": outcome.Cursor,
			"replayed": outcome.Replayed,
		})
	}
	response := Object{"data": Object{"results": results}}
	responseJSON, err := jsonText(response)
	if err != nil {
		return Result{}, err
	}
	summary, err := jsonText(Object{"kind": "mcp_atomic_records", "itemCount": len(results)})
	if err != nil {
		return Result{}, err
	}
	if _, err = tx.Exec(ctx, `INSERT INTO idempotency_receipts(actor_id,scope_id,command_id,request_hash,result_code,result_summary,response_body,completed_at)
		VALUES($1,$2,$3,$4,200,$5::jsonb,$6::jsonb,clock_timestamp())`, auth.principal.UserID, scope.FamilyID, batchKey, requestHash, summary, responseJSON); err != nil {
		return Result{}, err
	}
	if err = tx.Commit(ctx); err != nil {
		return Result{}, legacyQueryFailure(err)
	}
	return Result{Status: http.StatusOK, Body: response}, nil
}

func mcpBatchItemError(index int, err error) error {
	api := normalizedError(err)
	if api.Details == nil {
		api.Details = Object{"batchIndex": index}
	} else if details, ok := api.Details.(Object); ok {
		copy := copyObject(details)
		copy["batchIndex"] = index
		api.Details = copy
	} else {
		api.Details = Object{"batchIndex": index, "cause": api.Details}
	}
	return api
}

func mcpAtomicRecordKind(operation string) (string, bool) {
	switch operation {
	case "createFeedingRecord":
		return "feeding", true
	case "createSleepRecord":
		return "sleep", true
	case "createDiaperRecord":
		return "diaper", true
	case "createFoodRecord":
		return "food", true
	case "createSupplementRecord":
		return "supplement", true
	default:
		return "", false
	}
}

func mcpRecordHashes(kind string, scope Scope, id string, body Object) (string, string, error) {
	d, err := commandSpec(kind)
	if err != nil {
		return "", "", err
	}
	if kind == "food" || kind == "supplement" {
		return nutritionRecordHashes(d, "create", scope, id, 0, body)
	}
	hash, err := careRequestHash(d, "create", scope, id, 0, body)
	return hash, hash, err
}

func mcpRecordDTO(kind string, entity Object) Object {
	d, err := commandSpec(kind)
	if err != nil {
		return nil
	}
	if kind == "food" || kind == "supplement" {
		return nutritionRecordDTO(d, entity)
	}
	return careDTO(d, entity)
}
