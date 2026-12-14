"""知识体系重构 阶段2：作者主领域统计投影服务。

口径（冻结条款 §4.5）：
- 只统计「当前生效且 knowledge_status='knowledge'」的视频分类；
- 计数单元 = 满足 _visible_video_condition 可见性口径的 videos 行
  （普通完整视频 1 行计 1；merged 主题单元 1 行计 1；未合并分P 不重复计）；
- 按第一层祖先（taxonomy.l1_ancestor_id）汇总证据数；
- 防抖：无当前领域时第一个有效单元建立暂定领域（打平取「首个有效证据最早出现」的领域，
  与 node_id 大小无关）；打平保持当前；新领域须领先至少 2 个有效单元才自动移动；
  auto 状态下知识证据归零时 current_node_id 清空为 NULL（页面显示"暂无"）；
- 锁定（status='locked'）时不移动 current_node_id，只把「按自动规则本会移动到的领域」
  写进 suggested_node_id / suggested_evidence_json；evidence_json 每次都更新。

投影是统计结果，不是作者永久身份；不写 creator_type_preferences 等任何旧字段。
约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接），写操作在调用方事务内提交。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.services import taxonomy

# 防抖阈值：新领域须领先当前领域至少 2 个有效单元才自动移动
MIN_LEAD_TO_MOVE = 2


def catalogue_units(conn: sqlite3.Connection, creator_id: int) -> list[dict[str, Any]]:
    return conn.execute("""SELECT id,bvid,source_type,knowledge_status,node_id
        FROM library_current WHERE creator_id=? AND public_visible=1 ORDER BY id""",
        (int(creator_id),)).fetchall()


def _visible_units(conn: sqlite3.Connection, creator_id: int) -> list[dict[str, Any]]:
    """作者名下可见计数单元（复用 _visible_video_condition 口径）及其当前分类。"""
    from app.api.shared import _visible_video_condition

    return conn.execute(
        f"""
        SELECT v.id, v.bvid, v.source_type,
               vc.knowledge_status, vc.node_id
        FROM videos v
        LEFT JOIN video_classifications vc ON vc.video_id = v.id AND vc.is_current = 1
        WHERE v.creator_id = ? AND {_visible_video_condition('v')}
        ORDER BY v.id
        """,
        (int(creator_id),),
    ).fetchall()


def _evidence_by_l1(conn: sqlite3.Connection, units: list[dict[str, Any]]) -> dict[int, int]:
    """knowledge 单元按第一层祖先汇总证据数：{l1_node_id: count}。"""
    evidence: dict[int, int] = {}
    for unit in units:
        if unit["knowledge_status"] != "knowledge" or unit["node_id"] is None:
            continue
        l1_id = taxonomy.l1_ancestor_id(conn, int(unit["node_id"]))
        evidence[l1_id] = evidence.get(l1_id, 0) + 1
    return evidence


def _auto_decision(
    current_node_id: int | None, evidence: dict[int, int]
) -> tuple[int | None, bool]:
    """按自动规则计算 (应有主领域, 是否相对 current 发生移动)。

    - 无证据 → 保持现状，不移动（调用方在 auto 状态下负责清空，见 recompute_creator）；
    - 无当前领域 → 证据最多者建立暂定领域；打平时取「首个有效证据最早出现」的领域
      （evidence 按计数单元 id 升序的首见顺序插入，min 对相同 key 取先出现者，
      与 node_id 大小无关）；
    - 打平或领先不足 MIN_LEAD_TO_MOVE → 保持当前；
    - 领先 >= MIN_LEAD_TO_MOVE → 移动。
    """
    if not evidence:
        return current_node_id, False
    best_node, best_count = min(evidence.items(), key=lambda item: -item[1])
    if current_node_id is None:
        return best_node, True
    current_count = evidence.get(int(current_node_id), 0)
    if best_node == int(current_node_id):
        return int(current_node_id), False
    if best_count - current_count >= MIN_LEAD_TO_MOVE:
        return best_node, True
    return int(current_node_id), False


def _upsert_projection(
    conn: sqlite3.Connection,
    creator_id: int,
    *,
    current_node_id: int | None,
    evidence: dict[int, int],
    unit_count: int,
    status: str,
    lock_reason: str | None = None,
    locked_by: str | None = None,
    suggested_node_id: int | None = None,
) -> None:
    evidence_json = json.dumps({str(k): v for k, v in sorted(evidence.items())}, ensure_ascii=False)
    suggested_evidence_json = evidence_json if suggested_node_id is not None else None
    conn.execute(
        """
        INSERT INTO creator_domain_projection
          (creator_id, current_node_id, evidence_json, unit_count, status,
           lock_reason, locked_by, locked_at, suggested_node_id, suggested_evidence_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, CASE WHEN ? = 'locked' THEN CURRENT_TIMESTAMP ELSE NULL END, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(creator_id) DO UPDATE SET
          current_node_id = excluded.current_node_id,
          evidence_json = excluded.evidence_json,
          unit_count = excluded.unit_count,
          status = excluded.status,
          lock_reason = excluded.lock_reason,
          locked_by = excluded.locked_by,
          locked_at = CASE WHEN excluded.status = 'locked' AND creator_domain_projection.status != 'locked'
                           THEN CURRENT_TIMESTAMP
                           WHEN excluded.status = 'locked' THEN creator_domain_projection.locked_at
                           ELSE NULL END,
          suggested_node_id = excluded.suggested_node_id,
          suggested_evidence_json = excluded.suggested_evidence_json,
          updated_at = CURRENT_TIMESTAMP
        """,
        (
            int(creator_id),
            current_node_id,
            evidence_json,
            int(unit_count),
            status,
            lock_reason,
            locked_by,
            status,
            suggested_node_id,
            suggested_evidence_json,
        ),
    )


def recompute_creator(conn: sqlite3.Connection, creator_id: int) -> dict[str, Any]:
    """重算单个作者的主领域投影并 upsert，返回 {creator_id, current_node_id, moved, evidence, suggested}。"""
    creator_id = int(creator_id)
    existing = conn.execute(
        "SELECT * FROM creator_domain_projection WHERE creator_id = ?", (creator_id,)
    ).fetchone()

    units = _visible_units(conn, creator_id)
    evidence = _evidence_by_l1(conn, units)
    current_node_id = int(existing["current_node_id"]) if existing and existing["current_node_id"] else None
    # 死坐标不参与防抖（2026-08-13）：current 指向的节点若已不属于最新 published 版本，
    # 它就不是一个"竞争中的有效领域"，而是一具尸体——但 _auto_decision 会拿它去比票数，
    # 而它的票数恒为 0（没有任何视频还指向它），于是新领域必须领先 >= MIN_LEAD_TO_MOVE(2)
    # 才能顶掉它。结果是**只有 1 条知识视频的作者被永久钉死在废弃节点上**。
    # 实测 2026-08-13：4E 清完分类侧的死坐标后，49 条作者投影里仍有 29 条指向 v1 节点，
    # recompute_all 跑一遍 moved=0——典型如 creator 11，现投影 v1「政治学」、
    # 证据是 v2「政治学」（同一学科、不同 node_id），只因 1 票之差永远换不过来。
    # 防抖的本意是防止两个**有效**领域反复横跳，不是守一个已经不存在的坐标。
    # 置为 None 后走 _auto_decision 的"无当前领域 → 直接采纳最高票"分支。
    if current_node_id is not None:
        latest = conn.execute(
            "SELECT MAX(id) AS m FROM taxonomy_versions WHERE status = 'published'"
        ).fetchone()
        node_row = conn.execute(
            "SELECT version_id FROM taxonomy_nodes WHERE id = ?", (current_node_id,)
        ).fetchone()
        latest_id = latest["m"] if latest else None
        if node_row is None or (latest_id is not None and int(node_row["version_id"]) != int(latest_id)):
            current_node_id = None
    if not evidence:
        # 知识证据归零：auto 状态清空主领域（页面显示"暂无"）；
        # locked 状态由下方分支保持锁定值，suggested 照常按空证据更新（为 None）
        decided_node, moved = None, current_node_id is not None
    else:
        decided_node, moved = _auto_decision(current_node_id, evidence)

    locked = bool(existing and existing["status"] == "locked")
    if locked:
        # 锁定：不移动 current，仅把自动规则的目标写进 suggested_*；证据照常更新
        suggested_node_id = decided_node if moved else None
        _upsert_projection(
            conn,
            creator_id,
            current_node_id=current_node_id,
            evidence=evidence,
            unit_count=len(units),
            status="locked",
            lock_reason=existing["lock_reason"],
            locked_by=existing["locked_by"],
            suggested_node_id=suggested_node_id,
        )
        moved = False
    else:
        _upsert_projection(
            conn,
            creator_id,
            current_node_id=decided_node,
            evidence=evidence,
            unit_count=len(units),
            status="auto",
            suggested_node_id=None,
        )
        suggested_node_id = None

    return {
        "creator_id": creator_id,
        "current_node_id": decided_node if not locked else current_node_id,
        "moved": moved,
        "evidence": evidence,
        "suggested": suggested_node_id,
    }


def recompute_all(conn: sqlite3.Connection) -> dict[str, Any]:
    """全量重算作者投影。

    遍历集合 = 有 knowledge 当前分类视频的作者 ∪ creator_domain_projection 已有行的作者：
    后者保证「有投影行但当前知识证据已归零」的作者也会被重算并清空为暂无。
    """
    rows = conn.execute(
        """
        SELECT creator_id FROM (
            SELECT v.creator_id AS creator_id
            FROM videos v
            JOIN video_classifications vc ON vc.video_id = v.id AND vc.is_current = 1
            WHERE vc.knowledge_status = 'knowledge' AND v.creator_id IS NOT NULL
            UNION
            SELECT creator_id FROM creator_domain_projection
        )
        ORDER BY creator_id
        """
    ).fetchall()
    results = [recompute_creator(conn, int(r["creator_id"])) for r in rows]
    return {
        "creators": len(results),
        "moved": sum(1 for r in results if r["moved"]),
        "results": results,
    }


def lock_creator(
    conn: sqlite3.Connection, creator_id: int, reason: str, locked_by: str | None
) -> dict[str, Any]:
    """锁定作者主领域（reason 必填）。锁定时把当前重算结果写入，但 status='locked'。"""
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("锁定必须填写 reason")
    creator_id = int(creator_id)
    result = recompute_creator(conn, creator_id)
    row = conn.execute(
        "SELECT * FROM creator_domain_projection WHERE creator_id = ?", (creator_id,)
    ).fetchone()
    conn.execute(
        """
        UPDATE creator_domain_projection
        SET status = 'locked', lock_reason = ?, locked_by = ?, locked_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE creator_id = ?
        """,
        (reason, str(locked_by) if locked_by is not None else None, creator_id),
    )
    result["status"] = "locked"
    result["current_node_id"] = int(row["current_node_id"]) if row and row["current_node_id"] else None
    return result


def unlock_creator(conn: sqlite3.Connection, creator_id: int, unlocked_by: str | None = None) -> dict[str, Any]:
    """解锁作者主领域，恢复自动规则；解锁后立即按自动规则重算一次。"""
    creator_id = int(creator_id)
    row = conn.execute(
        "SELECT * FROM creator_domain_projection WHERE creator_id = ?", (creator_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"creator_domain_projection 不存在 creator_id={creator_id}")
    conn.execute(
        """
        UPDATE creator_domain_projection
        SET status = 'auto', lock_reason = NULL, locked_by = NULL, locked_at = NULL,
            updated_at = CURRENT_TIMESTAMP
        WHERE creator_id = ?
        """,
        (creator_id,),
    )
    result = recompute_creator(conn, creator_id)
    result["status"] = "auto"
    result["unlocked_by"] = str(unlocked_by) if unlocked_by is not None else None
    return result


def filter_options(conn: sqlite3.Connection, creator_id: int) -> dict[str, Any]:
    """作者页筛选项：实际涉及的第一层知识领域 + 非知识类 + 未分类 + 总单元数。

    严格区分 non_knowledge（显式判定）与 unclassified（无当前分类记录或记录为 unclassified）。
    """
    creator_id = int(creator_id)
    units = catalogue_units(conn, creator_id)
    domain_counts: dict[int, int] = {}
    non_knowledge_count = 0
    unclassified_count = 0
    for unit in units:
        status = unit["knowledge_status"]
        if status == "knowledge" and unit["node_id"] is not None:
            l1_id = taxonomy.l1_ancestor_id(conn, int(unit["node_id"]))
            domain_counts[l1_id] = domain_counts.get(l1_id, 0) + 1
        elif status == "non_knowledge":
            non_knowledge_count += 1
        else:
            unclassified_count += 1

    domains: list[dict[str, Any]] = []
    for node_id, count in sorted(domain_counts.items(), key=lambda item: (-item[1], item[0])):
        row = conn.execute(
            "SELECT name FROM taxonomy_nodes WHERE id = ?", (node_id,)
        ).fetchone()
        domains.append({"node_id": node_id, "name": row["name"] if row else str(node_id), "count": count})

    return {
        "creator_id": creator_id,
        "domains": domains,
        "non_knowledge_count": non_knowledge_count,
        "unclassified_count": unclassified_count,
        "total_units": len(units),
    }
