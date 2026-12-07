"""概念/议题/子类目治理路由（routes_admin 子模块）。端点 concepts、issues、sub-category-drafts、backfill-categories。"""
from __future__ import annotations

from ..shared import *

router = APIRouter()

AUTO_SUB_CATEGORY_DRAFT_PREFIXES = ("official-auto:", "official-subcategory:")

def _is_auto_sub_category_draft_id(template_id: str) -> bool:
    return template_id.startswith(AUTO_SUB_CATEGORY_DRAFT_PREFIXES)

class BackfillVideoCategoriesPayload(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    delay_seconds: float = Field(default=0.7, ge=0, le=5)
    creator_id: int | None = None
    apply_aggregate: bool = False
    dry_run: bool = False

def _register_sub_category(sub_category: str) -> None:
    """让现有按 VIDEO_TYPES 过滤的管道在本进程内立即认识新小分类。"""
    if sub_category and sub_category not in VIDEO_TYPES:
        VIDEO_TYPES.append(sub_category)

# 小分类(框架·具体) → 大分类(作者领域) 显式映射。
# 二维模型(blueprint §24，2026-06-23 拍板)：前缀=分析框架(科普讲解/事件分析/观点论证…)
# 跨领域通用，**不再决定大分类**；大分类=作者领域，按小分类全名显式指定。
# 查不到再退回旧的前缀/别名逻辑(兼容历史命名)。新增小分类时补这张表。

SUBCATEGORY_PARENT_CATEGORY = {
    "事件分析·国际时政": "时政分析",
    "事件分析·金融资本": "金融投资",
    "观点论证·时政时评": "时政分析",
    "观点论证·历史史观": "历史文明研究",
    "持仓复盘·金融实操": "金融投资",
    "深度访谈·人物观点": "计算机AI类",
    "战役叙事·历史军事": "历史文明研究",
    "科普讲解·自然演化": "自然科学",
    "科普讲解·技术原理": "计算机AI类",
    "数据解读·社会民生": "社会分析",
    "实操演示·AI工具": "计算机AI类",
    "思想梳理·人文学术": "文化类",
    "观点论证·技术趋势": "计算机AI类",
    "数据解读·行业财经": "社会分析",
    "日常·美食测评": "通用类型",
    "观点论证·政经批判": "政治经济学",
    "现象解读·社会经济": "社会分析",
}

def _parent_category_for_sub_category(sub_category: str) -> str:
    name = (sub_category or "").strip()
    if name in SUBCATEGORY_PARENT_CATEGORY:
        return SUBCATEGORY_PARENT_CATEGORY[name]
    prefix = name.split("·", 1)[0].strip() if "·" in name else name
    if prefix in VIDEO_TYPES:
        return prefix
    alias_map = {
        "时政": "时政分析",
        "时评": "时政分析",
        "金融": "金融投资",
        "金融实操": "金融投资",
        "政治经济": "政治经济学",
        "历史": "历史文明研究",
        "科学": "自然科学",
        "自然科学": "自然科学",
        "计算机": "计算机AI类",
        "AI": "计算机AI类",
        "社会": "社会分析",
        "心理": "心理哲学",
        "哲学": "心理哲学",
        "文化": "文化类",
    }
    return alias_map.get(prefix, "通用类型")

try:
    # 服务重启后，从已转正模板恢复动态小分类；首次空库会由 init_db 稍后创建表。
    with get_db() as _category_db:
        for _category_row in _category_db.execute("SELECT DISTINCT video_type FROM prompt_templates").fetchall():
            _register_sub_category(str(_category_row["video_type"]))
except Exception:
    pass

@router.get("/admin/sub-category-drafts")
def list_auto_sub_category_drafts() -> dict[str, Any]:
    """Phase 2：列出自动元分析生成的待审小分类模板。"""
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            """
            SELECT *
            FROM prompt_templates
            WHERE (id LIKE 'official-auto:%' OR id LIKE 'official-subcategory:%')
              AND review_status='pending'
            ORDER BY updated_at DESC, created_at DESC
            """
        ).fetchall()
    return {"items": rows}

