"""知识体系重构 阶段2：视频新分类读写服务。

约束（冻结条款 §4.2-5）：
- knowledge 必须有 node_id + analysis_type_id；non_knowledge/unclassified 二者必须 NULL；
- knowledge 节点必须属于最新 published taxonomy 版本且处于 active；depth=1 为待细分，depth>=2 完成；domain_limited 分析类型
  按 analysis_types.limited_domain 校验节点的第一层祖先领域；
- 每视频至多一条 is_current=1（部分唯一索引兜底），改写时同事务内置旧记录为 0、
  插入新版本（classification_version = 旧版本 + 1），历史永不覆盖；
- path_text 用 taxonomy.path_text 落快照，改名不断链；
- 写入成功后自动重算该视频作者的主领域投影（无 creator 跳过）。
约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接），写操作在调用方事务内提交。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from app.services import taxonomy

KNOWLEDGE_STATUSES = ("unclassified", "knowledge", "non_knowledge")
SOURCES = ("mechanical_mapping", "mimo_classification", "manual_correction", "formal_analysis")


def non_knowledge_sql(alias: str = "v") -> str:
    """有现行分类时仅认新表；无现行记录才读历史字段。"""
    return f"""(CASE WHEN EXISTS (
        SELECT 1 FROM video_classifications vc WHERE vc.video_id={alias}.id AND vc.is_current=1
    ) THEN EXISTS (
        SELECT 1 FROM video_classifications vc WHERE vc.video_id={alias}.id
        AND vc.is_current=1 AND vc.knowledge_status='non_knowledge'
    ) ELSE COALESCE({alias}.sub_category='非知识类'
        AND {alias}.sub_category_status='not_recommended', 0) END)"""


def is_non_knowledge(conn: sqlite3.Connection, video_id: int) -> bool:
    row = conn.execute(f"SELECT {non_knowledge_sql('v')} AS value FROM videos v WHERE v.id=?", (video_id,)).fetchone()
    return bool(row and row['value'])


def row_non_knowledge(row: dict[str, Any]) -> bool:
    current = row.get('classification')
    # synthesized 表示没有新记录，不能把占位 unclassified 当成真实分类。
    if isinstance(current, dict) and not current.get('synthesized', False):
        return current.get('knowledge_status') == 'non_knowledge'
    return row.get('sub_category') == '非知识类' and row.get('sub_category_status') == 'not_recommended'


def clear_legacy(conn: sqlite3.Connection, video_id: int) -> None:
    conn.execute("UPDATE videos SET sub_category=NULL, sub_category_status=NULL, sub_category_status_reason=NULL WHERE id=?", (video_id,))


def completion_state(conn: sqlite3.Connection, row: dict[str, Any] | None) -> str:
    """分类成功不等于分到了内容簇；死坐标绝不能冒完成。"""
    if not row or row.get('knowledge_status') == 'unclassified':
        return 'not_started'
    if row.get('knowledge_status') == 'non_knowledge':
        return 'completed'
    if row.get('knowledge_status') != 'knowledge' or not row.get('node_id'):
        return 'invalid'
    node = conn.execute(
        """SELECT n.depth,n.version_id,n.content_status,p.depth AS parent_depth,
                  p.version_id AS parent_version,p.content_status AS parent_status
           FROM taxonomy_nodes n LEFT JOIN taxonomy_nodes p ON p.id=n.parent_id WHERE n.id=?""",
        (row['node_id'],),
    ).fetchone()
    if not node or node['version_id'] != taxonomy._latest_published_version_id(conn) or node['content_status'] != 'active':
        return 'invalid'
    if node['depth'] == 1:
        return 'pending'
    if node['depth'] == 2:
        return 'completed'
    if (node['depth'] == 3 and node['parent_depth'] == 2
            and node['parent_version'] == node['version_id'] and node['parent_status'] == 'active'):
        return 'completed'
    return 'invalid'


def ready_for_typed_analysis(
    conn: sqlite3.Connection, row: dict[str, Any] | None,
) -> bool:
    """合法的一级学科即可写专题，分类本身仍可处于待细分。"""
    if not row or row.get("knowledge_status") != "knowledge" or not row.get("analysis_type_id"):
        return False
    if completion_state(conn, row) not in ("pending", "completed"):
        return False
    analysis_type = conn.execute(
        "SELECT scope, limited_domain FROM analysis_types WHERE type_id=? AND status='active'",
        (row["analysis_type_id"],),
    ).fetchone()
    if not analysis_type:
        return False
    if analysis_type["scope"] != "domain_limited" or not analysis_type["limited_domain"]:
        return True
    root = conn.execute(
        "SELECT name FROM taxonomy_nodes WHERE id=?",
        (taxonomy.l1_ancestor_id(conn, int(row["node_id"])),),
    ).fetchone()
    return bool(root and root["name"] == analysis_type["limited_domain"])


def for_job(conn: sqlite3.Connection, video_id: int, job_id: str | None = None) -> dict[str, Any] | None:
    """链内优先当前任务候选，公开读取仅认 current。"""
    return conn.execute("""SELECT * FROM video_classifications WHERE video_id=?
        AND (is_current=1 OR (source_job_id=? AND publication_status='candidate'))
        ORDER BY CASE WHEN source_job_id=? AND publication_status='candidate' THEN 0 ELSE 1 END, id DESC LIMIT 1""",
        (video_id,job_id,job_id)).fetchone()


def _active_publication_job_id() -> str | None:
    """仅 worker 正在执行的 job 才能写候选，普通人工修正仍直接发布。"""
    from app.services.jobs import active_job_id

    return active_job_id()


def set_classification(
    conn: sqlite3.Connection,
    video_id: int,
    knowledge_status: str,
    node_id: int | None,
    analysis_type_id: str | None,
    source: str,
    confidence: float | None = None,
    reason: str | None = None,
    created_by: str | None = None,
) -> int:
    """写入一条新的当前生效分类（同事务内置旧 current 为历史），返回新记录 id。

    节点只要求「属于最新 published 版本」，**不要求是叶子**。
    原因（2026-08-12 修，配合 taxonomy v2 的三层结构）：叶子曾被当作「分类完成」的判据，
    但三层坐标下完成的判据是 depth>=2（一级学科 > 内容簇），簇内三级只是自然细分。
    v2 里「计算机科学>人工智能」「文化>艺术」「文化>文化史」已带三级子节点——
    继续用叶子做门禁，会把落在这些簇上的**正常完成分类**判为非法；
    depth==1 的「待细分」按 blueprint §2.12.3 也是合法状态，同样不该被拦。
    深度是分类记录上的数据属性，不是准入门槛。
    """
    knowledge_status = str(knowledge_status or "").strip()
    if knowledge_status not in KNOWLEDGE_STATUSES:
        raise ValueError(f"非法 knowledge_status: {knowledge_status}")
    if source not in SOURCES:
        raise ValueError(f"非法 source: {source}")

    if knowledge_status == "knowledge":
        if not node_id or not analysis_type_id:
            raise ValueError("knowledge 分类必须提供 node_id 与 analysis_type_id")
        node = conn.execute(
            "SELECT id, version_id, depth, content_status FROM taxonomy_nodes WHERE id = ?", (int(node_id),)
        ).fetchone()
        if not node:
            raise ValueError(f"taxonomy_nodes 不存在 id={node_id}")
        # 节点必须属于最新 published 版本（draft 版本不自动生效）
        published_version_id = taxonomy._latest_published_version_id(conn)
        if published_version_id is None or int(node["version_id"]) != published_version_id:
            raise ValueError(f"节点 id={node_id} 不属于最新 published taxonomy 版本")
        # EA-15：版本仍是 published 不代表节点仍可用。废弃/合并节点只能留给历史
        # 分类记录追溯，不能成为新的 current，且不能借此恢复已废弃的“只能落叶子”规则。
        if str(node.get("content_status") or "active") != "active":
            raise ValueError(f"节点 id={node_id} 已失效，不能写入当前分类")
        atype = conn.execute(
            "SELECT type_id, scope, limited_domain FROM analysis_types WHERE type_id = ?",
            (str(analysis_type_id),),
        ).fetchone()
        if not atype:
            raise ValueError(f"analysis_types 不存在 type_id={analysis_type_id}")
        # domain_limited 类型按 analysis_types.limited_domain 校验 L1 祖先领域
        if atype["scope"] == "domain_limited" and atype["limited_domain"]:
            l1_id = taxonomy.l1_ancestor_id(conn, int(node_id))
            l1_row = conn.execute(
                "SELECT name FROM taxonomy_nodes WHERE id = ?", (l1_id,)
            ).fetchone()
            l1_name = l1_row["name"] if l1_row else None
            if l1_name != atype["limited_domain"]:
                raise ValueError(
                    f"分析类型 {atype['type_id']} 限领域「{atype['limited_domain']}」，"
                    f"节点 id={node_id} 的第一层祖先是「{l1_name}」"
                )
        snapshot = taxonomy.path_text(conn, int(node_id))
    else:
        # non_knowledge / unclassified：node_id 与 analysis_type_id 必须为 NULL
        node_id = None
        analysis_type_id = None
        snapshot = None

    active_job_id = _active_publication_job_id()
    prev = conn.execute(
        "SELECT id, classification_version FROM video_classifications WHERE video_id = ? AND is_current = 1",
        (int(video_id),),
    ).fetchone()
    next_version = int(prev["classification_version"]) + 1 if prev else 1
    # 官方链运行中只能先留下候选。这里绝不能提前取消旧 current：若后续
    # 类型化分析、卡片或结算失败，旧正式分类仍必须完整可读。
    if prev and not active_job_id:
        conn.execute(
            "UPDATE video_classifications SET is_current = 0 WHERE id = ?", (int(prev["id"]),)
        )
    cur = conn.execute(
        """
        INSERT INTO video_classifications
          (video_id, knowledge_status, node_id, path_text, analysis_type_id,
           source, confidence, reason, classification_version, is_current, created_by,
           source_job_id, publication_status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(video_id),
            knowledge_status,
            int(node_id) if node_id is not None else None,
            snapshot,
            str(analysis_type_id) if analysis_type_id is not None else None,
            source,
            confidence,
            reason,
            next_version,
            0 if active_job_id else 1,
            str(created_by) if created_by is not None else None,
            active_job_id,
            "candidate" if active_job_id else "published",
        ),
    )
    new_id = int(cur.lastrowid)
    if not active_job_id:
        clear_legacy(conn, int(video_id))
        _recompute_creator_projection(conn, int(video_id))
    return new_id


