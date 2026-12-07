"""知识体系重构 阶段3 阶段A：Prompt 模块库种子导入。

只读写新表（prompt_modules / classifier_policies），不触碰任何旧表。
种子来源：server/app/seeds/ 下 5 份 JSON：
- prompt_quality_rule_v1.json      → prompt_modules(layer='quality_rule', module_key='global', published)
- prompt_type_skeletons_v1.json    → prompt_modules(layer='type_skeleton', module_key=type_id, published) ×10
- prompt_component_protocol_v1.json → prompt_modules(layer='component_protocol', module_key='global', published)
- classifier_policy_v1.json        → classifier_policies(published)
- prompt_domain_lens_draft_v1.json → prompt_modules(layer='domain_lens', module_key=node_key, draft,
                                     source='model_candidate') ×44（草稿镜头来自模型候选，待人工复核，
                                     因此 source 不是 'seed'）

幂等口径：
- prompt_modules 按 (layer, module_key, version) 跳过已存在行；重复执行全部跳过，
  不会触发 published 部分唯一索引冲突；
- classifier_policies 按 version 跳过。

发布口径（v1.1 起）：
- 基础模块（quality_rule / type_skeleton / component_protocol）与分类器策略，
  首次导入（同 layer+module_key / 整张表无任何版本）时才直接 published；
  已有任意版本时新版本一律以 draft 导入，由人工复核后通过 publish_module 发布
  （发布会把同 key 旧 published 自动 archived），避免 seed 直接顶掉线上 published
  或触发 published 部分唯一索引冲突。

约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接）。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SEEDS_DIR = Path(__file__).resolve().parent.parent / "seeds"

# 九类正式组件 + 三类轻量关系结构白名单。
# 这里刻意不放骨架专属组件：分类器的内容特征、通用组件协议仍只认识这十二种。
NINE_COMPONENT_TYPES = [
    "insight_card",
    "causal_chain",
    "timeline",
    "process_steps",
    "attribute_matrix",
    "role_relation",
    "evidence_check",
    "paired_cards",
    "concept_collection",
    "generic_progression",
    "generic_parallel",
    "generic_contrast",
]

# 专属组件：仅特定分析类型允许生成；清洗器会据此拒绝跨类型误输出。
EXCLUSIVE_COMPONENT_TYPES: dict[str, set[str]] = {
    "stock_holdings_summary": {"portfolio_review"},
}

# 运行时总白名单：在通用组件基础上追加受类型限制的专属组件。
# 不要反向把它用于分类器的 content_features，避免专属组件污染九类通用组件体系。
ALL_COMPONENT_TYPES = [*NINE_COMPONENT_TYPES, *EXCLUSIVE_COMPONENT_TYPES]

# 领域镜头的四个固定类别（合并时分别按 key 处理）
LENS_CATEGORIES = ("objects", "attributes", "evidence", "boundaries")

LENS_CATEGORY_TITLES = {
    "objects": "重点对象",
    "attributes": "关键属性",
    "evidence": "证据形式",
    "boundaries": "边界提醒",
}


def _seed_status_for_module(conn: sqlite3.Connection, layer: str, module_key: str) -> str:
    """seed 导入初始状态：首次导入（同 layer+module_key 无任何版本）→ published；
    已有任意版本 → draft（人工复核后发布，防止 seed 直接顶替线上 published）。"""
    exists = conn.execute(
        "SELECT 1 FROM prompt_modules WHERE layer = ? AND module_key = ? LIMIT 1",
        (layer, module_key),
    ).fetchone()
    return "draft" if exists else "published"


def _insert_prompt_module(
    conn: sqlite3.Connection,
    layer: str,
    module_key: str,
    version: int,
    content: str,
    status: str,
    source: str,
    note: str | None = None,
) -> bool:
    """按 (layer, module_key, version) 幂等插入；已存在返回 False。"""
    exists = conn.execute(
        "SELECT 1 FROM prompt_modules WHERE layer = ? AND module_key = ? AND version = ?",
        (layer, module_key, version),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        """
        INSERT INTO prompt_modules (layer, module_key, version, content, status, source, note)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (layer, module_key, version, content, status, source, note),
    )
    return True


