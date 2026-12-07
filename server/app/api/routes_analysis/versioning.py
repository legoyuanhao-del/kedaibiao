"""版本路由（routes_analysis 子模块）。端点：/versions、/analysis-versions、/official-version-chain、/analysis-provenance、/set-default-version、/admin/analyses/switch-official。"""
from __future__ import annotations

from ..shared import *
from .analysis import APPROVED_SWITCH_TYPES

router = APIRouter()

@router.get("/videos/{video_key}/versions")
def get_video_versions(video_key: str, kind: str = "formal") -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    _require_admin()
    with get_db() as db:
        video = db.execute("SELECT id, title, bvid FROM videos WHERE id=?", (video_id,)).fetchone()
    if not video:
        raise HTTPException(status_code=404, detail="video not found")
    return {"video": video, "kind": kind, "versions": _version_rows(video_id, kind)}

@router.get("/videos/{video_key}/analysis-versions")
def list_analysis_versions(video_key: str) -> dict[str, Any]:
    """新旧对比页（PRD v7 §3.4）——18B/E5-3 起仅管理员可用。

    产品方冻结语义：历史版本/历史卡只允许管理员追溯；普通用户、未登录用户
    不能通过旧 analysis id、旧链接、卡片或碰撞读到历史内容。故本接口改为
    管理员只读版本链入口（含 version_status，历史版明确标“已被当前版替代”）。
    """
    _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        video = db.execute("SELECT id, title, bvid FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        rows = db.execute(
            """
            SELECT a.*, u.phone AS _phone, u.role AS _role,
                   u.bili_name AS _user_bili_name, u.display_pref AS _display_pref
            FROM analyses a LEFT JOIN users u ON u.id = a.created_by
            WHERE a.video_id = ? ORDER BY a.id DESC
            """,
            (video_id,),
        ).fetchall()
    versions = [_attributed_row(r) for r in rows]
    from app.services.version_chain import is_official_line, VERSION_STATUS_CURRENT, VERSION_STATUS_SUPERSEDED, VERSION_STATUS_USER
    for v in versions:
        if not is_official_line(v.get("prompt_template_id")):
            v["version_status"] = VERSION_STATUS_USER
        elif v.get("version_status") != VERSION_STATUS_CURRENT:
            v["version_status"] = VERSION_STATUS_SUPERSEDED
    return {"video": video, "versions": versions, "viewer": "admin", "version_chain": True}

