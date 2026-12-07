"""一期管理员账号封禁与会话撤销；用户提示词市场已独立归档。"""
import json
from fastapi import APIRouter, HTTPException, Request
from app.core.database import get_db
from app.services.jobs import cancel_queued_jobs_for_user
from app.api.shared import _require_admin
router = APIRouter(prefix="/api")

@router.post("/admin/users/{user_id}/ban")
def toggle_ban_user(user_id: int, request: Request):
    """封禁/解封用户"""
    admin = _require_admin()
    from app.services.mature_auth import require_private_proxy_owner
    require_private_proxy_owner(request, admin)
    user = admin
    with get_db() as db:
        row = db.execute("SELECT banned, role FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="user not found")
        if row.get("role") == "admin":
            raise HTTPException(status_code=409, detail="唯一管理员不能被封禁")
        new_val = 0 if row["banned"] else 1
        db.execute("UPDATE users SET banned = ? WHERE id = ?", (new_val, user_id))
        # 封禁立刻删除 session；_current_user() 还会做最终 banned 复核，防止
        # 并发请求正好已通过中间件时借旧 token 继续走。
        if new_val:
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    if new_val:
        # Core 会话和插件有限授权是两套存储，不能只删已淘汰的旧 sessions 表。
        from app.services.mature_auth import revoke_extension_authorizations_for_business_user
        revoke_extension_authorizations_for_business_user(user_id, action="ban_revoke_extension")
        with get_db() as db:
            auth_row = db.execute("SELECT auth_user_id FROM users WHERE id=?", (user_id,)).fetchone()
        if auth_row and auth_row.get("auth_user_id"):
            import asyncio
            from supertokens_python.recipe.session.asyncio import revoke_all_sessions_for_user
            try:
                asyncio.run(revoke_all_sessions_for_user(str(auth_row["auth_user_id"])))
            except Exception as exc:
                # Core 故障绝不能回滚已落地的封禁、插件码撤销或队列取消；业务层的
                # banned 复核仍会拒绝旧会话。留下可重试的审计事件，接口也明确告知
                # 调用方 Core 撤销尚待补做，不能谎称“全部会话已撤销”。
                with get_db() as db:
                    db.execute(
                        "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) VALUES (?, ?, ?, ?)",
                        ("core_session_revoke_pending", int(user["id"]), user_id,
                         json.dumps({"reason": str(exc)[:300], "retry": "管理员恢复 Core 后调用受控会话撤销重试接口"}, ensure_ascii=False)),
                    )
                core_revoke_pending = True
            else:
                core_revoke_pending = False
        else:
            core_revoke_pending = False
    else:
        core_revoke_pending = False
    cancelled = cancel_queued_jobs_for_user(user_id) if new_val else 0
    return {
        "id": user_id,
        "banned": bool(new_val),
        "cancelled_queued_jobs": cancelled,
        "core_session_revoke_pending": core_revoke_pending,
    }

@router.post("/admin/users/{user_id}/retry-core-session-revoke")
def retry_core_session_revoke(user_id: int, request: Request):
    """只为已封禁账号补做 Core 会话撤销，绝不能借重试把账号切回解封。

    Core 短暂不可用时，封禁、插件码撤销和队列取消必须先在业务库完成；这个
    受信管理员入口只补偿那一步外部会话撤销。每次结果都入审计，供恢复后追踪。
    """
    admin = _require_admin()
    from app.services.mature_auth import require_private_proxy_owner
    require_private_proxy_owner(request, admin)
    with get_db() as db:
        subject = db.execute("SELECT id, auth_user_id, banned FROM users WHERE id=?", (user_id,)).fetchone()
    if not subject:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not bool(subject.get("banned")):
        raise HTTPException(status_code=409, detail="只能为仍处于封禁状态的账号重试会话撤销")
    auth_user_id = str(subject.get("auth_user_id") or "").strip()
    if not auth_user_id:
        raise HTTPException(status_code=409, detail="该账号没有可撤销的 Core 身份")
    import asyncio
    from supertokens_python.recipe.session.asyncio import revoke_all_sessions_for_user
    try:
        asyncio.run(revoke_all_sessions_for_user(auth_user_id))
    except Exception as exc:
        with get_db() as db:
            db.execute(
                "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) VALUES (?, ?, ?, ?)",
                ("core_session_revoke_retry_failed", int(admin["id"]), user_id,
                 json.dumps({"reason": str(exc)[:300], "retry": "Core 恢复后可再次调用本受控重试接口"}, ensure_ascii=False)),
            )
        return {"id": user_id, "banned": True, "core_session_revoke_pending": True}
    with get_db() as db:
        db.execute(
            "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) VALUES (?, ?, ?, ?)",
            ("core_session_revoke_retried", int(admin["id"]), user_id,
             json.dumps({"result": "success"}, ensure_ascii=False)),
        )
    return {"id": user_id, "banned": True, "core_session_revoke_pending": False}
