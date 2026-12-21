package backend

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

type nativeAIAction struct {
	ActionID   string `json:"actionId"`
	EntityType string `json:"entityType"`
	Operation  string `json:"operation"`
	Summary    string `json:"summary"`
	Payload    Object `json:"payload"`
}
type nativeAIResult struct {
	Text    string
	Actions []nativeAIAction
	Usage   Object
	Model   string
}
type nativeProviderConfig struct {
	Mode, Endpoint, APIKey, Model, Fixture, ASRModel, TTSModel string
	DailySummaryReport                                         bool
	Timeout                                                    time.Duration
}
type nativeProviderError struct {
	Code       string
	Retryable  bool
	Message    string
	RetryAfter time.Duration
}

func (e *nativeProviderError) Error() string { return e.Message }
func providerFailure(code, message string, retryable bool) error {
	return &nativeProviderError{Code: code, Message: message, Retryable: retryable}
}
func providerFailureWithRetryAfter(code, message string, retryable bool, retryAfter time.Duration) error {
	return &nativeProviderError{Code: code, Message: message, Retryable: retryable, RetryAfter: retryAfter}
}

const maxProviderResponse = 4 * 1024 * 1024

func nativeProviderConfiguration() (nativeProviderConfig, error) {
	c := nativeProviderConfig{Mode: strings.ToLower(strings.TrimSpace(os.Getenv("GROWDESK_AI_PROVIDER"))), Timeout: 10 * time.Second,
		Model: strings.TrimSpace(os.Getenv("GROWDESK_AI_MODEL")), ASRModel: strings.TrimSpace(os.Getenv("GROWDESK_ASR_MODEL")),
		TTSModel: strings.TrimSpace(os.Getenv("GROWDESK_TTS_MODEL"))}
	if c.Mode == "openai" {
		c.Timeout = 60 * time.Second
	}
	if c.TTSModel == "" {
		c.TTSModel = "tts-1"
	}
	if raw := os.Getenv("GROWDESK_AI_TIMEOUT_MS"); raw != "" {
		n, e := strconv.ParseInt(raw, 10, 64)
		if e != nil || n < 100 || n > 180000 {
			return c, apiError(500, "AI_PROVIDER_CONFIG_INVALID", "AI timeout must be between 100 and 180000 milliseconds")
		}
		c.Timeout = time.Duration(n) * time.Millisecond
	}
	if c.Mode == "fixture" {
		c.Fixture = os.Getenv("GROWDESK_AI_FIXTURE_RESPONSE")
		if c.Fixture == "" {
			c.Fixture = os.Getenv("GROWDESK_AI_FIXTURE_TEXT")
		}
		if c.Fixture != "" {
			return c, nil
		}
	}
	if c.Mode == "openai" {
		c.APIKey = strings.TrimSpace(os.Getenv("GROWDESK_AI_API_KEY"))
		if c.APIKey == "" {
			c.APIKey = strings.TrimSpace(os.Getenv("OPENAI_API_KEY"))
		}
		if c.APIKey == "" {
			keyFile := strings.TrimSpace(os.Getenv("GROWDESK_AI_API_KEY_FILE"))
			if keyFile != "" {
				key, err := readOpenAIAPIKeyFile(keyFile)
				if err != nil {
					return c, apiError(500, "AI_PROVIDER_CONFIG_INVALID", "Official OpenAI API key file is invalid or unreadable")
				}
				c.APIKey = key
			}
		}
		if c.APIKey == "" {
			return c, apiError(503, "AI_PROVIDER_NOT_CONFIGURED", "GROWDESK_AI_API_KEY, OPENAI_API_KEY, or GROWDESK_AI_API_KEY_FILE is required for the official OpenAI provider")
		}
		endpoint, err := openAIResponsesEndpoint(os.Getenv("GROWDESK_AI_BASE_URL"))
		if err != nil {
			return c, apiError(500, "AI_PROVIDER_CONFIG_INVALID", "Official OpenAI base URL must use api.openai.com with an approved Responses path")
		}
		c.Endpoint = endpoint
		if c.Model == "" {
			c.Model = "gpt-6-luna"
		}
		if c.ASRModel == "" {
			c.ASRModel = "whisper-1"
		}
		return c, nil
	}
	if c.Mode == "compat" {
		c.Mode = "openai-compatible"
	}
	if c.Mode == "openai-compatible" {
		c.APIKey = strings.TrimSpace(os.Getenv("GROWDESK_AI_API_KEY"))
		if c.APIKey == "" {
			c.APIKey = strings.TrimSpace(os.Getenv("AI_API_KEY"))
		}
		if c.APIKey == "" {
			c.APIKey = strings.TrimSpace(os.Getenv("OPENAI_API_KEY"))
		}
		u, err := url.Parse(strings.TrimSpace(os.Getenv("GROWDESK_AI_BASE_URL")))
		if err == nil && u.Hostname() != "" && (u.Scheme == "https" || u.Scheme == "http") && u.User == nil && u.RawQuery == "" && u.Fragment == "" && c.APIKey != "" {
			u.Path = strings.TrimRight(u.Path, "/")
			if !strings.HasSuffix(u.Path, "/chat/completions") {
				u.Path += "/chat/completions"
			}
			c.Endpoint = u.String()
			if c.Model == "" {
				c.Model = "gpt-4o-mini"
			}
			if c.ASRModel == "" {
				c.ASRModel = "whisper-1"
			}
			return c, nil
		}
	}
	return c, apiError(503, "AI_PROVIDER_NOT_CONFIGURED", "Configure an approved AI provider, or an explicit isolated-test fixture")
}