@router.get("/videos/{video_key}/official-version-chain")
def get_official_version_chain(video_key: str) -> dict[str, Any]:
    """18B/E5-3：管理员只读版本链（当前正式版 + 系统历史版本 + 用户自制/其它）。

    每视频官方线恰好一个当前版；历史版明确标“已被当前版替代”并带跳回当前版入口；
    旧正文、旧卡、历史碰撞只在此管理员视图完整可追溯（不删除、不改出处）。
    非管理员一律 403。
    """
    _require_admin()
    video_id = _resolve_video_id(video_key)
    from app.services.version_chain import (
        analysis_version_status_rows,
        card_visibility_probe,
        VERSION_STATUS_CURRENT,
        VERSION_STATUS_SUPERSEDED,
        VERSION_STATUS_USER,
    )
    with get_db() as db:
        video = db.execute("SELECT id, title, bvid FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        rows = analysis_version_status_rows(db, video_id)
        current_list = rows.get(VERSION_STATUS_CURRENT) or []
        current = current_list[0] if current_list else None
        probe = card_visibility_probe(db, video_id)
    for bucket in (VERSION_STATUS_SUPERSEDED, VERSION_STATUS_USER):
        for item in rows.get(bucket, []):
            item["superseded_by"] = (current or {}).get("id")
    return {
        "video": video,
        "current": current,
        "historical": rows.get(VERSION_STATUS_SUPERSEDED) or [],
        "user_analyses": rows.get(VERSION_STATUS_USER) or [],
        "visibility": probe,
        "labels": {
            VERSION_STATUS_CURRENT: "当前正式版",
            VERSION_STATUS_SUPERSEDED: "已被当前版替代（系统历史版本）",
            VERSION_STATUS_USER: "用户自制/其它非官方",
        },
    }

@router.get("/videos/{video_key}/analysis-provenance")
def list_analysis_provenance(video_key: str) -> dict[str, Any]:
    """管理员查看新框架分析的运行条件，供批量任务按真实记录去重。"""
    _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        video = db.execute("SELECT id, title, bvid FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        rows = db.execute(
            """
            SELECT p.*
            FROM analysis_provenance p
            WHERE p.video_id=?
            ORDER BY p.analysis_id DESC
            """,
            (video_id,),
        ).fetchall()
    return {"video": video, "runs": rows}

@router.post("/admin/analyses/switch-official")
def switch_official_analyses(payload: dict[str, Any]) -> dict[str, Any]:
    """B3：批量把已验收类型视频的正式版切到新版 typed-writing 分析。

    只处理当前分类 analysis_type_id ∈ APPROVED_SWITCH_TYPES 的视频（7 类已验收）；
    未验收 3 类（battle_narrative/data_interpretation/operations_documentary）不在白名单，
    不会被误切。可逆：is_official 翻转（与 set-default-version 同一机制），旧版保留非官方、
    对比页可见、不删除。

    payload: {limit?: 只处理前 N 条（先小批验收）; dry_run?: 只预览不落库; video_ids?: 显式选择}
    返回逐条真实结果：bvid / 分析类型 / 旧官方 id / 新官方 id / 是否切换 / 说明。
    """
    admin = _require_admin()
    limit = int(payload.get("limit") or 0)
    dry_run = bool(payload.get("dry_run"))
    video_ids = [int(v) for v in (payload.get("video_ids") or []) if str(v).isdigit()]
    whitelist = tuple(sorted(APPROVED_SWITCH_TYPES))
    placeholders = ",".join("?" for _ in whitelist)
    with get_db() as db:
        if video_ids:
            id_ph = ",".join("?" for _ in video_ids)
            rows = db.execute(
                f"""
                SELECT vc.video_id, vc.analysis_type_id, v.bvid
                FROM video_classifications vc JOIN videos v ON v.id = vc.video_id
                WHERE vc.is_current=1 AND vc.video_id IN ({id_ph})
                  AND vc.analysis_type_id IN ({placeholders})
                ORDER BY vc.video_id
                """,
                tuple(video_ids) + whitelist,
            ).fetchall()
        else:
            rows = db.execute(
                f"""
                SELECT vc.video_id, vc.analysis_type_id, v.bvid
                FROM video_classifications vc JOIN videos v ON v.id = vc.video_id
                WHERE vc.is_current=1 AND vc.analysis_type_id IN ({placeholders})
                ORDER BY vc.video_id
                """,
                whitelist,
            ).fetchall()
        target_ids = [int(r["video_id"]) for r in rows]
        if limit > 0:
            target_ids = target_ids[:limit]
        id_to_meta = {int(r["video_id"]): (r["bvid"], r["analysis_type_id"]) for r in rows}
        results: list[dict[str, Any]] = []
        for vid in target_ids:
            bvid, atype = id_to_meta[vid]
            results.append(_switch_one_official(db, vid, bvid, atype, dry_run))
    return {
        "ok": True,
        "dry_run": dry_run,
        "total_targets": len(target_ids),
        "switched": sum(1 for r in results if r["switched"]),
        "already": sum(1 for r in results if not r["switched"] and not r["note"].startswith("无新版")),
        "items": results,
    }

def _switch_one_official(db, video_id: int, bvid: str, analysis_type: str, dry_run: bool) -> dict[str, Any]:
    """单条：最新 typed-writing 分析 vs 当前官方——不同则切（dry_run 只预览）。

    骨架类型必须与当前分类一致（2026-08-13 管理线程 review 补，理由见
    _maybe_auto_promote_official 的说明）：只认 `typed-writing:{当前分类类型}`，
    不认任何 typed-writing 分析。骨架对不上的视频会落到"无新版分析，需补跑"，
    这正是它该有的归宿——它缺的是一篇按当前类型重跑的分析，不是一次切换。
    """
    newest = db.execute(
        "SELECT id FROM analyses WHERE video_id=? AND prompt_template_id=? ORDER BY id DESC LIMIT 1",
        (video_id, f"typed-writing:{analysis_type}"),
    ).fetchone()
    official = db.execute(
        "SELECT id, prompt_template_id FROM analyses WHERE video_id=? AND is_official=1 ORDER BY id DESC LIMIT 1",
        (video_id,),
    ).fetchone()
    record: dict[str, Any] = {
        "video_id": video_id,
        "bvid": bvid,
        "analysis_type": analysis_type,
        "old_official_id": official["id"] if official else None,
        "new_official_id": None,
        "switched": False,
        "note": "",
    }
    if not newest:
        record["note"] = f"无「{analysis_type}」骨架的新版分析，需补跑（switch 不补跑）"
        return record
    record["new_official_id"] = newest["id"]
    already = bool(official and official["id"] == newest["id"]
                    and str(official["prompt_template_id"] or "") == f"typed-writing:{analysis_type}")
    if already:
        record["note"] = "已是新版正式版"
        return record
    if not dry_run:
        # 18B/E5-3：切换走版本链（新当前版 + 旧版标记历史）
        from app.services.version_chain import promote_to_current
        promote_to_current(db, video_id, newest["id"])
    record["switched"] = True
    record["note"] = f"旧 #{record['old_official_id']} → 新 #{newest['id']}"
    return record

@router.post("/videos/{video_key}/set-default-version")
def set_default_version(video_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    _require_admin()
    kind = str(payload.get("kind") or "")
    version_id = int(payload.get("version_id") or 0)
    table = "summaries" if kind == "formal" else "analyses" if kind == "analysis" else ""
    if not table or not version_id:
        raise HTTPException(status_code=400, detail="invalid kind or version_id")
    saved_template = None
    with get_db() as db:
        target = db.execute(f"SELECT * FROM {table} WHERE id=? AND video_id=?", (version_id, video_id)).fetchone()
        if not target or (kind == "formal" and target.get("summary_type") != "formal"):
            raise HTTPException(status_code=404, detail="version not found")
        if kind == "formal":
            db.execute("UPDATE summaries SET is_official=0 WHERE video_id=? AND summary_type='formal'", (video_id,))
        else:
            # 18B/E5-3：分析线切换走版本链（新当前版 + 旧版标记历史）；
            # 非官方线分析（用户自制/实验产物）拒绝设为当前正式版
            from app.services.version_chain import promote_to_current
            try:
                promote_to_current(db, video_id, version_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        if kind != "analysis":
            db.execute(f"UPDATE {table} SET is_official=1 WHERE id=?", (version_id,))
        if kind == "analysis" and payload.get("save_as_template"):
            video_type = str(payload.get("video_type") or target.get("video_type") or "通用类型").strip()
            prompt_text = str(payload.get("prompt_text") or target.get("experiment_prompt") or "").strip()
            template_name = str(payload.get("template_name") or "").strip()
            template_version = str(payload.get("template_version") or f"exp-{time.strftime('%Y%m%d-%H%M%S')}").strip()
            if video_type not in VIDEO_TYPES:
                raise HTTPException(status_code=400, detail="unknown video_type")
            if not prompt_text:
                raise HTTPException(status_code=400, detail="prompt_text is required when saving template")
            if not template_name:
                raise HTTPException(status_code=400, detail="template_name is required when saving template")
            template_id = f"{video_type}:{template_version}"
            if db.execute("SELECT id FROM prompt_templates WHERE id=?", (template_id,)).fetchone():
                raise HTTPException(status_code=409, detail="prompt template already exists")
            db.execute(
                """
                INSERT INTO prompt_templates (id, video_type, name, version, prompt_text, enabled, is_default)
                VALUES (?, ?, ?, ?, ?, 1, 0)
                """,
                (template_id, video_type, template_name, template_version, prompt_text),
            )
            saved_template = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
    write_html_artifact(
        video_id,
        "formal_summary" if kind == "formal" else "analysis",
        target.get("content_markdown") or "",
        title="标准总结（保留版本）" if kind == "formal" else f"{target.get('video_type') or '类型化'}分析（保留版本）",
        model_provider=target.get("model_provider"),
        model_name=target.get("model_name"),
        prompt_template_id=target.get("prompt_template_id") or target.get("prompt_version"),
        created_by=target.get("created_by"),
    )
    aggregate_result = None
    if kind == "analysis":
        aggregate_result = _apply_creator_aggregate_preference_for_video(video_id)
    export_markdown(video_id)
    if kind == "formal" and payload.get("save_prompt_as_system") and target.get("experiment_prompt"):
        config = {"prompts": {}}
        if SYSTEM_PROMPTS_PATH.exists():
            try:
                config = json.loads(SYSTEM_PROMPTS_PATH.read_text(encoding="utf-8"))
            except Exception:
                config = {"prompts": {}}
        prompts = config.setdefault("prompts", {})
        entry = prompts.setdefault("standard_summary_full", {})
        entry["prompt"] = target["experiment_prompt"]
        entry.setdefault("temperature", 0.2)
        SYSTEM_PROMPTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SYSTEM_PROMPTS_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "kind": kind, "version_id": version_id, "saved_template": saved_template, "creator_aggregate": aggregate_result, "versions": _version_rows(video_id, kind)}
