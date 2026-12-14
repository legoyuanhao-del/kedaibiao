"""知识体系重构 阶段2：学科树服务 —— 种子导入、树查询、路径解析。

只读写新表（taxonomy_versions / taxonomy_nodes / node_coordinates / analysis_types），
不触碰 videos.sub_category / analyses.video_type 等任何旧分类字段。
种子来源：server/app/seeds/knowledge_taxonomy_v1.json + analysis_types_v1.json。
约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from uuid import uuid4
from pathlib import Path
from typing import Any

SEEDS_DIR = Path(__file__).resolve().parent.parent / "seeds"


def seed_taxonomy(conn: sqlite3.Connection, seeds_dir: str | Path | None = None) -> dict[str, Any]:
    """从种子 JSON 幂等导入学科树 + 分析类型，返回统计。

    幂等口径：
    - taxonomy_versions 按 version 复用已存在行；已存在但 status 非 published 的同名版本
      幂等 UPDATE 为 published（种子版本即线上生效版本，重跑 seed 可修复历史 draft）；
    - taxonomy_nodes 按 (version_id, node_key) 跳过已存在节点；
    - node_coordinates 只在节点没有任何坐标行时插入（coord_version 用种子 version）；
    - analysis_types 按 type_id 判断：不存在则插入；已存在且 version 不同才更新
      name_zh/scope/limited_domain/definition/status/version，version 相同则不重复。
    """
    seeds_path = Path(seeds_dir) if seeds_dir else SEEDS_DIR
    stats: dict[str, Any] = {
        "versions": 0,
        "versions_promoted": 0,
        "nodes_created": 0,
        "nodes_skipped": 0,
        "coordinates_created": 0,
        "types_created": 0,
        "types_updated": 0,
    }

    taxonomy_files = sorted(seeds_path.glob("knowledge_taxonomy_v*.json"))
    for taxonomy_file in taxonomy_files:
        data = json.loads(taxonomy_file.read_text(encoding="utf-8"))
        version = str(data.get("version") or "").strip()
        if not version:
            continue
        row = conn.execute(
            "SELECT id, status FROM taxonomy_versions WHERE version = ?", (version,)
        ).fetchone()
        if row:
            version_id = int(row["id"])
            # 幂等修复：历史遗留的同名 draft 版本一律提升为 published
            # （种子即线上生效口径；重跑 seed 即可修复已 seed 过的旧库）
            if row["status"] != "published":
                conn.execute(
                    """
                    UPDATE taxonomy_versions
                    SET status = 'published', published_at = COALESCE(published_at, CURRENT_TIMESTAMP)
                    WHERE id = ?
                    """,
                    (version_id,),
                )
                stats["versions_promoted"] += 1
        else:
            cur = conn.execute(
                """
                INSERT INTO taxonomy_versions (version, status, published_at, note)
                VALUES (?, 'published', CURRENT_TIMESTAMP, ?)
                """,
                (version, data.get("note") or data.get("source")),
            )
            version_id = int(cur.lastrowid)
            stats["versions"] += 1

        id_by_key: dict[str, int] = {
            r["node_key"]: int(r["id"])
            for r in conn.execute(
                "SELECT node_key, id FROM taxonomy_nodes WHERE version_id = ?", (version_id,)
            ).fetchall()
        }
        # 种子里深层节点的 parent 是父节点 node_key，可能乱序/多级：
        # 循环解析，父节点未入库的留到下一轮，直到全部落库。
        pending = list(data.get("nodes") or [])
        while pending:
            progressed = False
            remaining: list[dict[str, Any]] = []
            for node in pending:
                node_key = str(node.get("node_key") or "").strip()
                if not node_key:
                    continue
                if node_key in id_by_key:
                    stats["nodes_skipped"] += 1
                    continue
                parent_key = node.get("parent")
                if parent_key and str(parent_key) not in id_by_key:
                    remaining.append(node)
                    continue
                parent_id = id_by_key.get(str(parent_key)) if parent_key else None
                depth = 1
                if parent_id is not None:
                    prow = conn.execute(
                        "SELECT depth FROM taxonomy_nodes WHERE id = ?", (parent_id,)
                    ).fetchone()
                    depth = int(prow["depth"]) + 1
                cur = conn.execute(
                    """
                    INSERT INTO taxonomy_nodes
                      (version_id, node_key, name, slug, parent_id, depth, definition, content_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        version_id,
                        node_key,
                        str(node.get("name") or "").strip(),
                        str(node.get("slug") or "").strip(),
                        parent_id,
                        depth,
                        node.get("definition") or "",
                        node.get("content_status") or "active",
                    ),
                )
                id_by_key[node_key] = int(cur.lastrowid)
                stats["nodes_created"] += 1
                progressed = True
            if not remaining:
                break
            if not progressed:
                unresolved = [str(n.get("node_key")) for n in remaining]
                raise ValueError(f"taxonomy seed 存在无法解析的父节点: {unresolved}")
            pending = remaining

        # 坐标：只在节点没有任何 node_coordinates 行时插入（版本化，只增不改）
        for node in data.get("nodes") or []:
            coord = node.get("coordinate")
            if not coord:
                continue
            node_id = id_by_key.get(str(node.get("node_key") or "").strip())
            if node_id is None:
                continue
            exists = conn.execute(
                "SELECT 1 FROM node_coordinates WHERE node_id = ? LIMIT 1", (node_id,)
            ).fetchone()
            if exists:
                continue
            conn.execute(
                """
                INSERT INTO node_coordinates
                  (node_id, x_center, x_min, x_max, y_center, y_min, y_max, coord_version, updated_by, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'seed', ?)
                """,
                (
                    node_id,
                    coord.get("x_center"),
                    coord.get("x_min"),
                    coord.get("x_max"),
                    coord.get("y_center"),
                    coord.get("y_min"),
                    coord.get("y_max"),
                    version,
                    coord.get("reason"),
                ),
            )
            stats["coordinates_created"] += 1

    types_file = seeds_path / "analysis_types_v1.json"
    if types_file.exists():
        tdata = json.loads(types_file.read_text(encoding="utf-8"))
        tversion = str(tdata.get("version") or "").strip()
        for item in tdata.get("types") or []:
            type_id = str(item.get("type_id") or "").strip()
            if not type_id:
                continue
            exists = conn.execute(
                "SELECT version FROM analysis_types WHERE type_id = ?", (type_id,)
            ).fetchone()
            if not exists:
                conn.execute(
                    """
                    INSERT INTO analysis_types (type_id, name_zh, scope, limited_domain, definition, status, version)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        type_id,
                        item.get("name_zh") or "",
                        item.get("scope") or "general",
                        item.get("limited_domain"),
                        item.get("definition") or "",
                        item.get("status") or "active",
                        tversion,
                    ),
                )
                stats["types_created"] += 1
            elif str(exists["version"]) != tversion:
                conn.execute(
                    """
                    UPDATE analysis_types
                    SET name_zh = ?, scope = ?, limited_domain = ?, definition = ?, status = ?, version = ?
                    WHERE type_id = ?
                    """,
                    (
                        item.get("name_zh") or "",
                        item.get("scope") or "general",
                        item.get("limited_domain"),
                        item.get("definition") or "",
                        item.get("status") or "active",
                        tversion,
                        type_id,
                    ),
                )
                stats["types_updated"] += 1

    return stats


def _latest_published_version_id(conn: sqlite3.Connection) -> int | None:
    """最新 published 版本 id；draft/archived 版本不参与普通读取与路径解析。"""
    row = conn.execute(
        "SELECT id FROM taxonomy_versions WHERE status = 'published' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return int(row["id"]) if row else None


def resolve_node_by_key(
    conn: sqlite3.Connection, node_key: str, version_id: int | None = None
) -> dict[str, Any] | None:
    """按 node_key 在指定版本里找节点；version_id 缺省用最新 published 版本。

    用于跨版本坐标对应（如 v1 节点在 v2 里的同名同键节点）与 4E 死坐标迁移：
    种子沿用的节点（v1→v2 原样保留）node_key/name/slug 不变，只是版本行不同，
    靠这个函数把「同一坐标」在另一版本里找出来。返回 dict row 或 None。
    """
    if version_id is None:
        version_id = _latest_published_version_id(conn)
    if version_id is None:
        return None
    return conn.execute(
        "SELECT * FROM taxonomy_nodes WHERE version_id = ? AND node_key = ?",
        (int(version_id), str(node_key)),
    ).fetchone()


def normalize_node_name(name: str) -> str:
    return re.sub(r"\s+", "", name).casefold()


def add_content_cluster(
    conn: sqlite3.Connection,
    parent_node_id: int,
    cluster_name: str,
    definition: str = "",
    note: str = "",
    *,
    depth: int = 2,
) -> int:
    """在当前发布树下追加二级或三级节点，保留全部原有节点 ID。"""
    version_id = _latest_published_version_id(conn)
    parent = conn.execute(
        """SELECT id, depth FROM taxonomy_nodes
           WHERE id=? AND version_id=? AND content_status='active'""",
        (parent_node_id, version_id),
    ).fetchone()
    if depth not in (2, 3) or not parent or parent["depth"] != depth - 1:
        raise ValueError("二级须挂在现役一级下，三级须挂在现役二级下")
    if depth == 3:
        parent_path = path_segments(conn, parent_node_id)
        root_id = parent_path[0]["id"]
        active_root = conn.execute(
            "SELECT 1 FROM taxonomy_nodes WHERE id=? AND version_id=? AND depth=1 AND content_status='active'",
            (root_id, version_id),
        ).fetchone()
        if len(parent_path) != 2 or not active_root:
            raise ValueError("三级分类须属于现役一级学科")
    name = str(cluster_name or "").strip()
    if not name or ">" in name:
        raise ValueError("分类名不能为空或含路径分隔符 >")
    siblings = conn.execute(
        "SELECT name FROM taxonomy_nodes WHERE version_id=? AND parent_id=?", (version_id, parent_node_id)
    )
    if any(normalize_node_name(row["name"]) == normalize_node_name(name) for row in siblings):
        raise ValueError(f"父节点下已存在同名分类：{name}")
    if depth == 2:
        count = conn.execute(
            """SELECT COUNT(*) AS total FROM taxonomy_nodes WHERE version_id=? AND parent_id=?
               AND depth=2 AND content_status='active'""", (version_id, parent_node_id)
        ).fetchone()["total"]
        if count >= 5:
            raise ValueError("每个一级学科最多保留 5 个二级分类，请先合并或调整已有分类")
    token = f"op-{uuid4().hex}"
    cur = conn.execute(
        """
        INSERT INTO taxonomy_nodes
          (version_id, node_key, name, slug, parent_id, depth, definition, content_status)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (version_id, token, name, token, parent_node_id, depth, definition),
    )
    if note:
        conn.execute(
            "UPDATE taxonomy_versions SET note = COALESCE(note, '') || ? WHERE id = ?",
            (note, version_id),
        )
    return int(cur.lastrowid)