def publish_job_classifications(conn: sqlite3.Connection, job_id: str) -> list[int]:
    """把一个已完整通过链路的分类候选统一切为 current。

    调用方须在同一最终发布事务中完成积分结算和其它产物发布；本函数不按
    时间或 BVID 猜归属，只处理 source_job_id 的精确候选。
    """
    rows = conn.execute(
        "SELECT id, video_id FROM video_classifications "
        "WHERE source_job_id=? AND publication_status='candidate' ORDER BY id",
        (str(job_id),),
    ).fetchall()
    ids: list[int] = []
    for row in rows:
        video_id = int(row["video_id"])
        candidate_id = int(row["id"])
        conn.execute(
            "UPDATE video_classifications SET is_current=0 WHERE video_id=? AND is_current=1",
            (video_id,),
        )
        conn.execute(
            "UPDATE video_classifications SET is_current=1, publication_status='published' WHERE id=?",
            (candidate_id,),
        )
        clear_legacy(conn, video_id)
        _recompute_creator_projection(conn, video_id)
        ids.append(candidate_id)
    return ids


def suppress_job_classifications(conn: sqlite3.Connection, job_id: str) -> int:
    """失败/封禁时保留可审计候选，但永不让它成为 current。"""
    cur = conn.execute(
        "UPDATE video_classifications SET is_current=0, publication_status='withdrawn' "
        "WHERE source_job_id=? AND publication_status='candidate'",
        (str(job_id),),
    )
    return int(cur.rowcount)


