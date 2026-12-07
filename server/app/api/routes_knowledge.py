"""Knowledge v2 routes: 学科树 / 视频新分类 / 作者主领域投影 / 管理员锁定与纠错（阶段2）

全部为新增端点，不改旧端点行为。读取端点在功能开关 OFF 时仍可用
（管理员/预览需要），响应带 feature_enabled 告知前端是否切换新读取。
"""
from .shared import *

import json

from app.core.config import load_features
from app.services import classification_v2, content_review, creator_projection, taxonomy

router = APIRouter()

# 作者信息区小字文案（阶段2 冻结口径：投影是统计结果，不是身份）
DOMAIN_PROJECTION_CAPTION = "本站目前收录作者视频的主领域"


def _feature_enabled() -> bool:
    return bool(load_features().get("knowledge_v2_read", False))


class DomainLockPayload(BaseModel):
    reason: str


class RecomputePayload(BaseModel):
    creator_key: str | None = None


class CorrectClassificationPayload(BaseModel):
    knowledge_status: str
    node_id: int | None = None
    path: list[str] | None = None
    analysis_type_id: str | None = None
    confidence: float | None = None
    reason: str | None = None


class ReviewVotePayload(BaseModel):
    choice: str  # A=分析正确 B=原始材料正确 C=都不对需管理员核查


class ReviewResolvePayload(BaseModel):
    action: str  # manual_edit/rerun_model/keep_analysis/material_flagged/closed
    note: str | None = None


@router.get("/knowledge/taxonomy/tree")
def knowledge_taxonomy_tree(include_inactive: str = "0") -> dict[str, Any]:
    """学科树（公开）。默认走动态「有内容才显示」口径；include_inactive=1 需 admin 看全量。"""
    want_inactive = str(include_inactive).strip().lower() in ("1", "true", "yes")
    if want_inactive:
        _require_admin()
    with get_db() as db:
        tree = taxonomy.get_tree(db, include_inactive=want_inactive)
        if not want_inactive:
            # 分类可见性统一：展示层套用动态口径（有内容节点 + 祖先；空 active 与废弃节点不显示）
            visible = taxonomy.visible_node_ids(db, _visible_video_condition("v"))
            tree = taxonomy.prune_tree_by_ids(tree, visible)
    return {"tree": tree, "feature_enabled": _feature_enabled()}


