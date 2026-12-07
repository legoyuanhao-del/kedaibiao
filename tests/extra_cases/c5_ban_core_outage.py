#!/usr/bin/env python3
"""C5：认证 Core 故障时封禁仍先落地的本地隔离验收。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


with tempfile.TemporaryDirectory(prefix="blih-c5-ban-outage-") as temp:
    os.environ["BLIH_DATA_DIR"] = temp
    # 不配置 Core：调用 revoke_all_sessions_for_user 会失败，正好覆盖故障分支。
    os.environ.pop("BLIH_SUPERTOKENS_CONNECTION_URI", None)
    from app.core.database import get_db, init_db
    from app.api.routes import _set_request_auth_unavailable, _set_request_user
    from app.api.prompts import toggle_ban_user
    from fastapi import Request
    from app.services.jobs import ensure_jobs_columns

    init_db()
    ensure_jobs_columns()
    with get_db() as db:
        db.execute("INSERT INTO users (id, role, credits) VALUES (1, 'admin', 0)")
        db.execute("INSERT INTO users (id, role, auth_user_id, credits) VALUES (2, 'user', 'core-user-2', 0)")
    from app.services.extension_authorizations import create_authorization, resolve_authorization
    permanent = create_authorization(2, "封禁回归", "permanent")["token"]
    assert resolve_authorization(permanent)
    _set_request_auth_unavailable(False)
    _set_request_user({"id": 1, "role": "admin"})
    os.environ["BLIH_TRUSTED_PROXY_PROOF"] = "isolated-proxy"
    with get_db() as db:
        db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,active,source_kind) VALUES('test-source',1,1,'stable-private-ip')")
    request = Request({"type": "http", "headers": [
        (b"x-blih-proxy-proof", b"isolated-proxy"),
        (b"x-blih-verified-source", b"test-source"),
    ]})
    result = toggle_ban_user(2, request)
    assert result["banned"] is True
    assert result["core_session_revoke_pending"] is True
    with get_db() as db:
        target = db.execute("SELECT banned FROM users WHERE id=2").fetchone()
        grant = db.execute("SELECT revoked_at FROM extension_authorizations WHERE user_id=2").fetchone()
        audit = db.execute("SELECT action FROM account_audit WHERE subject_user_id=2 ORDER BY id").fetchall()
    assert resolve_authorization(permanent) is None
    assert target["banned"] == 1
    assert grant["revoked_at"] is not None
    assert any(row["action"] == "core_session_revoke_pending" for row in audit)
    assert Path(temp, "app.db").exists()

print("[PASS] Core 故障时封禁、插件授权撤销与待重试审计先落地")