def seed_prompt_modules(conn: sqlite3.Connection, seeds_dir: str | Path | None = None) -> dict[str, Any]:
    """从 5 份种子 JSON 幂等导入 Prompt 模块与分类器策略，返回统计。"""
    seeds_path = Path(seeds_dir) if seeds_dir else SEEDS_DIR
    stats: dict[str, Any] = {
        "quality_rules": 0,
        "skeletons": 0,
        "component_protocols": 0,
        "policies": 0,
        "lens_drafts_created": 0,
        "lens_drafts_skipped": 0,
    }

    # 1. 统一质量规则（首次导入 published，已有旧版本时新版本 draft 待人工发布）
    quality_file = seeds_path / "prompt_quality_rule_v1.json"
    if quality_file.exists():
        data = json.loads(quality_file.read_text(encoding="utf-8"))
        layer = data.get("layer") or "quality_rule"
        module_key = data.get("module_key") or "global"
        if _insert_prompt_module(
            conn,
            layer=layer,
            module_key=module_key,
            version=int(data.get("version") or 1),
            content=str(data.get("content") or ""),
            status=_seed_status_for_module(conn, layer, module_key),
            source="seed",
            note=quality_file.name,
        ):
            stats["quality_rules"] += 1

    # 2. 十个分析类型骨架（content 存结构化 JSON；首次导入 published，已有旧版本时 draft）
    skeletons_file = seeds_path / "prompt_type_skeletons_v1.json"
    if skeletons_file.exists():
        data = json.loads(skeletons_file.read_text(encoding="utf-8"))
        version = int(data.get("version") or 1)
        for skeleton in data.get("skeletons") or []:
            type_id = str(skeleton.get("type_id") or "").strip()
            if not type_id:
                continue
            if _insert_prompt_module(
                conn,
                layer="type_skeleton",
                module_key=type_id,
                version=version,
                content=json.dumps(skeleton, ensure_ascii=False),
                status=_seed_status_for_module(conn, "type_skeleton", type_id),
                source="seed",
                note=skeletons_file.name,
            ):
                stats["skeletons"] += 1

    # 3. 九类结构组件协议（首次导入 published，已有旧版本时新版本 draft）
    protocol_file = seeds_path / "prompt_component_protocol_v1.json"
    if protocol_file.exists():
        data = json.loads(protocol_file.read_text(encoding="utf-8"))
        layer = data.get("layer") or "component_protocol"
        module_key = data.get("module_key") or "global"
        if _insert_prompt_module(
            conn,
            layer=layer,
            module_key=module_key,
            version=int(data.get("version") or 1),
            content=str(data.get("content") or ""),
            status=_seed_status_for_module(conn, layer, module_key),
            source="seed",
            note=protocol_file.name,
        ):
            stats["component_protocols"] += 1

    # 4. 分类器策略（按 version 跳过；表内已有任意版本时新版本 draft 待人工发布）
    policy_file = seeds_path / "classifier_policy_v1.json"
    if policy_file.exists():
        data = json.loads(policy_file.read_text(encoding="utf-8"))
        version = int(data.get("version") or 1)
        exists = conn.execute(
            "SELECT 1 FROM classifier_policies WHERE version = ?", (version,)
        ).fetchone()
        if not exists:
            any_version = conn.execute(
                "SELECT 1 FROM classifier_policies LIMIT 1"
            ).fetchone()
            conn.execute(
                """
                INSERT INTO classifier_policies (version, content, status, note)
                VALUES (?, ?, ?, ?)
                """,
                (version, str(data.get("content") or ""),
                 "draft" if any_version else "published", policy_file.name),
            )
            stats["policies"] += 1

    # 5. 44 份领域镜头草稿（draft + source='model_candidate'，待人工复核）
    lens_file = seeds_path / "prompt_domain_lens_draft_v1.json"
    if lens_file.exists():
        data = json.loads(lens_file.read_text(encoding="utf-8"))
        version = int(data.get("version") or 1)
        for item in data.get("lenses") or []:
            node_key = str(item.get("node_key") or "").strip()
            if not node_key:
                continue
            if _insert_prompt_module(
                conn,
                layer="domain_lens",
                module_key=node_key,
                version=version,
                content=json.dumps(item.get("lens") or {}, ensure_ascii=False),
                status="draft",
                source="model_candidate",
                note=lens_file.name,
            ):
                stats["lens_drafts_created"] += 1
            else:
                stats["lens_drafts_skipped"] += 1

    return stats


def get_published(conn: sqlite3.Connection, layer: str, module_key: str) -> dict[str, Any] | None:
    """某 (layer, module_key) 当前唯一 published 模块；无则 None。draft/archived 一律不返回。"""
    return conn.execute(
        "SELECT * FROM prompt_modules WHERE layer = ? AND module_key = ? AND status = 'published'",
        (str(layer), str(module_key)),
    ).fetchone()


def add_cluster_focus(conn: sqlite3.Connection, node_id: int, focus: str) -> None:
    """只允许二级的短关注点，和一级领域镜头合并。"""
    node = conn.execute("SELECT node_key, depth FROM taxonomy_nodes WHERE id=?", (node_id,)).fetchone()
    if not node or node["depth"] != 2 or not 0 < len(focus) <= 80:
        raise ValueError("仅二级分类可添加 1–80 字的关注点")
    content = json.dumps({"attributes": [{"key": "cluster_focus", "text": focus}]}, ensure_ascii=False)
    _insert_prompt_module(conn, "domain_lens", node["node_key"], 1, content, "published", "manual")