def get_tree(conn: sqlite3.Connection, include_inactive: bool = False, *, mode: str | None = None) -> list[dict[str, Any]]:
    """最新版本的嵌套学科树。

    节点含 id/node_key/name/slug/depth/content_status/definition/最新坐标/children。
    只读最新 published 版本（draft 版本不自动生效）。

    mode（分类可见性统一，见 task-taxonomy-visibility-unification.md）：
    - None（默认，兼容旧调用）：include_inactive=False → 只保留 content_status='active'
      的节点及其祖先（静态口径，知识地图旧行为/测试 golden 用）；include_inactive=True → 全量。
    - 'all_active'：全量但**排除废弃节点**（content_status='inactive'），空 active 节点保留
      ——分类器候选树用（“分类器永远看全树”，但废弃/合并节点不进候选）。

    展示层“有内容才显示”的动态口径不在这里（见 visible_node_ids + prune_tree_by_ids），
    由消费端（map-stats / taxonomy/tree）统一套用，避免 get_tree 语义在两个调用方打架。
    """
    version_id = _latest_published_version_id(conn)
    if version_id is None:
        return []
    rows = conn.execute(
        """
        SELECT n.id, n.node_key, n.name, n.slug, n.parent_id, n.depth, n.definition, n.content_status,
               c.x_center, c.x_min, c.x_max, c.y_center, c.y_min, c.y_max, c.coord_version, c.reason AS coord_reason
        FROM taxonomy_nodes n
        LEFT JOIN node_coordinates c ON c.id = (
            SELECT id FROM node_coordinates WHERE node_id = n.id ORDER BY id DESC LIMIT 1
        )
        WHERE n.version_id = ?
        ORDER BY n.id
        """,
        (version_id,),
    ).fetchall()

    nodes: dict[int, dict[str, Any]] = {}
    for r in rows:
        node = {
            "id": int(r["id"]),
            "node_key": r["node_key"],
            "name": r["name"],
            "slug": r["slug"],
            "parent_id": r["parent_id"],
            "depth": int(r["depth"]),
            "content_status": r["content_status"],
            "definition": r["definition"] or "",
            "coordinate": None,
            "children": [],
        }
        if r.get("x_center") is not None:
            node["coordinate"] = {
                "x_center": r["x_center"],
                "x_min": r["x_min"],
                "x_max": r["x_max"],
                "y_center": r["y_center"],
                "y_min": r["y_min"],
                "y_max": r["y_max"],
                "coord_version": r["coord_version"],
                "reason": r["coord_reason"],
            }
        nodes[node["id"]] = node

    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"]) if node["parent_id"] else None
        if parent:
            parent["children"].append(node)
        else:
            roots.append(node)

    if mode == "all_active":
        # 全量但排除废弃：保留所有非 inactive 节点；若其父节点是废弃节点，
        # 挂到最近的非废弃祖先（现实中废弃节点均为叶子，防御性处理）。
        keep: set[int] = {nid for nid, node in nodes.items() if node["content_status"] != "inactive"}
        extra: set[int] = set()
        for nid in keep:
            cur = nodes[nid].get("parent_id")
            while cur is not None and cur not in keep and cur not in extra:
                parent = nodes.get(cur)
                if parent and parent["content_status"] != "inactive":
                    extra.add(cur)
                cur = parent["parent_id"] if parent else None
        keep |= extra
        return _prune_by_ids(roots, keep)

    if include_inactive:
        return roots

    keep2: set[int] = set()
    for node in nodes.values():
        if node["content_status"] == "active":
            keep2.add(node["id"])
            parent_id = node["parent_id"]
            while parent_id and parent_id not in keep2:
                keep2.add(parent_id)
                parent = nodes.get(parent_id)
                parent_id = parent["parent_id"] if parent else None

    return _prune_by_ids(roots, keep2)


