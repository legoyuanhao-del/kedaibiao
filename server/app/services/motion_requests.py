"""读者动画申请：复用受限制作通道和正式积分账本，不启动模型。"""
from __future__ import annotations
import json
import hashlib
import os
import time
import uuid
from fastapi import HTTPException
from app.core.database import get_db
from app.services import motion_tasks as tasks
from app.services.account_identity import identity_verified
from app.services.credit_ledger import LedgerError, available_credits, price_quote, reserve_hold, settle_hold, release_hold

TERMINAL = {"failed", "cancelled", "rejected", "superseded"}
REUSABLE = {"queued", "retry_wait", "leased", "producing", "produced", "uploaded", "validating", "execution_unknown", "integrated"}

def billing_key(task_id):
    return "motion:" + task_id

def apply_terminal(db, task, status, reason=None):
    """与发布/终止共用事务；老的管理员免费制作任务没有预占，照常工作。"""
    if not dict(task).get("create_key", "").startswith("motion:"):
        return
    key = billing_key(task["id"])
    hold = db.execute("SELECT status FROM ledger_holds WHERE billing_key=?", (key,)).fetchone()
    if not hold or hold["status"] != "reserved":
        return
    if status == "integrated":
        settle_hold(db, billing_key=key, note="重点逻辑动画验收发布")
    elif status in TERMINAL:
        release_hold(db, billing_key=key, reason="动画未交付：" + str(reason or status))

def _quote(video):
    try:
        return price_quote("MOTION", video["duration"])
    except LedgerError as exc:
        return {"configured": False, "reason": str(exc)}

def _history(db, video_id, user_id, current_binding=None):
    """来源换版后，申请人仍能追溯自己旧任务及预占，绝不冒充当前版本。"""
    if not user_id:
        return []
    rows = db.execute("SELECT t.*,h.status AS billing_status,h.amount AS billing_amount,h.settled_amount,h.released_amount FROM motion_tasks t JOIN ledger_holds h ON h.billing_key='motion:'||t.id WHERE t.video_id=? AND h.user_id=? ORDER BY t.created_at DESC,t.id DESC LIMIT 20", (video_id,user_id)).fetchall()
    return [{"task": tasks.receipt_row(row, db), "binding": json.loads(row["binding_json"]), "status": row["status"], "billing": {"status": row["billing_status"], "amount": row["billing_amount"], "settledAmount": row["settled_amount"], "releasedAmount": row["released_amount"]}} for row in rows if row["binding_json"] != current_binding]

def public_agent_available(db):
    agent_id = os.environ.get("BLIH_MOTION_AGENT_ID", "")
    return bool(agent_id and db.execute(
        "SELECT id FROM motion_agents WHERE id=? AND enabled=1 AND expires_at>?", (agent_id, time.time())
    ).fetchone())