func providerHTTPClient(timeout time.Duration) *http.Client {
	return &http.Client{Timeout: timeout, Transport: &http.Transport{Proxy: http.ProxyFromEnvironment, DialContext: (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 30 * time.Second}).DialContext, TLSHandshakeTimeout: 5 * time.Second, ResponseHeaderTimeout: timeout, IdleConnTimeout: 30 * time.Second, MaxIdleConns: 8, MaxIdleConnsPerHost: 4, MaxConnsPerHost: 8}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

var actionUUID = regexp.MustCompile(`(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

func parseNativeAssistant(raw string) (nativeAIResult, error) {
	out := nativeAIResult{Text: raw, Actions: []nativeAIAction{}}
	if len(raw) > maxProviderResponse {
		return out, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI response exceeds the size budget", false)
	}
	normalized := strings.TrimSpace(raw)
	structured := strings.HasPrefix(normalized, "{")
	if strings.HasPrefix(normalized, "```") {
		fenced := strings.TrimSpace(strings.TrimPrefix(normalized, "```"))
		jsonFence := len(fenced) >= 4 && strings.EqualFold(fenced[:4], "json") &&
			(len(fenced) == 4 || fenced[4] == '\n' || fenced[4] == '\r' || fenced[4] == ' ' || fenced[4] == '\t')
		if jsonFence {
			normalized = strings.TrimSpace(fenced[4:])
			structured = true
		} else if strings.HasPrefix(fenced, "{") {
			// Keep accepting complete JSON in an unlabeled fence, while rejecting
			// an unfinished object instead of presenting it as a plain answer.
			normalized = fenced
			structured = true
		} else {
			return out, nil
		}
		normalized = strings.TrimSpace(strings.TrimSuffix(normalized, "```"))
	}
	// Ordinary text is a supported read-only answer. Structured JSON must be
	// a complete value before any action fields are interpreted.
	if !json.Valid([]byte(normalized)) {
		if structured {
			return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned incomplete structured output", false)
		}
		return out, nil
	}
	var object Object
	if err := decodeJSON([]byte(normalized), &object); err != nil || object == nil {
		if structured {
			return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned unsupported structured output", false)
		}
		return out, nil
	}
	out.Text = text(object["text"])
	out.Usage = obj(object["usage"])
	actions := object["actions"]
	if actions == nil {
		actions = object["proposedActions"]
	}
	if actions == nil {
		return out, nil
	}
	items, ok := actions.([]any)
	if !ok || len(items) > 32 {
		return out, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "Provider returned an invalid action list", false)
	}
	seen := map[string]bool{}
	for _, item := range items {
		a := obj(item)
		action := nativeAIAction{ActionID: text(a["actionId"]), EntityType: text(a["entityType"]), Operation: text(a["operation"]), Summary: text(a["summary"]), Payload: obj(a["payload"])}
		if !actionUUID.MatchString(action.ActionID) || seen[action.ActionID] || action.EntityType == "" || action.Operation == "" || action.Payload == nil {
			return out, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "Provider returned an invalid or duplicate action", false)
		}
		seen[action.ActionID] = true
		out.Actions = append(out.Actions, action)
	}
	return out, nil
}

func validateNativeChatFinishReason(reason string) error {
	switch reason {
	case "", "stop", "tool_calls":
		return nil
	default:
		return providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider did not finish a complete response", false)
	}
}

func parseNativeToolArguments(raw string) (nativeAIResult, error) {
	var value any
	if err := decodeJSON([]byte(raw), &value); err != nil {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned incomplete tool arguments", false)
	}
	if action := obj(value); action != nil && action["actionId"] != nil {
		value = Object{"actions": []any{action}}
	} else if obj(value) == nil {
		value = Object{"actions": value}
	}
	encoded, err := jsonText(value)
	if err != nil {
		return nativeAIResult{}, err
	}
	result, err := parseNativeAssistant(encoded)
	if err != nil {
		return nativeAIResult{}, err
	}
	if len(result.Actions) == 0 {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned no executable actions", false)
	}
	return result, nil
}

