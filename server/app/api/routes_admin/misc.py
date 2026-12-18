"""其余 admin 工具路由（routes_admin 子模块）。用户、prompt 模板、生成图、骨架心法。"""
from __future__ import annotations

from ..shared import *
from app.services.jobs import register_handler
from app.services import prompt_modules as _prompt_modules
from app.services.prompt_composer import BUILTIN_WRITING_MINDSETS as _BUILTIN_MINDSETS

router = APIRouter()

@router.get("/admin/users")
def list_users() -> list[dict[str, Any]]:
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            "SELECT id, phone, credits, role, created_at FROM users ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]

@router.post("/admin/users")
def create_user(payload: dict[str, Any]) -> dict[str, Any]:
    _require_admin()
    phone = (payload.get("phone") or "").strip()
    password = payload.get("password") or ""
    # L3：所有者管理员只能由安全初始化配置创建；后台用户管理只能建普通账号。
    role = payload.get("role") or "user"
    credits = int(payload.get("credits") or 0)
    if not phone or not password:
        raise HTTPException(status_code=400, detail="手机号和密码不能为空")
    if role != "user":
        raise HTTPException(status_code=403, detail="公开测试期不支持创建或提升管理员")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    pw_hash = salt.hex() + ":" + dk.hex()
    with get_db() as db:
        existing = db.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="该手机号已存在")
        db.execute(
            "INSERT INTO users (phone, password_hash, credits, role) VALUES (?, ?, ?, ?)",
            (phone, pw_hash, credits, role),
        )
        db.commit()
    return {"ok": True, "phone": phone}

@router.post("/admin/users/{user_id}/credits")
def adjust_credits(user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """后台人工调账：必须走 L7 账本，禁止直接 UPDATE users.credits。

    前端只传 amount 时自动生成不可复用的 billing_key（每次点击都是一次新调账）；
    传入 billing_key 则可审计复用（幂等，不二次加减）。
    """
    admin = _require_admin()
    amount = int(payload.get("amount") or 0)
    billing_key = str(payload.get("billing_key") or "").strip()
    note = str(payload.get("note") or "").strip() or "管理员后台调账"
    if not billing_key:
        billing_key = f"admin_manual:{int(user_id)}:{secrets.token_hex(8)}"
    from app.services.credit_ledger import LedgerError, adjust_credits as ledger_adjust
    if billing_key.startswith(("signup_bonus:", "voucher:")):
        raise HTTPException(status_code=400, detail="该操作键保留给注册赠分或兑换充值")
    try:
        with get_db() as db:
            db.execute("BEGIN IMMEDIATE")
            result = ledger_adjust(db, user_id=int(user_id), amount=amount, billing_key=billing_key, note=note)
            if not result["reused"]:
                db.execute(
                    "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) VALUES ('credit_adjust', ?, ?, ?)",
                    (int(admin["id"]), int(user_id),
                     json.dumps({"amount": amount, "billing_key": billing_key, "note": note, "source": "admin_users_credits"}, ensure_ascii=False)),
                )
    except LedgerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "credits": int(result["available_credits"]),
        "billing_key": result["billing_key"],
        "reused": bool(result.get("reused")),
    }

@router.get("/prompt-templates")
def list_prompt_templates() -> list[dict[str, Any]]:
    with get_db() as db:
        return db.execute(
            """
            SELECT * FROM prompt_templates
            WHERE id NOT LIKE 'official-auto:%'
            ORDER BY video_type, is_default DESC, enabled DESC, updated_at DESC
            """
        ).fetchall()