def _prune_by_ids(items: list[dict[str, Any]], keep: set[int]) -> list[dict[str, Any]]:
    """按 id 集合裁剪嵌套树（保留 keep 中的节点及其既有结构）。"""
    out: list[dict[str, Any]] = []
    for item in items:
        if item["id"] not in keep:
            continue
        item = dict(item)
        item["children"] = _prune_by_ids(item.get("children") or [], keep)
        out.append(item)
    return out


def visible_node_ids(conn: sqlite3.Connection, video_where_sql: str | None = None, *, catalogue=False) -> set[int]:
    """分类可见性统一：动态「有内容才显示」口径（图上显示集合）。

    返回「有当前知识分类内容（video_classifications.is_current=1 AND
    knowledge_status='knowledge'）的节点 + 其全部祖先」的 id 集合，并排除
    content_status='inactive'（废弃/合并）节点。空 active 节点不在集合里
    （有文章判进去自然就亮）。

    video_where_sql：videos 表别名的可见性条件片段（与库列表/地图同源，
    未转正原料不进图）；不传则不过滤（管理口径）。
    只读最新 published 版本。
    """
    version_id = _latest_published_version_id(conn)
    if version_id is None:
        return set()
    if catalogue:
        found = conn.execute("""SELECT DISTINCT node_id FROM library_current
            WHERE public_visible=1 AND knowledge_status='knowledge' AND node_id IS NOT NULL""")
    else:
        cond = f" AND {video_where_sql}" if (video_where_sql or "").strip() else ""
        found = conn.execute(f"""SELECT DISTINCT vc.node_id FROM video_classifications vc
            JOIN videos v ON v.id=vc.video_id
            WHERE vc.is_current=1 AND vc.knowledge_status='knowledge' AND vc.node_id IS NOT NULL{cond}""")
    content_ids = {int(row["node_id"]) for row in found}
    if not content_ids:
        return set()
    node_rows = conn.execute(
        "SELECT id, parent_id, content_status FROM taxonomy_nodes WHERE version_id = ?",
        (version_id,),
    ).fetchall()
    return active_paths_for_content(node_rows, content_ids)