func appendNativeActions(target *nativeAIResult, actions []nativeAIAction) error {
	seen := make(map[string]bool, len(target.Actions)+len(actions))
	for _, action := range target.Actions {
		seen[action.ActionID] = true
	}
	for _, action := range actions {
		if seen[action.ActionID] {
			return providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider repeated an action identifier", false)
		}
		seen[action.ActionID] = true
		target.Actions = append(target.Actions, action)
	}
	return nil
}

func parseNativeChatCompletion(object Object, defaultModel string, delta func(string) error) (nativeAIResult, error) {
	if object["error"] != nil {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned an error response", false)
	}
	choices, ok := object["choices"].([]any)
	if !ok || len(choices) == 0 {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned no choices", false)
	}
	choice := obj(choices[0])
	reason := text(choice["finish_reason"])
	if err := validateNativeChatFinishReason(reason); err != nil {
		return nativeAIResult{}, err
	}
	message := obj(choice["message"])
	calls, hasCalls := message["tool_calls"].([]any)
	if reason == "tool_calls" && (!hasCalls || len(calls) == 0) {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider finished a tool call without arguments", false)
	}
	content := text(message["content"])
	result, err := parseNativeAssistant(content)
	if err != nil {
		return result, err
	}
	if result.Text == "" {
		result.Text = content
	}
	if hasCalls && len(calls) > 0 {
		arguments := strings.Builder{}
		for _, call := range calls {
			arguments.WriteString(text(obj(obj(call)["function"])["arguments"]))
		}
		parsed, err := parseNativeToolArguments(arguments.String())
		if err != nil {
			return nativeAIResult{}, err
		}
		if err = appendNativeActions(&result, parsed.Actions); err != nil {
			return nativeAIResult{}, err
		}
	}
	result.Usage = obj(object["usage"])
	result.Model = text(object["model"])
	if result.Model == "" {
		result.Model = defaultModel
	}
	if delta != nil && result.Text != "" {
		err = delta(result.Text)
	}
	return result, err
}

func callNativeAI(ctx context.Context, c nativeProviderConfig, sessionID, babyID, message string, attachments []string, delta func(string) error) (nativeAIResult, error) {
	if len(message) > 256*1024 || len(attachments) > 16 {
		return nativeAIResult{}, providerFailure("AI_INPUT_TOO_LARGE", "AI input exceeds the configured budget", false)
	}
	if c.Mode == "fixture" {
		select {
		case <-ctx.Done():
			return nativeAIResult{}, ctx.Err()
		default:
		}
		if c.Fixture == "" {
			return nativeAIResult{}, providerFailure("AI_PROVIDER_NOT_CONFIGURED", "Explicit fixture content is required", false)
		}
		result, err := parseNativeAssistant(c.Fixture)
		if err == nil && delta != nil && result.Text != "" {
			err = delta(result.Text)
		}
		return result, err
	}
	if c.Mode == "openai" {
		return callNativeResponses(ctx, c,
			"You are GrowDesk's private baby-care assistant. Return JSON with a text string and an actions array. Use an empty actions array for read-only answers. Actions are proposals only; never claim a write has occurred. The server supplies the authorization scope.",
			message, delta)
	}
	if c.Mode != "openai-compatible" || c.Endpoint == "" || c.APIKey == "" {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_NOT_CONFIGURED", "AI provider is unavailable", false)
	}
	systemPrompt := "You are GrowDesk's private baby-care assistant. Return JSON with a text string and an actions array. Use an empty actions array for read-only answers. Actions are proposals only; never claim a write has occurred. The server supplies the authorization scope."
	metadata := Object{"sessionId": sessionID, "babyId": babyID, "attachmentIds": attachments}
	if c.DailySummaryReport {
		systemPrompt = nativeDailySummarySystemPrompt
		metadata = Object{}
		if sessionID != "" {
			metadata["sessionId"] = sessionID
		}
		if babyID != "" {
			metadata["babyId"] = babyID
		}
	}
	requestBody := Object{"model": c.Model, "stream": true, "messages": []Object{{"role": "system", "content": systemPrompt}, {"role": "user", "content": message}}}
	if len(metadata) > 0 {
		requestBody["metadata"] = metadata
	}
	raw, err := jsonBytes(requestBody)
	if err != nil {
		return nativeAIResult{}, err
	}
	ctx, cancel := context.WithTimeout(ctx, c.Timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.Endpoint, bytes.NewReader(raw))
	if err != nil {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_CONFIG_INVALID", "Invalid AI endpoint", false)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+c.APIKey)
	client := providerHTTPClient(c.Timeout)
	defer client.CloseIdleConnections()
	response, err := client.Do(req)
	if err != nil {
		return nativeAIResult{}, nativeProviderRequestError(ctx, err)
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		code := "AI_PROVIDER_HTTP_ERROR"
		if response.StatusCode == 401 || response.StatusCode == 403 {
			code = "AI_PROVIDER_AUTH_FAILED"
		}
		message := fmt.Sprintf("AI provider returned HTTP %d", response.StatusCode)
		retryable := response.StatusCode == 408 || response.StatusCode == 409 || response.StatusCode == 429 || response.StatusCode >= 500
		if response.StatusCode == http.StatusTooManyRequests {
			return nativeAIResult{}, providerFailureWithRetryAfter(code, message, retryable, parseProviderRetryAfter(response.Header.Get("Retry-After"), time.Now()))
		}
		return nativeAIResult{}, providerFailure(code, message, retryable)
	}
	if strings.Contains(strings.ToLower(response.Header.Get("Content-Type")), "text/event-stream") {
		result, e := readNativeAIStream(response.Body, delta)
		if result.Model == "" {
			result.Model = c.Model
		}
		return result, e
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, maxProviderResponse+1))
	if err != nil {
		return nativeAIResult{}, err
	}
	if len(body) > maxProviderResponse {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI response exceeds the size budget", false)
	}
	var object Object
	if err = decodeJSON(body, &object); err != nil {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned malformed JSON", false)
	}
	return parseNativeChatCompletion(object, c.Model, delta)
}

