"""插件独立授权。只在网站明确同意后增加限于全文、专题的申请权限。"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone

from app.core.database import get_db

TOKEN_PREFIX = "blih_ext_"
DEFAULT_TTL_DAYS = 30
NEVER_EXPIRES_SENTINEL = "9999-12-31 23:59:59"
SCOPES = frozenset({"extension:read", "extension:write"})
PANEL_SCOPE = "extension:analysis"
PANEL_ROUTE = re.compile(r"/api/videos/BV[A-Za-z0-9]{10}/panel-analysis/(quote|status|confirm)")
VIDEO_RESULT_PATH = re.compile(r"^/api/videos/([A-Za-z0-9_:.-]+)/(user-analyses|prompt-results)$")
CURRENT_PATH = "/api/me/extension-authorizations/current"


def ensure_schema(conn) -> None:
    """旧库只补这两个必要表；不迁移用户、会话、邮箱或账本。"""
    conn.executescript("""
      CREATE TABLE IF NOT EXISTS extension_authorizations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
        token_hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL, scopes_json TEXT NOT NULL,
        expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id)
      );
      CREATE TABLE IF NOT EXISTS account_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, actor_user_id INTEGER,
        subject_user_id INTEGER, detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
      );
      CREATE INDEX IF NOT EXISTS idx_extension_authorizations_user ON extension_authorizations(user_id);
    """)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def audit(conn, action: str, user_id: int, detail: dict) -> None:
    # 从不将凭据明文或哈希写进日志/审计正文。
    conn.execute("INSERT INTO account_audit(action,actor_user_id,subject_user_id,detail_json) VALUES(?,?,?,?)",
                 (action, user_id, user_id, json.dumps(detail, ensure_ascii=False)))


def is_never_expires(expires_at: str) -> bool:
    return expires_at == NEVER_EXPIRES_SENTINEL


def expiry_fields(expires_at: str) -> dict:
    permanent = is_never_expires(expires_at)
    return {"expires_at": utc_iso(expires_at), "never_expires": permanent,
            "ttl_mode": "permanent" if permanent else "30d"}


def create_authorization(user_id: int, label: str, ttl_mode: str = "30d", *, allow_analysis: bool = False) -> dict:
    if ttl_mode not in ("30d", "permanent"):
        raise ValueError("插件连接有效期无效")
    if not isinstance(allow_analysis, bool):
        raise ValueError("请明确选择是否允许插件发起积分分析")
    scopes = sorted(SCOPES | {PANEL_SCOPE} if allow_analysis else SCOPES)
    permanent = ttl_mode == "permanent"
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    with get_db() as db:
        row = db.execute("""
            INSERT INTO extension_authorizations(user_id, token_hash, label, scopes_json, expires_at)
            VALUES (?, ?, ?, ?, COALESCE(?, datetime('now', ?)))
            RETURNING id, expires_at
        """, (user_id, token_hash(token), label, json.dumps(scopes),
              NEVER_EXPIRES_SENTINEL if permanent else None, f"+{DEFAULT_TTL_DAYS} days")).fetchone()
        audit(db, "extension_authorization_created", user_id, {"grant_id": row["id"], "ttl_mode": ttl_mode, "allow_analysis": allow_analysis})
    return {"id": row["id"], "token": token, **expiry_fields(row["expires_at"]),
            "expires_in_seconds": None if permanent else DEFAULT_TTL_DAYS * 86400,
            "scopes": scopes, "warning": "授权仅限当前插件使用，请勿转发。"}


def list_authorizations(user_id: int) -> list[dict]:
    with get_db() as db:
        rows = db.execute("""
            SELECT id, label, created_at, expires_at, scopes_json FROM extension_authorizations
            WHERE user_id=? AND revoked_at IS NULL AND expires_at>CURRENT_TIMESTAMP
            ORDER BY id DESC
        """, (user_id,)).fetchall()
    return [{"id": row["id"], "label": row["label"], "created_at": utc_iso(row["created_at"]),
             **expiry_fields(row["expires_at"]), "scopes": json.loads(row["scopes_json"])} for row in rows]


def utc_iso(value: str) -> str:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def resolve_authorization(token: str) -> dict | None:
    if not token.startswith(TOKEN_PREFIX):
        return None
    with get_db() as db:
        grant = db.execute("""SELECT u.*, e.id AS extension_grant_id, e.expires_at AS extension_expires_at, e.scopes_json
          FROM extension_authorizations e JOIN users u ON u.id=e.user_id
          WHERE e.token_hash=? AND e.revoked_at IS NULL AND e.expires_at>CURRENT_TIMESTAMP AND u.banned=0""", (token_hash(token),)).fetchone()
    from .public_account_mode import permits_identity
    if not grant or not permits_identity(grant.get("phone_identity_hash")):
        return None
    if grant.get("phone_masked"):
        from .phone_identity import sessions_enabled

        if not sessions_enabled():
            return None
    grant = dict(grant)
    try:
        scopes = json.loads(grant.get("scopes_json") or "[]")
        if not isinstance(scopes, list) or not scopes or any(not isinstance(s, str) or s not in SCOPES | {PANEL_SCOPE} for s in scopes) or len(set(scopes)) != len(scopes):
            return None
        if PANEL_SCOPE in scopes and not SCOPES.issubset(scopes):
            return None
        grant["extension_authorization"] = {"kind": "extension", **expiry_fields(grant["extension_expires_at"]), "scopes": scopes}
    except (ValueError, TypeError):
        return None
    return grant


def revoke_all(user_id: int) -> int:
    with get_db() as db:
        count = db.execute("UPDATE extension_authorizations SET revoked_at=CURRENT_TIMESTAMP WHERE user_id=? AND revoked_at IS NULL", (user_id,)).rowcount
        audit(db, "extension_authorizations_revoked", user_id, {"count": count})
    return count


def revoke_current(user_id: int, grant_id: int) -> int:
    with get_db() as db:
        row = db.execute("""
            UPDATE extension_authorizations SET revoked_at=CURRENT_TIMESTAMP
            WHERE user_id=? AND id=? AND revoked_at IS NULL RETURNING expires_at
        """, (user_id, str(grant_id))).fetchone()
        detail = {"grant_id": grant_id, "revoked": int(row is not None)}
        if row:
            detail["ttl_mode"] = expiry_fields(row["expires_at"])["ttl_mode"]
        audit(db, "extension_authorization_disconnected", user_id, detail)
    return int(row is not None)


def scope_for_request(method: str, path: str) -> str | None:
    panel = PANEL_ROUTE.fullmatch(path)
    if panel and method.upper() == ("POST" if panel[1] == "confirm" else "GET"):
        return PANEL_SCOPE
    if method.upper() == "GET":
        if path in {"/api/me", "/api/health", "/api/bilibili/subtitle", "/api/bilibili/conclusion", "/api/videos/parts-status", "/api/creators"}:
            return "extension:read"
        if re.fullmatch(r"/api/videos/by-bvid/[^/]+(?:/(?:status|detail))?", path) or VIDEO_RESULT_PATH.fullmatch(path):
            return "extension:read"
    if method.upper() == "POST" and path == "/api/videos/capture":
        return "extension:write"
    if method.upper() == "DELETE" and path == CURRENT_PATH:
        return "extension:read"
    return None
