from datetime import datetime, timezone
import hmac
import os
import uuid
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from account_auth import AccountAuthStore
from mfa_security import MFAConfigurationError
from world_event_engine import WorldEventStore, EventValidationError, EventConflictError, EventNotFoundError
from test_world_seed import seed_test_universe, get_test_universe
from spatial_coordinates import (
    CoordinateValidationError, convert_distance, describe_coordinate_system,
    scene_to_world, world_to_scene,
)
from spatial_hierarchy import (
    SpatialHierarchyError, compose_hierarchical_position, describe_spatial_hierarchy,
)
from world_time_control import WorldClockStore, WorldClockError
from spatial_frame_store import SpatialFrameStore, SpatialFrameError

from content_ingest import ContentStore, inspect_content, load_manifest, validate_manifest
from world_rule_registry import WorldRuleStore, RuleValidationError, RuleConflictError, RuleNotFoundError
from world_rule_dependencies import RuleDependencyStore, RuleDependencyError, RuleDependencyConflict

app = FastAPI(title="星海玄界服务接口", description="星海玄界数字宇宙应用后端服务", version="0.2.28")
cors_origins = [origin.strip() for origin in os.getenv(
    "XUANJIE_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",") if origin.strip()]
app.add_middleware(CORSMiddleware, allow_origins=cors_origins,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["Content-Type", "Authorization"])

def _configured_role_tokens():
    return {
        "ADMIN": os.getenv("XUANJIE_ADMIN_TOKEN", ""),
        "EDITOR": os.getenv("XUANJIE_EDITOR_TOKEN", ""),
        "REVIEWER": os.getenv("XUANJIE_REVIEWER_TOKEN", ""),
        "READ_ONLY": os.getenv("XUANJIE_READONLY_TOKEN", ""),
    }


def _resolve_legacy_role(supplied: str):
    # 首个独立管理员账户建立后，停用旧共享角色密钥，避免绕过账户身份与会话审计。
    if auth_store.count_accounts() > 0:
        return None
    return _resolve_token_role(supplied)


def _resolve_token_role(supplied: str):
    configured = _configured_role_tokens()
    valid = [(role, token) for role, token in configured.items() if len(token) >= 32]
    matches = [role for role, token in valid if hmac.compare_digest(supplied, token)]
    # 同一密钥不能同时代表多个角色；发生配置冲突时拒绝认证，避免权限意外提升。
    return matches[0] if len(matches) == 1 else None


def _role_can_write(role: str, method: str, path: str) -> bool:
    if role == "ADMIN":
        return True
    if role == "EDITOR":
        return not (path.startswith("/api/admin/") or path == "/api/auth/verify" or
                    (path.startswith("/api/v1/content/records/") and path.endswith("/review")))
    if role == "REVIEWER":
        return method == "POST" and path.startswith("/api/v1/content/records/") and path.endswith("/review")
    return False


@app.middleware("http")
async def protect_api_writes(request, call_next):
    """按角色保护 API 写入，并记录成功与拒绝的写入尝试。"""
    is_api_write = request.url.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}
    if not is_api_write or request.url.path == "/api/auth/login":
        return await call_next(request)

    request_id = uuid.uuid4().hex
    actor = "ANONYMOUS"
    configured = [token for token in _configured_role_tokens().values() if len(token) >= 32]
    authorization = request.headers.get("Authorization", "")
    scheme, _, supplied = authorization.partition(" ")
    account = auth_store.resolve_session(supplied) if scheme.lower() == "bearer" and supplied else None
    legacy_role = (_resolve_token_role(supplied) if request.url.path == "/api/auth/bootstrap" else _resolve_legacy_role(supplied)) if scheme.lower() == "bearer" and supplied else None
    role = account["role"] if account else legacy_role
    actor = f"ACCOUNT:{account['id']}" if account else (f"LEGACY:{legacy_role}" if legacy_role else "ANONYMOUS")
    if request.url.path == "/api/auth/bootstrap":
        if legacy_role != "ADMIN":
            response = JSONResponse(status_code=401, content={"detail": "首次初始化必须使用现有管理员引导密钥"})
        else:
            response = await call_next(request)
    elif role is None:
        if not configured and auth_store.count_accounts() == 0:
            response = JSONResponse(status_code=503, content={"detail": "尚未配置管理员引导密钥，账户系统无法初始化"})
        else:
            response = JSONResponse(status_code=401, content={"detail": "需要有效的身份认证凭据"})
    elif request.url.path in {"/api/auth/verify", "/api/auth/logout", "/api/auth/change-password", "/api/auth/mfa/setup", "/api/auth/mfa/confirm", "/api/auth/mfa/disable", "/api/auth/ws-ticket"} or (request.url.path.startswith("/api/auth/sessions/") and request.url.path.endswith("/revoke")):
        response = await call_next(request)
    elif not _role_can_write(role, request.method, request.url.path):
        response = JSONResponse(status_code=403, content={"detail": "当前账户角色无权执行此操作"})
    else:
        try:
            response = await call_next(request)
        except Exception:
            _record_system_audit(actor, request.method, request.url.path, 500, request_id)
            raise

    try:
        _record_system_audit(actor, request.method, request.url.path, response.status_code, request_id)
    except Exception:
        # 审计存储异常不能伪装成业务请求失败，避免客户端重试已成功的写入。
        pass
    response.headers["X-Request-ID"] = request_id
    return response

def resolve_base_dir(backend_dir: Path) -> Path:
    """兼容本机 backend/ 子目录与 Docker 中直接复制到 /app 的目录布局。"""
    backend_dir = backend_dir.resolve()
    project_dir = backend_dir.parent
    manifest = project_dir / "data" / "v2.6" / "v2.6_migration_manifest.json"
    return project_dir if manifest.is_file() else backend_dir


BASE_DIR = resolve_base_dir(Path(__file__).resolve().parent)
DB_PATH = Path(os.getenv("XUANJIE_CONTENT_DB", str(BASE_DIR / "data" / "content_archive.sqlite3")))
content_store = ContentStore(DB_PATH)
auth_store = AccountAuthStore(DB_PATH)
world_event_store = WorldEventStore(DB_PATH)
world_clock_store = WorldClockStore(DB_PATH)
spatial_frame_store = SpatialFrameStore(DB_PATH)
world_rule_store = WorldRuleStore(DB_PATH)
world_rule_dependency_store = RuleDependencyStore(DB_PATH)


class SimulationSocketHub:
    """按世界隔离的只读实时状态推送。"""

    def __init__(self):
        self.clients: dict[str, set[WebSocket]] = {}

    async def connect(self, world_id: str, websocket: WebSocket):
        await websocket.accept()
        self.clients.setdefault(world_id, set()).add(websocket)

    def disconnect(self, world_id: str, websocket: WebSocket):
        peers = self.clients.get(world_id)
        if peers is not None:
            peers.discard(websocket)
            if not peers:
                self.clients.pop(world_id, None)

    async def publish(self, world_id: str, message: dict):
        peers = tuple(self.clients.get(world_id, set()))
        if not peers:
            return
        for websocket in peers:
            try:
                await websocket.send_json(message)
            except Exception:
                self.disconnect(world_id, websocket)


simulation_socket_hub = SimulationSocketHub()


async def publish_entity_state(world_id: str, entity_id: str, tick: int | None = None,
                               event_id: str | None = None, message_type: str = "ENTITY_STATE_UPDATED"):
    state = world_event_store.get_entity_state(world_id, entity_id)
    await simulation_socket_hub.publish(world_id, {
        "message_version": 1,
        "message_id": uuid.uuid4().hex,
        "message_type": message_type,
        "world_id": world_id,
        "simulation_tick": tick,
        "entity_id": entity_id,
        "event_id": event_id,
        "state_version": state["state_version"],
        "payload": state,
    })


def _record_system_audit(actor: str, action: str, resource: str, status_code: int, request_id: str) -> None:
    """写入不包含请求正文、密钥或客户端地址的管理操作审计记录。"""
    with content_store._connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                resource TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT INTO system_audit_logs(actor,action,resource,status_code,request_id,created_at) VALUES(?,?,?,?,?,?)",
            (actor, action, resource, status_code, request_id, datetime.now(timezone.utc).isoformat()),
        )