@router.put("/prompt-templates/{template_id}")
def update_prompt_template(template_id: str, payload: PromptTemplatePayload) -> dict[str, Any]:
    _require_admin()
    if template_id.startswith("official-auto:"):
        raise HTTPException(status_code=409, detail="视频专属官方 Prompt 已锁定，不可编辑")
    with get_db() as db:
        existing = db.execute("SELECT video_type FROM prompt_templates WHERE id = ?", (template_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="prompt template not found")
        if payload.video_type not in VIDEO_TYPES and payload.video_type != existing["video_type"]:
            raise HTTPException(status_code=400, detail="unknown video_type")
        db.execute(
            """
            UPDATE prompt_templates
            SET video_type = ?, name = ?, version = ?, prompt_text = ?, enabled = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (payload.video_type, payload.name, payload.version, payload.prompt_text, 1 if payload.enabled else 0, template_id),
        )
        return db.execute("SELECT * FROM prompt_templates WHERE id = ?", (template_id,)).fetchone()

@router.post("/prompt-templates")
def create_prompt_template(payload: PromptTemplatePayload) -> dict[str, Any]:
    _require_admin()
    if payload.video_type not in VIDEO_TYPES:
        raise HTTPException(status_code=400, detail="unknown video_type")
    template_id = f"{payload.video_type}:{payload.version}"
    with get_db() as db:
        exists = db.execute("SELECT id FROM prompt_templates WHERE id = ?", (template_id,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="prompt template already exists")
        db.execute(
            """
            INSERT INTO prompt_templates (id, video_type, name, version, prompt_text, enabled, is_default)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (template_id, payload.video_type, payload.name, payload.version, payload.prompt_text, 1 if payload.enabled else 0),
        )
        return db.execute("SELECT * FROM prompt_templates WHERE id = ?", (template_id,)).fetchone()

@router.post("/prompt-templates/{template_id}/set-default")
def set_default_prompt_template(template_id: str) -> dict[str, Any]:
    _require_admin()
    if template_id.startswith("official-auto:"):
        raise HTTPException(status_code=409, detail="视频专属官方 Prompt 不能设为大类默认模板")
    with get_db() as db:
        selected = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
        if not selected:
            raise HTTPException(status_code=404, detail="prompt template not found")
        db.execute("UPDATE prompt_templates SET is_default=0 WHERE video_type=?", (selected["video_type"],))
        db.execute(
            "UPDATE prompt_templates SET is_default=1, enabled=1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (template_id,),
        )
        return db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()

def _mindset_lines(content_json: str) -> list[str]:
    try:
        data = json.loads(content_json or "{}")
    except json.JSONDecodeError:
        return []
    return [str(x).strip() for x in (data.get("writing_mindset") or []) if str(x).strip()]

def _skeleton_mindset_entry(db: Any, type_id: str, name_zh: str) -> dict[str, Any]:
    pub = _prompt_modules.get_published(db, "type_skeleton", type_id)
    drafts = db.execute(
        "SELECT * FROM prompt_modules WHERE layer='type_skeleton' AND module_key=? AND status='draft' "
        "ORDER BY version DESC",
        (type_id,),
    ).fetchall()
    published = None
    if pub:
        lines = _mindset_lines(pub["content"])
        source = "module"
        if not lines and type_id in _BUILTIN_MINDSETS:
            # 模块 JSON 尚未带 writing_mindset：写作时由 prompt_composer 内置回退接管，
            # 这里展示的"生效文本"必须与线上实际一致，故回退显示内置版本
            lines = list(_BUILTIN_MINDSETS[type_id])
            source = "builtin_fallback"
        elif not lines:
            source = "none"
        published = {
            "module_id": int(pub["id"]),
            "version": int(pub["version"]),
            "mindset_text": "\n".join(lines),
            "mindset_source": source,
            "note": pub["note"],
            "created_at": pub["created_at"],
        }
    latest_draft = None
    if drafts:
        d = drafts[0]
        latest_draft = {
            "module_id": int(d["id"]),
            "version": int(d["version"]),
            "mindset_text": "\n".join(_mindset_lines(d["content"])),
            "note": d["note"],
            "created_at": d["created_at"],
        }
    return {"type_id": type_id, "name_zh": name_zh, "published": published, "latest_draft": latest_draft}

@router.get("/admin/skeleton-mindsets")
def list_skeleton_mindsets() -> list[dict[str, Any]]:
    """12C：官方骨架心法列表。每类型返回当前 published（含生效来源）与最新草稿。"""
    _require_admin()
    with get_db() as db:
        types = db.execute(
            "SELECT type_id, name_zh FROM analysis_types WHERE status='active' ORDER BY type_id"
        ).fetchall()
        return [_skeleton_mindset_entry(db, t["type_id"], t["name_zh"]) for t in types]

class SkeletonMindsetDraftPayload(BaseModel):
    mindset_text: str
    note: str | None = None

@router.put("/admin/skeleton-mindsets/{type_id}/draft")
def save_skeleton_mindset_draft(type_id: str, payload: SkeletonMindsetDraftPayload) -> dict[str, Any]:
    """12C：心法存为新草稿。基于当前 published 的 JSON 只替换 writing_mindset
    （sections 等其余字段原样保留），版本号取该类型 MAX(version)+1。草稿不生效。"""
    user = _require_admin()
    lines = [s.strip() for s in (payload.mindset_text or "").splitlines() if s.strip()]
    if not lines:
        raise HTTPException(status_code=400, detail="心法不能为空（每行一句）")
    with get_db() as db:
        pub = _prompt_modules.get_published(db, "type_skeleton", type_id)
        if not pub:
            raise HTTPException(status_code=404, detail=f"类型 {type_id} 没有 published 骨架")
        try:
            content = json.loads(pub["content"])
        except json.JSONDecodeError:
            raise HTTPException(status_code=500, detail="published 骨架内容不是合法 JSON")
        content["writing_mindset"] = lines
        next_version = db.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM prompt_modules "
            "WHERE layer='type_skeleton' AND module_key=?",
            (type_id,),
        ).fetchone()["v"]
        cur = db.execute(
            "INSERT INTO prompt_modules (layer, module_key, version, content, status, source, note, created_by) "
            "VALUES ('type_skeleton', ?, ?, ?, 'draft', 'manual', ?, ?)",
            (type_id, int(next_version), json.dumps(content, ensure_ascii=False),
             payload.note, str(user.get("id"))),
        )
        row = db.execute("SELECT * FROM prompt_modules WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return {
        "ok": True,
        "draft": {"module_id": int(row["id"]), "version": int(row["version"]), "status": row["status"]},
    }

