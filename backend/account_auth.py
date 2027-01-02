"""独立账户、密码哈希与可撤销服务端会话。"""
from __future__ import annotations
import hashlib, hmac, json, re, secrets, sqlite3, time
from pathlib import Path
from contextlib import contextmanager
from mfa_security import (MFAConfigurationError, decrypt_totp_secret, encrypt_totp_secret, generate_recovery_codes, generate_totp_secret, hash_recovery_code, provisioning_uri, verify_recovery_code, verify_totp, matching_totp_step)

PBKDF2_ITERATIONS = 600_000
SESSION_TTL_SECONDS = 8 * 60 * 60
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 5
LOGIN_SOURCE_MAX_FAILURES = 30
USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{3,64}$")
ROLES = {"ADMIN", "EDITOR", "REVIEWER", "READ_ONLY"}

class AccountAuthStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS auth_accounts (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('ADMIN','EDITOR','REVIEWER','READ_ONLY')),
                enabled INTEGER NOT NULL DEFAULT 1,
                mfa_enabled INTEGER NOT NULL DEFAULT 0,
                mfa_secret_enc TEXT,
                mfa_pending_secret_enc TEXT,
                mfa_pending_created_at INTEGER,
                mfa_last_totp_step INTEGER,
                mfa_recovery_hashes TEXT NOT NULL DEFAULT '[]',
                created_at NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                session_id TEXT,
                account_id TEXT NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_account ON auth_sessions(account_id);
            CREATE TABLE IF NOT EXISTS auth_login_limits (
                limit_key TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK(scope IN ('identity','source')),
                window_started INTEGER NOT NULL, failures INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_login_limits_window ON auth_login_limits(window_started);
            """)
            account_columns = {row[1] for row in conn.execute("PRAGMA table_info(auth_accounts)")}
            for column, definition in (("mfa_enabled", "INTEGER NOT NULL DEFAULT 0"), ("mfa_secret_enc", "TEXT"), ("mfa_pending_secret_enc", "TEXT"), ("mfa_pending_created_at", "INTEGER"), ("mfa_last_totp_step", "INTEGER"), ("mfa_recovery_hashes", "TEXT NOT NULL DEFAULT '[]'")):
                if column not in account_columns:
                    conn.execute(f"ALTER TABLE auth_accounts ADD COLUMN {column} {definition}")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(auth_sessions)")}
            if "session_id" not in columns:
                conn.execute("ALTER TABLE auth_sessions ADD COLUMN session_id TEXT")
            conn.execute("DROP TABLE IF EXISTS auth_login_attempts")
            conn.execute("DELETE FROM auth_login_limits WHERE window_started < CAST(strftime('%s','now') AS INTEGER)-2592000")
            conn.execute("UPDATE auth_sessions SET session_id=substr(token_hash,1,32) WHERE session_id IS NULL OR session_id='' ")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_auth_sessions_session_id ON auth_sessions(session_id)")
            conn.execute("DELETE FROM auth_sessions WHERE (expires_at < CAST(strftime('%s','now') AS INTEGER)-2592000) OR (revoked_at IS NOT NULL AND revoked_at < CAST(strftime('%s','now') AS INTEGER)-2592000)")

    @staticmethod
    def _password_hash(password: str, salt: bytes | None = None) -> str:
        salt = salt or secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
        return f"pbkdf2_sha256\u0024{PBKDF2_ITERATIONS}\u0024{salt.hex()}\u0024{digest.hex()}"

    @staticmethod
    def _verify_password(password: str, encoded: str) -> bool:
        try:
            algorithm, iterations, salt_hex, digest_hex = encoded.split("\u0024", 3)
            if algorithm != "pbkdf2_sha256" or int(iterations) < 300_000: return False
            candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)).hex()
            return hmac.compare_digest(candidate, digest_hex)
        except (ValueError, TypeError):
            return False

    def count_accounts(self):
        with self._connect() as conn: return int(conn.execute("SELECT COUNT(*) FROM auth_accounts").fetchone()[0])

    def create_account(self, username: str, password: str, role: str):
        username, role = username.strip(), role.upper()
        if not USERNAME_PATTERN.fullmatch(username): raise ValueError("账户名须为3至64位字母、数字、点、下划线或连字符")
        if len(password) < 12 or len(password) > 256: raise ValueError("密码长度必须为12至256个字符")
        if role not in ROLES: raise ValueError("无效的账户角色")
        account_id = secrets.token_hex(16)
        try:
            with self._connect() as conn:
                conn.execute("INSERT INTO auth_accounts(id,username,password_hash,role) VALUES(?,?,?,?)",
                    (account_id, username, self._password_hash(password), role))
        except sqlite3.IntegrityError as exc: raise ValueError("账户名已存在") from exc
        return self.get_account(account_id)

    def create_initial_admin(self, username: str, password: str):
        username = username.strip()
        if not USERNAME_PATTERN.fullmatch(username):
            raise ValueError("账户名须为3至64位字母、数字、点、下划线或连字符")
        if len(password) < 12 or len(password) > 256:
            raise ValueError("密码长度必须为12至256个字符")
        account_id = secrets.token_hex(16)
        password_hash = self._password_hash(password)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT COUNT(*) FROM auth_accounts").fetchone()[0] != 0:
                raise ValueError("账户系统已初始化")
            conn.execute("INSERT INTO auth_accounts(id,username,password_hash,role) VALUES(?,?,?,'ADMIN')",
                (account_id, username, password_hash))
        return self.get_account(account_id)

    def get_account(self, account_id: str):
        with self._connect() as conn:
            row = conn.execute("SELECT id,username,role,enabled,created_at,updated_at FROM auth_accounts WHERE id=?", (account_id,)).fetchone()
        return dict(row) if row else None

    def list_accounts(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT id,username,role,enabled,created_at,updated_at FROM auth_accounts ORDER BY created_at,id").fetchall()
        return [dict(row) for row in rows]

    def update_account(self, account_id: str, role: str | None = None, enabled: bool | None = None):
        account = self.get_account(account_id)
        if not account: raise LookupError("账户不存在")
        next_role = role.upper() if role is not None else account["role"]
        if next_role not in ROLES: raise ValueError("无效的账户角色")
        next_enabled = account["enabled"] if enabled is None else int(enabled)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if account["role"] == "ADMIN" and (next_role != "ADMIN" or not next_enabled):
                admins = conn.execute("SELECT COUNT(*) FROM auth_accounts WHERE role='ADMIN' AND enabled=1").fetchone()[0]
                if admins <= 1: raise ValueError("不能禁用或降级最后一个启用的管理员")
            conn.execute("UPDATE auth_accounts SET role=?,enabled=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                (next_role, next_enabled, account_id))
            if not next_enabled or next_role != account["role"]:
                conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (int(time.time()), account_id))
        return self.get_account(account_id)

    @staticmethod
    def _rate_limit_keys(username: str, source_ip: str):
        normalized_username = username.strip().casefold()
        normalized_source = source_ip.strip()[:128] or 'unknown'
        identity_material = f'identity|{normalized_username}|{normalized_source}'.encode()
        source_material = f'source|{normalized_source}'.encode()
        return hashlib.sha256(identity_material).hexdigest(), hashlib.sha256(source_material).hexdigest()

    def _register_login_attempt(self, username: str, source_ip: str):
        identity_key, source_key = self._rate_limit_keys(username, source_ip)
        now = int(time.time())
        with self._connect() as conn:
            # 在同一 SQLite 写事务中检查并增加计数，避免并发请求绕过阈值。
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute('SELECT limit_key,scope,window_started,failures FROM auth_login_limits WHERE limit_key IN (?,?)', (identity_key, source_key)).fetchall()
            for row in rows:
                maximum = LOGIN_MAX_FAILURES if row['scope'] == 'identity' else LOGIN_SOURCE_MAX_FAILURES
                if now - row['window_started'] < LOGIN_WINDOW_SECONDS and row['failures'] >= maximum:
                    return True
            for key, scope in ((identity_key, 'identity'), (source_key, 'source')):
                row = next((item for item in rows if item['limit_key'] == key), None)
                if not row or now - row['window_started'] >= LOGIN_WINDOW_SECONDS:
                    conn.execute('INSERT OR REPLACE INTO auth_login_limits(limit_key,scope,window_started,failures) VALUES(?,?,?,1)', (key, scope, now))
                else:
                    conn.execute('UPDATE auth_login_limits SET failures=failures+1 WHERE limit_key=?', (key,))
        return False
    def _clear_login_failures(self, username: str, source_ip: str):
        identity_key, source_key = self._rate_limit_keys(username, source_ip)
        with self._connect() as conn:
            conn.execute('DELETE FROM auth_login_limits WHERE limit_key IN (?,?)', (identity_key, source_key))

    def login(self, username: str, password: str, source_ip: str = 'unknown', totp_code_value: str | None = None, recovery_code: str | None = None, encryption_key: str | None = None):
        username = username.strip()
        source_ip = source_ip.strip()[:128] or 'unknown'
        if self._register_login_attempt(username, source_ip):
            raise PermissionError('登录请求过多，请稍后重试')
        with self._connect() as conn:
            row = conn.execute('SELECT * FROM auth_accounts WHERE username=? COLLATE NOCASE', (username,)).fetchone()
        if not row or not row['enabled'] or not self._verify_password(password, row['password_hash'] if row else ''):
            raise PermissionError('账户名或密码错误')
        if row['mfa_enabled'] and not self.verify_login_factor(row['id'], totp_code_value, recovery_code, encryption_key):
            raise PermissionError('需要有效的动态验证码或一次性恢复码')
        self._clear_login_failures(username, source_ip)
        token = secrets.token_urlsafe(48)
        now = int(time.time())
        with self._connect() as conn:
            conn.execute('INSERT INTO auth_sessions(token_hash,session_id,account_id,created_at,expires_at) VALUES(?,?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), secrets.token_hex(16), row['id'], now, now+SESSION_TTL_SECONDS))
        return token, self.get_account(row['id']), now+SESSION_TTL_SECONDS

    def begin_mfa_enrollment(self, account_id: str, current_password: str, encryption_key: str):
        account = self.get_account(account_id)
        if not account:
            raise LookupError("账户不存在")
        with self._connect() as conn:
            row = conn.execute("SELECT mfa_enabled,password_hash FROM auth_accounts WHERE id=?", (account_id,)).fetchone()
            if not self._verify_password(current_password, row["password_hash"]):
                raise PermissionError("当前密码不正确")
            if row["mfa_enabled"]:
                raise ValueError("该账户已经启用双重验证")
        secret = generate_totp_secret()
        encrypted = encrypt_totp_secret(secret, encryption_key)
        with self._connect() as conn:
            conn.execute("UPDATE auth_accounts SET mfa_pending_secret_enc=?,mfa_pending_created_at=? WHERE id=? AND mfa_enabled=0",
                         (encrypted, int(time.time()), account_id))
        return {"secret": secret, "otpauth_uri": provisioning_uri(secret, account["username"])}

    def confirm_mfa_enrollment(self, account_id: str, code: str, encryption_key: str):
        with self._connect() as conn:
            row = conn.execute("SELECT mfa_pending_secret_enc,mfa_pending_created_at,mfa_enabled FROM auth_accounts WHERE id=?", (account_id,)).fetchone()
            if not row:
                raise LookupError("账户不存在")
            if row["mfa_enabled"]:
                raise ValueError("该账户已经启用双重验证")
            if not row["mfa_pending_secret_enc"]:
                raise ValueError("请先开始双重验证绑定")
            if not row["mfa_pending_created_at"] or int(time.time())-row["mfa_pending_created_at"] > 600:
                conn.execute("UPDATE auth_accounts SET mfa_pending_secret_enc=NULL,mfa_pending_created_at=NULL WHERE id=?", (account_id,))
                raise ValueError("双重验证绑定已超时，请重新开始")
            secret = decrypt_totp_secret(row["mfa_pending_secret_enc"], encryption_key)
            accepted_step = matching_totp_step(secret, code)
            if accepted_step is None:
                raise PermissionError("动态验证码不正确或已过期")
            recovery_codes = generate_recovery_codes()
            recovery_hashes = [hash_recovery_code(value) for value in recovery_codes]
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("""UPDATE auth_accounts SET mfa_enabled=1,mfa_secret_enc=?,
                mfa_pending_secret_enc=NULL,mfa_pending_created_at=NULL,mfa_last_totp_step=?,mfa_recovery_hashes=?,
                updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND mfa_enabled=0 AND mfa_pending_secret_enc=?""",
                (row["mfa_pending_secret_enc"], accepted_step, json.dumps(recovery_hashes), account_id, row["mfa_pending_secret_enc"]))
            if cur.rowcount != 1:
                raise ValueError("双重验证绑定状态已变化，请重新开始")
        return recovery_codes

    def mfa_status(self, account_id: str):
        with self._connect() as conn:
            row = conn.execute("SELECT mfa_enabled,mfa_recovery_hashes FROM auth_accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            raise LookupError("账户不存在")
        try:
            remaining = len(json.loads(row["mfa_recovery_hashes"] or "[]"))
        except (TypeError, ValueError):
            remaining = 0
        return {"enabled": bool(row["mfa_enabled"]), "recovery_codes_remaining": remaining}

    def verify_login_factor(self, account_id: str, totp_code_value: str | None,
                            recovery_code: str | None, encryption_key: str | None) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT mfa_enabled,mfa_secret_enc,mfa_recovery_hashes,mfa_last_totp_step FROM auth_accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
        if not row or not row["mfa_enabled"]:
            return bool(row)
        # 先尝试独立恢复码：即使加密密钥暂时不可用，用户仍可使用一次性恢复码登录并处理 MFA。
        if recovery_code:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute("SELECT mfa_recovery_hashes FROM auth_accounts WHERE id=? AND mfa_enabled=1 AND enabled=1", (account_id,)).fetchone()
                hashes = json.loads(current["mfa_recovery_hashes"] or "[]") if current else []
                for index, encoded in enumerate(hashes):
                    if verify_recovery_code(recovery_code, encoded):
                        hashes.pop(index)
                        conn.execute("UPDATE auth_accounts SET mfa_recovery_hashes=? WHERE id=?",
                                     (json.dumps(hashes), account_id))
                        return True
        if totp_code_value and row["mfa_secret_enc"]:
            secret = decrypt_totp_secret(row["mfa_secret_enc"], encryption_key)
            accepted_step = matching_totp_step(secret, totp_code_value)
            if accepted_step is not None:
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute("SELECT mfa_last_totp_step FROM auth_accounts WHERE id=? AND mfa_enabled=1 AND enabled=1", (account_id,)).fetchone()
                    last_step = current["mfa_last_totp_step"] if current else None
                    if current and (last_step is None or accepted_step > last_step):
                        conn.execute("UPDATE auth_accounts SET mfa_last_totp_step=? WHERE id=?", (accepted_step, account_id))
                        return True
        return False

    def disable_mfa(self, account_id: str, current_password: str, totp_code_value: str | None,
                    recovery_code: str | None, encryption_key: str | None):
        with self._connect() as conn:
            row = conn.execute("SELECT password_hash,mfa_enabled FROM auth_accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
        if not row or not self._verify_password(current_password, row["password_hash"]):
            raise PermissionError("当前密码不正确")
        if not row["mfa_enabled"]:
            raise ValueError("该账户尚未启用双重验证")
        if not self.verify_login_factor(account_id, totp_code_value, recovery_code, encryption_key):
            raise PermissionError("动态验证码或恢复码不正确")
        with self._connect() as conn:
            conn.execute("UPDATE auth_accounts SET mfa_enabled=0,mfa_secret_enc=NULL,mfa_pending_secret_enc=NULL,mfa_pending_created_at=NULL,mfa_last_totp_step=NULL,mfa_recovery_hashes='[]',updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (account_id,))
            conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (int(time.time()), account_id))

    def resolve_session(self, token: str):
        if not token: return None
        digest = hashlib.sha256(token.encode()).hexdigest(); now = int(time.time())
        with self._connect() as conn:
            row = conn.execute("""SELECT a.id,a.username,a.role,a.enabled,s.expires_at
                FROM auth_sessions s JOIN auth_accounts a ON a.id=s.account_id
                WHERE s.token_hash=? AND s.revoked_at IS NULL AND s.expires_at>? AND a.enabled=1""", (digest,now)).fetchone()
        return dict(row) if row else None


    def list_sessions(self, account_id: str):
        with self._connect() as conn:
            rows = conn.execute("SELECT session_id,created_at,expires_at,revoked_at FROM auth_sessions WHERE account_id=? ORDER BY created_at DESC LIMIT 100", (account_id,)).fetchall()
        return [dict(row) for row in rows]

    def revoke_session_by_id(self, account_id: str, session_id: str):
        with self._connect() as conn:
            cur = conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE account_id=? AND session_id=? AND revoked_at IS NULL",
                (int(time.time()), account_id, session_id))
        return cur.rowcount > 0

    def change_password(self, account_id: str, current_password: str, new_password: str):
        if len(new_password) < 12 or len(new_password) > 256:
            raise ValueError("新密码长度必须为12至256个字符")
        with self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM auth_accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
            if not row or not self._verify_password(current_password, row["password_hash"]):
                raise PermissionError("当前密码不正确")
            conn.execute("UPDATE auth_accounts SET password_hash=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                (self._password_hash(new_password), account_id))
            conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (int(time.time()), account_id))

    def admin_reset_password(self, account_id: str, new_password: str):
        if len(new_password) < 12 or len(new_password) > 256:
            raise ValueError("新密码长度必须为12至256个字符")
        with self._connect() as conn:
            cur = conn.execute("UPDATE auth_accounts SET password_hash=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                (self._password_hash(new_password), account_id))
            if cur.rowcount == 0:
                raise LookupError("账户不存在")
            conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (int(time.time()), account_id))

    def revoke_session(self, token: str):
        if not token: return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as conn:
            cursor = conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (int(time.time()),digest))
        return cursor.rowcount > 0