def _node_chain(conn: sqlite3.Connection, node_id: int) -> list[dict[str, Any]]:
    """L1 → 叶 的节点链（含自身）；节点不存在返回空链。带环路保护。"""
    chain: list[dict[str, Any]] = []
    current_id: int | None = int(node_id)
    seen: set[int] = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        row = conn.execute(
            "SELECT id, node_key, name, parent_id, depth FROM taxonomy_nodes WHERE id = ?", (current_id,)
        ).fetchone()
        if not row:
            break
        chain.append(row)
        current_id = row["parent_id"]
    chain.reverse()
    return chain


def merge_domain_lens(conn: sqlite3.Connection, node_id: int) -> dict[str, Any] | None:
    """沿 L1→L2 合并 published 领域镜头；三级只用于检索。

    - 叶子无镜头时自然回溯到最近祖先（整条链都参与收集）；
    - 四类（objects/attributes/evidence/boundaries）分别按 key 合并：父级在前，
      子级同 key 覆盖 text（保留父级位置）、新 key 追加；
    - 路径上没有任何 published 镜头 → 返回 None。

    返回 {text: 渲染后的一段 Markdown（标题"领域镜头（路径）" + 四类 bullet，兼容旧调用方）、
          merged: {类别 → 按合并顺序的 text 列表}（供组合器按骨架 lens_slots 填槽用，
                  四个类别恒在，无内容则为空列表）、
          path: "L1 > ... > 叶" 路径字符串、
          participants: [{module_id, module_key, node_key, name, version}]（按 L1→叶顺序）、
          source_node_key: 实际生效镜头链（node_key 列表）}
    """
    chain = [node for node in _node_chain(conn, node_id) if node["depth"] <= 2]
    if not chain:
        return None
    merged: dict[str, dict[str, str]] = {cat: {} for cat in LENS_CATEGORIES}
    participants: list[dict[str, Any]] = []
    for node in chain:
        pub = get_published(conn, "domain_lens", node["node_key"])
        if not pub:
            continue
        try:
            lens = json.loads(pub["content"])
        except (json.JSONDecodeError, TypeError):
            continue
        for cat in LENS_CATEGORIES:
            entries = lens.get(cat) or []
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                key = str(entry.get("key") or "").strip()
                text = str(entry.get("text") or "").strip()
                if not key or not text:
                    continue
                # dict 保序：同 key 覆盖 text 但保留父级位置；新 key 追加在末尾
                merged[cat][key] = text
        participants.append({
            "module_id": int(pub["id"]),
            "module_key": pub["module_key"],
            "node_key": node["node_key"],
            "name": node["name"],
            "version": int(pub["version"]),
        })
    if not participants:
        return None

    path = " > ".join(str(n["name"]) for n in chain)
    lines = [f"领域镜头（{path}）", ""]
    for cat in LENS_CATEGORIES:
        items = merged[cat]
        if not items:
            continue
        lines.append(f"{LENS_CATEGORY_TITLES[cat]}：")
        for text in items.values():
            lines.append(f"- {text}")
        lines.append("")
    return {
        "text": "\n".join(lines).strip(),
        # merged：类别 → 按合并顺序的 text 列表（dict.values 天然保序，父级在前、子级追加）
        "merged": {cat: list(merged[cat].values()) for cat in LENS_CATEGORIES},
        "path": path,
        "participants": participants,
        "source_node_key": [p["node_key"] for p in participants],
    }


def publish_module(
    conn: sqlite3.Connection,
    module_id: int,
    published_by: str,
    note: str | None = None,
) -> dict[str, Any]:
    """发布模块：同 (layer, module_key) 的旧 published 同事务先置 archived（部分唯一索引兜底）。"""
    row = conn.execute("SELECT * FROM prompt_modules WHERE id = ?", (int(module_id),)).fetchone()
    if not row:
        raise ValueError(f"prompt_modules 不存在 id={module_id}")
    if row["status"] == "published":
        return row  # 幂等：已是 published
    conn.execute(
        """
        UPDATE prompt_modules SET status = 'archived'
        WHERE layer = ? AND module_key = ? AND status = 'published' AND id != ?
        """,
        (row["layer"], row["module_key"], int(module_id)),
    )
    conn.execute(
        """
        UPDATE prompt_modules
        SET status = 'published', created_by = ?, note = COALESCE(?, note)
        WHERE id = ?
        """,
        (str(published_by), note, int(module_id)),
    )
    return conn.execute("SELECT * FROM prompt_modules WHERE id = ?", (int(module_id),)).fetchone()