def _require_admin_token(authorization: str) -> None:
    scheme, _, supplied = authorization.partition(" ")
    account = auth_store.resolve_session(supplied) if scheme.lower() == "bearer" and supplied else None
    role = account["role"] if account else (_resolve_legacy_role(supplied) if scheme.lower() == "bearer" else None)
    if role is None:
        raise HTTPException(status_code=401, detail="需要有效的管理员身份认证")
    if role != "ADMIN":
        raise HTTPException(status_code=403, detail="仅管理员可执行此操作")


@app.get("/api/admin/audit")
def list_admin_audit(limit: int = Query(default=100, ge=1, le=500),
                     authorization: str = Header(default="", alias="Authorization")):
    """仅管理员可查询系统写入操作审计记录。"""
    _require_admin_token(authorization)
    with content_store._connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                resource TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
        """)
        rows = conn.execute(
            "SELECT id,actor,action,resource,status_code,request_id,created_at "
            "FROM system_audit_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"items": [dict(row) for row in rows], "count": len(rows), "canon_write_allowed": False}

class SimulationConfig(BaseModel):
    mode: str = Field(default="hybrid", pattern="^(hybrid|real|fantasy)$")
    time_scale: float = Field(default=1.0, gt=0, le=100000)
    paused: bool = False

class SnapshotRestoreRequest(BaseModel):
    restore_key: str = Field(min_length=1, max_length=200)


class WorldClockConfigureRequest(BaseModel):
    paused: bool | None = None
    rate: float | None = Field(default=None, gt=0, le=100000)
    expected_version: int | None = Field(default=None, ge=1)


class WorldClockAdvanceRequest(BaseModel):
    seconds_per_tick: float = Field(default=1.0, gt=0, le=86400)
    expected_version: int | None = Field(default=None, ge=1)


class SpatialFrameRequest(BaseModel):
    parent_frame_id: str | None = Field(default=None, max_length=128)
    level: str = Field(min_length=1, max_length=32)
    unit: str = Field(default="m", min_length=1, max_length=8)
    position: dict
    orientation: dict = Field(default_factory=lambda: {"x": 0, "y": 0, "z": 0, "w": 1})
    entity_id: str | None = Field(default=None, max_length=128)
    source_reference: str = Field(default="", max_length=2048)


class SpatialRelativeBatchRequest(BaseModel):
    origin_frame_id: str = Field(min_length=1, max_length=128)
    frame_ids: list[str] = Field(min_length=1, max_length=500)


class WorldEventSubmitRequest(BaseModel):
    world_id: str = Field(min_length=1, max_length=128)
    entity_id: str = Field(min_length=1, max_length=128)
    event_type: str = Field(default="STATE_PATCH", pattern="^(STATE_PATCH|RESOURCE_DELTA)$")
    payload: dict
    idempotency_key: str = Field(min_length=1, max_length=200)
    expected_state_version: int | None = Field(default=None, ge=0)
    scheduled_tick: int = Field(default=0, ge=0)
    priority: int = Field(default=100, ge=0, le=1000)

class AccountBootstrapRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)

class AccountLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, min_length=6, max_length=6)
    recovery_code: str | None = Field(default=None, min_length=16, max_length=64)

class MFASetupRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)

class MFAConfirmRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6)

class MFADisableRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, min_length=6, max_length=6)
    recovery_code: str | None = Field(default=None, min_length=16, max_length=64)

class AccountCreateRequest(AccountBootstrapRequest):
    role: str = Field(default="READ_ONLY", pattern="^(ADMIN|EDITOR|REVIEWER|READ_ONLY)$")

class AccountUpdateRequest(BaseModel):
    role: str | None = Field(default=None, pattern="^(ADMIN|EDITOR|REVIEWER|READ_ONLY)$")
    enabled: bool | None = None

class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)

class PasswordResetRequest(BaseModel):
    new_password: str = Field(min_length=12, max_length=256)

def _bearer_value(authorization: str) -> str:
    scheme, _, supplied = authorization.partition(" ")
    return supplied if scheme.lower() == "bearer" else ""

@app.post("/api/auth/ws-ticket")
def issue_simulation_ws_ticket(authorization: str = Header(default="", alias="Authorization")):
    session_token = _bearer_value(authorization)
    account = auth_store.resolve_session(session_token)
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    ticket = __import__("secrets").token_urlsafe(32)
    ticket_hash = __import__("hashlib").sha256(ticket.encode()).hexdigest()
    session_hash = __import__("hashlib").sha256(session_token.encode()).hexdigest()
    expires_at = int(__import__("time").time()) + 60
    with auth_store._connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS websocket_tickets (
                ticket_hash TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                session_token_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                consumed_at INTEGER
            )
        """)
        conn.execute(
            "INSERT INTO websocket_tickets(ticket_hash,account_id,session_token_hash,expires_at) VALUES(?,?,?,?)",
            (ticket_hash, account["id"], session_hash, expires_at),
        )
    return {"ticket": ticket, "expires_in": 60, "one_time": True}