class SkeletonMindsetPublishPayload(BaseModel):
    module_id: int | None = None
    note: str | None = None

@router.post("/admin/skeleton-mindsets/{type_id}/publish")
def publish_skeleton_mindset(type_id: str, payload: SkeletonMindsetPublishPayload) -> dict[str, Any]:
    """12C：发布草稿（缺省最新草稿）。发布后旧 published 转 archived、published 恰好一条。"""
    user = _require_admin()
    with get_db() as db:
        if payload.module_id is not None:
            draft = db.execute(
                "SELECT * FROM prompt_modules WHERE id=? AND layer='type_skeleton' AND module_key=? AND status='draft'",
                (int(payload.module_id), type_id),
            ).fetchone()
        else:
            draft = db.execute(
                "SELECT * FROM prompt_modules WHERE layer='type_skeleton' AND module_key=? AND status='draft' "
                "ORDER BY version DESC LIMIT 1",
                (type_id,),
            ).fetchone()
        if not draft:
            raise HTTPException(status_code=404, detail=f"类型 {type_id} 没有可发布的草稿")
        old_pub = _prompt_modules.get_published(db, "type_skeleton", type_id)
        try:
            row = _prompt_modules.publish_module(db, int(draft["id"]), str(user.get("id")), payload.note)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        pubs = db.execute(
            "SELECT COUNT(*) AS c FROM prompt_modules "
            "WHERE layer='type_skeleton' AND module_key=? AND status='published'",
            (type_id,),
        ).fetchone()["c"]
    return {
        "ok": True,
        "published": {"module_id": int(row["id"]), "version": int(row["version"]), "status": row["status"]},
        "archived_old_module_id": int(old_pub["id"]) if old_pub and int(old_pub["id"]) != int(row["id"]) else None,
        "published_count": int(pubs),
    }