@router.get("/knowledge/taxonomy/map-stats")
def knowledge_taxonomy_map_stats() -> dict[str, Any]:
    """知识地图数据（公开读）：有当前知识视频的学科节点 + 聚合视频数 + 坐标 + 分析类型。

    - count = 归入该节点及其子孙的当前知识视频数（video_classifications.is_current=1
      AND knowledge_status='knowledge'）；
    - 只返回 count>0 的节点及必要祖先（产品规则：空节点不显示）；
    - 坐标取 node_coordinates 最新一行（版本化，只增不改），可能为 None，
      前端按原型坐标配置兜底；
    - analysis_types 随响应一并返回（现行 10 种分析类型，前端类型 tabs 数据源）。
    """
    with get_db() as db:
        nodes: list[dict[str, Any]] = []
        version_id = taxonomy._latest_published_version_id(db)
        if version_id is not None:
            rows = db.execute(
                """
                SELECT n.id, n.node_key, n.name, n.parent_id, n.depth, n.definition,
                       c.x_center, c.y_center
                FROM taxonomy_nodes n
                LEFT JOIN node_coordinates c ON c.id = (
                    SELECT id FROM node_coordinates WHERE node_id = n.id ORDER BY id DESC LIMIT 1
                )
                WHERE n.version_id = ?
                ORDER BY n.id
                """,
                (version_id,),
            ).fetchall()
            direct: dict[int, int] = {}
            for row in db.execute(
                f"""
                SELECT vc.node_id, COUNT(*) AS cnt
                FROM video_classifications vc
                JOIN videos v ON v.id = vc.video_id
                WHERE vc.is_current = 1 AND vc.knowledge_status = 'knowledge' AND vc.node_id IS NOT NULL
                  AND {_visible_video_condition('v')}
                GROUP BY vc.node_id
                """
            ).fetchall():
                direct[int(row["node_id"])] = int(row["cnt"])

            keep = taxonomy.visible_node_ids(db, _visible_video_condition("v"))
            rows = [r for r in rows if int(r["id"]) in keep]
            by_id = {int(r["id"]): r for r in rows}
            children: dict[int, list[int]] = {}
            for r in rows:
                if r["parent_id"] is not None:
                    children.setdefault(int(r["parent_id"]), []).append(int(r["id"]))

            # 自底向上聚合：count = 自身直下视频 + 各子孙聚合值
            agg: dict[int, int] = {}
            for r in sorted(rows, key=lambda x: -int(x["depth"])):
                nid = int(r["id"])
                agg[nid] = direct.get(nid, 0) + sum(agg.get(cid, 0) for cid in children.get(nid, []))

            # 分类可见性统一：图上显示集合 = 有内容的节点 + 其全部祖先（排除废弃 inactive 节点）
            # （与 map-stats 旧的 count>0 口径同源，抽成 taxonomy.visible_node_ids 复用；
            #   差别：废弃/合并节点即使有内容也不显示，见 task-taxonomy-visibility-unification.md）
            keep = taxonomy.visible_node_ids(db, _visible_video_condition("v"))

            def _path_text(nid: int) -> str:
                names: list[str] = []
                cur: int | None = nid
                seen: set[int] = set()
                while cur is not None and cur not in seen:
                    seen.add(cur)
                    row = by_id.get(cur)
                    if not row:
                        break
                    names.append(str(row["name"]))
                    cur = int(row["parent_id"]) if row["parent_id"] is not None else None
                return " > ".join(reversed(names))

            for r in rows:
                nid = int(r["id"])
                if nid not in keep:
                    continue
                nodes.append({
                    "node_id": nid,
                    "node_key": str(r["node_key"]),
                    "name": str(r["name"]),
                    "depth": int(r["depth"]),
                    "parent_id": int(r["parent_id"]) if r["parent_id"] is not None else None,
                    "count": agg.get(nid, 0),
                    "path_text": _path_text(nid),
                    "desc": str(r["definition"] or ""),
                    "x": float(r["x_center"]) if r["x_center"] is not None else None,
                    "y": float(r["y_center"]) if r["y_center"] is not None else None,
                })

        analysis_types = [
            {"type_id": str(t["type_id"]), "name_zh": str(t["name_zh"])}
            for t in db.execute(
                "SELECT type_id, name_zh FROM analysis_types WHERE status = 'active' ORDER BY rowid"
            ).fetchall()
        ]
    return {
        "nodes": nodes,
        "analysis_types": analysis_types,
        "feature_enabled": _feature_enabled(),
    }


@router.get("/knowledge/videos/{video_key}/classification")
def knowledge_video_classification(video_key: str) -> dict[str, Any]:
    """视频当前生效的新分类（公开读）。无记录返回 knowledge_status='unclassified'。"""
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        _require_readable_video(db, video_id)
        row = classification_v2.get_current(db, video_id)
        if not row:
            return {
                "video_id": video_id,
                "knowledge_status": "unclassified",
                "synthesized": True,
                "completion_status": "not_started",
                "node_id": None,
                "node_name": None,
                "path_text": None,
                "analysis_type_id": None,
                "analysis_type_name": None,
                "feature_enabled": _feature_enabled(),
            }
        node_name = None
        if row["node_id"] is not None:
            node = db.execute(
                "SELECT name FROM taxonomy_nodes WHERE id = ?", (row["node_id"],)
            ).fetchone()
            node_name = node["name"] if node else None
        type_name = None
        if row["analysis_type_id"]:
            atype = db.execute(
                "SELECT name_zh FROM analysis_types WHERE type_id = ?", (row["analysis_type_id"],)
            ).fetchone()
            type_name = atype["name_zh"] if atype else None
        segments = None
        if row["knowledge_status"] == "knowledge" and row["node_id"] is not None:
            segments = taxonomy.path_segments(db, int(row["node_id"]))
        return {
            "video_id": video_id,
            "knowledge_status": row["knowledge_status"],
            "synthesized": False,
            "completion_status": classification_v2.completion_state(db, row),
            "node_id": row["node_id"],
            "node_name": node_name,
            "path_text": row["path_text"],
            "path_segments": segments,
            "analysis_type_id": row["analysis_type_id"],
            "analysis_type_name": type_name,
            "source": row["source"],
            "confidence": row["confidence"],
            "reason": row["reason"],
            "classification_version": row["classification_version"],
            "feature_enabled": _feature_enabled(),
        }


