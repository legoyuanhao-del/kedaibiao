"""User-facing routes: auth, profile, extension"""
from .shared import *

from typing import Literal
from fastapi import Body
from app.core.video_key import video_identity
from app.services.account_identity import identity_verified
from app.services.credit_ledger import LEDGER_DISPLAY_SEGMENT, signup_bonus_amount, available_credits, wallet_breakdown

router = APIRouter()

# manifest 声明的文件，以及选项页、后台脚本和 Chrome 本地化直接加载的文件。
EXTENSION_RUNTIME_FILES = (
    "_locales/en_US/messages.json",
    "_locales/zh_CN/messages.json",
    "background.js",
    "bili_api.js",
    "content.css",
    "content.js",
    "help.html",
    "icons/icon128.png",
    "manifest.json",
    "options.html",
    "options.js",
    "page_hook.js",
    "reading-renderer.css",
    "reading-renderer.js",
    "settings.js",
    "site-links.js",
    "web_auth_bridge.js",
)

@router.get("/auth-status")
async def account_service_status(response: Response):
    from app.services.mature_auth import account_service_status as read_status
    response.headers["Cache-Control"] = "no-store"
    result = await read_status()
    result['signup_bonus_credits'] = result['signup_bonus_amount'] = signup_bonus_amount()
    result['contact_email'] = os.getenv('CONTACT_EMAIL', '').strip()
    return result


@router.get("/extension/download")
async def download_extension():
    """打包 Chrome 插件为 zip 并下载"""
    if not EXTENSION_DIR.is_dir():
        raise HTTPException(status_code=404, detail="扩展目录不存在")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in EXTENSION_RUNTIME_FILES:
            path = EXTENSION_DIR / name
            if not path.is_file() or not path.resolve().is_relative_to(EXTENSION_DIR.resolve()):
                raise HTTPException(status_code=503, detail="扩展安装包缺少运行文件，请联系管理员")
            zf.write(path, name)
    buf.seek(0)

    return StreamingResponse(buf, media_type="application/zip", headers={
        "Content-Disposition": "attachment; filename=bili-learning-hub-extension.zip"
    })

# --- M7.3: Admin 用户管理 ---

@router.post("/auth/login")
def login() -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="旧手机号密码入口已停用，请通过网站登录页进入")


@router.post("/auth/phone/send")
async def send_phone_code(request: Request, response: Response, payload: Any = Body(None)) -> dict:
    from app.services.phone_identity import send

    response.headers["Cache-Control"] = "no-store"
    return await send(request, payload)


@router.post("/auth/phone/verify")
async def verify_phone_code(request: Request, response: Response, payload: Any = Body(None)) -> dict:
    from app.services.phone_identity import verify

    response.headers["Cache-Control"] = "no-store"
    return await verify(request, payload)

@router.post("/auth/logout")
def logout() -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="请使用 SuperTokens 会话退出接口")

# M7.3.1: 修改密码
@router.post("/auth/change-password")
def change_password() -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="请使用邮箱找回密码流程；旧密码不可迁移为邮箱身份")