def active_paths_for_content(node_rows, content_ids):
    """Nodes with content and their ancestors, provided the entire path is active."""
    by_id = {int(r["id"]): r for r in node_rows}
    keep: set[int] = set()
    for nid in content_ids:
        cur = nid
        path: set[int] = set()
        while cur is not None:
            node = by_id.get(cur)
            if cur in path or not node or node["content_status"] != "active":
                path.clear()
                break
            path.add(cur)
            cur = int(node["parent_id"]) if node["parent_id"] is not None else None
        keep.update(path)
    return keep



def prune_tree_by_ids(tree: list[dict[str, Any]], keep_ids: set[int]) -> list[dict[str, Any]]:
    """按 id 集合裁剪嵌套树（与 get_tree 内部的裁剪同口径，展示端复用）。"""
    return _prune_by_ids(tree, keep_ids)


def resolve_path(conn: sqlite3.Connection, path_names: list[str]) -> dict[str, Any] | None:
    """按名称逐层解析路径（如 ["计算机科学","人工智能","大语言模型"]），返回叶子节点行。

    只在最新 published 版本内解析；draft 版本节点不可见。
    """
    names = [str(n).strip() for n in path_names if str(n).strip()]
    if not names:
        return None
    version_id = _latest_published_version_id(conn)
    if version_id is None:
        return None
    parent_id: int | None = None
    current: dict[str, Any] | None = None
    for name in names:
        if parent_id is None:
            row = conn.execute(
                "SELECT * FROM taxonomy_nodes WHERE version_id = ? AND parent_id IS NULL AND name = ?",
                (version_id, name),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM taxonomy_nodes WHERE version_id = ? AND parent_id = ? AND name = ?",
                (version_id, parent_id, name),
            ).fetchone()
        if not row:
            return None
        current = row
        parent_id = int(row["id"])
    return current


