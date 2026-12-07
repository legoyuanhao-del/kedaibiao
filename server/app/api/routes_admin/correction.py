"""纠错路由（routes_admin 子模块）。端点 non-knowledge override、classification-candidates、rejudge 启动 helper。"""
from __future__ import annotations

from typing import Literal

from ..shared import *
from app.services import taxonomy, classifier_v2, classification_v2, prompt_modules
from app.services.jobs import register_handler

router = APIRouter()

# ---- 11A ③：非知识判定的人工翻案通道 ----

@router.post("/admin/videos/{video_key}/override-non-knowledge")
def override_non_knowledge(video_key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """admin 推翻非知识判定并触发真实重判（不是只改状态字段）。

    铁律（blueprint §2.8.2）把误判代价从"多花一次钱"变成"永久封死"，必须留出口。
    与通用 rejudge 的差别：这里是显式"翻案"语义——仅当当前生效判定是非知识才受理
    （否则 409），并重判走完整依赖链：没有标准总结会先补生成，判定器用完整输入重跑，
    新记录由 set_classification 版本化落库（旧记录 is_current 翻 0，历史保留）。
    """
    from app.api.routes_analysis import _classification_snapshot, _ensure_analysis_pipeline
    from app.services import classification_v2

    admin = _require_admin()
    video_id = _resolve_video_id(video_key)
    note = str((payload or {}).get("note") or "").strip()[:500]
    with get_db() as db:
        video = db.execute("SELECT id, bvid, page_number, source_type, sub_category, sub_category_status FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        current = classification_v2.get_current(db, video_id)
        from ..routes_analysis.analysis import _assert_m2_source
        _assert_m2_source(db, video_id)
        current_status = str((current or {}).get("knowledge_status") or "")
        if not _is_non_knowledge_video(video_id, db=db):
            raise HTTPException(
                status_code=409,
                detail=f"当前生效判定不是非知识类（knowledge_status={current_status or '无记录'}），无需翻案；"
                       "要重判请用通用 rejudge 端点。",
            )
        old_snapshot = _classification_snapshot(db, current)
        # 成功发布新分类时才清理旧标记；失败必须保留旧事实。

    active_job = find_active_job_by_bvid(_job_target_key(video))
    if active_job:
        return {"job_id": active_job["id"], "status": active_job["status"], "deduped": True}

    job_id = create_job(
        "override_non_knowledge", target_bvid=_job_target_key(video), user_id=int(admin["id"]),
        params={"video_id": video_id, "note": note, "old_snapshot": old_snapshot},
    )
    append_job_log(job_id, f"人工翻案：推翻非知识判定并触发重判（操作人 user_id={admin['id']}）" + (f"；备注：{note}" if note else ""))

    return {"job_id": job_id, "status": "queued", "message": "翻案重判已启动"}

@register_handler("override_non_knowledge")
async def _job_override_non_knowledge(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    # 与同步端点 override_non_knowledge 同源的惰性 import：worker 独立进程执行 handler，
    # 不会经过端点的函数体，必须在此重新导入（否则 NameError——修复预存在功能断点）。
    from app.api.routes_analysis import _classification_snapshot, _ensure_analysis_pipeline
    from app.services import classification_v2
    video_id = int(params["video_id"])
    note = str(params.get("note") or "")
    old_snapshot = params.get("old_snapshot")
    result = await _ensure_analysis_pipeline(
        video_id, job_id, force=False, include_analysis=False, force_classify=True,
    )
    clf = result.get("classification_v2") or {}
    with get_db() as db:
        new_snapshot = _classification_snapshot(db, classification_v2.for_job(db, video_id, job_id))
    return {
        "classification_v2": clf,
        "old_classification": old_snapshot,
        "current_classification": new_snapshot,
        "override_note": note,
    }

# ---- R3：分类缺口提案池（classification_candidates，kind='model_gap'）----

@router.get("/admin/classification-candidates")
def list_classification_candidates(status: str = "pending") -> dict[str, Any]:
    """同父同名聚合，并给待审批的草案提供合法父级选项。"""
    _require_admin()
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    with get_db() as db:
        rows = db.execute(
            """SELECT c.*, v.bvid, v.page_number, v.title AS video_title, vc.id AS current_classification_id,
                      vc.knowledge_status, vc.node_id, vc.path_text
               FROM classification_candidates c JOIN videos v ON v.id=c.video_id
               LEFT JOIN video_classifications vc ON vc.video_id=c.video_id AND vc.is_current=1
               WHERE c.kind='model_gap' AND c.status=? ORDER BY c.id""",
            (status,),
        ).fetchall()
        tree = taxonomy.get_tree(db, mode="all_active")
        parents_by_root = {
            root["id"]: [
                {"id": root["id"], "name": root["name"], "depth": 1},
                *[{"id": node["id"], "name": f"{root['name']} > {node['name']}", "depth": 2}
                  for node in root["children"] if node["depth"] == 2],
            ]
            for root in tree
        }
        for row in rows:
            draft = _proposal_data(row)
            parent = _resolve_proposal_parent(db, draft.get("proposed_parent_node_id"))
            name = str(draft.get("proposed_node") or "").strip()
            if not parent or not name:
                continue
            parent_id = int(parent["id"])
            root_id = taxonomy.l1_ancestor_id(db, parent_id)
            if status == "pending" and (
                row["knowledge_status"] != "knowledge" or row["node_id"] != root_id
                or row["classification_id"] not in (None, row["current_classification_id"])
                or _raw_material_reason(db, row["video_id"])
            ):
                continue
            key = (parent_id, taxonomy.normalize_node_name(name))
            group = groups.setdefault(key, {
                "key": f"{parent_id}:{key[1]}",
                "proposed_parent_node_id": parent_id,
                "parent_name": taxonomy.path_text(db, parent_id),
                "proposed_node": name,
                "proposed_depth": int(parent["depth"]) + 1,
                "parent_options": parents_by_root.get(root_id, []),
                "definition": "",
                "reason": "",
                "created_at": row["created_at"],
                "count": 0,
                "videos": [],
                "candidate_ids": [],
            })
            group["definition"] = group["definition"] or draft.get("definition") or ""
            group["reason"] = group["reason"] or draft.get("reason") or ""
            group["videos"].append({
                "video_id": row["video_id"], "bvid": row["bvid"], "page_number": row["page_number"],
                "title": row["video_title"], "current_path": row["path_text"] or "未分类",
            })
            group["candidate_ids"].append(row["id"])
            group["count"] += 1
    return {"items": sorted(groups.values(), key=lambda g: (-g["count"], g["proposed_node"]))}


@router.get("/admin/classification-candidates/suspicious")
def list_suspicious_no_fit_candidates(status: str = "pending") -> dict[str, Any]:
    """K5：可疑 no_fit 候选（弃选却无理由 / 解析不出，kind='suspicious_no_fit'）。

    与 model_gap 提案池分开列出：这些不是「需要新簇」，而是「模型没答上来/弃选无理由」，
    供管理员复核后决定重判或忽略；可被后续重判覆盖（status=rejected）。只读不写。
    """
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            """
            SELECT c.id, c.video_id, c.kind, c.payload_json, c.status, c.admin_note,
                   c.resolved_by, c.resolved_at, c.created_at,
                   v.bvid, v.title AS video_title,
                   (SELECT vc.path_text FROM video_classifications vc
                    WHERE vc.video_id = v.id AND vc.is_current = 1 LIMIT 1) AS current_path
            FROM classification_candidates c
            JOIN videos v ON v.id = c.video_id
            WHERE c.kind = 'suspicious_no_fit'
              AND (:status = 'all' OR c.status = :status)
            ORDER BY c.id DESC
            """,
            {"status": str(status or "pending")},
        ).fetchall()
    items = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            payload = {}
        items.append({
            "id": row["id"],
            "video_id": row["video_id"],
            "bvid": row["bvid"],
            "video_title": row["video_title"],
            "current_path": row["current_path"] or "未分类",
            "signal": payload.get("signal"),
            "reason": payload.get("reason"),
            "raw_snippet": payload.get("raw_snippet"),
            "gap": payload.get("gap"),
            "status": row["status"],
            "admin_note": row["admin_note"],
            "resolved_by": row["resolved_by"],
            "resolved_at": row["resolved_at"],
            "created_at": row["created_at"],
        })
    return {"items": items}

@router.post("/admin/classification-candidates/{candidate_id}/reject")
def reject_classification_candidate(candidate_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """驳回一条分类缺口提案：status=rejected + admin_note，可填备注。"""
    admin = _require_admin()
    admin_name = str(admin.get("phone") or "").strip() or "admin"
    note = str((payload or {}).get("admin_note") or "").strip()
    with get_db() as db:
        row = db.execute(
            "SELECT id, status FROM classification_candidates WHERE id = ?", (int(candidate_id),)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="提案不存在")
        if str(row["status"] or "") == "rejected":
            return {"ok": True, "message": "该提案已是 rejected"}
        db.execute(
            "UPDATE classification_candidates SET status='rejected', admin_note=?, resolved_by=?, resolved_at=CURRENT_TIMESTAMP WHERE id=?",
            (note, admin_name, int(candidate_id)),
        )
    return {"ok": True, "candidate_id": int(candidate_id), "status": "rejected", "admin_note": note}


# ---- 骨架「说不」：type_gap 观察聚合、多视频确认成候选（管理端） ----

@router.get("/admin/type-gap-observations")
def list_type_gap_observations(status: str = "pending") -> dict[str, Any]:
    """骨架「说不」观察聚合（只读，仅 admin）。

    stage1 判定给出现有分析类型覆盖不到的缺口（type_gap 非 null）时，
    classifier_v2.record_type_gap_observation 已把观察落 type_gap_observations；
    本端点按结构缺口归组，展示每条来源视频及当前分类落点。count 按不同视频计——
    够 ≥2 条才可确认成候选（confirm_type_gap_candidate）。
    status=pending 只列未处理；all 全部（含已处理）。
    """
    _require_admin()
    include_handled = str(status or "pending").strip().lower() == "all"
    with get_db() as db:
        # 聚合走 classifier_v2.aggregate_type_gap_observations，与 confirm 同口径（按不同 video_id 计）
        aggregate = classifier_v2.aggregate_type_gap_observations(db, include_handled=include_handled)
        if include_handled:
            rows = db.execute("SELECT * FROM type_gap_observations").fetchall()
        else:
            rows = db.execute("SELECT * FROM type_gap_observations WHERE handled = 0").fetchall()
        video_ids = sorted({int(r["video_id"]) for r in rows})
        vinfo: dict[int, dict[str, Any]] = {}
        if video_ids:
            placeholders = ",".join("?" for _ in video_ids)
            for v in db.execute(
                f"SELECT id, bvid, page_number, title FROM videos WHERE id IN ({placeholders})", tuple(video_ids)
            ).fetchall():
                vinfo[int(v["id"])] = {"bvid": v["bvid"], "page_number": v["page_number"], "title": v["title"]}
            for c in db.execute(
                f"SELECT video_id, knowledge_status, path_text, analysis_type_id "
                f"FROM video_classifications WHERE is_current=1 AND video_id IN ({placeholders})",
                tuple(video_ids),
            ).fetchall():
                info = vinfo.get(int(c["video_id"]))
                if info is not None:
                    info["current_path"] = c["path_text"] or ""
                    info["current_type"] = c["analysis_type_id"] or ""
                    info["current_status"] = c["knowledge_status"]
    agg_by_structure = {a["structure"]: a for a in aggregate}
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        structure = r["structure"]
        g = groups.setdefault(structure, {
            "structure": structure,
            "count": 0, "video_ids": [], "observation_ids": [], "videos": [],
            "reason": r["reason"] or "", "first_created_at": r["created_at"],
        })
        vid = int(r["video_id"])
        if vid not in g["video_ids"]:
            g["video_ids"].append(vid)
            g["count"] += 1
        g["observation_ids"].append(int(r["id"]))
        info = vinfo.get(vid) or {}
        g["videos"].append({
            "video_id": vid,
            "bvid": info.get("bvid"),
            "page_number": info.get("page_number"),
            "title": info.get("title"),
            "current_path": info.get("current_path", "未分类"),
            "current_type": info.get("current_type"),
            "current_status": info.get("current_status"),
            "structure": structure,
            "reason": r["reason"] or "",
            "analysis_type_id": r["analysis_type_id"],
            "classifier_policy_version": r["classifier_policy_version"],
            "observation_id": int(r["id"]),
            "handled": int(r["handled"] or 0),
            "handled_by": r["handled_by"],
            "handled_at": r["handled_at"],
            "created_at": r["created_at"],
        })
    for structure, g in groups.items():
        g["videos"].sort(key=lambda v: v["video_id"])
        g["observation_ids"].sort()
        agg = agg_by_structure.get(structure)
        if agg is not None:
            g["agg_count"] = agg["count"]
        g["confirmable"] = g["count"] >= 2 and all(not v["handled"] for v in g["videos"])
    items = sorted(groups.values(), key=lambda g: (-g["count"], g["structure"]))
    return {"items": items, "total": len(items)}


@router.post("/admin/type-gap-observations/confirm")
def confirm_type_gap_candidate(payload: dict[str, Any]) -> dict[str, Any]:
    """管理员勾选 ≥2 个不同视频 + 填结构说明与理由 → 多视频确认成候选。

    复用 classifier_v2.confirm_type_candidate（≥2 视频铁律与 evidence 组装都在它里面，不改），
    写入 analysis_type_candidates（status='pending'）。
    """
    admin = _require_admin()
    admin_name = str(admin.get("phone") or "").strip() or "admin"
    video_ids = [int(v) for v in (payload.get("video_ids") or [])]
    structure = str(payload.get("structure") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    structure_note = f"{structure}：{reason}" if structure and reason else (structure or reason)
    with get_db() as db:
        try:
            candidate_id = classifier_v2.confirm_type_candidate(
                db, video_ids, structure_note, reason, confirmed_by=admin_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "candidate_id": candidate_id, "status": "pending", "video_count": len(video_ids)}


@router.post("/admin/type-gap-observations/{observation_id}/dismiss")
def dismiss_type_gap_observation(observation_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """把一条 type_gap 观察标记为已处理（不再出现在 pending 列表）。只改该行，不动候选。"""
    admin = _require_admin()
    admin_name = str(admin.get("phone") or "").strip() or "admin"
    note = str((payload or {}).get("note") or "").strip()[:500]
    with get_db() as db:
        row = db.execute("SELECT id FROM type_gap_observations WHERE id = ?", (int(observation_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="观察不存在")
        db.execute(
            "UPDATE type_gap_observations SET handled=1, handled_note=?, handled_by=?, handled_at=CURRENT_TIMESTAMP WHERE id=?",
            (note or None, admin_name, int(observation_id)),
        )
    return {"ok": True, "observation_id": int(observation_id), "handled": True}


@router.get("/admin/type-gap-candidates")
def list_type_gap_candidates(status: str = "pending") -> dict[str, Any]:
    """列出已确认的骨架候选（analysis_type_candidates，仅 admin，一直读不写）。"""
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            """
            SELECT * FROM analysis_type_candidates
            WHERE (:status = 'all' OR status = :status)
            ORDER BY id DESC
            """,
            {"status": str(status or "pending")},
        ).fetchall()
    items = []
    for row in rows:
        try:
            evidence = json.loads(row["evidence"] or "{}")
        except (json.JSONDecodeError, TypeError):
            evidence = {}
        items.append({
            "id": row["id"],
            "video_ids": evidence.get("video_ids") or [],
            "structure_note": evidence.get("structure_note") or "",
            "observations": evidence.get("observations") or [],
            "confirmed_by": evidence.get("confirmed_by"),
            "reason": row["reason"] or "",
            "status": row["status"],
            "admin_note": row["admin_note"],
            "reviewed_by": row["reviewed_by"],
            "reviewed_at": row["reviewed_at"],
            "created_at": row["created_at"],
        })
    return {"items": items}


@router.post("/admin/type-gap-candidates/{candidate_id}/review")
def review_type_gap_candidate(candidate_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """管理员对已确认候选标记状态（默认 accepted=已处理）。“新建骨架”的拍板不在本接口。"""
    admin = _require_admin()
    admin_name = str(admin.get("phone") or "").strip() or "admin"
    new_status = str((payload or {}).get("status") or "accepted").strip()
    note = str((payload or {}).get("note") or "").strip()[:500]
    with get_db() as db:
        row = db.execute("SELECT id, status FROM analysis_type_candidates WHERE id = ?", (int(candidate_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="候选不存在")
        db.execute(
            "UPDATE analysis_type_candidates SET status=?, admin_note=?, reviewed_by=?, reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
            (new_status, note or None, admin_name, int(candidate_id)),
        )
    return {"ok": True, "candidate_id": int(candidate_id), "status": new_status}


def _resolve_proposal_parent(db, proposed_parent_id: Any) -> dict[str, Any] | None:
    """只把曾经的一级提案映射到当前版本。二级父节点须仍然现役。"""
    try:
        node_id = int(proposed_parent_id)
    except (ValueError, TypeError, OverflowError):
        return None
    if not 0 < node_id <= 2**63 - 1:
        return None
    row = db.execute("SELECT * FROM taxonomy_nodes WHERE id=?", (node_id,)).fetchone()
    if not row:
        return None
    version_id = taxonomy._latest_published_version_id(db)
    if row["version_id"] == version_id:
        return row if row["depth"] in (1, 2) and row["content_status"] == "active" else None
    if row["depth"] != 1:
        return None
    return db.execute(
        """SELECT * FROM taxonomy_nodes WHERE version_id=? AND depth=1
           AND name=? AND content_status='active'""",
        (version_id, row["name"]),
    ).fetchone()


def _launch_rejudge_batch(rows: list[dict[str, Any]], admin_user_id: int) -> str | None:
    """把一批视频（含当前分类）投进批量重判 job，返回 job_id。

    供批量重判端点与 K3 认可流程共用；收尾诚实/断点续跑语义与 batch_rejudge 一致。
    """
    if not rows:
        return None

    job_id = create_job(
        "batch_rejudge", target_bvid=None, user_id=admin_user_id,
        params={"rows": [dict(r) for r in rows]},
    )
    return job_id

class ClassificationApproval(BaseModel):
    depth: Literal[2, 3]
    parent_node_id: int
    name: str = Field(min_length=1, max_length=40)
    definition: str = Field(min_length=1, max_length=80)
    focus: str = Field(default="", max_length=80)
    resume_missing: bool = False
    rejudge_other_pending: bool = False


def _proposal_data(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(row["payload_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


@router.post("/admin/classification-candidates/{candidate_id}/approve")
def approve_classification_candidate(candidate_id: int, payload: ClassificationApproval) -> dict[str, Any]:
    admin = _require_admin()
    admin_user_id = int(admin["id"])
    admin_name = str(admin.get("phone") or "").strip() or "admin"
    name, definition, focus = payload.name.strip(), payload.definition.strip(), payload.focus.strip()
    if not name or not definition or (payload.depth == 3 and focus):
        raise HTTPException(400, detail="分类名和定义不能为空，三级分类不能设置关注点")

    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM classification_candidates WHERE id=? AND kind='model_gap'", (candidate_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, detail="分类提案不存在")
        if row["status"] != "pending":
            raise HTTPException(409, detail="该提案已处理，请刷新")

        original = _proposal_data(row)
        old_parent = _resolve_proposal_parent(db, original.get("proposed_parent_node_id"))
        parent = _resolve_proposal_parent(db, payload.parent_node_id)
        original_name = str(original.get("proposed_node") or "").strip()
        if not old_parent or not parent or not original_name:
            raise HTTPException(400, detail="找不到提案的现役父节点或名称")
        root_id = taxonomy.l1_ancestor_id(db, old_parent["id"])
        if taxonomy.l1_ancestor_id(db, parent["id"]) != root_id:
            raise HTTPException(400, detail="新分类须留在原提案的一级学科下")

        grouped, assignments = [], {}
        siblings = db.execute(
            "SELECT * FROM classification_candidates WHERE kind='model_gap' AND status='pending'"
        ).fetchall()
        for proposal in siblings:
            draft = _proposal_data(proposal)
            if taxonomy.normalize_node_name(str(draft.get("proposed_node") or "")) != taxonomy.normalize_node_name(original_name):
                continue
            proposed_parent = _resolve_proposal_parent(db, draft.get("proposed_parent_node_id"))
            if not proposed_parent or proposed_parent["id"] != old_parent["id"]:
                continue
            video_id = int(proposal["video_id"])
            current = classification_v2.get_current(db, video_id)
            if not current or current["knowledge_status"] != "knowledge" or current["node_id"] != root_id:
                continue
            if proposal["classification_id"] is not None and proposal["classification_id"] != current["id"]:
                continue
            if _raw_material_reason(db, video_id):
                continue
            grouped.append(proposal["id"])
            assignments[video_id] = current
        if candidate_id not in grouped:
            raise HTTPException(409, detail="来源视频已不在原一级待细分，请刷新后复核")

        try:
            new_node_id = taxonomy.add_content_cluster(
                db, parent["id"], name, definition,
                note=f"\n{admin_name} 审批新增 depth={payload.depth}「{name}」（提案 #{candidate_id}）",
                depth=payload.depth,
            )
            if focus:
                prompt_modules.add_cluster_focus(db, new_node_id, focus)
            for video_id, current in assignments.items():
                classification_v2.set_classification(
                    db, video_id, "knowledge", new_node_id, current["analysis_type_id"],
                    source="manual_correction", reason=f"管理员确认分类提案 #{candidate_id}",
                    created_by=admin_name,
                )
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc

        db.executemany(
            """UPDATE classification_candidates SET status='accepted',admin_note=?,resolved_by=?,
               resolved_at=CURRENT_TIMESTAMP WHERE id=?""",
            [(f"建类并归档到节点 {new_node_id}", admin_name, cid) for cid in grouped],
        )
        remaining = db.execute(
            """SELECT v.id, v.bvid, v.title, v.creator_id, cr.name AS creator_name
               FROM video_classifications vc JOIN videos v ON v.id=vc.video_id
               LEFT JOIN creators cr ON cr.id=v.creator_id
               WHERE vc.is_current=1 AND vc.knowledge_status='knowledge' AND vc.node_id=?""",
            (root_id,),
        ).fetchall() if payload.rejudge_other_pending else []
        assigned_videos = [db.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone() for vid in assignments]

    resume_jobs, queue_errors, resumed_videos = [], [], set()
    if payload.resume_missing:
        from app.api.routes_analysis.analysis import _chain_db_snapshot
        from app.services.paragraph_summary import PARAGRAPH_EXCLUSION_GROUP, get_paragraph_summary_bundle

        for video in assigned_videos:
            vid = int(video["id"])
            target = _job_target_key(video)
            steps = _chain_db_snapshot(vid)["steps"]
            needed = []
            if not get_paragraph_summary_bundle(vid)["has_outline"]:
                needed.append(("resume_classified_paragraph", PARAGRAPH_EXCLUSION_GROUP))
            if any(steps[step]["status"] != "completed" for step in ("typed_analysis", "components")):
                needed.append(("resume_classified_artifacts", None))
            for kind, group in needed:
                try:
                    job_id = create_job(kind, target_bvid=target, user_id=admin_user_id,
                                        params={"video_id": vid}, exclusion_group_override=group)
                    resume_jobs.append(job_id)
                    resumed_videos.add(vid)
                except HTTPException as exc:
                    queue_errors.append({"video_id": vid, "kind": kind, "error": exc.detail})
    try:
        rejudge_job_id = _launch_rejudge_batch(remaining, admin_user_id)
    except HTTPException as exc:
        rejudge_job_id = None
        queue_errors.append({"error": exc.detail})
    return {
        "ok": True, "cluster_id": new_node_id, "parent": parent["name"], "cluster": name,
        "accepted_candidate_ids": grouped, "classified_video_ids": sorted(assignments),
        "resume_job_ids": resume_jobs, "resume_video_ids": sorted(resumed_videos), "queue_errors": queue_errors,
        "rejudge_job_id": rejudge_job_id, "rejudge_count": len(remaining) if rejudge_job_id else 0,
    }


@register_handler("resume_classified_paragraph")
async def _job_resume_classified_paragraph(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.routes_analysis.analysis import _assert_analysis_generation_gate
    from app.api.routes_video.upload import generate_paragraph_summary

    video_id = int(params["video_id"])
    with get_db() as db:
        _assert_analysis_generation_gate(db, video_id, require_formal=True, require_knowledge=True)
    paragraph = await generate_paragraph_summary(str(video_id))
    return {"video_id": video_id, "paragraph_status": paragraph["status"]}


@register_handler("resume_classified_artifacts")
async def _job_resume_classified_artifacts(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.routes_analysis.analysis import (
        _assert_analysis_generation_gate, _chain_db_snapshot, _job_generate_artifact, _job_restructure_analysis,
    )

    video_id = int(params["video_id"])
    with get_db() as db:
        _assert_analysis_generation_gate(db, video_id, require_formal=True, require_knowledge=True)
    snapshot = _chain_db_snapshot(video_id)
    if snapshot["steps"]["typed_analysis"]["status"] != "completed":
        return await _job_generate_artifact(
            job_id, {"video_id": video_id, "artifact_type": "analysis", "force": False},
        )
    if snapshot["steps"]["components"]["status"] != "completed":
        existing = snapshot["analysis"]
        return await _job_restructure_analysis(job_id, {
            "video_id": video_id, "analysis_id": existing["id"], "content_markdown": existing["content_markdown"],
        })
    return {"video_id": video_id, "status": "existing"}