def _extension_version() -> str:
    """插件版本直接读 manifest.json。

    原来这里硬编码成字符串，每次 bump manifest 都要手动同步，2026-08-14 就漂了
    一次（manifest 0.1.24 而 health 仍报 0.1.23）——健康检查报错版本比不报更糟。
    """
    try:
        return str(json.loads((EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8")).get("version") or "unknown")
    except (OSError, ValueError, TypeError):
        return "unknown"


@router.head("/health")
@router.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "server_version": SERVER_VERSION, "extension_version": _extension_version()}

@router.get("/me")
def current_user(response: Response, include_credits: bool = False) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    user = _current_user()
    grant = _extension_authorization_grant()
    if grant:
        identity = {"id": user.get("id"), "role": "user", "is_admin": False,
                    "nickname": user.get("nickname"), "extension_authorization": grant["extension_authorization"]}
        # 旧版身份响应保持不变。余额来自该授权归属账号，绝不接受目标用户参数。
        if include_credits and "extension:read" in (_extension_authorization_scopes() or ()):
            with get_db() as db:
                identity["credits"] = available_credits(db, user["id"])
        return identity
    from app.services.account_security import pending_security_operation
    balance = 0
    if user.get("id"):
        with get_db() as db:
            balance = available_credits(db, user["id"])
    return {
        "pending_security_operation": pending_security_operation(user["id"]) if user.get("id") else None,
        "id": user.get("id"),
        "phone_masked": user.get("phone_masked"),
        "credits": balance,
        "role": user.get("role") or "user",
        "is_admin": user.get("role") == "admin",
        "bili_uid": user.get("bili_uid"),
        "bili_name": user.get("bili_name"),
        "nickname": user.get("nickname"),
        "display_pref": user.get("display_pref") or "register",
        "email": user.get("email"),
        "email_verified": bool(user.get("email_verified")),
        "identity_verified": identity_verified(user),
        "username": user.get("username"),
        "username_required": bool(user.get("id") and not user.get("username")),
    }

@router.get("/me/account")
def account_summary(request: Request, response: Response = None) -> dict[str, Any]:
    from app.services.account_pricing import account_pricing
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    user = _require_auth()
    from app.services.account_security import website_session, pending_email, pending_security_operation
    website_session(request, user)
    with get_db() as db:
        db.execute("BEGIN")
        breakdown = wallet_breakdown(db, int(user['id']))
        pricing = account_pricing(db)
        # 结算时账面变动为零。另列实收，避免误读为免费或再次扣费。
        entries = db.execute(f"""
            SELECT entry_type,amount,balance_after,billing_key,{LEDGER_DISPLAY_SEGMENT},note,created_at,
                   CASE WHEN e.entry_type='settle' THEN
                       (SELECT h.settled_amount FROM ledger_holds h
                        WHERE h.billing_key=e.billing_key AND h.user_id=e.user_id AND h.status='settled')
                   END AS charged
            FROM ledger_entries e WHERE e.user_id=? ORDER BY e.id DESC LIMIT 100
        """, (user['id'],)).fetchall()
        held = db.execute("SELECT COALESCE(SUM(amount-settled_amount-released_amount),0) AS total FROM ledger_holds WHERE user_id=? AND status='reserved'", (user['id'],)).fetchone()['total']
        # 两种分析在jobs，动画在motion_tasks；都以站内身份与账本归属隔离。
        rows = db.execute("SELECT j.id,j.video_id,j.kind,j.status,j.created_at,v.bvid,v.page_number,v.title AS video_title FROM jobs j LEFT JOIN videos v ON v.id=j.video_id WHERE j.user_id=? ORDER BY j.created_at DESC LIMIT 100", (user['id'],)).fetchall()
        motions = db.execute("SELECT t.id,t.video_id,v.bvid,v.page_number,v.title AS video_title,'motion' AS kind,t.status,datetime(t.created_at,'unixepoch') AS created_at FROM motion_tasks t LEFT JOIN videos v ON v.id=t.video_id JOIN ledger_holds h ON h.billing_key='motion:'||t.id WHERE h.user_id=? ORDER BY t.created_at DESC LIMIT 100", (user['id'],)).fetchall()
    for item in [*rows, *motions]: item.update(video_identity(item))
    public_user = {key: user.get(key) for key in ('id','username','email','email_verified','phone_masked','nickname','display_pref','bili_name')}
    public_user['identity_verified'] = identity_verified(user)
    public_user['username_required'] = not bool(user.get('username'))
    return {'user': public_user, 'pricing': pricing, 'wallet': {**breakdown, 'held': int(held), 'entries': entries},
            'requests': {'analysis': rows, 'motion': motions},
            'pending_email': pending_email(user['id']), 'pending_security_operation': pending_security_operation(user['id'])}

@router.get("/me/articles")
def personal_articles(
    request: Request, response: Response,
    scope: Literal["all", "formal", "analysis", "motion"] = "all",
    q: str = Query("", max_length=100), page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=50),
):
    from app.services.account_security import website_session
    from app.services.personal_library import list_articles
    user = _require_auth()
    website_session(request, user)
    response.headers["Cache-Control"] = "no-store"
    with get_db() as db:
        db.execute("BEGIN")
        return list_articles(db, int(user["id"]), scope=scope, q=q.strip(), page=page, page_size=page_size)


@router.post("/me/username")
def set_account_username(payload: dict[str, Any], request: Request):
    user = _require_auth()
    from app.services.account_security import website_session
    from app.services.account_identity import complete_username
    website_session(request, user)
    return complete_username(user['id'], payload.get('username'))

@router.post("/me/security/password")
async def account_change_password(payload: dict[str, Any], request: Request):
    from app.services.account_security import change_password
    return await change_password(request, _require_auth(), payload)

@router.post("/me/security/password/recover")
async def account_recover_password(payload: dict[str, Any], request: Request):
    from app.services.account_security import recover_password_change
    return await recover_password_change(request, _require_auth(), payload)

@router.post("/me/security/email-change")
async def account_request_email_change(payload: dict[str, Any], request: Request):
    from app.services.account_security import request_email_change
    return await request_email_change(request, _require_auth(), payload)

@router.post("/me/security/email-change/confirm")
async def account_confirm_email_change(payload: dict[str, Any], request: Request):
    from app.services.account_security import confirm_email_change
    return await confirm_email_change(request, _require_auth(), payload)

@router.get("/me/ledger")
def my_ledger() -> dict[str, Any]:
    user = _require_auth()
    from app.services.credit_ledger import reconcile_user
    user_id = int(user["id"])
    with get_db() as db:
        db.execute("BEGIN")
        rows = db.execute(f"SELECT entry_type, amount, balance_after, billing_key, job_id, {LEDGER_DISPLAY_SEGMENT}, note, created_at FROM ledger_entries WHERE user_id=? ORDER BY id DESC LIMIT 100", (user_id,)).fetchall()
        reconciliation = reconcile_user(db, user_id)
        wallet = wallet_breakdown(db, user_id)
        reconciliation.update(book_balance=reconciliation["available_credits"],
                              expired_credits=wallet["expired_credits"], available_credits=wallet["available"])
    return {"balance": reconciliation["available_credits"], "entries": rows, "reconciliation": reconciliation}

def _website_grant_owner() -> int:
    user = _require_auth()
    if _extension_authorization_scopes() is not None:
        raise HTTPException(status_code=403, detail="请从网站账号管理插件连接")
    return int(user["id"])


@router.post("/me/extension-authorizations")
def create_extension_authorization(response: Response, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.services.extension_authorizations import create_authorization
    user_id = _website_grant_owner()
    response.headers["Cache-Control"] = "no-store"
    payload = payload or {}
    label = str(payload.get("label") or "Chrome 插件").strip()[:80]
    try:
        return create_authorization(user_id, label, payload.get("ttl_mode", "30d"),
                                    allow_analysis=payload.get("allow_analysis", False))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/me/extension-authorizations")
def active_extension_authorizations(response: Response) -> list[dict[str, Any]]:
    from app.services.extension_authorizations import list_authorizations
    response.headers["Cache-Control"] = "no-store"
    return list_authorizations(_website_grant_owner())


@router.delete("/me/extension-authorizations")
def revoke_extension_authorizations() -> dict[str, Any]:
    from app.services.extension_authorizations import revoke_all
    return {"revoked": revoke_all(_website_grant_owner())}


@router.delete("/me/extension-authorizations/current")
def disconnect_current_extension() -> dict[str, Any]:
    user = _require_auth()
    grant = _extension_authorization_grant()
    if not grant:
        raise HTTPException(status_code=403, detail="仅插件连接码可断开当前连接")
    from app.services.extension_authorizations import revoke_current
    return {"revoked": revoke_current(int(user["id"]), int(grant["extension_grant_id"]))}


@router.delete("/me/extension-authorizations/{grant_id:int}")
def revoke_extension_authorization(grant_id: int) -> dict[str, Any]:
    from app.services.extension_authorizations import revoke_current
    user_id = _website_grant_owner()
    if not revoke_current(user_id, grant_id):
        raise HTTPException(status_code=404, detail="未找到该插件连接")
    return {"revoked": 1}


@router.post("/admin/credits/adjust")
def admin_adjust_credits(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    """唯一的人工改积分入口：必须管理员、私有反代可信设备、不可变原因键。"""
    admin = _require_admin()
    from app.services.mature_auth import require_private_proxy_owner
    require_private_proxy_owner(request, admin)
    try:
        user_id = int(payload["user_id"])
        amount = int(payload["amount"])
        billing_key = str(payload["billing_key"]).strip()
        note = str(payload["note"]).strip()
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="user_id、amount、billing_key、note 必填") from exc
    if not note or not billing_key:
        raise HTTPException(status_code=400, detail="人工调整必须留下不可为空的原因和操作键")
    if billing_key.startswith(("signup_bonus:", "voucher:")):
        raise HTTPException(status_code=400, detail="该操作键保留给注册赠分或兑换充值")
    from app.services.credit_ledger import LedgerError, adjust_credits
    try:
        with get_db() as db:
            db.execute("BEGIN IMMEDIATE")
            result = adjust_credits(db, user_id=user_id, amount=amount, billing_key=billing_key, note=note)
            if not result["reused"]:
                db.execute(
                    "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) "
                    "VALUES ('credit_adjust', ?, ?, ?)",
                    (int(admin["id"]), user_id, json.dumps({"amount": amount, "billing_key": billing_key, "note": note}, ensure_ascii=False)),
                )
    except LedgerError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result

@router.put("/me/display-pref")
def update_display_pref(payload: dict[str, Any]) -> dict[str, Any]:
    user = _require_auth()
    preference = str(payload.get("display_pref") or "").strip()
    if preference not in {"register", "bili", "nickname"}:
        raise HTTPException(status_code=400, detail="display_pref must be register, bili or nickname")
    if preference == "bili" and not user.get("bili_name"):
        raise HTTPException(status_code=400, detail="尚未关联 B站账号，请先用插件上传一次分析")
    if preference == "nickname" and not user.get("nickname"):
        raise HTTPException(status_code=400, detail="尚未设置昵称，请先注册昵称")
    with get_db() as db:
        db.execute("UPDATE users SET display_pref = ? WHERE id = ?", (preference, user["id"]))
    return {"ok": True, "display_pref": preference}

@router.put("/me/nickname")
def update_nickname(payload: dict[str, Any]) -> dict[str, Any]:
    user = _require_auth()
    nickname = str(payload.get("nickname") or "").strip()
    if not nickname:
        raise HTTPException(status_code=400, detail="昵称不能为空")
    if len(nickname) > 32:
        raise HTTPException(status_code=400, detail="昵称最多 32 个字符")
    with get_db() as db:
        db.execute("UPDATE users SET nickname = ? WHERE id = ?", (nickname, user["id"]))
    return {"ok": True, "nickname": nickname}

@router.get("/me/resources")
def current_user_resources() -> dict[str, Any]:
    user = _current_user()
    user_id = user.get("id")
    with get_db() as db:
        balance = available_credits(db, user_id) if user_id else 0
        owned_video_count = db.execute("SELECT COUNT(*) AS count FROM videos WHERE imported_by = ?", (user_id,)).fetchone()["count"] if user_id else 0
        # 18A：公开统计按资产口径——未转正原料不计入
        public_video_count = db.execute(f"SELECT COUNT(*) AS count FROM videos v WHERE {_visible_video_condition('v')}").fetchone()["count"]
        transactions = db.execute(
            """
            SELECT action_type, cost, balance_after, ref_id, created_at
            FROM credit_transactions
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 20
            """,
            (user_id,),
        ).fetchall() if user_id else []
        recent_videos = db.execute(
            f"""
            SELECT v.id, v.title, v.bvid, v.page_number, v.saved_at, c.name AS creator_name
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.imported_by = ? AND {_visible_video_condition('v')}
            ORDER BY v.saved_at DESC
            LIMIT 8
            """,
            (user_id,),
        ).fetchall() if user_id else []
    return {
        "user": {
            "id": user.get("id"),
            "phone": user.get("phone"),
            "credits": balance,
            "role": user.get("role") or "user",
            "is_admin": user.get("role") == "admin",
            "bili_uid": user.get("bili_uid"),
            "bili_name": user.get("bili_name"),
            "nickname": user.get("nickname"),
            "display_pref": user.get("display_pref") or "register",
        },
        "owned": {"video_count": owned_video_count},
        "public": {"video_count": public_video_count},
        "transactions": transactions,
        "recent_videos": [{**v, **video_identity(v)} for v in recent_videos],
    }

@router.get("/me/analyses")
def my_analyses() -> list[dict[str, Any]]:
    """当前用户最近建立的分析（标准总结/类型化分析）"""
    user = _current_user()
    user_id = user.get("id")
    if not user_id:
        return []
    with get_db() as db:
        # 标准总结（formal_summary）
        summaries = db.execute(
            f"""
            SELECT s.video_id, v.title AS video_title, v.bvid, v.page_number,
                   s.model_name, s.created_at, '标准总结' AS kind
            FROM summaries s
            JOIN videos v ON v.id = s.video_id
            WHERE s.created_by = ? AND s.summary_type = 'formal' AND s.is_official=1 AND {_visible_video_condition('v')}
            ORDER BY s.created_at DESC
            LIMIT 15
            """,
            (user_id,),
        ).fetchall()
        # 类型化分析
        analyses = db.execute(
            f"""
            SELECT a.video_id, v.title AS video_title, v.bvid, v.page_number,
                   a.model_name, a.created_at, '类型化分析' AS kind
            FROM analyses a
            JOIN videos v ON v.id = a.video_id
            WHERE a.created_by = ? AND a.is_official=1 AND {_visible_video_condition('v')}
            ORDER BY a.created_at DESC
            LIMIT 15
            """,
            (user_id,),
        ).fetchall()
        # 合并排序
        all_items = [{**r, **video_identity(r)} for r in [*summaries, *analyses]]
        all_items.sort(key=lambda x: x["created_at"] or "", reverse=True)
        return all_items[:15]



@router.get("/me/jobs")
def my_jobs(limit: int = 50) -> list[dict[str, Any]]:
    """当前用户的任务记录"""
    from .routes_analysis.jobs import apply_analysis_job_visibility
    user = _current_user()
    user_id = user.get("id")
    if not user_id:
        return []
    safe_limit = max(1, min(100, int(limit or 50)))
    with get_db() as db:
        rows = db.execute(
            """
            SELECT j.*, v.title AS video_title, v.bvid AS video_bvid, v.page_number
            FROM jobs j
            LEFT JOIN videos v ON v.id = j.video_id
            WHERE j.user_id = ?
            ORDER BY j.created_at DESC
            LIMIT ?
            """,
            (user_id, safe_limit),
        ).fetchall()
    for row in rows:
        row.update(video_identity(row))
        if row.get("logs_json"):
            try:
                row["logs"] = json.loads(row["logs_json"])
            except json.JSONDecodeError:
                row["logs"] = []
        if row.get("result_json"):
            try:
                row["result"] = json.loads(row["result_json"])
            except json.JSONDecodeError:
                row["result"] = None
        # E10-B：payload/租约字段只对内使用，不对外泄漏（与 /jobs、/jobs/{id} 同口径）
        row.pop("payload_json", None)
        row.pop("worker_id", None)
        row.pop("lease_until", None)
        apply_analysis_job_visibility(row, user)
    return rows

@router.get("/creators/{creator_key}/knowledge-profile")
def creator_knowledge_profile(creator_key: str) -> dict[str, Any]:
    """UP 主单页知识图谱（公开读）。

    - 内容域树：按 video_classifications(is_current=1) 的 path_text 切分建树，
      一级学科 > 二级内容簇 > 三级细分；**只有停在 depth1 的节点**带
      pending_refine=True（待细分，合法状态不是故障）。depth>=2 即分类完成（北极星 §2.12.3）。
    - 骨架分布：按 analyses.video_type（is_official=1）统计，与内容域正交，
      不挂在内容域树上。
    - 分母口径：树节点 pct = 节点视频数 ÷ knowledge 视频总数；
      骨架 pct = 该类型分析条数 ÷ 官方分析总条数。
    """
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        class_rows = db.execute(
            """
            SELECT knowledge_status,path_text FROM library_current WHERE creator_id=? AND public_visible=1
            """,
            (creator_id,),
        ).fetchall()
        skel_rows = db.execute(
            """
            SELECT json_extract(t.value,'$.name') AS name, SUM(json_extract(t.value,'$.count')) AS count
            FROM library_current i JOIN json_each(i.official_type_counts) t
            WHERE i.creator_id=? AND i.public_visible=1
            GROUP BY name ORDER BY count DESC,name
            """,
            (creator_id,),
        ).fetchall()

    totals = {"videos": len(class_rows), "knowledge": 0, "non_knowledge": 0, "unclassified": 0}
    # 用 children_map 临时建树，最后转成有序数组
    root: dict[str, Any] = {"children_map": {}}
    for r in class_rows:
        status = r["knowledge_status"] or "unclassified"
        if status == "knowledge" and r["path_text"]:
            totals["knowledge"] += 1
            segments = [s.strip() for s in str(r["path_text"]).split(">") if s.strip()]
            node = root
            for depth, name in enumerate(segments[:3], start=1):
                child = node["children_map"].setdefault(
                    name, {"name": name, "depth": depth, "own": 0, "total": 0, "children_map": {}}
                )
                child["total"] += 1
                node = child
            if segments:
                node["own"] += 1
        elif status == "non_knowledge":
            totals["non_knowledge"] += 1
        else:
            totals["unclassified"] += 1

    knowledge_total = totals["knowledge"]

    def _emit(node: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for child in node["children_map"].values():
            out.append({
                "name": child["name"],
                "depth": child["depth"],
                "count": child["total"],
                "pct": round(child["total"] / knowledge_total, 4) if knowledge_total else 0,
                # 待细分 = **只判到一级**（depth==1）。北极星 §2.12.3：depth>=2 即分类完成；
                # 三级是"该簇内部最自然的切法"，不是必须走到的层级，停在二级是正常终态。
                # （原写法 depth < 3 会把绝大多数已完成分类的二级节点误标成待细分。）
                "pending_refine": child["own"] > 0 and child["depth"] < 2,
                "own_count": child["own"],
                "children": _emit(child),
            })
        out.sort(key=lambda x: (-x["count"], x["name"]))
        return out

    total_analyses = sum(int(r["count"]) for r in skel_rows)
    skeleton_items = [
        {
            "name": r["name"] or "未标注类型",
            "count": int(r["count"]),
            "pct": round(int(r["count"]) / total_analyses, 4) if total_analyses else 0,
        }
        for r in skel_rows
    ]
    return {
        "creator_id": creator_id,
        "totals": totals,
        "domain_tree": _emit(root),
        "skeleton": {"total_analyses": total_analyses, "items": skeleton_items},
    }