def path_text(conn: sqlite3.Connection, node_id: int) -> str:
    """生成 "根 > … > 叶" 路径快照文本。"""
    names: list[str] = []
    current_id: int | None = int(node_id)
    seen: set[int] = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        row = conn.execute(
            "SELECT id, name, parent_id FROM taxonomy_nodes WHERE id = ?", (current_id,)
        ).fetchone()
        if not row:
            break
        names.append(str(row["name"]))
        current_id = row["parent_id"]
    names.reverse()
    return " > ".join(names)


def path_segments(conn: sqlite3.Connection, node_id: int) -> list[dict[str, Any]]:
    """沿 parent_id 上溯到根，返回从根到叶子的路径段。

    每个元素含 id、name、depth；不补空层级，叶子是什么深度就返回什么深度。
    """
    segments: list[dict[str, Any]] = []
    current_id: int | None = int(node_id)
    seen: set[int] = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        row = conn.execute(
            "SELECT id, name, depth, parent_id FROM taxonomy_nodes WHERE id = ?", (current_id,)
        ).fetchone()
        if not row:
            break
        segments.append({
            "id": int(row["id"]),
            "name": str(row["name"]),
            "depth": int(row["depth"]),
        })
        current_id = row["parent_id"]
    segments.reverse()
    return segments


def l1_ancestor_id(conn: sqlite3.Connection, node_id: int) -> int:
    """第一层（depth=1）祖先 id；节点本身在第一层时返回自身 id。"""
    current_id: int | None = int(node_id)
    seen: set[int] = set()
    last_id = current_id
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        last_id = current_id
        row = conn.execute(
            "SELECT id, parent_id, depth FROM taxonomy_nodes WHERE id = ?", (current_id,)
        ).fetchone()
        if not row:
            break
        if int(row["depth"]) <= 1 or row["parent_id"] is None:
            return int(row["id"])
        current_id = row["parent_id"]
    return int(last_id)