def _shadow_markdown(parsed_json: str | None) -> str:
    """兼容阶段 3 协议的影子分析正文读取。

    影子结果不进入旧 analyses 表。这里仅为管理员预览将协议 JSON 转成
    StructuredAnalysis 可消费的 markdown；不做任何模型修补或改写。
    """
    if not parsed_json:
        return ""
    try:
        payload = json.loads(parsed_json)
    except (TypeError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    direct = payload.get("analysis_markdown")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    sections = payload.get("sections")
    if not isinstance(sections, list):
        return ""
    blocks: list[str] = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        title = str(section.get("title") or "").strip()
        markdown = str(section.get("markdown") or "").strip()
        if title:
            blocks.append(f"## {title}")
        if markdown:
            blocks.append(markdown)
    return "\n\n".join(blocks).strip()


def _shadow_sections(parsed_json: str | None) -> list[dict[str, str]]:
    """管理员预览使用的章节锚点清单，不向前端泄漏整份协议 JSON。"""
    try:
        payload = json.loads(parsed_json or "{}")
    except (TypeError, json.JSONDecodeError):
        return []
    sections = payload.get("sections") if isinstance(payload, dict) else None
    if not isinstance(sections, list):
        return []
    return [
        {"section_id": str(s.get("section_id") or ""), "title": str(s.get("title") or "")}
        for s in sections
        if isinstance(s, dict) and s.get("section_id") and s.get("title")
    ]


def _composition_preview(db, composition_id: int | None) -> dict[str, Any] | None:
    """管理员验收用的真实 Prompt 快照；只读，不重新组装也不调用模型。"""
    if not composition_id:
        return None
    composition = db.execute(
        "SELECT * FROM prompt_compositions WHERE id = ?", (int(composition_id),)
    ).fetchone()
    if not composition:
        return None
    try:
        refs = json.loads(composition["modules_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        refs = []
    ids = [int(ref["module_id"]) for ref in refs if isinstance(ref, dict) and ref.get("module_id")]
    module_by_id: dict[int, Any] = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        rows = db.execute(
            f"SELECT id, layer, module_key, version, content FROM prompt_modules WHERE id IN ({placeholders})",
            tuple(ids),
        ).fetchall()
        module_by_id = {int(module["id"]): module for module in rows}
    modules = []
    for ref in refs:
        if not isinstance(ref, dict) or not ref.get("module_id"):
            continue
        module = module_by_id.get(int(ref["module_id"]))
        modules.append({
            "layer": str(ref.get("layer") or (module["layer"] if module else "")),
            "module_key": str(ref.get("module_key") or (module["module_key"] if module else "")),
            "version": ref.get("version") if ref.get("version") is not None else (module["version"] if module else None),
            "content": str(module["content"] or "") if module else "（历史模块内容已不可用）",
        })
    return {
        "composition_id": int(composition["id"]),
        "final_hash": composition["final_hash"],
        "composer_version": composition["composer_version"],
        "protocol_version": composition["protocol_version"],
        "modules": modules,
        "final_prompt": composition["final_prompt"],
    }


@router.get("/admin/knowledge/videos/{video_key}/shadow-analysis")
def admin_shadow_analysis_preview(video_key: str) -> dict[str, Any]:
    """管理员读取一条视频最新的阶段 3 类型化分析影子结果。

    这是验收入口，而不是发布入口：普通用户永远不会通过此接口看到影子
    分析，也不会把结果写回旧官方 analyses 表。
    """
    _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        row = db.execute(
            """
            SELECT si.*, sb.name AS batch_name, sb.status AS batch_status,
                   tn.name AS node_name, at.name_zh AS analysis_type_name
            FROM shadow_items si
            JOIN shadow_batches sb ON sb.id = si.batch_id
            LEFT JOIN taxonomy_nodes tn ON tn.id = si.node_id
            LEFT JOIN analysis_types at ON at.type_id = si.analysis_type_id
            WHERE si.video_id = ?
              AND sb.kind = 'typed_analysis'
              AND si.item_status IN ('done', 'degraded')
            ORDER BY si.updated_at DESC, si.id DESC
            LIMIT 1
            """,
            (video_id,),
        ).fetchone()
        prompt = _composition_preview(db, row["composition_id"] if row else None)
    if not row:
        return {"video_id": video_id, "item": None}

    item = dict(row)
    return {
        "video_id": video_id,
        "item": {
            "id": item["id"],
            "batch_name": item["batch_name"],
            "batch_status": item["batch_status"],
            "item_status": item["item_status"],
            "path_text": item["path_text"],
            "node_name": item["node_name"],
            "analysis_type_id": item["analysis_type_id"],
            "analysis_type_name": item["analysis_type_name"],
            "confidence": item["confidence"],
            "provider": item["provider"],
            "model": item["model"],
            "created_at": item["created_at"],
            "updated_at": item["updated_at"],
            "warnings_json": item["warnings_json"],
            "content_markdown": _shadow_markdown(item["parsed_json"]),
            "sections": _shadow_sections(item["parsed_json"]),
            "prompt": prompt,
        },
    }


def _new_pipeline_analysis_row(db, video_id: int, analysis_id: int | None = None):
    """取一篇可追溯到写作 composition 的两 pass 分析。

    骨架打磨页只读这类新版分析：旧官方模板没有模块快照，不能伪装成
    “共同骨架 + 领域填充 + 最终 Prompt”的可比材料。
    """
    params: list[Any] = [video_id]
    where = "a.video_id=? AND a.prompt_template_id LIKE 'typed-writing:%'"
    if analysis_id is not None:
        where += " AND a.id=?"
        params.append(int(analysis_id))
    return db.execute(
        f"""
        SELECT a.*, v.title AS video_title, v.bvid, vc.path_text,
               vc.analysis_type_id, at.name_zh AS analysis_type_name
        FROM analyses a
        JOIN videos v ON v.id=a.video_id
        LEFT JOIN video_classifications vc ON vc.video_id=v.id AND vc.is_current=1
        LEFT JOIN analysis_types at ON at.type_id=vc.analysis_type_id
        WHERE {where}
        ORDER BY a.id DESC
        LIMIT 1
        """,
        tuple(params),
    ).fetchone()


@router.get("/admin/knowledge/videos/{video_key}/skeleton-workbench")
def admin_skeleton_workbench_video(video_key: str, analysis_id: int | None = None) -> dict[str, Any]:
    """骨架打磨工作台的只读材料。

    返回某一篇新版分析实际使用的 Prompt 快照和最终文章。前端据模块层级
    分别展示共同骨架、领域镜头与最终 Prompt，而不是临时重新组合一份。
    """
    _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        row = _new_pipeline_analysis_row(db, video_id, analysis_id)
        if not row:
            raise HTTPException(
                status_code=404,
                detail="该视频暂无可追溯 Prompt 快照的新两 pass 分析",
            )
        try:
            content_json = json.loads(row["content_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            content_json = {}
        writing = content_json.get("writing") if isinstance(content_json, dict) else {}
        composition_id = writing.get("composition_id") if isinstance(writing, dict) else None
        prompt = _composition_preview(db, composition_id)
    if not prompt:
        raise HTTPException(status_code=404, detail="该分析缺少已保存的写作 Prompt 快照")

    return {
        "video": {
            "id": int(row["video_id"]),
            "title": str(row["video_title"] or ""),
            "bvid": str(row["bvid"] or ""),
            "path_text": str(row["path_text"] or ""),
            "analysis_type_id": str(row["analysis_type_id"] or ""),
            "analysis_type_name": str(row["analysis_type_name"] or row["video_type"] or ""),
        },
        "analysis": {
            "id": int(row["id"]),
            "created_at": row["created_at"],
            "model_provider": row["model_provider"],
            "model_name": row["model_name"],
            "content_markdown": row["content_markdown"],
            "content_json": content_json,
        },
        "prompt": prompt,
    }


@router.get("/knowledge/creators/{creator_key}/domain-projection")
def knowledge_creator_domain_projection(creator_key: str) -> dict[str, Any]:
    """作者主领域统计投影（公开读）。"""
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM creator_domain_projection WHERE creator_id = ?", (creator_id,)
        ).fetchone()
        current_name = None
        if row and row["current_node_id"]:
            node = db.execute(
                "SELECT name FROM taxonomy_nodes WHERE id = ?", (row["current_node_id"],)
            ).fetchone()
            current_name = node["name"] if node else None
        suggested_name = None
        if row and row["suggested_node_id"]:
            node = db.execute(
                "SELECT name FROM taxonomy_nodes WHERE id = ?", (row["suggested_node_id"],)
            ).fetchone()
            suggested_name = node["name"] if node else None
    return {
        "creator_id": creator_id,
        "projection": row,
        "current_node_id": row["current_node_id"] if row else None,
        "current_domain_name": current_name,
        "suggested_node_id": row["suggested_node_id"] if row else None,
        "suggested_domain_name": suggested_name,
        "caption": DOMAIN_PROJECTION_CAPTION,
        "feature_enabled": _feature_enabled(),
    }


@router.get("/knowledge/creators/{creator_key}/filter-options")
def knowledge_creator_filter_options(creator_key: str) -> dict[str, Any]:
    """作者页筛选项（公开读）：实际涉及的第一层领域 + 非知识类 + 未分类。"""
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        options = creator_projection.filter_options(db, creator_id)
    options["feature_enabled"] = _feature_enabled()
    return options


@router.get("/knowledge/creators/{creator_key}/classification-map")
def knowledge_creator_classification_map(creator_key: str) -> dict[str, Any]:
    """作者可见单元的分类映射（公开读），供前端对 /creators/{key}/home 的 groups 做客户端筛选。

    key 与 groups 内视频行对齐：merged 主题单元用其合成 bvid（parent_bvid::merge_id），
    普通单分P 视频用其 bvid（即 group 的 bvid）。
    """
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        units = creator_projection._visible_units(db, creator_id)
        name_cache: dict[int, str | None] = {}
        mapping: dict[str, Any] = {}
        for unit in units:
            l1_id = None
            l1_name = None
            if unit["knowledge_status"] == "knowledge" and unit["node_id"] is not None:
                l1_id = taxonomy.l1_ancestor_id(db, int(unit["node_id"]))
                if l1_id not in name_cache:
                    row = db.execute(
                        "SELECT name FROM taxonomy_nodes WHERE id = ?", (l1_id,)
                    ).fetchone()
                    name_cache[l1_id] = row["name"] if row else None
                l1_name = name_cache[l1_id]
            mapping[unit["bvid"]] = {
                "video_id": int(unit["id"]),
                "knowledge_status": unit["knowledge_status"] or "unclassified",
                "l1_node_id": l1_id,
                "l1_name": l1_name,
            }
    return {
        "creator_id": creator_id,
        "map": mapping,
        "feature_enabled": _feature_enabled(),
    }


@router.post("/admin/knowledge/creators/{creator_key}/domain-lock")
def knowledge_creator_domain_lock(creator_key: str, payload: DomainLockPayload) -> dict[str, Any]:
    """锁定作者主领域（admin；reason 必填）。"""
    user = _require_admin()
    reason = (payload.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="锁定必须填写 reason")
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        try:
            result = creator_projection.lock_creator(
                db, creator_id, reason, locked_by=str(user.get("id"))
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "result": result}


@router.post("/admin/knowledge/creators/{creator_key}/domain-unlock")
def knowledge_creator_domain_unlock(creator_key: str) -> dict[str, Any]:
    """解锁作者主领域（admin），恢复自动规则并立即重算。"""
    user = _require_admin()
    creator_id = _resolve_creator_id(creator_key)
    with get_db() as db:
        try:
            result = creator_projection.unlock_creator(
                db, creator_id, unlocked_by=str(user.get("id"))
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "result": result}


@router.post("/admin/knowledge/creators/recompute")
def knowledge_creators_recompute(payload: RecomputePayload | None = None) -> dict[str, Any]:
    """重算作者主领域投影（admin）。body 带 creator_key 时只算单个，否则全量。"""
    _require_admin()
    with get_db() as db:
        if payload and payload.creator_key:
            creator_id = _resolve_creator_id(payload.creator_key)
            result = creator_projection.recompute_creator(db, creator_id)
            return {"ok": True, "scope": "single", "result": result}
        summary = creator_projection.recompute_all(db)
    return {"ok": True, "scope": "all", "summary": summary}


@router.post("/admin/knowledge/classifications/{video_key}/correct")
def knowledge_classification_correct(video_key: str, payload: CorrectClassificationPayload) -> dict[str, Any]:
    """管理员纠错（admin）：写 manual_correction 新版本 + 闭环 pending 用户异议。

    knowledge_status='knowledge' 时可用 node_id 或 path（名称路径，如 ["计算机科学","人工智能","大语言模型"]）定位节点。

    B17：纠错成功后、同一事务内清旧兼容门禁字段（sub_category 三件套）。
    新体系 video_classifications.is_current=1 才是现行真相；旧三字段只是兼容期兜底，
    人工纠错后不能让它覆盖新结论。对 knowledge / non_knowledge / unclassified 一致执行；
    非知识门禁由新 current 承担（shared._is_non_knowledge_video 认 video_classifications），
    这里只做机械清理，不回写旧字段、不碰旧自动判定函数。
    纠错失败（ValueError → 400）时本 with 块异常退出、get_db 不提交，旧字段与新分类都原样保留。
    """
    user = _require_admin()
    video_id = _resolve_video_id(video_key)
    knowledge_status = (payload.knowledge_status or "").strip()
    node_id = payload.node_id
    with get_db() as db:
        if knowledge_status == "knowledge" and node_id is None and payload.path:
            node = taxonomy.resolve_path(db, payload.path)
            if not node:
                raise HTTPException(status_code=400, detail=f"路径无法解析: {payload.path}")
            node_id = int(node["id"])
        try:
            new_id = classification_v2.correct_classification(
                db,
                video_id,
                knowledge_status,
                node_id,
                payload.analysis_type_id,
                reason=payload.reason,
                corrected_by=str(user.get("id")),
                confidence=payload.confidence,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # B17：纠错已成功后清旧兜底字段（三种合法纠错结果一致执行）
        db.execute(
            "UPDATE videos SET sub_category=NULL, sub_category_status=NULL, sub_category_status_reason=NULL WHERE id=?",
            (video_id,),
        )
        current = classification_v2.get_current(db, video_id)
    return {"ok": True, "classification_id": new_id, "current": current}


# ── 内容核查提示区（scanner-v1.5：发现、记录、用户端提示 + 投票 + 管理员闭环）──


@router.get("/knowledge/videos/{video_key}/review-items")
def knowledge_video_review_items(video_key: str) -> dict[str, Any]:
    """该视频最新 typed_analysis 影子批次关联的核查项（公开读）。

    含每项 A/B/C 计数与比例；登录用户附带自己的选择（匿名/未投票为 None）。
    无核查项时 items 为空列表，前端据此整体隐藏区域。
    """
    video_id = _resolve_video_id(video_key)
    user = _current_user()
    with get_db() as db:
        _require_readable_video(db, video_id)
        result = content_review.list_for_video(db, video_id, user_id=user.get("id"))
    result["feature_enabled"] = _feature_enabled()
    return result


@router.post("/knowledge/videos/{video_key}/review-items/{item_id}/vote")
def knowledge_video_review_vote(video_key: str, item_id: int, payload: ReviewVotePayload) -> dict[str, Any]:
    """核查项投票（需登录；匿名 401）。choice∈A/B/C，一人一票，改选覆盖。

    C 达到 5 个不同用户时自动 escalated 并创建管理员待办（幂等）。
    """
    user = _require_auth()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        _require_readable_video(db, video_id)
        item = db.execute(
            "SELECT video_id FROM content_review_items WHERE id = ?", (int(item_id),)
        ).fetchone()
        if not item or int(item["video_id"]) != video_id:
            raise HTTPException(status_code=404, detail="review item not found")
        try:
            result = content_review.vote(db, int(item_id), int(user["id"]), payload.choice)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.post("/admin/content-review/{item_id}/resolve")
def admin_content_review_resolve(item_id: int, payload: ReviewResolvePayload) -> dict[str, Any]:
    """管理员闭环（admin）：只写 action 流水 + status='resolved'，不改原始表述。"""
    user = _require_admin()
    with get_db() as db:
        try:
            result = content_review.resolve(
                db, int(item_id), payload.action, payload.note, actor=str(user.get("id"))
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/admin/content-review")
def admin_content_review_list(status: str = "") -> dict[str, Any]:
    """管理员核查项列表（admin）：按 status 过滤（open/escalated/resolved，空=全部）。"""
    _require_admin()
    status = (status or "").strip()
    if status and status not in ("open", "escalated", "resolved"):
        raise HTTPException(status_code=400, detail="invalid status filter")
    with get_db() as db:
        items = content_review.list_items(db, status=status or None)
    return {"items": items, "count": len(items)}
