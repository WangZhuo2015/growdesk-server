package backend

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestAdminResetTarget(t *testing.T) {
	if err := checkAdminResetTarget("wangzhuo"); err == nil || normalizedError(err).Status != 403 || normalizedError(err).Code != "FORBIDDEN" {
		t.Fatal("model settings account must use self-service password recovery")
	}
	if err := checkAdminResetTarget("test_reset_member"); err != nil {
		t.Fatal(err)
	}
}

func TestAdminResetPasswordIntegration(t *testing.T) {
	h := newReviewBoundariesPG(t)
	s := h.server
	s.Config = Config{JWTSecret: randomHex(32), RequestTimeout: 10 * time.Second, MaxBodyBytes: 4096}
	s.Log = slog.Default()
	s.slots = make(chan struct{}, 2)
	s.hashSlots = make(chan struct{}, 2)
	s.Handlers = make(map[string]Handler)
	s.Public = make(map[string]bool)
	s.registerAuth()

	ctx := t.Context()
	admin := newReviewTenantFixture(t, h.controlDB)
	outsider := newReviewTenantFixture(t, h.controlDB)
	member, username := newID(), "test_reset_"+randomHex(6)
	oldPassword, newPassword := randomHex(16), randomHex(16)
	hash, err := s.passwordHash(ctx, oldPassword, 10)
	if err != nil {
		t.Fatal("could not prepare test credentials")
	}
	t.Cleanup(func() {
		if _, err := s.DB.Exec(context.Background(), "DELETE FROM users WHERE id=$1", member); err != nil {
			t.Error("failed to clean up test member")
		}
	})
	exec := func(query string, args ...any) {
		t.Helper()
		if _, err := s.DB.Exec(ctx, query, args...); err != nil {
			t.Fatal("failed to prepare test member")
		}
	}
	exec(`INSERT INTO users(id,username,password_hash,password_hash_needs_rehash,display_name,updated_at)
		VALUES($1,$2,$3,true,'test_member',NOW())`, member, username, hash)
	exec("INSERT INTO user_sync_states(user_id,epoch,cursor,updated_at) VALUES($1,$2,7,NOW())", member, newID())
	exec(`INSERT INTO family_members(id,family_id,user_id,role,status,updated_at)
		VALUES($1,$2,$3,'member','active',NOW())`, newID(), admin.familyID, member)
	session := func(uid string) string {
		t.Helper()
		tokens, err := s.createSession(ctx, s.DB, uid, "test_device", "")
		if err != nil {
			t.Fatal("failed to create test session")
		}
		return tokens.AccessToken
	}
	adminToken, memberToken := session(admin.userID), session(member)
	session(member)
	outsiderToken := session(outsider.userID)

	const path = "/api/v1/auth/password/admin-reset"
	post := func(url, token string, body Object, status int, code string) Object {
		t.Helper()
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatal("request encoding failed")
		}
		req := httptest.NewRequest("POST", url, bytes.NewReader(raw))
		req.Header.Set("Content-Type", "application/json")
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		w := httptest.NewRecorder()
		s.ServeHTTP(w, req)
		var result Object
		if json.Unmarshal(w.Body.Bytes(), &result) != nil {
			t.Fatal("invalid JSON response")
		}
		if w.Code != status || text(obj(result["error"])["code"]) != code {
			t.Fatalf("%s: expected %d %s, got status %d or unexpected error code", url, status, code, w.Code)
		}
		return result
	}
	body := Object{"targetUserId": member, "newPassword": newPassword}
	post(path, "", body, 401, "UNAUTHORIZED")
	post(path, memberToken, Object{"targetUserId": admin.userID, "newPassword": newPassword}, 403, "FORBIDDEN")
	self := post(path, adminToken, Object{"targetUserId": strings.ToUpper(admin.userID), "newPassword": newPassword}, 400, "BAD_REQUEST")
	if !strings.Contains(text(obj(self["error"])["message"]), "changePassword") {
		t.Error("missing self-service guidance")
	}
	post(path, adminToken, Object{"targetUserId": newID(), "newPassword": newPassword}, 404, "RECORD_NOT_FOUND")
	post(path, outsiderToken, body, 404, "RECORD_NOT_FOUND")
	for _, pw := range []string{newPassword[:7], randomHex(51)} {
		post(path, adminToken, Object{"targetUserId": member, "newPassword": pw}, 400, "FST_ERR_VALIDATION")
	}
	exec("UPDATE users SET deleted_at=NOW() WHERE id=$1", member)
	post(path, adminToken, body, 404, "RECORD_NOT_FOUND")
	exec("UPDATE users SET deleted_at=NULL WHERE id=$1", member)
	result := post(path, adminToken, body, 200, "")
	if len(result) != 1 || len(obj(result["data"])) != 1 || obj(result["data"])["success"] != true {
		t.Fatal("unexpected success payload")
	}

	var valid bool
	err = s.DB.QueryRow(ctx, `SELECT password_hash_version=2 AND NOT password_hash_needs_rehash
		AND split_part(password_hash,'$',3)='12' AND cursor=8
		AND (SELECT count(*)=2 AND bool_and(revoked_at IS NOT NULL) FROM device_sessions WHERE user_id=$1)
		AND (SELECT count(*)=2 AND bool_and(revoked_at IS NOT NULL) FROM refresh_credentials WHERE user_id=$1)
		FROM users u JOIN user_sync_states st ON st.user_id=u.id WHERE u.id=$1`, member).Scan(&valid)
	if err != nil || !valid {
		t.Fatal("incorrect password metadata, sync cursor or revocation state")
	}
	post(path, memberToken, body, 401, "SESSION_REVOKED")
	post(path, adminToken, Object{"targetUserId": admin.userID, "newPassword": newPassword}, 400, "BAD_REQUEST")
	post("/api/v1/auth/login", "", Object{"username": username, "password": oldPassword}, 401, "INVALID_CREDENTIALS")
	post("/api/v1/auth/login", "", Object{"username": username, "password": newPassword}, 200, "")
}