@router.post("/admin/sub-category-drafts/{template_id:path}/promote")
def promote_auto_sub_category_draft(template_id: str) -> dict[str, Any]:
    """Phase 2：把自动生成的待审小分类模板转正为该小分类默认模板。"""
    _require_admin()
    if not _is_auto_sub_category_draft_id(template_id):
        raise HTTPException(status_code=400, detail="只能转正自动生成的待审小分类模板")
    with get_db() as db:
        template = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
        if not template:
            raise HTTPException(status_code=404, detail="待审小分类模板不存在")
        sub_category = str(template["video_type"])
        parent_category = template.get("parent_category") or _parent_category_for_sub_category(sub_category)
        _register_sub_category(sub_category)
        db.execute("UPDATE prompt_templates SET is_default=0 WHERE video_type=?", (sub_category,))
        db.execute(
            """
            UPDATE prompt_templates
            SET parent_category=?, enabled=1, is_default=1, review_status='approved', name=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (parent_category, sub_category + "（官方）", template_id),
        )
        updated = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
    return {"ok": True, "template": updated}

@router.delete("/admin/sub-category-drafts/{template_id:path}")
def reject_auto_sub_category_draft(template_id: str) -> dict[str, Any]:
    """Phase 2：拒绝并删除自动生成的待审小分类模板。"""
    _require_admin()
    if not _is_auto_sub_category_draft_id(template_id):
        raise HTTPException(status_code=400, detail="只能删除自动生成的待审小分类模板")
    with get_db() as db:
        template = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
        if not template:
            raise HTTPException(status_code=404, detail="待审小分类模板不存在")
        db.execute("DELETE FROM prompt_templates WHERE id=?", (template_id,))
    return {"ok": True, "deleted_id": template_id, "sub_category": template.get("video_type") or ""}

@router.get("/admin/sub-category-unclassified")
def list_auto_sub_category_unclassified(limit: int = 200) -> dict[str, Any]:
    """Phase 2：按大分类列出已有标准总结、但还没有小分类的视频池。"""
    _require_admin()
    safe_limit = max(1, min(500, int(limit or 200)))
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.saved_at, v.published_at,
                   c.name AS creator_name,
                   {_video_type_expr('v')} AS parent_category,
                   s.created_at AS formal_summary_at
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN summaries s ON s.id = (
                SELECT s2.id
                FROM summaries s2
                WHERE s2.video_id = v.id
                  AND s2.summary_type='formal'
                  AND s2.is_official=1
                ORDER BY s2.created_at DESC
                LIMIT 1
            )
            WHERE (v.sub_category IS NULL OR v.sub_category = '')
              AND s.id IS NOT NULL
              AND {_visible_video_condition('v')}
            ORDER BY parent_category, s.created_at DESC, v.saved_at DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        parent = str(row.get("parent_category") or "通用类型")
        if parent not in grouped:
            grouped[parent] = {"parent_category": parent, "count": 0, "ready": False, "items": []}
        grouped[parent]["count"] += 1
        grouped[parent]["items"].append(row)
    for group in grouped.values():
        group["ready"] = int(group["count"]) >= 3
    items = sorted(grouped.values(), key=lambda item: (-int(item["count"]), str(item["parent_category"])))
    return {"items": items, "min_cluster_size": 3}

@router.post("/admin/sub-category-unclassified/{parent_category:path}/generate")
def generate_auto_sub_category_from_pool(parent_category: str) -> dict[str, Any]:
    """Phase 2：管理员对某个大分类待归类池手动触发元分析 job。"""
    _require_admin()
    from app.api.routes_analysis import trigger_subcategory_meta_job_for_parent

    result = trigger_subcategory_meta_job_for_parent(parent_category, {"source": "admin_manual"})
    return result

@router.put("/admin/videos/{video_key}/sub-category")
def classify_video_sub_category(video_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """开发期手动归类视频为小分类。
    两字段体系：video_type 保留为大分类，sub_category 存小分类名。
    小分类名格式如"时政·国际局势博弈分析"，前缀即大分类。
    """
    video_id = _resolve_video_id(video_key)
    _require_admin()
    sub_category = str(payload.get("sub_category") or "").strip()
    if not sub_category:
        raise HTTPException(status_code=400, detail="小分类名不能为空")
    _register_sub_category(sub_category)
    big_category = _parent_category_for_sub_category(sub_category)
    with get_db() as db:
        video = db.execute("SELECT id, title FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="视频不存在")
        # 更新视频的小分类（videos 表只有 sub_category，video_type 由 analyses/creator_preferences 推导）
        # 手动指定时清空"不建议类型化分析"状态
        db.execute(
            "UPDATE videos SET sub_category=?, sub_category_status=NULL, sub_category_status_reason=NULL WHERE id=?",
            (sub_category, video_id),
        )
        # 同步到已有的 analyses：video_type 设为大分类，sub_category 为小分类
        db.execute(
            "UPDATE analyses SET video_type=?, sub_category=? WHERE video_id=?",
            (big_category, sub_category, video_id),
        )
    return {"ok": True, "video_id": video_id, "video_title": video["title"], "sub_category": sub_category, "big_category": big_category}

@router.post("/admin/videos/backfill-categories")
async def backfill_video_categories(payload: BackfillVideoCategoriesPayload | None = None) -> dict[str, Any]:
    """一次性回填存量视频的 B站分区，供 Phase C 聚合使用。

    videos.category 只存单条视频自己的 B站分区信号，不经过我们的分类结论。
    """
    _require_admin()
    import asyncio

    from app.services.library import _video_partition_label

    payload = payload or BackfillVideoCategoriesPayload()
    where = ["(category IS NULL OR TRIM(category) = '')", "bvid IS NOT NULL", "TRIM(bvid) != ''"]
    params: list[Any] = []
    if payload.creator_id is not None:
        where.append("creator_id = ?")
        params.append(int(payload.creator_id))

    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT bvid, COUNT(*) AS video_count, MIN(id) AS sample_video_id
            FROM videos
            WHERE {' AND '.join(where)}
            GROUP BY bvid
            ORDER BY MAX(saved_at) DESC, MAX(id) DESC
            LIMIT ?
            """,
            (*params, int(payload.limit)),
        ).fetchall()

    stats: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(payload.dry_run),
        "limit": int(payload.limit),
        "delay_seconds": float(payload.delay_seconds),
        "creator_id": payload.creator_id,
        "unique_bvids": len(rows),
        "fetched": 0,
        "updated_bvids": 0,
        "updated_videos": 0,
        "skipped_no_partition": 0,
        "failed": 0,
        "failures": [],
        "samples": [],
        "affected_creator_ids": [],
        "aggregate_results": [],
    }
    affected_creator_ids: set[int] = set()

    for index, row in enumerate(rows):
        bvid = str(row["bvid"] or "").strip()
        if not bvid:
            continue
        try:
            metadata = await fetch_video_view(bvid)
            stats["fetched"] += 1
            label = _video_partition_label(metadata)
            if not label:
                stats["skipped_no_partition"] += 1
                if len(stats["samples"]) < 10:
                    stats["samples"].append({"bvid": bvid, "status": "no_partition"})
                continue

            with get_db() as db:
                blank_params: list[Any] = [bvid]
                blank_creator_clause = ""
                if payload.creator_id is not None:
                    blank_creator_clause = " AND creator_id = ?"
                    blank_params.append(int(payload.creator_id))
                blank_rows = db.execute(
                    f"""
                    SELECT id, creator_id
                    FROM videos
                    WHERE bvid = ?
                      AND (category IS NULL OR TRIM(category) = '')
                      {blank_creator_clause}
                    """,
                    tuple(blank_params),
                ).fetchall()
                if not payload.dry_run:
                    db.execute(
                        f"""
                        UPDATE videos
                        SET category = ?
                        WHERE bvid = ?
                          AND (category IS NULL OR TRIM(category) = '')
                          {blank_creator_clause}
                        """,
                        (label, *blank_params),
                    )

            updated_count = len(blank_rows)
            stats["updated_bvids"] += 1
            stats["updated_videos"] += updated_count
            for blank in blank_rows:
                if blank.get("creator_id") is not None:
                    affected_creator_ids.add(int(blank["creator_id"]))
            if len(stats["samples"]) < 10:
                stats["samples"].append(
                    {
                        "bvid": bvid,
                        "category": label,
                        "video_count": updated_count,
                        "dry_run": bool(payload.dry_run),
                    }
                )
        except Exception as exc:
            stats["failed"] += 1
            if len(stats["failures"]) < 20:
                stats["failures"].append({"bvid": bvid, "error": str(exc)[:300]})
        if payload.delay_seconds and index < len(rows) - 1:
            await asyncio.sleep(float(payload.delay_seconds))

    stats["affected_creator_ids"] = sorted(affected_creator_ids)
    if payload.apply_aggregate and not payload.dry_run:
        creator_ids = [int(payload.creator_id)] if payload.creator_id is not None else stats["affected_creator_ids"]
        for creator_id in creator_ids:
            stats["aggregate_results"].append(_apply_creator_aggregate_preference(int(creator_id)))
    return stats

# --- M4 tag 归一化：admin 概念合并工具 ---



# --- B/C: 议题归一化 admin 兜底 ---