def _state(db, video_id, user_id=None):
    # freeze 使用与成品可见性相同的公开来源门禁，同时校验专题和有效结构组件。
    try:
        package = tasks.freeze(db, video_id)
    except HTTPException as exc:
        return {"videoId": video_id, "binding": None, "status": "unavailable", "task": None,
                "quote": None, "canApply": False, "reason": "当前没有可制作的正式专题或有效结构组件", "billing": None, "previousRequests": _history(db, video_id, user_id)}
    from app.services.static_motion_registry import inspect_static_motions
    static_check = inspect_static_motions(video_id, package['binding'])
    static_motions = static_check['items']
    binding = tasks.encoded(package["binding"])
    row = db.execute("SELECT * FROM motion_tasks WHERE video_id=? AND binding_json=? AND mode='manual' ORDER BY CASE WHEN status='integrated' THEN 0 WHEN status IN ('queued','retry_wait','leased','producing','produced','uploaded','validating','execution_unknown') THEN 1 ELSE 2 END,created_at DESC,id DESC LIMIT 1", (video_id, binding)).fetchone()
    state = "not_requested"
    if row:
        if row["status"] == "integrated": state = "playable"
        elif row["status"] in ("produced", "uploaded", "validating"): state = "awaiting_review"
        elif row["status"] in ("leased", "producing", "execution_unknown"): state = "producing"
        elif row["status"] in ("queued", "retry_wait"): state = "queued"
        else: state = "failed"
    if static_motions:
        state = "playable"
    video = db.execute("SELECT duration FROM videos WHERE id=?", (video_id,)).fetchone()
    quote = _quote(video)
    reusable = bool(static_motions or row and row["status"] in REUSABLE)
    static_blocked = static_check['availability'] in ('unknown', 'unavailable') and not reusable
    if static_blocked:
        state = 'unavailable'
    configured = bool(quote.get("configured", "amount" in quote))
    agent = public_agent_available(db)
    account = db.execute("SELECT credits,email_verified,phone_masked,banned FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
    available = available_credits(db, user_id) if account else 0
    eligible = bool(identity_verified(account) and not account["banned"])
    can_apply = not reusable and not static_blocked and configured and bool(agent) and eligible and available >= int(quote.get("amount") or 0)
    reason = None if reusable or can_apply else (quote.get("reason") if not configured else "动画制作身份尚未配置或已过期")
    if not reusable:
        if not account: reason = "请先登录后申请动画"
        elif not identity_verified(account): reason = "请先验证邮箱后申请动画"
        elif account["banned"]: reason = "账号已封禁"
        elif configured and available < int(quote.get("amount") or 0): reason = "积分不足"
    if static_blocked:
        reason = '已有动画成品资源需修复，暂不可播放；不会再次收取制作费' if static_check['availability'] == 'unavailable' else '动画成品登记暂不可用，请稍后重试；不会先行扣费'
    receipt = tasks.receipt_row(row, db) if row else None
    billing = None
    if row:
        hold = db.execute("SELECT * FROM ledger_holds WHERE billing_key=?", (billing_key(row["id"]),)).fetchone()
        if hold:
            billing = {"status": hold["status"], "amount": hold["amount"], "settledAmount": hold["settled_amount"], "releasedAmount": hold["released_amount"], "paidByCurrentUser": bool(user_id and int(user_id) == hold["user_id"])}
        receipt["needsAttention"] = row["status"] == "execution_unknown" or (state != "playable" and time.time() - row["updated_at"] > 86400)
    quote_key = hashlib.sha256(tasks.encoded({"videoId": video_id, "binding": package["binding"], "quote": quote}).encode()).hexdigest()
    return {"staticAvailability": static_check["availability"], "staticMotions": static_motions, "availableCredits": available, "quote_key": quote_key, "previousRequests": _history(db, video_id, user_id, binding), "videoId": video_id, "binding": package["binding"], "status": state, "task": receipt,
            "quote": quote, "canApply": can_apply, "reason": reason, "billing": billing}

def state(video_id, user_id=None):
    with get_db() as db:
        db.execute("BEGIN")
        return _state(db, video_id, user_id)

def request(video_id, user, confirmed_quote_key=None):
    if not user.get("id"):
        raise HTTPException(401, "请先登录")
    if not identity_verified(user):
        raise HTTPException(403, "请先验证邮箱")
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        from app.services.creator_blocks import require_video
        require_video(db,video_id)
        from app.services.runtime_ops import require_motion_open, admit
        require_motion_open(db)
        result = _state(db, video_id, user["id"])
        if result["status"] in ("playable", "queued", "producing", "awaiting_review"):
            return {**result, "reused": True}
        if not result["canApply"]:
            raise HTTPException(409, result["reason"] or "当前无法申请动画")
        if not confirmed_quote_key or confirmed_quote_key != result.get("quote_key"):
            raise HTTPException(409, "报价或来源已变化，请重新查看积分后确认申请")
        package = tasks.freeze(db, video_id)
        raw = tasks.encoded(package)
        ident = str(uuid.uuid4())
        now = time.time()
        key = billing_key(ident)
        admit(db, "motion", ident)
        try:
            reserve_hold(db, user_id=int(user["id"]), billing_key=key, job_id=key, segment="MOTION", duration_seconds=package["video"].get("duration"), note="读者申请重点逻辑动画预占", price_snapshot=result["quote"])
        except LedgerError as exc:
            raise HTTPException(409, str(exc)) from None
        agent_id = os.environ["BLIH_MOTION_AGENT_ID"]
        tasks.assert_active(db, agent_id)
        data = {"videoId": video_id, "binding": package["binding"], "userId": int(user["id"])}
        db.execute("INSERT INTO motion_tasks(id,video_id,bvid,page_number,agent_id,mode,input_json,input_sha256,binding_json,status,available_at,create_key,request_hash,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?,?,?,?,?)", (ident, video_id, package["video"]["bvid"], package["video"]["page_number"], agent_id, "manual", raw, tasks.digest(raw), tasks.encoded(package["binding"]), now, key, tasks.digest(tasks.encoded(data)), int(user["id"]), now, now))
        return {**_state(db, video_id, user["id"]), "reused": False}

def terminate(task_id, actor_id, reason, confirmed_stopped):
    if not confirmed_stopped:
        raise HTTPException(409, "终止前必须确认制作进程已停止")
    reason = str(reason).strip()
    if not reason:
        raise HTTPException(422, "终止必须填写原因")
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        task = db.execute("SELECT * FROM motion_tasks WHERE id=?", (task_id,)).fetchone()
        if not task: raise HTTPException(404, "动画任务不存在")
        if task["status"] == "integrated": raise HTTPException(409, "已发布作品不能按失败退款")
        if task["status"] not in TERMINAL:
            tasks.mark(db, task, "cancelled", "operator_terminated")
        apply_terminal(db, task, "cancelled", reason)
        db.execute("INSERT INTO account_audit(action,actor_user_id,subject_user_id,detail_json) VALUES('motion_terminate',?,?,?)", (actor_id, task["created_by"], json.dumps({"taskId": task_id, "reason": reason, "confirmedStopped": True}, ensure_ascii=False)))
        return tasks.receipt_row(db.execute("SELECT * FROM motion_tasks WHERE id=?", (task_id,)).fetchone(), db)

def admin_list():
    with get_db() as db:
        rows = db.execute("SELECT * FROM motion_tasks ORDER BY created_at DESC,id DESC LIMIT 100").fetchall()
        return {"items": [tasks.receipt_row(row, db) for row in rows]}
