"""独立账户、密码哈希与可撤销服务端会话。"""
from __future__ import annotations
import hashlib, hmac, re, secrets, sqlite3, time
from pathlib import Path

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

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS auth_accounts (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('ADMIN','EDITOR','REVIEWER','READ_ONLY')),
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                session_id TEXT,
                account_id TEXT NOT NULL REFERENCES auth_accounts(id) ON DELETE CASCADE,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_account ON auth_sessions(account_id);
            CREATE TABLE IF NOT EXISTS auth_login_attempts (
                username_key TEXT PRIMARY KEY, window_started INTEGER NOT NULL, failures INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_login_limits (
                limit_key TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK(scope IN ('identity','source')),
                window_started INTEGER NOT NULL, failures INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_login_limits_window ON auth_login_limits(window_started);
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(auth_sessions)")}
            if "session_id" not in columns:
                conn.execute("ALTER TABLE auth_sessions ADD COLUMN session_id TEXT")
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

    def _rate_limited(self, username: str, source_ip: str):
        identity_key, source_key = self._rate_limit_keys(username, source_ip)
        now = int(time.time())
        with self._connect() as conn:
            rows = conn.execute('SELECT scope,window_started,failures FROM auth_login_limits WHERE limit_key IN (?,?)', (identity_key, source_key)).fetchall()
        for row in rows:
            maximum = LOGIN_MAX_FAILURES if row['scope'] == 'identity' else LOGIN_SOURCE_MAX_FAILURES
            if now - row['window_started'] < LOGIN_WINDOW_SECONDS and row['failures'] >= maximum:
                return True
        return False

    def _record_login_failure(self, username: str, source_ip: str):
        identity_key, source_key = self._rate_limit_keys(username, source_ip)
        now = int(time.time())
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            for key, scope in ((identity_key, 'identity'), (source_key, 'source')):
                row = conn.execute('SELECT window_started,failures FROM auth_login_limits WHERE limit_key=?', (key,)).fetchone()
                if not row or now - row['window_started'] >= LOGIN_WINDOW_SECONDS:
                    conn.execute('INSERT OR REPLACE INTO auth_login_limits(limit_key,scope,window_started,failures) VALUES(?,?,?,1)', (key, scope, now))
                else:
                    conn.execute('UPDATE auth_login_limits SET failures=failures+1 WHERE limit_key=?', (key,))

    def _clear_login_failures(self, username: str, source_ip: str):
        identity_key, source_key = self._rate_limit_keys(username, source_ip)
        with self._connect() as conn:
            conn.execute('DELETE FROM auth_login_limits WHERE limit_key IN (?,?)', (identity_key, source_key))

    def login(self, username: str, password: str, source_ip: str = 'unknown'):
        username = username.strip()
        source_ip = source_ip.strip()[:128] or 'unknown'
        if self._rate_limited(username, source_ip):
            raise PermissionError('登录请求过多，请稍后重试')
        with self._connect() as conn:
            row = conn.execute('SELECT * FROM auth_accounts WHERE username=? COLLATE NOCASE', (username,)).fetchone()
        if not row or not row['enabled'] or not self._verify_password(password, row['password_hash'] if row else ''):
            self._record_login_failure(username, source_ip)
            raise PermissionError('账户名或密码错误')
        self._clear_login_failures(username, source_ip)
        token = secrets.token_urlsafe(48)
        now = int(time.time())
        with self._connect() as conn:
            conn.execute('INSERT INTO auth_sessions(token_hash,session_id,account_id,created_at,expires_at) VALUES(?,?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), secrets.token_hex(16), row['id'], now, now+SESSION_TTL_SECONDS))
        return token, self.get_account(row['id']), now+SESSION_TTL_SECONDS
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