def archive_module(
    conn: sqlite3.Connection,
    module_id: int,
    archived_by: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """归档模块（published/draft → archived）。"""
    row = conn.execute("SELECT * FROM prompt_modules WHERE id = ?", (int(module_id),)).fetchone()
    if not row:
        raise ValueError(f"prompt_modules 不存在 id={module_id}")
    conn.execute(
        """
        UPDATE prompt_modules
        SET status = 'archived',
            created_by = COALESCE(?, created_by),
            note = COALESCE(?, note)
        WHERE id = ?
        """,
        (str(archived_by) if archived_by is not None else None, note, int(module_id)),
    )
    return conn.execute("SELECT * FROM prompt_modules WHERE id = ?", (int(module_id),)).fetchone()


def list_modules(
    conn: sqlite3.Connection,
    layer: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """按 layer / status 过滤列出模块（不过滤则全量），按 layer/module_key/version 排序。"""
    sql = "SELECT * FROM prompt_modules"
    conds: list[str] = []
    params: list[Any] = []
    if layer is not None:
        conds.append("layer = ?")
        params.append(str(layer))
    if status is not None:
        conds.append("status = ?")
        params.append(str(status))
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY layer, module_key, version"
    return conn.execute(sql, params).fetchall()


# ============ E9：classifier_policies 发布路径 ============
# 背景：classifier_policies 只有种子导入（seed_prompt_modules 对已存在版本一律写 draft），
# 没有任何工具能把它转成 published——策略 v5 从 2026-08-12 起躺在 draft 里从未生效，
# 线上一直跑描述旧坐标的 v4（K9 就是这么来的）。这里补发布函数与自检，语义对齐 publish_module。


def classifier_policy_published_state(conn: sqlite3.Connection) -> tuple[int, list[dict[str, Any]]]:
    """published 策略现状：返回 (数量, 行列表)。

    判定器（classifier_v2）读的是 ``WHERE status='published' LIMIT 1``（无 ORDER BY）——
    多于一条会随机取，这就是 E9 要防的脏状态；0 条判定器直接报错不可用。
    """
    rows = conn.execute(
        "SELECT * FROM classifier_policies WHERE status = 'published'"
    ).fetchall()
    return len(rows), list(rows)


def assert_single_published_classifier_policy(conn: sqlite3.Connection) -> None:
    """E9 自检：classifier_policies 恰好一条 published，否则报错。

    - 0 条：判定器会报'没有 published 的分类器策略'，发布/检查命令在此提前给出可读错误；
    - 多条：判定器会随机取（无 ORDER BY），是必须人工清理的脏状态。
    """
    count, rows = classifier_policy_published_state(conn)
    if count == 1:
        return
    detail = "; ".join(f"#{r['id']} v{r['version']}" for r in rows)
    if count == 0:
        raise ValueError(
            "E9 自检失败：classifier_policies 没有 published 策略"
            "（判定器将报'没有 published 的分类器策略'，需要先发布一条）"
        )
    raise ValueError(
        f"E9 自检失败：classifier_policies 有 {count} 条 published（{detail}）——"
        f"判定器 WHERE status='published' LIMIT 1 无 ORDER BY 会随机取，需人工清理到恰好一条"
    )


def publish_classifier_policy(
    conn: sqlite3.Connection,
    policy_id: int,
    published_by: str,
    note: str | None = None,
) -> dict[str, Any]:
    """发布分类器策略（E9）。语义与 publish_module 对齐：

    - 发布时把同表旧 published 先置 archived（同一事务，由调用方提交/回滚）；
    - 幂等：已是 published 再发一次不报错（仍跑一次自检，防历史脏状态）；
    - 记录发布人（created_by）与备注（note，缺省保留原 note）；
    - 发布前后都跑自检：published 必须恰好一条，否则抛 ValueError（调用方回滚）。
    """
    row = conn.execute(
        "SELECT * FROM classifier_policies WHERE id = ?", (int(policy_id),)
    ).fetchone()
    if not row:
        raise ValueError(f"classifier_policies 不存在 id={policy_id}")
    if row["status"] == "published":
        assert_single_published_classifier_policy(conn)
        return row
    # 发布前自检：库里已脏（多条 published，如部分唯一索引缺失的旧库）时不静默盖过
    assert_single_published_classifier_policy(conn)
    conn.execute(
        "UPDATE classifier_policies SET status = 'archived' WHERE status = 'published' AND id != ?",
        (int(policy_id),),
    )
    conn.execute(
        "UPDATE classifier_policies SET status = 'published', created_by = ?, note = COALESCE(?, note) WHERE id = ?",
        (str(published_by), note, int(policy_id)),
    )
    assert_single_published_classifier_policy(conn)
    return conn.execute(
        "SELECT * FROM classifier_policies WHERE id = ?", (int(policy_id),)
    ).fetchone()
