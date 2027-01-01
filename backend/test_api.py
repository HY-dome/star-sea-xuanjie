import unittest
import os
import tempfile
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    from main import app
    CLIENT_AVAILABLE = True
except Exception:
    CLIENT_AVAILABLE = False

@unittest.skipUnless(CLIENT_AVAILABLE, "FastAPI 测试依赖不可用")
class ContentApiTests(unittest.TestCase):
    def setUp(self):
        import main
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_role_tokens = {key: os.environ.get(key) for key in (
            "XUANJIE_ADMIN_TOKEN", "XUANJIE_EDITOR_TOKEN", "XUANJIE_REVIEWER_TOKEN", "XUANJIE_READONLY_TOKEN", "XUANJIE_MFA_ENCRYPTION_KEY", "XUANJIE_MFA_ENCRYPTION_KEY"
        )}
        self.test_admin_token = "test-admin-token-" + ("x" * 40)
        self.test_editor_token = "test-editor-token-" + ("x" * 40)
        self.test_reviewer_token = "test-reviewer-token-" + ("x" * 40)
        self.test_readonly_token = "test-readonly-token-" + ("x" * 40)
        os.environ["XUANJIE_ADMIN_TOKEN"] = self.test_admin_token
        os.environ["XUANJIE_EDITOR_TOKEN"] = self.test_editor_token
        os.environ["XUANJIE_REVIEWER_TOKEN"] = self.test_reviewer_token
        os.environ["XUANJIE_READONLY_TOKEN"] = self.test_readonly_token
        import base64
        self.test_mfa_key = base64.urlsafe_b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
        os.environ["XUANJIE_MFA_ENCRYPTION_KEY"] = self.test_mfa_key
        import base64
        self.test_mfa_key = base64.urlsafe_b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
        os.environ["XUANJIE_MFA_ENCRYPTION_KEY"] = self.test_mfa_key
        self.previous_auth_store = main.auth_store
        main.content_store = main.ContentStore(Path(self.temp_dir.name) / "api-test.sqlite3")
        from account_auth import AccountAuthStore
        main.auth_store = AccountAuthStore(Path(self.temp_dir.name) / "api-test.sqlite3")
        self.client = TestClient(app, headers={"Authorization": f"Bearer {self.test_admin_token}"})

    def tearDown(self):
        self.client.close()
        import main
        main.auth_store = self.previous_auth_store
        for key, value in self.previous_role_tokens.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()




    def test_totp_mfa_enrollment_login_and_one_time_recovery_codes(self):
        import main
        from mfa_security import totp_code
        bootstrap = self.client.post("/api/auth/bootstrap", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"})
        self.assertEqual(bootstrap.status_code, 200)
        login = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"}).json()
        headers = {"Authorization":"Bearer "+login["access_token"]}
        setup = self.client.post("/api/auth/mfa/setup", headers=headers, json={"current_password":"correct-horse-battery-mfa"})
        self.assertEqual(setup.status_code, 200)
        secret = setup.json()["secret"]
        self.assertIn("otpauth://totp/", setup.json()["otpauth_uri"])
        bad_confirm = self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":"000000"})
        self.assertEqual(bad_confirm.status_code, 401)
        confirmed = self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":totp_code(secret)})
        self.assertEqual(confirmed.status_code, 200)
        codes = confirmed.json()["recovery_codes"]
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(codes[0].replace("-","")), 32)
        with main.auth_store._connect() as conn:
            stored = conn.execute("SELECT mfa_secret_enc,mfa_recovery_hashes,mfa_enabled FROM auth_accounts WHERE username='mfa.admin'").fetchone()
        self.assertTrue(stored["mfa_enabled"])
        self.assertNotIn(secret, stored["mfa_secret_enc"])
        self.assertNotIn(codes[0], stored["mfa_recovery_hashes"])
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
        no_factor = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"})
        self.assertEqual(no_factor.status_code, 401)
        valid_totp = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","totp_code":totp_code(secret)})
        self.assertEqual(valid_totp.status_code, 200)
        self.client.post("/api/auth/logout", headers={"Authorization":"Bearer "+valid_totp.json()["access_token"]})
        recovery_login = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","recovery_code":codes[0]})
        self.assertEqual(recovery_login.status_code, 200)
        reused = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","recovery_code":codes[0]})
        self.assertEqual(reused.status_code, 401)
        self.assertEqual(main.auth_store.mfa_status(bootstrap.json()["account"]["id"])["recovery_codes_remaining"], 9)

    def test_mfa_can_be_disabled_only_with_password_and_second_factor(self):
        import main
        from mfa_security import totp_code
        self.client.post("/api/auth/bootstrap", json={"username":"mfa.disable","password":"correct-horse-battery-disable"})
        login = self.client.post("/api/auth/login", json={"username":"mfa.disable","password":"correct-horse-battery-disable"}).json()
        headers = {"Authorization":"Bearer "+login["access_token"]}
        setup = self.client.post("/api/auth/mfa/setup", headers=headers, json={"current_password":"correct-horse-battery-disable"}).json()
        self.assertEqual(self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":totp_code(setup["secret"])}).status_code, 200)
        denied = self.client.post("/api/auth/mfa/disable", headers=headers, json={"current_password":"wrong-password","totp_code":totp_code(setup["secret"])})
        self.assertEqual(denied.status_code, 401)
        disabled = self.client.post("/api/auth/mfa/disable", headers=headers, json={"current_password":"correct-horse-battery-disable","totp_code":totp_code(setup["secret"])})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
        self.assertFalse(main.auth_store.mfa_status(login["account"]["id"])["enabled"])

    def test_mfa_setup_fails_closed_without_encryption_key(self):
        self.client.post("/api/auth/bootstrap", json={"username":"mfa.nokey","password":"correct-horse-battery-nokey"})
        login = self.client.post("/api/auth/login", json={"username":"mfa.nokey","password":"correct-horse-battery-nokey"}).json()
        os.environ.pop("XUANJIE_MFA_ENCRYPTION_KEY", None)
        try:
            response = self.client.post("/api/auth/mfa/setup", headers={"Authorization":"Bearer "+login["access_token"]}, json={"current_password":"correct-horse-battery-nokey"})
            self.assertEqual(response.status_code, 503)
        finally:
            os.environ["XUANJIE_MFA_ENCRYPTION_KEY"] = self.test_mfa_key


    def test_totp_mfa_enrollment_login_and_one_time_recovery_codes(self):
        import main
        from mfa_security import totp_code
        bootstrap = self.client.post("/api/auth/bootstrap", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"})
        self.assertEqual(bootstrap.status_code, 200)
        login = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"}).json()
        headers = {"Authorization":"Bearer "+login["access_token"]}
        setup = self.client.post("/api/auth/mfa/setup", headers=headers)
        self.assertEqual(setup.status_code, 200)
        secret = setup.json()["secret"]
        self.assertIn("otpauth://totp/", setup.json()["otpauth_uri"])
        bad_confirm = self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":"000000"})
        self.assertEqual(bad_confirm.status_code, 401)
        confirmed = self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":totp_code(secret)})
        self.assertEqual(confirmed.status_code, 200)
        codes = confirmed.json()["recovery_codes"]
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(codes[0].replace("-","")), 32)
        with main.auth_store._connect() as conn:
            stored = conn.execute("SELECT mfa_secret_enc,mfa_recovery_hashes,mfa_enabled FROM auth_accounts WHERE username='mfa.admin'").fetchone()
        self.assertTrue(stored["mfa_enabled"])
        self.assertNotIn(secret, stored["mfa_secret_enc"])
        self.assertNotIn(codes[0], stored["mfa_recovery_hashes"])
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
        no_factor = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa"})
        self.assertEqual(no_factor.status_code, 401)
        valid_totp = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","totp_code":totp_code(secret)})
        self.assertEqual(valid_totp.status_code, 200)
        self.client.post("/api/auth/logout", headers={"Authorization":"Bearer "+valid_totp.json()["access_token"]})
        recovery_login = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","recovery_code":codes[0]})
        self.assertEqual(recovery_login.status_code, 200)
        reused = self.client.post("/api/auth/login", json={"username":"mfa.admin","password":"correct-horse-battery-mfa","recovery_code":codes[0]})
        self.assertEqual(reused.status_code, 401)
        self.assertEqual(main.auth_store.mfa_status(bootstrap.json()["account"]["id"])["recovery_codes_remaining"], 9)

    def test_mfa_can_be_disabled_only_with_password_and_second_factor(self):
        import main
        from mfa_security import totp_code
        self.client.post("/api/auth/bootstrap", json={"username":"mfa.disable","password":"correct-horse-battery-disable"})
        login = self.client.post("/api/auth/login", json={"username":"mfa.disable","password":"correct-horse-battery-disable"}).json()
        headers = {"Authorization":"Bearer "+login["access_token"]}
        setup = self.client.post("/api/auth/mfa/setup", headers=headers).json()
        self.assertEqual(self.client.post("/api/auth/mfa/confirm", headers=headers, json={"code":totp_code(setup["secret"])}).status_code, 200)
        denied = self.client.post("/api/auth/mfa/disable", headers=headers, json={"current_password":"wrong-password","totp_code":totp_code(setup["secret"])})
        self.assertEqual(denied.status_code, 401)
        disabled = self.client.post("/api/auth/mfa/disable", headers=headers, json={"current_password":"correct-horse-battery-disable","totp_code":totp_code(setup["secret"])})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
        self.assertFalse(main.auth_store.mfa_status(login["account"]["id"])["enabled"])

    def test_mfa_setup_fails_closed_without_encryption_key(self):
        self.client.post("/api/auth/bootstrap", json={"username":"mfa.nokey","password":"correct-horse-battery-nokey"})
        login = self.client.post("/api/auth/login", json={"username":"mfa.nokey","password":"correct-horse-battery-nokey"}).json()
        os.environ.pop("XUANJIE_MFA_ENCRYPTION_KEY", None)
        try:
            response = self.client.post("/api/auth/mfa/setup", headers={"Authorization":"Bearer "+login["access_token"]})
            self.assertEqual(response.status_code, 503)
        finally:
            os.environ["XUANJIE_MFA_ENCRYPTION_KEY"] = self.test_mfa_key

    def test_account_bootstrap_login_me_logout_and_session_revocation(self):
        bootstrap = self.client.post("/api/auth/bootstrap", json={"username": "root.admin", "password": "correct-horse-battery-1"})
        self.assertEqual(bootstrap.status_code, 200)
        duplicate = self.client.post("/api/auth/bootstrap", json={"username": "other.admin", "password": "correct-horse-battery-2"})
        self.assertEqual(duplicate.status_code, 409)
        login = self.client.post("/api/auth/login", json={"username": "root.admin", "password": "correct-horse-battery-1"})
        self.assertEqual(login.status_code, 200)
        token = login.json()["access_token"]
        headers = {"Authorization": "Bearer " + token}
        me = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["account"]["username"], "root.admin")
        self.assertEqual(me.json()["account"]["role"], "ADMIN")
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)

    def test_account_password_hash_is_not_plaintext_and_login_rate_limited_per_source_pair(self):
        import main
        main.auth_store.create_initial_admin("rate.admin", "correct-horse-battery-3")
        with main.auth_store._connect() as conn:
            stored = conn.execute("SELECT password_hash FROM auth_accounts WHERE username='rate.admin'").fetchone()[0]
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertNotIn("correct-horse-battery-3", stored)
        for _ in range(5):
            response = self.client.post("/api/auth/login", headers={"X-Real-IP":"203.0.113.10"},
                json={"username":"rate.admin","password":"wrong-password"})
            self.assertEqual(response.status_code, 401)
        blocked = self.client.post("/api/auth/login", headers={"X-Real-IP":"203.0.113.10"},
            json={"username":"rate.admin","password":"correct-horse-battery-3"})
        self.assertEqual(blocked.status_code, 429)
        # 攻击者来源的失败尝试不应锁住同一账户从其他来源的正常登录。
        recovered = self.client.post("/api/auth/login", headers={"X-Real-IP":"198.51.100.20"},
            json={"username":"rate.admin","password":"correct-horse-battery-3"})
        self.assertEqual(recovered.status_code, 200)
        with main.auth_store._connect() as conn:
            keys = [row[0] for row in conn.execute("SELECT limit_key FROM auth_login_limits").fetchall()]
        self.assertNotIn("203.0.113.10", str(keys))

    def test_login_rate_limit_is_atomic_under_concurrent_failures(self):
        import main
        from concurrent.futures import ThreadPoolExecutor
        def attempt(_):
            try:
                main.auth_store.login('missing.concurrent', 'bad-password', '203.0.113.77')
                return 'unexpected-success'
            except PermissionError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(attempt, range(10)))
        self.assertEqual(results.count('账户名或密码错误'), 5)
        self.assertEqual(results.count('登录请求过多，请稍后重试'), 5)
        identity_key, source_key = main.auth_store._rate_limit_keys('missing.concurrent', '203.0.113.77')
        with main.auth_store._connect() as conn:
            rows = conn.execute('SELECT limit_key,failures FROM auth_login_limits WHERE limit_key IN (?,?)', (identity_key, source_key)).fetchall()
        self.assertEqual({row['limit_key']: row['failures'] for row in rows}, {identity_key: 5, source_key: 5})
    def test_login_rate_limit_applies_to_source_across_many_usernames(self):
        for index in range(30):
            response = self.client.post("/api/auth/login", headers={"X-Real-IP":"192.0.2.55"},
                json={"username":f"unknown.user{index}","password":"not-the-password"})
            self.assertEqual(response.status_code, 401)
        limited = self.client.post("/api/auth/login", headers={"X-Real-IP":"192.0.2.55"},
            json={"username":"another.unknown","password":"not-the-password"})
        self.assertEqual(limited.status_code, 429)
        other_source = self.client.post("/api/auth/login", headers={"X-Real-IP":"192.0.2.56"},
            json={"username":"another.unknown","password":"not-the-password"})
        self.assertEqual(other_source.status_code, 401)

    def test_login_rate_limit_recovers_after_window(self):
        import main, time
        main.auth_store.create_initial_admin("window.admin", "correct-horse-battery-3")
        for _ in range(5):
            self.client.post("/api/auth/login", headers={"X-Real-IP":"203.0.113.99"},
                json={"username":"window.admin","password":"wrong-password"})
        identity_key, source_key = main.auth_store._rate_limit_keys("window.admin","203.0.113.99")
        with main.auth_store._connect() as conn:
            conn.execute("UPDATE auth_login_limits SET window_started=? WHERE limit_key IN (?,?)",
                (int(time.time())-901, identity_key, source_key))
        recovered = self.client.post("/api/auth/login", headers={"X-Real-IP":"203.0.113.99"},
            json={"username":"window.admin","password":"correct-horse-battery-3"})
        self.assertEqual(recovered.status_code, 200)

    def test_admin_can_create_and_disable_individual_accounts(self):
        bootstrap = self.client.post("/api/auth/bootstrap", json={"username": "owner.admin", "password": "correct-horse-battery-4"})
        self.assertEqual(bootstrap.status_code, 200)
        login = self.client.post("/api/auth/login", json={"username": "owner.admin", "password": "correct-horse-battery-4"}).json()
        admin_headers = {"Authorization": "Bearer " + login["access_token"]}
        created = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username": "story.editor", "password": "correct-horse-battery-5", "role": "EDITOR"})
        self.assertEqual(created.status_code, 200)
        account_id = created.json()["account"]["id"]
        editor_login = self.client.post("/api/auth/login", json={"username": "story.editor", "password": "correct-horse-battery-5"}).json()
        editor_headers = {"Authorization": "Bearer " + editor_login["access_token"]}
        self.assertEqual(self.client.post("/api/v1/content/inspect", headers=editor_headers,
            json={"filename":"个人账户测试.md","content":"编辑账户可写入"}).status_code, 200)
        disabled = self.client.patch("/api/admin/accounts/" + account_id, headers=admin_headers, json={"enabled": False})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=editor_headers).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={
            "username": "story.editor", "password": "correct-horse-battery-5"}).status_code, 401)

    def test_account_management_requires_admin_and_prevents_last_admin_lockout(self):
        self.client.post("/api/auth/bootstrap", json={"username": "only.admin", "password": "correct-horse-battery-6"})
        login = self.client.post("/api/auth/login", json={"username": "only.admin", "password": "correct-horse-battery-6"}).json()
        headers = {"Authorization": "Bearer " + login["access_token"]}
        account_id = login["account"]["id"]
        last_admin = self.client.patch("/api/admin/accounts/" + account_id, headers=headers, json={"enabled": False})
        self.assertEqual(last_admin.status_code, 409)
        denied = self.client.get("/api/admin/accounts", headers={"Authorization": "Bearer " + self.test_editor_token})
        self.assertEqual(denied.status_code, 401)

    def test_session_history_is_limited_to_one_hundred_rows(self):
        import main, hashlib, time
        account = main.auth_store.create_initial_admin("session.limit", "correct-horse-battery-f")
        now = int(time.time())
        with main.auth_store._connect() as conn:
            for index in range(105):
                token_hash = hashlib.sha256(("synthetic-session-" + str(index)).encode()).hexdigest()
                conn.execute("INSERT INTO auth_sessions(token_hash,session_id,account_id,created_at,expires_at) VALUES(?,?,?,?,?)",
                    (token_hash, "session-" + str(index), account["id"], now-index, now+3600))
        login = self.client.post("/api/auth/login", json={"username":"session.limit","password":"correct-horse-battery-f"}).json()
        headers = {"Authorization":"Bearer " + login["access_token"]}
        listing = self.client.get("/api/auth/sessions", headers=headers)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.json()["items"]), 100)

    def test_account_can_list_and_revoke_one_session(self):
        self.client.post("/api/auth/bootstrap", json={"username":"sessions.admin","password":"correct-horse-battery-7"})
        first = self.client.post("/api/auth/login", json={"username":"sessions.admin","password":"correct-horse-battery-7"}).json()
        second = self.client.post("/api/auth/login", json={"username":"sessions.admin","password":"correct-horse-battery-7"}).json()
        headers = {"Authorization":"Bearer " + first["access_token"]}
        listing = self.client.get("/api/auth/sessions", headers=headers)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.json()["items"]), 2)
        target = next(x for x in listing.json()["items"] if x["session_id"] != listing.json()["current_session_id"])
        revoked = self.client.post("/api/auth/sessions/" + target["session_id"] + "/revoke", headers=headers)
        self.assertEqual(revoked.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization":"Bearer " + second["access_token"]}).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 200)

    def test_change_password_revokes_all_existing_sessions(self):
        self.client.post("/api/auth/bootstrap", json={"username":"password.admin","password":"correct-horse-battery-8"})
        login = self.client.post("/api/auth/login", json={"username":"password.admin","password":"correct-horse-battery-8"}).json()
        headers = {"Authorization":"Bearer " + login["access_token"]}
        changed = self.client.post("/api/auth/change-password", headers=headers,
            json={"current_password":"correct-horse-battery-8","new_password":"correct-horse-battery-9"})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"username":"password.admin","password":"correct-horse-battery-8"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"username":"password.admin","password":"correct-horse-battery-9"}).status_code, 200)

    def test_admin_password_reset_revokes_target_sessions(self):
        self.client.post("/api/auth/bootstrap", json={"username":"reset.admin","password":"correct-horse-battery-a"})
        admin_login = self.client.post("/api/auth/login", json={"username":"reset.admin","password":"correct-horse-battery-a"}).json()
        admin_headers = {"Authorization":"Bearer " + admin_login["access_token"]}
        created = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username":"reset.editor","password":"correct-horse-battery-b","role":"EDITOR"}).json()
        account_id = created["account"]["id"]
        editor_login = self.client.post("/api/auth/login", json={"username":"reset.editor","password":"correct-horse-battery-b"}).json()
        reset = self.client.post(f"/api/admin/accounts/{account_id}/reset-password", headers=admin_headers,
            json={"new_password":"correct-horse-battery-c"})
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization":"Bearer "+editor_login["access_token"]}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"username":"reset.editor","password":"correct-horse-battery-c"}).status_code, 200)

    def test_user_cannot_revoke_another_accounts_session(self):
        self.client.post("/api/auth/bootstrap", json={"username":"owner.admin","password":"correct-horse-battery-d"})
        admin_login = self.client.post("/api/auth/login", json={"username":"owner.admin","password":"correct-horse-battery-d"}).json()
        admin_headers = {"Authorization":"Bearer "+admin_login["access_token"]}
        editor = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username":"other.editor","password":"correct-horse-battery-e","role":"EDITOR"}).json()["account"]
        editor_login = self.client.post("/api/auth/login", json={"username":"other.editor","password":"correct-horse-battery-e"}).json()
        editor_headers = {"Authorization":"Bearer "+editor_login["access_token"]}
        own = self.client.get("/api/auth/sessions", headers=editor_headers).json()["items"][0]
        denied = self.client.post("/api/auth/sessions/"+own["session_id"]+"/revoke", headers=admin_headers)
        self.assertEqual(denied.status_code, 404)

    def test_individual_account_roles_and_role_change_revoke_sessions(self):
        import main
        self.client.post("/api/auth/bootstrap", json={"username":"rbac.admin","password":"correct-horse-battery-g"})
        admin_login = self.client.post("/api/auth/login", json={"username":"rbac.admin","password":"correct-horse-battery-g"}).json()
        admin_headers = {"Authorization":"Bearer " + admin_login["access_token"]}
        editor = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username":"rbac.editor","password":"correct-horse-battery-h","role":"EDITOR"}).json()["account"]
        reviewer = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username":"rbac.reviewer","password":"correct-horse-battery-i","role":"REVIEWER"}).json()["account"]
        readonly = self.client.post("/api/admin/accounts", headers=admin_headers,
            json={"username":"rbac.readonly","password":"correct-horse-battery-j","role":"READ_ONLY"}).json()["account"]
        record = self.client.post("/api/v1/content/ingest", headers=admin_headers,
            json={"filename":"个人角色权限.md","content":"角色授权回归样本"}).json()
        editor_login = self.client.post("/api/auth/login", json={"username":"rbac.editor","password":"correct-horse-battery-h"}).json()
        reviewer_login = self.client.post("/api/auth/login", json={"username":"rbac.reviewer","password":"correct-horse-battery-i"}).json()
        readonly_login = self.client.post("/api/auth/login", json={"username":"rbac.readonly","password":"correct-horse-battery-j"}).json()
        editor_headers = {"Authorization":"Bearer "+editor_login["access_token"]}
        reviewer_headers = {"Authorization":"Bearer "+reviewer_login["access_token"]}
        readonly_headers = {"Authorization":"Bearer "+readonly_login["access_token"]}
        self.assertEqual(self.client.post("/api/v1/content/inspect", headers=editor_headers,
            json={"filename":"editor.md","content":"editor"}).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/content/inspect", headers=reviewer_headers,
            json={"filename":"reviewer.md","content":"reviewer"}).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/content/inspect", headers=readonly_headers,
            json={"filename":"readonly.md","content":"readonly"}).status_code, 403)
        review = self.client.post("/api/v1/content/records/"+record["id"]+"/review", headers=reviewer_headers,
            json={"action":"MARK_STRUCTURED","note":"个人审核员权限"})
        self.assertEqual(review.status_code, 200)
        changed = self.client.patch("/api/admin/accounts/"+reviewer["id"], headers=admin_headers,
            json={"role":"READ_ONLY"})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=reviewer_headers).status_code, 401)
        relogin = self.client.post("/api/auth/login", json={"username":"rbac.reviewer","password":"correct-horse-battery-i"}).json()
        self.assertEqual(self.client.post("/api/v1/content/inspect",
            headers={"Authorization":"Bearer "+relogin["access_token"]},
            json={"filename":"reviewer-after-role-change.md","content":"must be denied"}).status_code, 403)
        disabled = self.client.patch("/api/admin/accounts/"+readonly["id"], headers=admin_headers, json={"enabled":False})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.client.post("/api/auth/login", json={"username":"rbac.readonly","password":"correct-horse-battery-j"}).status_code, 401)

    def test_expired_individual_account_session_is_rejected(self):
        import main, time
        self.client.post("/api/auth/bootstrap", json={"username":"expire.admin","password":"correct-horse-battery-k"})
        login = self.client.post("/api/auth/login", json={"username":"expire.admin","password":"correct-horse-battery-k"}).json()
        headers = {"Authorization":"Bearer "+login["access_token"]}
        digest = __import__("hashlib").sha256(login["access_token"].encode()).hexdigest()
        with main.auth_store._connect() as conn:
            conn.execute("UPDATE auth_sessions SET expires_at=? WHERE token_hash=?", (int(time.time())-1,digest))
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/content/inspect", headers=headers,
            json={"filename":"expired.md","content":"must be denied"}).status_code, 401)

    def test_write_api_rejects_missing_or_invalid_admin_token(self):
        missing = self.client.post("/api/v1/content/inspect", headers={"Authorization": ""}, json={
            "filename": "匿名资料.md", "content": "不应被处理"
        })
        invalid = self.client.post("/api/v1/content/inspect", headers={
            "Authorization": "Bearer wrong-token"
        }, json={"filename": "伪造资料.md", "content": "不应被处理"})
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 401)

    def test_write_api_fails_closed_without_server_secret(self):
        import main
        role_keys = ("XUANJIE_ADMIN_TOKEN", "XUANJIE_EDITOR_TOKEN", "XUANJIE_REVIEWER_TOKEN", "XUANJIE_READONLY_TOKEN")
        previous = {key: os.environ.pop(key, None) for key in role_keys}
        response = self.client.post("/api/v1/content/inspect", json={
            "filename": "未配置密钥.md", "content": "不应被处理"
        })
        self.assertEqual(response.status_code, 503)
        for key, value in previous.items():
            if value is not None:
                os.environ[key] = value

    def test_admin_auth_verification_endpoint(self):
        response = self.client.post("/api/auth/verify")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["authenticated"])
        self.assertEqual(response.json()["role"], "ADMIN")
        reviewer = self.client.post("/api/auth/verify", headers={"Authorization": f"Bearer {self.test_reviewer_token}"})
        self.assertEqual(reviewer.status_code, 200)
        self.assertEqual(reviewer.json()["role"], "REVIEWER")

    def test_admin_audit_log_records_write_attempts(self):
        success = self.client.post("/api/v1/content/inspect", json={
            "filename": "审计测试.md", "content": "这是测试内容"
        })
        denied = self.client.post("/api/v1/content/inspect", headers={"Authorization": ""}, json={
            "filename": "匿名测试.md", "content": "不得执行"
        })
        self.assertEqual(success.status_code, 200)
        self.assertEqual(denied.status_code, 401)
        audit = self.client.get("/api/admin/audit", headers={
            "Authorization": f"Bearer {self.test_admin_token}"
        })
        self.assertEqual(audit.status_code, 200)
        items = audit.json()["items"]
        self.assertGreaterEqual(len(items), 2)
        self.assertEqual(items[0]["actor"], "ANONYMOUS")
        self.assertEqual(items[0]["status_code"], 401)
        self.assertEqual(items[1]["actor"], "LEGACY:ADMIN")
        self.assertEqual(items[1]["status_code"], 200)
        self.assertTrue(success.headers.get("X-Request-ID"))

    def test_admin_audit_endpoint_requires_authentication(self):
        response = self.client.get("/api/admin/audit", headers={"Authorization": ""})
        self.assertEqual(response.status_code, 401)

    def test_duplicate_role_secrets_fail_closed(self):
        os.environ["XUANJIE_EDITOR_TOKEN"] = self.test_admin_token
        response = self.client.post("/api/auth/verify",
            headers={"Authorization": f"Bearer {self.test_admin_token}"})
        self.assertEqual(response.status_code, 401)

    def test_rbac_editor_reviewer_and_readonly_permissions(self):
        editor = self.client.post("/api/v1/content/inspect",
            headers={"Authorization": f"Bearer {self.test_editor_token}"},
            json={"filename": "编辑资料.md", "content": "编辑者可提交审核资料"})
        self.assertEqual(editor.status_code, 200)

        readonly = self.client.post("/api/v1/content/inspect",
            headers={"Authorization": f"Bearer {self.test_readonly_token}"},
            json={"filename": "只读资料.md", "content": "只读角色不得写入"})
        self.assertEqual(readonly.status_code, 403)

        reviewer_ingest = self.client.post("/api/v1/content/inspect",
            headers={"Authorization": f"Bearer {self.test_reviewer_token}"},
            json={"filename": "审核员越权.md", "content": "审核员不得导入"})
        self.assertEqual(reviewer_ingest.status_code, 403)

        record = self.client.post("/api/v1/content/ingest",
            json={"filename": "待审核记录.md", "content": "审核员处理的资料"})
        record_id = record.json()["id"]
        review = self.client.post(f"/api/v1/content/records/{record_id}/review",
            headers={"Authorization": f"Bearer {self.test_reviewer_token}"},
            json={"action": "MARK_STRUCTURED", "note": "角色权限测试"})
        self.assertEqual(review.status_code, 200)

        audit = self.client.get("/api/admin/audit",
            headers={"Authorization": f"Bearer {self.test_editor_token}"})
        self.assertEqual(audit.status_code, 403)

    def test_readonly_role_can_read_public_endpoints(self):
        response = self.client.get("/api/health",
            headers={"Authorization": f"Bearer {self.test_readonly_token}"})
        self.assertEqual(response.status_code, 200)

    def test_read_api_remains_public(self):
        response = self.client.get("/api/health", headers={"Authorization": ""})
        self.assertEqual(response.status_code, 200)

    def test_inspect_does_not_write_canon(self):
        response = self.client.post("/api/v1/content/inspect", json={
            "filename": "卷一.md", "content": "玄初少年"
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["canon_write_allowed"])
        self.assertEqual(body["lifecycle_status"], "REVIEW")
        self.assertEqual(len(body["sha256"]), 64)

    def test_invalid_evidence_rejected(self):
        response = self.client.post("/api/v1/content/inspect", json={
            "filename": "资料.md", "content": "文本", "evidence_status": "AUTO_CANON"
        })
        self.assertEqual(response.status_code, 422)

    def test_ingest_and_review_endpoints(self):
        response = self.client.post("/api/v1/content/ingest", json={
            "filename": "接口测试.md", "content": "资料原文", "source_reference": "自动化测试样本"
        })
        self.assertEqual(response.status_code, 200)
        record_id = response.json()["id"]
        self.assertFalse(response.json()["canon_write_allowed"])
        detail = self.client.get(f"/api/v1/content/records/{record_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["content"], "资料原文")
        reviewed = self.client.post(f"/api/v1/content/records/{record_id}/review", json={
            "action": "MARK_STRUCTURED", "note": "接口审核测试"
        })
        self.assertEqual(reviewed.status_code, 200)
        self.assertEqual(reviewed.json()["lifecycle_status"], "STRUCTURED")

    def test_batch_ingest_endpoint(self):
        response = self.client.post("/api/v1/content/ingest-batch", json={"items": [
            {"filename": "批次甲.md", "content": "同一内容"},
            {"filename": "批次乙.md", "content": "同一内容"},
        ]})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["atomic"])
        self.assertEqual(response.json()["items"][1]["lifecycle_status"], "DUPLICATE")
        self.assertFalse(response.json()["canon_write_allowed"])

    def test_canon_write_action_is_rejected(self):
        response = self.client.post("/api/v1/content/ingest", json={
            "filename": "保护测试.md", "content": "不得自动入正式档案"
        })
        record_id = response.json()["id"]
        rejected = self.client.post(f"/api/v1/content/records/{record_id}/review", json={
            "action": "WRITE_CANON"
        })
        self.assertEqual(rejected.status_code, 422)

    def test_world_entity_source_api(self):
        record = self.client.post("/api/v1/content/ingest", json={
            "filename": "角色来源.md", "content": "林玄出身于星海"
        }).json()
        entity_response = self.client.post("/api/v1/world/entities", json={
            "entity_type": "CHARACTER", "name": "林玄", "description": "主角"
        })
        self.assertEqual(entity_response.status_code, 200)
        entity = entity_response.json()
        linked = self.client.post(f"/api/v1/world/entities/{entity['id']}/sources", json={
            "record_id": record["id"], "relation": "SUPPORTS", "note": "人物来源证据"
        })
        self.assertEqual(linked.status_code, 200)
        detail = self.client.get(f"/api/v1/world/entities/{entity['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["sources"][0]["filename"], "角色来源.md")
        self.assertFalse(detail.json()["canon_write_allowed"])

    def test_entity_source_link_is_idempotent_and_missing_record_rejected(self):
        entity = self.client.post("/api/v1/world/entities", json={
            "entity_type": "LOCATION", "name": "星海边境"
        }).json()
        record = self.client.post("/api/v1/content/ingest", json={
            "filename": "边境资料.md", "content": "星海边境位于诸天长垣之外"
        }).json()
        path = f"/api/v1/world/entities/{entity['id']}/sources"
        payload = {"record_id": record["id"], "relation": "SUPPORTS", "note": "来源核验"}
        self.assertEqual(self.client.post(path, json=payload).status_code, 200)
        self.assertEqual(self.client.post(path, json=payload).status_code, 200)
        detail = self.client.get(f"/api/v1/world/entities/{entity['id']}").json()
        self.assertEqual(len(detail["sources"]), 1)
        missing = self.client.post(path, json={"record_id": "missing-record", "relation": "SUPPORTS"})
        self.assertEqual(missing.status_code, 404)

    def test_world_entity_rejects_invalid_type(self):
        response = self.client.post("/api/v1/world/entities", json={
            "entity_type": "UNKNOWN", "name": "未知对象"
        })
        self.assertEqual(response.status_code, 422)

    def test_content_search_and_stats_endpoints(self):
        self.client.post("/api/v1/content/ingest", json={
            "filename": "星海人物设定.md", "content": "人物资料", "source_reference": "第十五卷资料"
        })
        found = self.client.get("/api/v1/content/records", params={"keyword": "人物设定"})
        self.assertEqual(found.status_code, 200)
        self.assertEqual(len(found.json()["items"]), 1)
        stats = self.client.get("/api/v1/content/stats")
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.json()["records_total"], 1)
        self.assertFalse(stats.json()["canon_write_allowed"])

    def test_entity_relations_api(self):
        a = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"林玄"}).json()
        b = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"星海宗"}).json()
        response = self.client.post(f"/api/v1/world/entities/{a['id']}/relations", json={
            "target_entity_id": b["id"], "relation": "MEMBER_OF", "note": "人物与宗门关系"
        })
        self.assertEqual(response.status_code, 200)
        listed = self.client.get(f"/api/v1/world/entities/{a['id']}/relations")
        self.assertEqual(len(listed.json()["items"]), 1)
        self.assertFalse(listed.json()["canon_write_allowed"])

    def test_world_graph_api(self):
        a = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"林玄"}).json()
        b = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"星海宗"}).json()
        self.client.post(f"/api/v1/world/entities/{a['id']}/relations", json={
            "target_entity_id": b["id"], "relation": "MEMBER_OF"
        })
        graph = self.client.get("/api/v1/world/graph")
        self.assertEqual(graph.status_code, 200)
        self.assertEqual(graph.json()["node_count"], 2)
        self.assertEqual(graph.json()["edge_count"], 1)
        self.assertFalse(graph.json()["canon_write_allowed"])

    def test_event_timeline_api(self):
        event = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"诸天之战"}).json()
        place = self.client.post("/api/v1/world/entities", json={"entity_type":"LOCATION", "name":"诸天长垣"}).json()
        saved = self.client.put(f"/api/v1/world/events/{event['id']}/timeline", json={
            "event_date":"第九纪元", "date_precision":"ERA", "location_entity_id":place["id"]
        })
        self.assertEqual(saved.status_code, 200)
        timeline = self.client.get("/api/v1/world/events/timeline")
        self.assertEqual(timeline.status_code, 200)
        self.assertEqual(timeline.json()["items"][0]["location_name"], "诸天长垣")

    def test_world_era_registry_and_sorted_timeline_api(self):
        era2 = self.client.post("/api/v1/world/time/eras", json={
            "era_code": "ERA_2", "era_name": "第二纪元", "order_index": 2
        })
        era1 = self.client.post("/api/v1/world/time/eras", json={
            "era_code": "ERA_1", "era_name": "第一纪元", "order_index": 1
        })
        self.assertEqual(era1.status_code, 200)
        self.assertEqual(era2.status_code, 200)
        event2 = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"后期事件"}).json()
        event1 = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"早期事件"}).json()
        saved2 = self.client.put(f"/api/v1/world/events/{event2['id']}/timeline", json={
            "event_date":"第二纪元第3年", "date_precision":"YEAR", "era_code":"ERA_2", "year_in_era":3
        })
        saved1 = self.client.put(f"/api/v1/world/events/{event1['id']}/timeline", json={
            "event_date":"第一纪元第80年", "date_precision":"YEAR", "era_code":"ERA_1", "year_in_era":80
        })
        self.assertEqual(saved1.status_code, 200)
        timeline = self.client.get("/api/v1/world/events/timeline").json()["items"]
        self.assertEqual([item["name"] for item in timeline], ["早期事件", "后期事件"])

    def test_world_era_duplicate_order_rejected(self):
        payload = {"era_code":"ERA_A", "era_name":"甲纪元", "order_index":1}
        self.assertEqual(self.client.post("/api/v1/world/time/eras", json=payload).status_code, 200)
        duplicate = self.client.post("/api/v1/world/time/eras", json={
            "era_code":"ERA_B", "era_name":"乙纪元", "order_index":1
        })
        self.assertEqual(duplicate.status_code, 422)

    def test_event_participant_api(self):
        event = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"星海初战"}).json()
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"林玄"}).json()
        added = self.client.post(f"/api/v1/world/events/{event['id']}/participants", json={
            "participant_entity_id": character["id"], "role": "主导者", "note": "事件发起者"
        })
        self.assertEqual(added.status_code, 200)
        self.assertFalse(added.json()["canon_write_allowed"])
        listed = self.client.get(f"/api/v1/world/events/{event['id']}/participants")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["items"][0]["participant_name"], "林玄")

    def test_event_participant_rejects_invalid_role(self):
        event = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"测试战役"}).json()
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"测试人物"}).json()
        response = self.client.post(f"/api/v1/world/events/{event['id']}/participants", json={
            "participant_entity_id": character["id"], "role": "随便写"
        })
        self.assertEqual(response.status_code, 422)

    def test_character_specific_relationship_requires_characters(self):
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"甲"}).json()
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"乙宗"}).json()
        response = self.client.post(f"/api/v1/world/entities/{character['id']}/relations", json={
            "target_entity_id": faction["id"], "relation": "MASTER_OF"
        })
        self.assertEqual(response.status_code, 422)

    def test_manifest_endpoint(self):
        response = self.client.get("/api/v1/content/manifest-check")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["passed"])

    def test_base_dir_supports_local_and_docker_layouts(self):
        import main
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            local_project = root / "local-project"
            local_backend = local_project / "backend"
            local_backend.mkdir(parents=True)
            local_manifest = local_project / "data" / "v2.6" / "v2.6_migration_manifest.json"
            local_manifest.parent.mkdir(parents=True)
            local_manifest.write_text("{}", encoding="utf-8")
            self.assertEqual(main.resolve_base_dir(local_backend), local_project.resolve())

            docker_app = root / "app"
            docker_app.mkdir()
            docker_manifest = docker_app / "data" / "v2.6" / "v2.6_migration_manifest.json"
            docker_manifest.parent.mkdir(parents=True)
            docker_manifest.write_text("{}", encoding="utf-8")
            self.assertEqual(main.resolve_base_dir(docker_app), docker_app.resolve())

    def test_character_cultivation_and_affiliation_apis(self):
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"接口人物"}).json()
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"接口宗门"}).json()
        cultivation = self.client.post(f"/api/v1/world/characters/{character['id']}/cultivation", json={
            "realm":"化神", "substage":"中期", "detail":"稳定境界"
        })
        self.assertEqual(cultivation.status_code, 200)
        self.assertFalse(cultivation.json()["canon_write_allowed"])
        self.assertEqual(len(self.client.get(f"/api/v1/world/characters/{character['id']}/cultivation").json()["items"]), 1)
        affiliation = self.client.post(f"/api/v1/world/characters/{character['id']}/affiliations", json={
            "organization_entity_id":faction["id"], "role":"弟子"
        })
        self.assertEqual(affiliation.status_code, 200)
        self.assertEqual(len(self.client.get(f"/api/v1/world/characters/{character['id']}/affiliations").json()["items"]), 1)

    def test_character_cultivation_api_rejects_unapproved_realm(self):
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"非法境界测试"}).json()
        response = self.client.post(f"/api/v1/world/characters/{character['id']}/cultivation", json={"realm":"纪元主宰"})
        self.assertEqual(response.status_code, 422)


    def test_character_biography_timeline_combines_records(self):
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"生平汇总人物"}).json()
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"生平汇总宗门"}).json()
        event = self.client.post("/api/v1/world/entities", json={"entity_type":"EVENT", "name":"星海试炼"}).json()
        self.client.post("/api/v1/world/time/eras", json={"era_code":"BIO1", "era_name":"生平测试纪元", "order_index":1})
        self.client.post(f"/api/v1/world/characters/{character['id']}/cultivation", json={"realm":"筑基", "substage":"初期", "era_code":"BIO1", "year_in_era":2})
        self.client.post(f"/api/v1/world/characters/{character['id']}/affiliations", json={"organization_entity_id":faction['id'], "role":"弟子", "start_era_code":"BIO1", "start_year":1})
        self.client.post(f"/api/v1/world/events/{event['id']}/participants", json={"participant_entity_id":character['id'], "role":"参与者"})
        self.client.put(f"/api/v1/world/events/{event['id']}/timeline", json={"event_date":"生平测试纪元第3年", "date_precision":"YEAR", "era_code":"BIO1", "year_in_era":3})
        response = self.client.get(f"/api/v1/world/characters/{character['id']}/biography")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body['canon_write_allowed'])
        self.assertEqual(body['count'], 3)
        self.assertEqual([item['kind'] for item in body['items']], ['AFFILIATION', 'CULTIVATION', 'EVENT'])

    def test_character_biography_rejects_non_character(self):
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"非人物生平查询"}).json()
        response = self.client.get(f"/api/v1/world/characters/{faction['id']}/biography")
        self.assertEqual(response.status_code, 404)


    def test_faction_evolution_relations_accept_valid_direction(self):
        old = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"旧星海宗"}).json()
        new = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"新星海宗"}).json()
        response = self.client.post(f"/api/v1/world/entities/{new['id']}/relations", json={
            "target_entity_id": old["id"], "relation":"INHERITS_FROM", "note":"承接旧宗传承"
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["relation"], "INHERITS_FROM")
        self.assertFalse(response.json()["canon_write_allowed"])

    def test_faction_evolution_rejects_character_endpoint(self):
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"沿革宗门"}).json()
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"沿革人物"}).json()
        response = self.client.post(f"/api/v1/world/entities/{faction['id']}/relations", json={
            "target_entity_id": character["id"], "relation":"SPLIT_FROM"
        })
        self.assertEqual(response.status_code, 422)

    def test_founded_by_requires_faction_to_character_direction(self):
        faction = self.client.post("/api/v1/world/entities", json={"entity_type":"FACTION", "name":"创立宗门"}).json()
        character = self.client.post("/api/v1/world/entities", json={"entity_type":"CHARACTER", "name":"开山祖师"}).json()
        valid = self.client.post(f"/api/v1/world/entities/{faction['id']}/relations", json={
            "target_entity_id": character["id"], "relation":"FOUNDED_BY"
        })
        invalid = self.client.post(f"/api/v1/world/entities/{character['id']}/relations", json={
            "target_entity_id": faction["id"], "relation":"FOUNDED_BY"
        })
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(invalid.status_code, 422)


if __name__ == "__main__":
    unittest.main()
