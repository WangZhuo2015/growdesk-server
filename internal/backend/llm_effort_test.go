package backend

import (
	"net/http/httptest"
	"testing"
)

func TestLlmEffortContractValidation(t *testing.T) {
	contract, err := LoadContract()
	if err != nil {
		t.Fatal(err)
	}
	route := contract.ByID["upsertWebAiPreference"]
	if route == nil {
		t.Fatal("preference route missing")
	}
	for _, tc := range []struct {
		name    string
		present bool
		effort  any
		ok      bool
	}{
		{"missing", false, nil, true}, {"reset", true, nil, true},
		{"low", true, "low", true}, {"medium", true, "medium", true},
		{"high", true, "high", true}, {"xhigh", true, "xhigh", true}, {"max", true, "max", true},
		{"unsupported", true, "none", false}, {"number", true, 1, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			body := Object{"feature": "chat", "source": "api", "profileId": "test_profile", "modelId": "test_model"}
			if tc.present {
				body["reasoningEffort"] = tc.effort
			}
			err := route.Validate(httptest.NewRequest("PUT", "/api/v1/web/ai/preferences", nil), nil, body)
			if (err == nil) != tc.ok {
				t.Fatalf("valid=%v: %v", tc.ok, err)
			}
		})
	}
	for _, tc := range []struct {
		feature string
		ok      bool
	}{{"chat", true}, {"voice", true}, {"tips", false}, {"medical_ocr", false}} {
		body := Object{"feature": tc.feature, "source": "api", "profileId": "test_profile", "modelId": "test_model", "reasoningEffort": "max"}
		err := route.Validate(httptest.NewRequest("PUT", "/api/v1/web/ai/preferences", nil), nil, body)
		if (err == nil) != tc.ok {
			t.Fatalf("feature %s, valid=%v: %v", tc.feature, tc.ok, err)
		}
	}
}
