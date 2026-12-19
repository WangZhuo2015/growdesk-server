package backend

import (
	"testing"
)

func TestFamilyNotificationPreferencesValidation(t *testing.T) {
	body := Object{"timeZone": "Asia/Shanghai", "kinds": Object{"family_record": true}, "quietHours": nil}
	pref, err := requestFamilyPreference(body)
	if err != nil || pref.Quiet || !pref.Enabled {
		t.Fatal(pref, err)
	}
	for _, bad := range []Object{
		{"timeZone": "Local"}, {"timeZone": "test_Invalid/Zone"},
		{"kinds": Object{"family_record": "true"}},
		{"quietHours": Object{"start": "24:00", "end": "07:00"}},
		{"quietHours": Object{"start": "22:00", "end": "22:00"}},
		{"quietHours": Object{"start": "2:00", "end": "07:00"}},
		{"babyId": "not-a-uuid"},
	} {
		candidate := copyObject(body)
		for key, value := range bad {
			candidate[key] = value
		}
		if _, err := requestFamilyPreference(candidate); err == nil {
			t.Fatal("accepted invalid preference", bad)
		}
	}
}
