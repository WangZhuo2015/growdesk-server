package backend

import (
	"context"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

type reviewBoundariesPG struct {
	serverDB  *pgxpool.Pool
	controlDB *pgxpool.Pool
	server    *Server
}

type reviewTenantFixture struct {
	userID   string
	familyID string
	babyID   string
}

func newReviewBoundariesPG(t *testing.T) *reviewBoundariesPG {
	t.Helper()
	rawURL := os.Getenv("TEST_REVIEW_DATABASE_URL")
	if rawURL == "" {
		t.Skip("set TEST_REVIEW_DATABASE_URL to an owned, migrated test_ PostgreSQL database to run review boundary integration tests")
	}
	if err := ValidateDatabaseURL(rawURL, true); err != nil {
		t.Fatalf("TEST_REVIEW_DATABASE_URL failed the loopback test-database guard: %v", err)
	}
	open := func(applicationName string, maxConns int32) *pgxpool.Pool {
		cfg, err := pgxpool.ParseConfig(rawURL)
		if err != nil {
			t.Fatalf("parse TEST_REVIEW_DATABASE_URL: %v", err)
		}
		cfg.MaxConns = maxConns
		cfg.MinConns = 0
		cfg.ConnConfig.ConnectTimeout = 5 * time.Second
		cfg.ConnConfig.RuntimeParams["application_name"] = applicationName
		cfg.ConnConfig.RuntimeParams["timezone"] = "UTC"
		pool, err := pgxpool.NewWithConfig(context.Background(), cfg)
		if err != nil {
			t.Fatalf("connect owned review test database: %v", err)
		}
		if err := pool.Ping(context.Background()); err != nil {
			pool.Close()
			t.Fatalf("ping owned review test database: %v", err)
		}
		t.Cleanup(pool.Close)
		return pool
	}
	h := &reviewBoundariesPG{
		serverDB:  open("review-boundaries-server", 6),
		controlDB: open("review-boundaries-control", 8),
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	var database, role, owner string
	var superuser bool
	if err := h.controlDB.QueryRow(ctx, `SELECT current_database(), current_user, rolsuper, pg_get_userbyid(datdba)
		FROM pg_database JOIN pg_roles ON rolname=current_user WHERE datname=current_database()`).Scan(&database, &role, &superuser, &owner); err != nil {
		t.Fatalf("verify PostgreSQL test-database ownership: %v", err)
	}
	if superuser || !strings.HasPrefix(database, "test_") || !strings.HasPrefix(role, "test_") || owner != role {
		t.Fatalf("refusing non-owned test database (database=%q role=%q owner=%q superuser=%t)", database, role, owner, superuser)
	}
	for _, table := range []string{"users", "families", "family_members", "babies", "baby_members", "family_sync_states", "feeding_records"} {
		var exists bool
		if err := h.controlDB.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, "public."+table).Scan(&exists); err != nil {
			t.Fatalf("check migrated test table %s: %v", table, err)
		}
		if !exists {
			t.Fatalf("test database is missing public.%s; apply the tracked Prisma migrations", table)
		}
	}
	contract, err := LoadContract()
	if err != nil {
		t.Fatalf("load contract for review boundaries: %v", err)
	}
	h.server = &Server{DB: h.serverDB, Contract: contract}
	return h
}

func newReviewTenantFixture(t *testing.T, db *pgxpool.Pool) *reviewTenantFixture {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	seed := strings.ReplaceAll(newID(), "-", "")
	fx := &reviewTenantFixture{userID: newID(), familyID: newID(), babyID: newID()}
	t.Cleanup(func() {
		cleanupCtx, cleanupCancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cleanupCancel()
		_, _ = db.Exec(cleanupCtx, `DELETE FROM families WHERE id=$1`, fx.familyID)
		_, _ = db.Exec(cleanupCtx, `DELETE FROM users WHERE id=$1`, fx.userID)
	})
	tx, err := db.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer rollback(tx)
	statements := []struct {
		sql  string
		args []any
	}{
		{`INSERT INTO users(id,username,password_hash,display_name,created_at,updated_at) VALUES($1,$2,'test_hash','Test Review',clock_timestamp(),clock_timestamp())`, []any{fx.userID, "test_review_" + seed}},
		{`INSERT INTO families(id,name,created_at,updated_at) VALUES($1,'Test Review Family',clock_timestamp(),clock_timestamp())`, []any{fx.familyID}},
		{`INSERT INTO family_members(id,family_id,user_id,role,relation,status,created_at,updated_at) VALUES($1,$2,$3,'admin','parent','active',clock_timestamp(),clock_timestamp())`, []any{newID(), fx.familyID, fx.userID}},
		{`INSERT INTO babies(id,family_id,nickname,birth_date,created_at,updated_at) VALUES($1,$2,'Test Baby',DATE '2026-01-01',clock_timestamp(),clock_timestamp())`, []any{fx.babyID, fx.familyID}},
		{`INSERT INTO baby_members(id,family_id,baby_id,user_id,role,status,created_at,updated_at) VALUES($1,$2,$3,$4,'admin','active',clock_timestamp(),clock_timestamp())`, []any{newID(), fx.familyID, fx.babyID, fx.userID}},
		{`INSERT INTO family_sync_states(family_id,epoch,cursor,permission_version,created_at,updated_at) VALUES($1,$2,0,1,clock_timestamp(),clock_timestamp())`, []any{fx.familyID, newID()}},
	}
	for _, statement := range statements {
		if _, err := tx.Exec(ctx, statement.sql, statement.args...); err != nil {
			t.Fatalf("seed owned test tenant: %v", err)
		}
	}
	if err := tx.Commit(ctx); err != nil {
		t.Fatalf("commit owned test tenant: %v", err)
	}
	return fx
}

// Reuse the guarded, owner-checked local PostgreSQL harness and its test tenants.
func (h *reviewBoundariesPG) reviewExec(t *testing.T, sql string, args ...any) {
	t.Helper()
	if _, err := h.controlDB.Exec(t.Context(), sql, args...); err != nil {
		t.Fatal(err)
	}
}

func TestReviewSharedBabyPrivacy(t *testing.T) {
	h := newReviewBoundariesPG(t)
	owner := newReviewTenantFixture(t, h.controlDB)
	peer := newReviewTenantFixture(t, h.controlDB)
	ctx := t.Context()
	fid, bid := owner.familyID, owner.babyID
	h.reviewExec(t, `INSERT INTO family_members(id,family_id,user_id,role,status,updated_at) VALUES($1,$2,$3,'member','active',now())`, newID(), fid, peer.userID)
	h.reviewExec(t, `INSERT INTO baby_members(id,family_id,baby_id,user_id,role,status,updated_at) VALUES($1,$2,$3,$4,'member','active',now())`, newID(), fid, bid, peer.userID)
	private, shared, medicine := newID(), newID(), newID()
	h.reviewExec(t, `INSERT INTO attachments(id,family_id,baby_id,uploader_id,purpose,mime_type,byte_size,sha256,object_key,status,expires_at,updated_at)
        VALUES($1,$3,$4,$5,'ai_input','image/png',3,repeat('a',64),$1::text,'ready',now()+interval '1 hour',now()),
              ($2,$3,$4,$5,'growth_photo','image/png',3,repeat('b',64),$2::text,'ready',now()+interval '1 hour',now())`, private, shared, fid, bid, owner.userID)
	h.reviewExec(t, `INSERT INTO medication_records(id,family_id,baby_id,medicine_name,administered_at,dose_amount,dose_unit,updated_at)
        VALUES($1,$2,$3,'test_product',now(),1,'test_unit',now())`, medicine, fid, bid)
	for _, id := range []string{owner.userID, peer.userID} {
		_, err := h.server.readNativeAttachment(ctx, id, private, false, false)
		if id == owner.userID && err != nil {
			t.Fatal(err)
		}
		if id == peer.userID && (err == nil || normalizedError(err).Code != "ATTACHMENT_ACCESS_DENIED") {
			t.Fatal("private input authorization mismatch")
		}
		if _, err := h.server.readNativeAttachment(ctx, id, shared, false, false); err != nil {
			t.Fatal(err)
		}
		content, err := h.server.buildNativeSnapshot(ctx, nativeTaskInput{Version: 1, UserID: id, FamilyID: fid})
		if err != nil {
			t.Fatal(err)
		}
		seen := map[string]bool{}
		for _, page := range content.Pages {
			for _, record := range page.Data {
				seen[page.EntityType+":"+text(record["id"])] = true
			}
		}
		if seen["attachment:"+private] != (id == owner.userID) || !seen["attachment:"+shared] || !seen["medication:"+medicine] {
			t.Fatal("snapshot visibility or medication projection mismatch")
		}
	}
	task := nativeTaskInput{UserID: peer.userID, FamilyID: fid, BabyID: bid, AttachmentIDs: []string{private}}
	if _, err := taskAttachments(ctx, h.serverDB, task, "ai_chat_run"); err == nil || normalizedError(err).Code != "ATTACHMENT_ACCESS_DENIED" {
		t.Fatal("task accepted a peer's private upload")
	}
	if _, err := h.server.readNativeAttachment(ctx, peer.userID, private, true, false); err == nil || normalizedError(err).Code != "ATTACHMENT_ACCESS_DENIED" {
		t.Fatal("peer authorized to delete a private upload")
	}
	sid := newID()
	h.reviewExec(t, `INSERT INTO ai_sessions(id,user_id,baby_id,updated_at) VALUES($1,$2,$3,now())`, sid, peer.userID, bid)
	_, err := h.server.appendWebAIMessage(ctx, &Request{Principal: Principal{UserID: peer.userID}, Params: map[string]string{"id": sid},
		Body: Object{"id": newID(), "image": "/api/attachments/" + private, "role": "user", "content": "test_attachment"}})
	if err == nil || normalizedError(err).Code != "AI_IMAGE_ATTACHMENT_INVALID" {
		t.Fatal("Web message accepted a peer's private upload")
	}

	// A signed family cursor must not survive a principal or permission change.
	signingKey := strings.Repeat("test_", 8)
	t.Setenv("SESSION_SECRET", signingKey)
	h.reviewExec(t, `INSERT INTO family_changes(family_id,cursor,entity_type,entity_id,version,op,payload) VALUES
        ($1,1,'feeding','test_hidden',1,'upsert',jsonb_build_object('babyId',$2::text)),
        ($1,2,'feeding','test_missing_scope',1,'upsert','{}'),
        ($1,3,'medication',$3,1,'upsert',jsonb_build_object('babyId',$4::text)),
        ($1,4,'book_status','test_shared',1,'upsert','{}')`, fid, peer.babyID, medicine, bid)
	h.reviewExec(t, `UPDATE family_sync_states SET cursor=4 WHERE family_id=$1`, fid)
	feed := func(uid, cursor string) (Object, error) {
		r := &Request{Principal: Principal{UserID: uid}, HTTP: httptest.NewRequest("GET", "/?limit=1&cursor="+cursor, nil)}
		res, err := h.server.changeFeed(ctx, r, "family", fid)
		return obj(res.Body), err
	}
	first, err := feed(owner.userID, "")
	if err != nil {
		t.Fatal(err)
	}
	if rows := first["changes"].([]Object); len(rows) != 1 || rows[0]["entityId"] != medicine || first["hasMore"] != true {
		t.Fatal("unauthorized rows consumed a page")
	}
	cursor := text(first["nextCursor"])
	legacy, err := signSyncCursor(syncCursor{Scope: "family", ScopeID: fid, Epoch: text(first["epoch"]), Position: "4", HighWater: "4", Mode: "tail", SchemaVersion: 1}, signingKey)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := feed(owner.userID, legacy); err == nil || normalizedError(err).Code != "SYNC_RESET_REQUIRED" {
		t.Fatal("legacy cursor without user and permissions accepted")
	}
	next, err := feed(owner.userID, cursor)
	if err != nil {
		t.Fatal(err)
	}
	if rows := next["changes"].([]Object); len(rows) != 1 || rows[0]["entityType"] != "book_status" || next["hasMore"] != false {
		t.Fatal("lost shared change")
	}
	if _, err := feed(peer.userID, cursor); err == nil || normalizedError(err).Status != 410 {
		t.Fatal("cursor accepted for another user")
	}
	h.reviewExec(t, `UPDATE family_sync_states SET permission_version=permission_version+1 WHERE family_id=$1`, fid)
	if _, err := feed(owner.userID, cursor); err == nil || normalizedError(err).Code != "SYNC_RESET_REQUIRED" {
		t.Fatal("stale permission version accepted")
	}
	orphan := newID()
	h.reviewExec(t, `INSERT INTO sync_snapshots(id,scope,scope_id,epoch,high_water,expires_at,updated_at)
        VALUES($1,'family',$2,$3,0,now()+interval '1 day',now())`, orphan, fid, newID())
	t.Cleanup(func() {
		if _, err := h.controlDB.Exec(context.Background(), "DELETE FROM sync_snapshots WHERE id=$1", orphan); err != nil {
			t.Error(err)
		}
	})
	if _, err := readNativeFamilySnapshot(ctx, h.serverDB, owner.userID, fid, orphan); err == nil || normalizedError(err).Status != 404 {
		t.Fatal("snapshot without owner evidence accepted")
	}
}

func TestReviewMcpRefreshResource(t *testing.T) {
	h := newReviewBoundariesPG(t)
	fx := newReviewTenantFixture(t, h.controlDB)
	s := h.server
	s.Config = Config{PublicURL: "https://test.example.invalid", JWTSecret: strings.Repeat("test_", 8)}
	client, session, grant, raw := newID(), newID(), newID(), newID()
	h.reviewExec(t, `INSERT INTO user_sync_states(user_id,epoch,updated_at) VALUES($1,$2,now())`, fx.userID, newID())
	h.reviewExec(t, `INSERT INTO device_sessions(id,user_id,device_label,absolute_expires_at) VALUES($1,$2,'test_device',now()+interval '1 hour')`, session, fx.userID)
	h.reviewExec(t, `INSERT INTO mcp_oauth_clients(client_id,client_name,redirect_uris) VALUES($1,'test_client',ARRAY['https://test.invalid/callback'])`, client)
	t.Cleanup(func() {
		if _, err := h.controlDB.Exec(context.Background(), "DELETE FROM mcp_oauth_clients WHERE client_id=$1", client); err != nil {
			t.Error(err)
		}
	})
	h.reviewExec(t, `INSERT INTO mcp_oauth_grants(id,client_id,user_id,session_id,family_id,baby_id,scope,resource,expires_at)
		VALUES($1,$2,$3,$4,$5,$6,ARRAY['baby:read'],'https://old.invalid/mcp',now()+interval '1 hour')`, grant, client, fx.userID, session, fx.familyID, fx.babyID)
	h.reviewExec(t, `INSERT INTO mcp_oauth_refresh_credentials(token_hash,grant_id,client_id,expires_at) VALUES($1,$2,$3,now()+interval '1 hour')`, hashText(raw), grant, client)
	refresh := func(body Object, status int, code string) {
		t.Helper()
		body["refresh_token"] = raw
		res, err := s.refreshMcpOAuthToken(t.Context(), &Request{Body: body}, nil, mcpOAuthClientCredentials{clientID: client, method: "none"})
		if err != nil || res.Status != status || text(obj(res.Body)["error"]) != code {
			t.Fatalf("expected %d %s, got status %d, err %v", status, code, res.Status, err)
		}
	}
	refresh(Object{}, 400, "invalid_grant")
	h.reviewExec(t, `UPDATE mcp_oauth_grants SET resource=$2 WHERE id=$1`, grant, s.mcpResourceAudience())
	refresh(Object{"resource": "https://old.invalid/mcp"}, 400, "invalid_target")
	// Neither rejection should have consumed the credential.
	refresh(Object{"resource": s.mcpResourceAudience()}, 200, "")
}
