"""18B/E5-3 官方正式版本链：状态定义 + 转正/降级 + 消费端可见性过滤器。

产品语义（冻结，见 docs/task-18b-e5-official-version-chain.md）：
- 官方线 = 系统/官方分析线（typed-writing:*/official-subcategory:*/official-auto:*）。
  用户自制 prompt 的分析（user-custom:* 及其它模板）是独立创作，不进版本链。
- 每视频官方线恰好一个「当前系统正式版」；其余官方线产物为「系统历史版本」，
  只读、仅管理员可追溯；用户自制/其它为第三类，同样不混入官方历史。
- 本模块只做「机械状态」：谁当前、谁历史、谁用户；合格与否由迁移/验收流程判定
  （见 scripts/migrate_18b_official_version_chain.py），不在此猜选。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

# version_status 取值（写入 analyses.version_status）
VERSION_STATUS_CURRENT = "current"      # 当前系统正式版
VERSION_STATUS_SUPERSEDED = "superseded"  # 系统历史版本（曾被正式/候选，均只读）
VERSION_STATUS_USER = "user"            # 用户自制 / 其它非官方分析

# 官方线模板前缀（B3 约定：typed-writing 两 pass；旧 B3 小分类模板；official-auto 官方专属）
OFFICIAL_LINE_PREFIXES = (
    "typed-writing:",
    "official-subcategory:",
    "official-auto:",
)

# 当前版/历史版/用户版 的中文标签（管理界面展示用）
VERSION_STATUS_LABELS = {
    VERSION_STATUS_CURRENT: "当前正式版",
    VERSION_STATUS_SUPERSEDED: "系统历史版本（已被当前版替代）",
    VERSION_STATUS_USER: "用户自制/其它非官方",
}


def is_official_line(prompt_template_id: str | None) -> bool:
    """是否属于系统/官方分析线（版本链治理范围）。"""
    template_id = str(prompt_template_id or "")
    return any(template_id.startswith(prefix) for prefix in OFFICIAL_LINE_PREFIXES)


def official_line_sql(alias: str = "a") -> str:
    """SQL 片段：判断某 analyses 行是否属于官方线。alias 为表别名。"""
    conds = " OR ".join(f"{alias}.prompt_template_id LIKE '{prefix}%'" for prefix in OFFICIAL_LINE_PREFIXES)
    return f"({conds})"


def current_official_sql(alias: str = "a") -> str:
    """公开与下游共用的当前正式行条件；候选/历史不能遮蔽有效当前版。"""
    return (f"{alias}.is_official=1 AND {alias}.version_status='current' "
            f"AND {alias}.publication_status='published' AND {official_line_sql(alias)}")


def current_analysis_row(db: sqlite3.Connection, video_id: int) -> dict[str, Any] | None:
    """取该视频当前系统正式版（is_official=1 且官方线）；无则 None。"""
    row = db.execute(
        f"""
        SELECT a.* FROM analyses a
        WHERE a.video_id = ? AND {current_official_sql('a')}
        ORDER BY a.id DESC LIMIT 1
        """,
        (video_id,),
    ).fetchone()
    return dict(row) if row else None


def current_analysis_id(db: sqlite3.Connection, video_id: int) -> int | None:
    row = current_analysis_row(db, video_id)
    return int(row["id"]) if row else None


def set_version_status(db: sqlite3.Connection, analysis_id: int, status: str) -> None:
    """显式写入 version_status（只接受受控取值）。"""
    if status not in (VERSION_STATUS_CURRENT, VERSION_STATUS_SUPERSEDED, VERSION_STATUS_USER):
        raise ValueError(f"未知 version_status: {status}")
    db.execute(
        "UPDATE analyses SET version_status = ? WHERE id = ?",
        (status, analysis_id),
    )


def _is_qualified_content(db: sqlite3.Connection, analysis_id: int) -> bool:
    """机械合格判据（迁移/验收共用，不调模型）：正文非空 + 结构化 pass 完成。

    用于审计、异常候选人工清单与转正前的最低完整性门禁；不在此判断文章语义质量。
    """
    row = db.execute(
        "SELECT content_markdown, content_json FROM analyses WHERE id = ?",
        (analysis_id,),
    ).fetchone()
    if not row or not str(row.get("content_markdown") or "").strip():
        return False
    try:
        cj = json.loads(row.get("content_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(cj, dict):
        return False
    structure = cj.get("structure")
    return isinstance(structure, dict) and structure.get("status") == "completed"


def promote_to_current(db: sqlite3.Connection, video_id: int, analysis_id: int) -> None:
    """把 analysis_id 设为该视频当前系统正式版（同一事务内由调用方保证）。

    - 新当前版：is_official=1 + version_status='current'
    - 原当前版（若有且不同）：is_official=0 + version_status='superseded'
    - 其它官方线候选：version_status='superseded'
    - 非官方线（用户自制/其它）：version_status='user'
    幂等：analysis_id 已是当前版时直接返回。
    """
    target = db.execute(
        "SELECT id, video_id, is_official, version_status, prompt_template_id FROM analyses WHERE id = ?",
        (analysis_id,),
    ).fetchone()
    if not target or int(target["video_id"]) != video_id:
        raise ValueError("分析不存在或不属于该视频")
    # EA-08：只有完整、可消费的官方候选才可以替换 current。这里必须在任何
    # is_official 翻转之前检查，避免 partial/failed/空正文把已经合格的当前版挤掉。
    # 这只是机械完整性，不重新解释产品质量判据。
    if not _is_qualified_content(db, analysis_id):
        raise ValueError("候选分析正文为空或组件结构未完成，不能替换当前正式版")
    # 18B/E5-3：只有官方线分析可成为「当前系统正式版」；用户自制/其它非官方分析
    # （user-custom:*、自定义实验等）是独立创作，不得被并入或自动转正。
    if not is_official_line(target.get("prompt_template_id")):
        raise ValueError("非官方线分析不能设为当前正式版（用户自制/实验产物独立创作）")
    from app.services.safety_refusal import resolve_if_published
    if target["is_official"] and target.get("version_status") == VERSION_STATUS_CURRENT:
        resolve_if_published(db, video_id, "analysis")
        return
    # 原当前版降级
    db.execute(
        "UPDATE analyses SET is_official = 0, version_status = ? WHERE video_id = ? AND is_official = 1",
        (VERSION_STATUS_SUPERSEDED, video_id),
    )
    # 其它官方线候选标记为历史
    db.execute(
        f"""
        UPDATE analyses SET version_status = ?
        WHERE video_id = ? AND is_official = 0 AND {official_line_sql('analyses')}
        """,
        (VERSION_STATUS_SUPERSEDED, video_id),
    )
    # 非官方线标记为用户/其它
    db.execute(
        f"""
        UPDATE analyses SET version_status = ?
        WHERE video_id = ? AND is_official = 0 AND NOT ({official_line_sql('analyses')})
        """,
        (VERSION_STATUS_USER, video_id),
    )
    # 新当前版
    db.execute(
        "UPDATE analyses SET is_official = 1, version_status = ? WHERE id = ?",
        (VERSION_STATUS_CURRENT, analysis_id),
    )

    resolve_if_published(db, video_id, "analysis")

def analysis_version_status_rows(db: sqlite3.Connection, video_id: int) -> dict[str, list[dict[str, Any]]]:
    """该视频版本链全量（管理员只读视图的数据源）。

    返回 {current: [...], superseded: [...], user: [...]}，每行附 card_count 与
    该版是否曾被正式（由 is_official 在迁移前快照推断；迁移后当前版 is_official=1）。
    """
    rows = db.execute(
        "SELECT * FROM analyses WHERE video_id = ? ORDER BY id DESC",
        (video_id,),
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {
        VERSION_STATUS_CURRENT: [],
        VERSION_STATUS_SUPERSEDED: [],
        VERSION_STATUS_USER: [],
    }
    for r in rows:
        d = dict(r)
        status = d.get("version_status") or VERSION_STATUS_USER
        if not is_official_line(d.get("prompt_template_id")):
            status = VERSION_STATUS_USER
        d["card_count"] = db.execute(
            "SELECT COUNT(*) AS c FROM knowledge_points WHERE source_analysis_id = ?",
            (d["id"],),
        ).fetchone()["c"]
        d["comparison_count"] = _comparison_count_for_analysis(db, int(d["id"]))
        out.setdefault(status, []).append(d)
    return out


def _comparison_count_for_analysis(db: sqlite3.Connection, analysis_id: int) -> int:
    """引用了该分析观点卡的碰撞/比较数量（历史 PK/碰撞不删除，仅管理员统计可见）。"""
    card_ids = [
        int(r["id"])
        for r in db.execute(
            "SELECT id FROM knowledge_points WHERE source_analysis_id = ?", (analysis_id,)
        ).fetchall()
    ]
    if not card_ids:
        return 0
    count = 0
    for row in db.execute("SELECT source_point_ids FROM comparisons").fetchall():
        try:
            ids = json.loads(row["source_point_ids"] or "[]")
        except (TypeError, json.JSONDecodeError):
            continue
        if any(int(pid) in card_ids for pid in ids if str(pid).isdigit()):
            count += 1
    return count


# ---------------------------------------------------------------------------
# 消费端可见性（普通用户/匿名只能消费「当前正式版及其当前衍生物」）
# ---------------------------------------------------------------------------

def public_analysis_visibility_sql(alias: str = "a", video_alias: str = "v") -> str:
    """分析行对普通用户可见 ⇔ 它是该视频当前系统正式版，且其视频本身是合法知识资产。

    用于检索/搜索/碰撞等把 analyses 与其它表 JOIN 的读路径；
    管理员路径不经过此过滤器（走 admin 专用接口）。
    P7：叠加原料边界（未转正多P 原料不可见）与非知识边界（非知识视频无公开分析正文）。
    """
    from app.api.shared import _non_knowledge_condition, _visible_video_condition  # 延迟避免循环导入

    return (
        f"{current_official_sql(alias)} "
        f"AND {alias}.id = (SELECT id FROM analyses WHERE video_id = {video_alias}.id "
        f"AND {current_official_sql('analyses')} ORDER BY id DESC LIMIT 1)"
        f" AND {_visible_video_condition(video_alias)} AND NOT ({_non_knowledge_condition(video_alias)})"
    )


def public_card_visibility_sql(alias: str = "kp", video_alias: str = "v") -> str:
    """观点卡对普通用户可见 ⇔ 视频是合法知识资产 且（无来源分析的标准总结轻观点/用户增补
    或来源分析 = 当前正式版）。

    旧卡保留原 source_analysis_id（绝不迁改），只是对非管理员消费路径隐藏；
    管理员版本链视图不受此过滤影响。
    P7：叠加原料边界（未转正多P 原料的卡不可见）与非知识边界（非知识视频无公开卡）。
    """
    from app.api.shared import _non_knowledge_condition, _visible_video_condition  # 延迟避免循环导入

    return (
        # `status` 不是只有列表页才需要看的旧筛选条件：候选链在失败后会
        # 将卡标为 suppressed。若这里漏掉它，某个异常的 "published +
        # suppressed" 行仍可能从聚合/直达读取中露出。
        f"COALESCE({alias}.publication_status, 'published')='published' "
        f"AND COALESCE({alias}.status, 'active')='active' AND ({alias}.source_analysis_id IS NULL OR "
        f"{alias}.source_analysis_id = (SELECT id FROM analyses WHERE video_id = {video_alias}.id "
        f"AND is_official = 1 AND {official_line_sql('analyses')} ORDER BY id DESC LIMIT 1))"
        f" AND {_visible_video_condition(video_alias)} AND NOT ({_non_knowledge_condition(video_alias)})"
    )


def card_visibility_probe(db: sqlite3.Connection, video_id: int) -> dict[str, Any]:
    """当前版卡片状态探针（供「当前版尚无卡」显式展示）。"""
    current = current_analysis_row(db, video_id)
    current_cards = 0
    if current:
        current_cards = db.execute(
            "SELECT COUNT(*) AS c FROM knowledge_points WHERE source_analysis_id = ?",
            (current["id"],),
        ).fetchone()["c"]
    total_public = db.execute(
        f"""
        SELECT COUNT(*) AS c FROM knowledge_points kp
        JOIN videos v ON v.id = kp.video_id
        WHERE kp.video_id = ? AND {public_card_visibility_sql("kp", "v")}
        """,
        (video_id,),
    ).fetchone()["c"]
    return {
        "has_current": bool(current),
        "current_analysis_id": int(current["id"]) if current else None,
        "current_version_cards": current_cards,
        "total_public_cards": total_public,
    }