@app.websocket("/api/v1/simulation/stream")
async def simulation_stream(websocket: WebSocket, world_id: str, ticket: str):
    ticket_hash = __import__("hashlib").sha256(ticket.encode()).hexdigest()
    now = int(__import__("time").time())
    account = None
    with auth_store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS websocket_tickets (
                ticket_hash TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                session_token_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                consumed_at INTEGER
            )
        """)
        row = conn.execute("""
            SELECT t.account_id FROM websocket_tickets t
            JOIN auth_sessions s ON s.token_hash=t.session_token_hash
            JOIN auth_accounts a ON a.id=t.account_id
            WHERE t.ticket_hash=? AND t.expires_at>? AND t.consumed_at IS NULL
              AND s.revoked_at IS NULL AND s.expires_at>? AND a.enabled=1
        """, (ticket_hash, now, now)).fetchone()
        if row:
            conn.execute(
                "UPDATE websocket_tickets SET consumed_at=? WHERE ticket_hash=? AND consumed_at IS NULL",
                (now, ticket_hash),
            )
            account = row["account_id"]
    if not account or not world_id or len(world_id) > 128:
        await websocket.close(code=4401)
        return
    await simulation_socket_hub.connect(world_id, websocket)
    try:
        while True:
            message = await websocket.receive_text()
            if message == "PING":
                await websocket.send_json({"message_type": "PONG", "message_version": 1})
    except WebSocketDisconnect:
        simulation_socket_hub.disconnect(world_id, websocket)


@app.post("/api/auth/bootstrap")
def bootstrap_first_admin(request: AccountBootstrapRequest):
    try:
        account = auth_store.create_initial_admin(request.username, request.password)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"created": True, "account": account, "next_step": "请使用新账户名和密码登录"}

@app.post("/api/auth/login")
def login_account(request: AccountLoginRequest, http_request: Request):
    # Nginx 覆盖 X-Real-IP；Compose 后端仅绑定本机回环地址。
    source_ip = http_request.headers.get("x-real-ip") or (http_request.client.host if http_request.client else "unknown")
    try:
        token, account, expires_at = auth_store.login(request.username, request.password, source_ip, request.totp_code, request.recovery_code, os.getenv('XUANJIE_MFA_ENCRYPTION_KEY'))
    except MFAConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermissionError as exc:
        status = 429 if "过多" in str(exc) else 401
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"authenticated": True, "access_token": token, "token_type": "bearer",
            "expires_at": expires_at, "account": account}

@app.get("/api/auth/me")
def current_account(authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    return {"authenticated": True, "account": account, "expires_at": account["expires_at"]}

@app.post("/api/auth/logout")
def logout_account(authorization: str = Header(default="", alias="Authorization")):
    if not auth_store.revoke_session(_bearer_value(authorization)):
        raise HTTPException(status_code=401, detail="会话无效或已经退出")
    return {"logged_out": True}

@app.get("/api/auth/sessions")
def list_my_sessions(authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    current_digest = __import__("hashlib").sha256(_bearer_value(authorization).encode()).hexdigest()
    with auth_store._connect() as conn:
        current = conn.execute("SELECT session_id FROM auth_sessions WHERE token_hash=?", (current_digest,)).fetchone()
    return {"items": auth_store.list_sessions(account["id"]), "current_session_id": current["session_id"] if current else None}

@app.post("/api/auth/sessions/{session_id}/revoke")
def revoke_my_session(session_id: str, authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    if not auth_store.revoke_session_by_id(account["id"], session_id):
        raise HTTPException(status_code=404, detail="会话不存在或已经撤销")
    return {"revoked": True}

@app.post("/api/auth/change-password")
def change_my_password(request: PasswordChangeRequest, authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    try:
        auth_store.change_password(account["id"], request.current_password, request.new_password)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"changed": True, "sessions_revoked": True}


@app.get("/api/auth/mfa/status")
def my_mfa_status(authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    return auth_store.mfa_status(account["id"])

@app.post("/api/auth/mfa/setup")
def setup_my_mfa(request: MFASetupRequest, authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    try:
        return auth_store.begin_mfa_enrollment(account["id"], request.current_password, os.getenv("XUANJIE_MFA_ENCRYPTION_KEY"))
    except MFAConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@app.post("/api/auth/mfa/confirm")
def confirm_my_mfa(request: MFAConfirmRequest, authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    try:
        codes = auth_store.confirm_mfa_enrollment(account["id"], request.code, os.getenv("XUANJIE_MFA_ENCRYPTION_KEY"))
    except MFAConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"enabled": True, "recovery_codes": codes, "warning": "恢复码仅显示这一次，请立即保存到密码管理器或离线安全位置。"}

@app.post("/api/auth/mfa/disable")
def disable_my_mfa(request: MFADisableRequest, authorization: str = Header(default="", alias="Authorization")):
    account = auth_store.resolve_session(_bearer_value(authorization))
    if not account:
        raise HTTPException(status_code=401, detail="登录会话无效或已过期")
    try:
        auth_store.disable_mfa(account["id"], request.current_password, request.totp_code, request.recovery_code, os.getenv("XUANJIE_MFA_ENCRYPTION_KEY"))
    except MFAConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"disabled": True, "sessions_revoked": True}

@app.get("/api/admin/accounts")
def list_accounts(authorization: str = Header(default="", alias="Authorization")):
    _require_admin_token(authorization)
    return {"items": auth_store.list_accounts(), "count": auth_store.count_accounts()}

@app.post("/api/admin/accounts")
def create_account(request: AccountCreateRequest, authorization: str = Header(default="", alias="Authorization")):
    _require_admin_token(authorization)
    try:
        account = auth_store.create_account(request.username, request.password, request.role)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"created": True, "account": account}

@app.post("/api/admin/accounts/{account_id}/reset-password")
def reset_account_password(account_id: str, request: PasswordResetRequest,
                           authorization: str = Header(default="", alias="Authorization")):
    _require_admin_token(authorization)
    try:
        auth_store.admin_reset_password(account_id, request.new_password)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"reset": True, "sessions_revoked": True}

@app.patch("/api/admin/accounts/{account_id}")
def update_account(account_id: str, request: AccountUpdateRequest,
                   authorization: str = Header(default="", alias="Authorization")):
    _require_admin_token(authorization)
    try:
        account = auth_store.update_account(account_id, request.role, request.enabled)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"updated": True, "account": account}


@app.post("/api/auth/verify")
def verify_admin_authentication(authorization: str = Header(default="", alias="Authorization")):
    """验证角色凭据并返回最小角色信息。"""
    scheme, _, supplied = authorization.partition(" ")
    account = auth_store.resolve_session(supplied) if scheme.lower() == "bearer" and supplied else None
    role = account["role"] if account else (_resolve_legacy_role(supplied) if scheme.lower() == "bearer" else None)
    if role is None:
        raise HTTPException(status_code=401, detail="身份认证失败")
    return {"authenticated": True, "role": role, "account": account}

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "star-sea-xuanjie-api", "utc": datetime.now(timezone.utc).isoformat()}

@app.get("/api/v1/space/layers")
def get_layers():
    return {"items": [
        {"id":"U01","name":"尘微境"},{"id":"U02","name":"星壤境"},{"id":"U03","name":"星宫境"},
        {"id":"U04","name":"星簇境"},{"id":"U05","name":"道云境"},{"id":"U06","name":"星河境"},
        {"id":"U07","name":"万界境"},{"id":"U08","name":"神庭境"},{"id":"U09","name":"超星天域"},
        {"id":"U10","name":"诸天长垣"},{"id":"U11","name":"现世诸天"}
    ]}

@app.post("/api/v1/simulation/config")
def set_config(config: SimulationConfig):
    return {"accepted": True, "config": config.model_dump(), "note": "当前版本仅校验配置，尚未接入完整模拟引擎。"}

class ContentInspectRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(max_length=12 * 1024 * 1024)
    source_kind: str = Field(default="USER_PROVIDED", max_length=64)
    evidence_status: str = Field(default="P-PENDING", max_length=32)
    semantic_version: str = Field(default="1.0.0", max_length=32)

class ContentIngestRequest(ContentInspectRequest):
    source_reference: str = Field(default="", max_length=2048)

class ContentBatchIngestRequest(BaseModel):
    items: list[ContentIngestRequest] = Field(min_length=1, max_length=50)

class ContentReviewRequest(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=4000)

class WorldEntityRequest(BaseModel):
    entity_type: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=8000)

class EntitySourceRequest(BaseModel):
    record_id: str = Field(min_length=1, max_length=64)
    relation: str = Field(default="MENTIONS", max_length=40)
    note: str = Field(default="", max_length=2000)

class EntityRelationRequest(BaseModel):
    target_entity_id: str = Field(min_length=1, max_length=64)
    relation: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=2000)

class EventTimelineRequest(BaseModel):
    event_date: str = Field(min_length=1, max_length=120)
    date_precision: str = Field(default="UNKNOWN", max_length=20)
    location_entity_id: str = Field(default="", max_length=64)
    era_code: str = Field(default="", max_length=32)
    year_in_era: int | None = Field(default=None, ge=0, le=1_000_000_000)
    day_in_year: int | None = Field(default=None, ge=0, le=10_000_000)

class EventParticipantRequest(BaseModel):
    participant_entity_id: str = Field(min_length=1, max_length=64)
    role: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=2000)

class CharacterCultivationRequest(BaseModel):
    realm: str = Field(min_length=1, max_length=32)
    substage: str = Field(default="", max_length=80)
    detail: str = Field(default="", max_length=500)
    era_code: str = Field(default="", max_length=32)
    year_in_era: int | None = Field(default=None, ge=0, le=1_000_000_000)
    note: str = Field(default="", max_length=2000)
    source_record_id: str = Field(default="", max_length=64)

class CharacterAffiliationRequest(BaseModel):
    organization_entity_id: str = Field(min_length=1, max_length=64)
    role: str = Field(default="", max_length=120)
    start_era_code: str = Field(default="", max_length=32)
    start_year: int | None = Field(default=None, ge=0, le=1_000_000_000)
    end_era_code: str = Field(default="", max_length=32)
    end_year: int | None = Field(default=None, ge=0, le=1_000_000_000)
    note: str = Field(default="", max_length=2000)
    source_record_id: str = Field(default="", max_length=64)

class WorldEraRequest(BaseModel):
    era_code: str = Field(min_length=1, max_length=32)
    era_name: str = Field(min_length=1, max_length=120)
    order_index: int = Field(ge=0, le=1_000_000)
    description: str = Field(default="", max_length=4000)

@app.post("/api/v1/content/inspect")
def inspect_source(request: ContentInspectRequest):
    try:
        return inspect_content(request.filename, request.content, request.source_kind, request.evidence_status)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.post("/api/v1/content/ingest")
def ingest_source(request: ContentIngestRequest):
    try:
        return content_store.ingest(request.filename, request.content, request.source_kind,
                                    request.source_reference, request.evidence_status)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.post("/api/v1/content/ingest-batch")
def ingest_content_batch(request: ContentBatchIngestRequest):
    try:
        payload = [item.model_dump() for item in request.items]
        items = content_store.ingest_many(payload)
        return {"items": items, "count": len(items), "atomic": True,
                "canon_write_allowed": False,
                "message": "整批资料已保存至审核区；未写入正式世界档案。"}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.get("/api/v1/spatial/coordinate-system")
def get_spatial_coordinate_system():
    return describe_coordinate_system()


@app.post("/api/v1/spatial/convert-distance")
def convert_spatial_distance(payload: dict):
    try:
        return {
            "value": convert_distance(payload.get("value"), payload.get("from_unit"), payload.get("to_unit")),
            "from_unit": payload.get("from_unit"),
            "to_unit": payload.get("to_unit"),
        }
    except CoordinateValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/spatial/world-to-scene")
def convert_world_to_scene(payload: dict):
    try:
        return {
            "position": world_to_scene(
                payload.get("position", {}), payload.get("origin", {}),
                payload.get("scene_units_per_meter"),
            ),
            "coordinate_frame": "origin-relative-local",
        }
    except CoordinateValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/spatial/scene-to-world")
def convert_scene_to_world(payload: dict):
    try:
        return {
            "position": scene_to_world(
                payload.get("position", {}), payload.get("origin", {}),
                payload.get("scene_units_per_meter"),
            ),
            "coordinate_frame": "physical-world",
            "unit": "m",
        }
    except CoordinateValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/content/records")
def list_content_records(status: str | None = None, keyword: str | None = Query(default=None, max_length=120), limit: int = Query(default=50, ge=1, le=200)):
    return {"items": content_store.list_records(status, limit, keyword)}

@app.get("/api/v1/content/stats")
def get_content_stats():
    return content_store.content_stats()

@app.get("/api/v1/content/records/{record_id}")
def get_content_record(record_id: str):
    record = content_store.get_record(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="资料记录不存在")
    return record

@app.post("/api/v1/content/records/{record_id}/review")
def review_content_record(record_id: str, request: ContentReviewRequest):
    try:
        record = content_store.review(record_id, request.action, request.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not record:
        raise HTTPException(status_code=404, detail="资料记录不存在")
    return record

@app.get("/api/v1/content/manifest-check")
def check_content_manifest():
    manifest_path = BASE_DIR / "data" / "v2.6" / "v2.6_migration_manifest.json"
    if not manifest_path.exists():
        raise HTTPException(status_code=503, detail="迁移清单文件不存在")
    return validate_manifest(load_manifest(manifest_path))


@app.post("/api/v1/world/test-fixtures/{world_id}")
def create_test_world_fixture(
    world_id: str,
    authorization: str = Header(default="", alias="Authorization"),
):
    """仅管理员可生成隔离测试宇宙；不会写入正式设定档案。"""
    _require_admin_token(authorization)
    try:
        return seed_test_universe(world_id, content_store, world_event_store)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (RuntimeError, EventValidationError, EventConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/world/test-fixtures/{world_id}")
def read_test_world_fixture(world_id: str):
    try:
        return get_test_universe(world_id, content_store, world_event_store)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/world/entities")
def create_world_entity(request: WorldEntityRequest):
    try:
        return content_store.create_entity(request.entity_type, request.name, request.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.get("/api/v1/world/entities")
def list_world_entities(entity_type: str | None = None, limit: int = Query(default=100, ge=1, le=200)):
    return {"items": content_store.list_entities(entity_type, limit)}

@app.get("/api/v1/world/entities/{entity_id}")
def get_world_entity(entity_id: str):
    entity = content_store.get_entity(entity_id)
    if not entity:
        raise HTTPException(status_code=404, detail="世界实体不存在")
    return entity

@app.post("/api/v1/world/entities/{entity_id}/sources")
def link_world_entity_source(entity_id: str, request: EntitySourceRequest):
    try:
        return content_store.link_entity_source(entity_id, request.record_id, request.relation, request.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/world/entities/{entity_id}/relations")
def create_entity_relation(entity_id: str, request: EntityRelationRequest):
    try:
        return content_store.link_entities(entity_id, request.target_entity_id, request.relation, request.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/graph")
def get_world_graph(limit: int = Query(default=200, ge=1, le=500)):
    return content_store.list_world_graph(limit)

@app.get("/api/v1/world/entities/{entity_id}/relations")
def get_entity_relations(entity_id: str):
    try:
        return {"items": content_store.list_entity_relations(entity_id), "canon_write_allowed": False}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.post("/api/v1/world/time/eras")
def create_world_era(request: WorldEraRequest):
    try:
        return content_store.create_era(request.era_code, request.era_name, request.order_index,
                                        request.description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.get("/api/v1/world/time/eras")
def list_world_eras():
    return {"items": content_store.list_eras(), "canon_write_allowed": False}

@app.put("/api/v1/world/events/{entity_id}/timeline")
def set_event_timeline(entity_id: str, request: EventTimelineRequest):
    try:
        return content_store.set_event_date(entity_id, request.event_date, request.date_precision,
                                             request.location_entity_id, request.era_code,
                                             request.year_in_era, request.day_in_year)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/events/timeline")
def get_event_timeline():
    return {"items": content_store.list_event_timeline(), "canon_write_allowed": False}

@app.post("/api/v1/world/events/{event_entity_id}/participants")
def add_event_participant(event_entity_id: str, request: EventParticipantRequest):
    try:
        return content_store.add_event_participant(event_entity_id, request.participant_entity_id,
                                                   request.role, request.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/events/{event_entity_id}/participants")
def list_event_participants(event_entity_id: str):
    try:
        return {"items": content_store.list_event_participants(event_entity_id),
                "canon_write_allowed": False}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/characters/{character_entity_id}/biography")
def get_character_biography(character_entity_id: str):
    try:
        return content_store.get_character_biography_timeline(character_entity_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.post("/api/v1/world/characters/{character_entity_id}/cultivation")
def add_character_cultivation(character_entity_id: str, request: CharacterCultivationRequest):
    try:
        return content_store.add_cultivation_record(character_entity_id, request.realm, request.substage,
            request.detail, request.era_code, request.year_in_era, request.note, request.source_record_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/characters/{character_entity_id}/cultivation")
def list_character_cultivation(character_entity_id: str):
    try:
        return {"items": content_store.list_cultivation_history(character_entity_id), "canon_write_allowed": False}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.post("/api/v1/world/characters/{character_entity_id}/affiliations")
def add_character_affiliation(character_entity_id: str, request: CharacterAffiliationRequest):
    try:
        return content_store.add_character_affiliation(character_entity_id, request.organization_entity_id,
            request.role, request.start_era_code, request.start_year, request.end_era_code,
            request.end_year, request.note, request.source_record_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/world/characters/{character_entity_id}/affiliations")
def list_character_affiliations(character_entity_id: str):
    try:
        return {"items": content_store.list_character_affiliations(character_entity_id), "canon_write_allowed": False}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc



# 世界事件执行接口（V0.2.28）
@app.post("/api/v1/simulation/events")
def submit_world_event(request: WorldEventSubmitRequest):
    try:
        return world_event_store.submit_event(
            request.world_id, request.entity_id, request.event_type, request.payload,
            request.idempotency_key, request.expected_state_version,
            request.scheduled_tick, request.priority,
        )
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/simulation/worlds/{world_id}/ticks/{tick}/execute")
async def execute_simulation_tick(world_id: str, tick: int):
    try:
        result = world_event_store.run_tick(world_id, tick)
        for event in result["events"]:
            if event["status"] == "SUCCEEDED":
                await publish_entity_state(world_id, event["entity_id"], tick=tick, event_id=event["event_id"])
        return result
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/simulation/worlds/{world_id}/ticks/{tick}/snapshot")
def create_simulation_snapshot(world_id: str, tick: int):
    try:
        return world_event_store.create_snapshot(world_id, tick)
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/simulation/snapshots/{snapshot_id}")
def get_simulation_snapshot(snapshot_id: str):
    snapshot = world_event_store.get_snapshot(snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="模拟快照不存在")
    return snapshot


@app.get("/api/v1/simulation/snapshots/{snapshot_id}/diff")
def get_simulation_snapshot_diff(snapshot_id: str):
    result = world_event_store.get_snapshot_diff(snapshot_id)
    if result is None:
        raise HTTPException(status_code=404, detail="模拟快照不存在")
    return result


@app.get("/api/v1/simulation/worlds/{world_id}/timeline")
def get_simulation_timeline(
    world_id: str,
    entity_id: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=200, ge=1, le=500),
):
    try:
        return {
            "world_id": world_id,
            "entity_id": entity_id,
            "events": world_event_store.list_world_timeline(world_id, entity_id, limit),
            "read_only": True,
        }
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/simulation/worlds/{world_id}/entities/{entity_id}/replay")
def replay_simulation_entity_state(
    world_id: str,
    entity_id: str,
    state_version: int | None = Query(default=None, ge=0),
):
    try:
        return world_event_store.replay_entity_state(world_id, entity_id, state_version)
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/simulation/snapshots/{snapshot_id}/restore")
async def restore_simulation_snapshot(snapshot_id: str, request: SnapshotRestoreRequest):
    try:
        result = world_event_store.restore_snapshot(snapshot_id, request.restore_key)
        for item in result["restored_entities"]:
            await publish_entity_state(result["world_id"], item["entity_id"], tick=result["tick"], event_id=item["event_id"], message_type="ENTITY_STATE_RESTORED")
        return result
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EventNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/simulation/events/{event_id}")
def get_world_event(event_id: str):
    event = world_event_store.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="世界事件不存在")
    return event


@app.post("/api/v1/simulation/events/{event_id}/execute")
async def execute_world_event(event_id: str):
    try:
        result = world_event_store.execute_event(event_id)
        if result["status"] == "SUCCEEDED":
            await publish_entity_state(result["world_id"], result["entity_id"], event_id=event_id)
        return result
    except EventNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/simulation/events/{event_id}/cancel")
def cancel_world_event(event_id: str):
    try:
        return world_event_store.cancel_event(event_id)
    except EventNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/simulation/entities/{entity_id}/state")
def get_simulation_entity_state(entity_id: str, world_id: str = Query(min_length=1, max_length=128)):
    return world_event_store.get_entity_state(world_id, entity_id)


@app.get("/api/v1/simulation/entities/{entity_id}/state/versions")
def get_simulation_entity_state_versions(entity_id: str, world_id: str = Query(min_length=1, max_length=128)):
    return {"items": world_event_store.list_state_versions(world_id, entity_id)}
@app.get("/api/v1/spatial/hierarchy")
def get_spatial_hierarchy_contract():
    return describe_spatial_hierarchy()


@app.post("/api/v1/spatial/compose-hierarchy")
def compose_spatial_hierarchy(payload: dict):
    try:
        return compose_hierarchical_position(payload.get("frames"))
    except SpatialHierarchyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/simulation/worlds/{world_id}/clock")
def get_world_clock(world_id: str):
    try:
        return world_clock_store.get(world_id)
    except WorldClockError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.put("/api/v1/simulation/worlds/{world_id}/clock")
def configure_world_clock(world_id: str, request: WorldClockConfigureRequest):
    try:
        return world_clock_store.configure(
            world_id, paused=request.paused, rate=request.rate,
            expected_version=request.expected_version,
        )
    except WorldClockError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/simulation/worlds/{world_id}/clock/advance")
async def advance_world_clock(world_id: str, request: WorldClockAdvanceRequest):
    try:
        current = world_clock_store.get(world_id)
        if not current["paused"]:
            raise WorldClockError("自动运行状态下禁止手动推进；请先暂停世界时钟")
        if request.expected_version is not None and request.expected_version != current["version"]:
            raise WorldClockError("世界时钟版本冲突，请重新读取后再操作")
        next_tick = current["tick"] + 1
        simulation = world_event_store.run_tick(world_id, next_tick)
        updated = world_clock_store.advance_completed_tick(
            world_id, next_tick, request.seconds_per_tick, current["version"],
        )
        for event in simulation["events"]:
            if event["status"] == "SUCCEEDED":
                await publish_entity_state(world_id, event["entity_id"], tick=next_tick, event_id=event["event_id"])
        return {"clock": updated, "simulation": simulation, "audit_recorded": True}
    except EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (EventConflictError, WorldClockError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/simulation/worlds/{world_id}/clock/audit")
def get_world_clock_audit(world_id: str, limit: int = Query(default=100, ge=1, le=500)):
    try:
        return {"world_id": world_id, "items": world_clock_store.list_audit(world_id, limit), "read_only": True}
    except WorldClockError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.put("/api/v1/spatial/worlds/{world_id}/frames/{frame_id}")
def put_spatial_reference_frame(world_id: str, frame_id: str, request: SpatialFrameRequest):
    try:
        return spatial_frame_store.put_frame(
            world_id, frame_id, request.level, request.position, request.unit,
            request.parent_frame_id, request.entity_id, request.source_reference,
            request.orientation,
        )
    except SpatialFrameError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/spatial/worlds/{world_id}/frames")
def list_spatial_reference_frames(
    world_id: str,
    parent_frame_id: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    try:
        result = spatial_frame_store.list_frames_page(world_id, parent_frame_id, limit, offset)
        return {"world_id": world_id, **result}
    except SpatialFrameError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/spatial/worlds/{world_id}/frames/{frame_id}/subtree")
def get_spatial_reference_frame_subtree(
    world_id: str,
    frame_id: str,
    max_depth: int = Query(default=8, ge=0, le=8),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    try:
        return {
            "world_id": world_id,
            **spatial_frame_store.list_subtree_page(world_id, frame_id, max_depth, limit, offset),
        }
    except SpatialFrameError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/v1/spatial/worlds/{world_id}/frames/{frame_id}/tiles")
def query_spatial_child_tiles(
    world_id: str,
    frame_id: str,
    min_x: str = Query(..., min_length=1, max_length=100),
    max_x: str = Query(..., min_length=1, max_length=100),
    min_y: str = Query(..., min_length=1, max_length=100),
    max_y: str = Query(..., min_length=1, max_length=100),
    min_z: str = Query(..., min_length=1, max_length=100),
    max_z: str = Query(..., min_length=1, max_length=100),
    tile_size_m: str = Query(default="1000000", min_length=1, max_length=100),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    candidate_offset: int = Query(default=0, ge=0),
):
    try:
        return spatial_frame_store.query_child_tiles(
            world_id, frame_id,
            {"min_x": min_x, "max_x": max_x, "min_y": min_y,
             "max_y": max_y, "min_z": min_z, "max_z": max_z},
            tile_size_m, limit, offset, candidate_offset=candidate_offset,
        )
    except SpatialFrameError as exc:
        raise HTTPException(status_code=404 if "不存在" in str(exc) else 422, detail=str(exc)) from exc


@app.get("/api/v1/spatial/worlds/{world_id}/frames/{frame_id}/position")
def get_spatial_reference_frame_position(world_id: str, frame_id: str):
    try:
        return spatial_frame_store.compose_position(world_id, frame_id)
    except SpatialFrameError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@app.get("/api/v1/spatial/worlds/{world_id}/frames/{frame_id}/relative-position")
def get_spatial_relative_reference_frame_position(
    world_id: str,
    frame_id: str,
    origin_frame_id: str = Query(..., min_length=1, max_length=128),
):
    try:
        return spatial_frame_store.compose_relative_position(world_id, frame_id, origin_frame_id)
    except SpatialFrameError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/spatial/worlds/{world_id}/relative-positions")
def get_spatial_relative_reference_frame_positions(
    world_id: str, request: SpatialRelativeBatchRequest,
):
    try:
        return spatial_frame_store.compose_relative_positions(
            world_id, request.frame_ids, request.origin_frame_id,
        )
    except SpatialFrameError as exc:
        status = 404 if "不存在" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@app.get("/api/v1/spatial/schema")
def get_spatial_schema_status():
    return spatial_frame_store.schema_status()


class WorldRuleCreateRequest(BaseModel):
    rule_code: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    system: str = Field(pattern="^(REAL|XUANJIE|HYBRID)$")
    category: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=8000)
    priority: int = Field(default=100, ge=0, le=1000)
    scope: dict = Field(default_factory=dict)
    parameters: dict = Field(default_factory=dict)
    cost: dict = Field(default_factory=dict)
    effect: dict = Field(default_factory=dict)
    bridge: dict | None = None
    source_reference: str = Field(default="", max_length=2048)
    evidence_status: str = Field(default="P-PENDING", max_length=32)


class WorldRuleTransitionRequest(BaseModel):
    action: str = Field(pattern="^(SUBMIT|APPROVE|REJECT|PUBLISH|RETIRE)$")
    note: str = Field(default="", max_length=4000)


def _world_rule_actor(authorization: str) -> str:
    supplied = _bearer_value(authorization)
    account = auth_store.resolve_session(supplied) if supplied else None
    if account:
        return account["username"]
    role = _resolve_legacy_role(supplied) if supplied else None
    return f"LEGACY_{role}" if role else "UNKNOWN"


@app.post("/api/v1/world/rules")
def create_world_rule(
    request: WorldRuleCreateRequest,
    authorization: str = Header(default="", alias="Authorization"),
):
    try:
        item = world_rule_store.create_rule(request.model_dump(), actor=_world_rule_actor(authorization))
        return {**item, "canon_write_allowed": False,
                "message": "规则已进入草稿区；当前仅登记与校验，不会执行或写入正式世界档案。"}
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuleConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/world/rules")
def list_world_rules(
    system: str | None = Query(default=None, max_length=16),
    lifecycle_status: str | None = Query(default=None, max_length=16),
    category: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    try:
        return {**world_rule_store.list_rules(system, lifecycle_status, category, limit, offset),
                "canon_write_allowed": False}
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}")
def get_world_rule(rule_id: str):
    item = world_rule_store.get_rule(rule_id)
    if not item:
        raise HTTPException(status_code=404, detail="规则不存在")
    return {**item, "canon_write_allowed": False}


@app.get("/api/v1/world/rules/{rule_id}/conflicts")
def get_world_rule_conflicts(rule_id: str):
    try:
        return {"rule_id": rule_id, "items": world_rule_store.find_conflicts(rule_id),
                "canon_write_allowed": False,
                "note": "当前检测同体系、同类别、同作用范围、同优先级的精确冲突；不等同于完整语义冲突分析。"}
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}/audit")
def get_world_rule_audit(rule_id: str, limit: int = Query(default=100, ge=1, le=500)):
    try:
        return {"items": world_rule_store.audit_history(rule_id, limit), "canon_write_allowed": False}
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/world/rules/{rule_id}/transition")
def transition_world_rule(
    rule_id: str,
    request: WorldRuleTransitionRequest,
    authorization: str = Header(default="", alias="Authorization"),
):
    _require_admin_token(authorization)
    try:
        item = world_rule_store.transition(
            rule_id, request.action, actor=_world_rule_actor(authorization), note=request.note,
        )
        return {**item, "canon_write_allowed": False,
                "message": "规则审核状态已更新；本接口不执行规则，也不修改正式世界状态。"}
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuleConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class WorldRuleDependencyRequest(BaseModel):
    depends_on_rule_id: str = Field(min_length=1, max_length=128)
    min_version: int = Field(default=1, ge=1)
    max_version: int | None = Field(default=None, ge=1)


@app.post("/api/v1/world/rules/{rule_id}/dependencies")
def add_world_rule_dependency(
    rule_id: str,
    request: WorldRuleDependencyRequest,
    authorization: str = Header(default="", alias="Authorization"),
):
    _require_admin_token(authorization)
    try:
        return world_rule_dependency_store.add_dependency(
            rule_id, request.depends_on_rule_id, request.min_version, request.max_version,
        )
    except RuleDependencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuleDependencyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}/dependencies")
def list_world_rule_dependencies(rule_id: str):
    try:
        return world_rule_dependency_store.list_dependencies(rule_id)
    except RuleDependencyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}/dependency-resolution")
def resolve_world_rule_dependencies(
    rule_id: str,
    require_published: bool = Query(default=False),
):
    try:
        return world_rule_dependency_store.resolve(rule_id, require_published=require_published)
    except RuleDependencyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}/versions")
def list_world_rule_versions(rule_id: str, limit: int = Query(default=50, ge=1, le=200)):
    try:
        return {"rule_id": rule_id, "items": world_rule_store.list_published_versions(rule_id, limit),
                "immutable": True, "execution_implemented": False}
    except RuleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuleValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/world/rules/{rule_id}/versions/{semantic_version}")
def get_world_rule_version(rule_id: str, semantic_version: str):
    item = world_rule_store.get_published_version(rule_id, semantic_version)
    if not item:
        raise HTTPException(status_code=404, detail="指定语义版本的已发布快照不存在")
    return {**item, "execution_implemented": False}