// Stream chunks are processed as they arrive. The byte, line and aggregate
// budgets bound memory; cancellation closes the HTTP body through its context.
func readNativeAIStream(reader io.Reader, delta func(string) error) (nativeAIResult, error) {
	limited := &io.LimitedReader{R: reader, N: maxProviderResponse + 1}
	scanner := bufio.NewScanner(limited)
	scanner.Buffer(make([]byte, 4096), 256*1024)
	var frame []string
	var content, arguments strings.Builder
	var usage Object
	var model string
	done := false
	toolCallFinish := false
	consume := func() error {
		if len(frame) == 0 {
			return nil
		}
		data := strings.Join(frame, "\n")
		frame = nil
		if data == "[DONE]" {
			done = true
			return nil
		}
		var object Object
		if err := decodeJSON([]byte(data), &object); err != nil {
			return providerFailure("AI_PROVIDER_INVALID_RESPONSE", "Malformed AI streaming JSON", false)
		}
		if object["error"] != nil {
			return providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider returned an error response", false)
		}
		if value := obj(object["usage"]); value != nil {
			usage = value
		}
		if value := text(object["model"]); value != "" {
			model = value
		}
		choices, _ := object["choices"].([]any)
		if len(choices) == 0 {
			return nil
		}
		choice := obj(choices[0])
		if reason := text(choice["finish_reason"]); reason != "" {
			if err := validateNativeChatFinishReason(reason); err != nil {
				return err
			}
			if reason == "tool_calls" {
				toolCallFinish = true
			}
		}
		chunk := obj(choice["delta"])
		textDelta := text(chunk["content"])
		content.WriteString(textDelta)
		if calls, ok := chunk["tool_calls"].([]any); ok {
			for _, call := range calls {
				arguments.WriteString(text(obj(obj(call)["function"])["arguments"]))
			}
		}
		if content.Len()+arguments.Len() > maxProviderResponse {
			return providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI output exceeds the size budget", false)
		}
		if delta != nil && textDelta != "" {
			return delta(textDelta)
		}
		return nil
	}
	for scanner.Scan() {
		line := scanner.Text()
		if line == "" {
			if err := consume(); err != nil {
				return nativeAIResult{}, err
			}
			if done {
				break
			}
		} else if strings.HasPrefix(line, "data:") {
			frame = append(frame, strings.TrimLeft(strings.TrimPrefix(line, "data:"), " "))
		}
	}
	if err := scanner.Err(); err != nil {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI stream exceeded its line budget or was interrupted", false)
	}
	if limited.N <= 0 {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI stream exceeds the byte budget", false)
	}
	if err := consume(); err != nil {
		return nativeAIResult{}, err
	}
	if !done {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI stream ended without its completion marker", true)
	}
	if toolCallFinish && arguments.Len() == 0 {
		return nativeAIResult{}, providerFailure("AI_PROVIDER_INVALID_RESPONSE", "AI provider finished a tool call without arguments", false)
	}
	result, err := parseNativeAssistant(content.String())
	if err != nil {
		return result, err
	}
	if result.Text == "" {
		result.Text = content.String()
	}
	result.Usage = usage
	result.Model = model
	if arguments.Len() > 0 {
		parsed, err := parseNativeToolArguments(arguments.String())
		if err != nil {
			return result, err
		}
		if err = appendNativeActions(&result, parsed.Actions); err != nil {
			return nativeAIResult{}, err
		}
	}
	return result, nil
}