def _recompute_creator_projection(conn: sqlite3.Connection, video_id: int) -> None:
    """分类写入/改写后自动重算该视频作者的主领域投影；无 creator 则跳过。"""
    row = conn.execute("SELECT creator_id FROM videos WHERE id = ?", (int(video_id),)).fetchone()
    if not row or row["creator_id"] is None:
        return
    # 延迟 import 避免循环依赖（creator_projection 间接引用 app.api.shared）
    from app.services import creator_projection

    creator_projection.recompute_creator(conn, int(row["creator_id"]))


def get_current(conn: sqlite3.Connection, video_id: int) -> dict[str, Any] | None:
    """视频当前生效分类记录（无则 None）。"""
    return conn.execute(
        "SELECT * FROM video_classifications WHERE video_id = ? AND is_current = 1",
        (int(video_id),),
    ).fetchone()


def get_current_map(conn: sqlite3.Connection, video_ids: list[int]) -> dict[int, dict[str, Any]]:
    """批量取当前生效分类：{video_id: 记录}。"""
    ids = [int(v) for v in video_ids]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM video_classifications WHERE is_current = 1 AND video_id IN ({placeholders})",
        ids,
    ).fetchall()
    return {int(r["video_id"]): r for r in rows}


def correct_classification(
    conn: sqlite3.Connection,
    video_id: int,
    knowledge_status: str,
    node_id: int | None,
    analysis_type_id: str | None,
    reason: str | None,
    corrected_by: str | None,
    confidence: float | None = None,
) -> int:
    """管理员纠错：写 manual_correction 新版本，并闭环该视频 pending 的 user_objection 候选。"""
    new_id = set_classification(
        conn,
        video_id,
        knowledge_status,
        node_id,
        analysis_type_id,
        source="manual_correction",
        confidence=confidence,
        reason=reason,
        created_by=corrected_by,
    )
    conn.execute(
        """
        UPDATE classification_candidates
        SET status = 'accepted', resolved_by = ?, resolved_at = CURRENT_TIMESTAMP
        WHERE video_id = ? AND kind = 'user_objection' AND status = 'pending'
        """,
        (str(corrected_by) if corrected_by is not None else None, int(video_id)),
    )
    return new_id
