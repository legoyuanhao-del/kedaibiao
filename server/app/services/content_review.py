"""内容核查提示区（scanner-v1.5）：扫描结果 → 核查项转换 + 投票 + 管理员闭环。

产品定位：扫描器发现的内容风险不再阻断分析展示，而是转入「用户端提示 + 投票 + 管理员闭环」。
六类内容核查类型（CONTENT_REVIEW_TYPES）各生成 content_review_items 行（fingerprint 幂等）；
quote_style_suspected（STYLE_TYPES）仅作内部 telemetry，不生成核查项。

纪律：只写 content_review_* 三表与 admin_review_items（INSERT OR IGNORE 幂等），
不覆盖任何原始 analysis_excerpt/material，历史全留；不调用模型。

约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.services import analysis_protocol, prompt_composer

SCANNER_VERSION = "scanner-v1.5"

# 六类内容核查类型：生成 content_review_items（scanner-v1.5 起转入用户端提示区，
# 不阻断分析展示，不导致 shadow item failed/degraded）
CONTENT_REVIEW_TYPES = (
    "numeric_claim_unmatched",
    "summary_conflict_suspected",
    "unsupported_fact_suspected",
    "external_citation_suspected",
    "quote_not_verbatim",
    "term_binding_mismatch",
)
# 提示类：仅 telemetry，不生成核查项
STYLE_TYPES = (
    "quote_style_suspected",
)

VOTE_CHOICES = ("A", "B", "C")  # A=分析正确 B=原始材料正确 C=都不对需管理员核查
ESCALATION_THRESHOLD = 5        # C 票达到 5 个不同 user_id → escalated + admin 待办
RESOLVE_ACTIONS = ("manual_edit", "rerun_model", "keep_analysis", "material_flagged", "closed")

# 材料来源标注（与 content_review_items.material_source 对齐）
MATERIAL_SOURCES = ("subtitle", "description", "published_at", "formal_summary")

# 内容核查展示专用别名：只用于把已经被扫描器标出的风险项带回视频原文，
# 不用于判断事实真假，更不会把模型自行猜出的相近词当作原文。
DISPLAY_ALIAS_DEFAULTS: dict[str, list[str]] = {
    "wood wide web": ["树维网", "WWW"],
}
DISPLAY_ALIAS_FILENAME = "content_review_aliases.json"


def _load_display_aliases() -> dict[str, list[str]]:
    aliases = {key: list(values) for key, values in DISPLAY_ALIAS_DEFAULTS.items()}
    path = Path(__file__).resolve().parents[2] / "config" / DISPLAY_ALIAS_FILENAME
    if not path.is_file():
        return aliases
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return aliases
    if not isinstance(payload, dict):
        return aliases
    for key, values in payload.items():
        if isinstance(key, str) and isinstance(values, list):
            cleaned = [str(value).strip() for value in values if str(value).strip()]
            if cleaned:
                aliases[key.strip().lower()] = cleaned
    return aliases


def assemble_analysis_materials(conn: sqlite3.Connection, video_id: int) -> dict[str, Any]:
    """事实保真扫描的材料装配（从 shadow 工具提取的可复用函数）。

    返回 {
      input_text: 硬白名单（标题+简介+发布时间行+字幕，v1.4 口径，不含正式总结）,
      summary_text: 正式标准化总结全文（低信任来源）,
      parts: {subtitle, description, published_at, formal_summary} 分来源原文,
    }"""
    video = conn.execute(
        "SELECT title, description, published_at FROM videos WHERE id = ?", (int(video_id),)
    ).fetchone()
    transcript = conn.execute(
        "SELECT content_text FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
        (int(video_id),),
    ).fetchone()
    summary = conn.execute(
        """
        SELECT content_markdown FROM summaries
        WHERE video_id = ? AND summary_type = 'formal' AND is_official = 1
        ORDER BY id DESC LIMIT 1
        """,
        (int(video_id),),
    ).fetchone()
    published_line = (
        f"发布时间：{prompt_composer._format_published_at(video['published_at'])}" if video else ""
    )
    parts = {
        "subtitle": (transcript["content_text"] or "") if transcript else "",
        "description": (video["description"] or "") if video else "",
        "published_at": published_line,
        "formal_summary": (summary["content_markdown"] or "") if summary else "",
    }
    title = (video["title"] or "") if video else ""
    input_text = "\n".join(p for p in (title, parts["description"], published_line, parts["subtitle"]) if p)
    return {"input_text": input_text, "summary_text": parts["formal_summary"], "parts": parts}


def _fingerprint(ref_type: str, ref_id: int, issue_type: str, analysis_excerpt: str) -> str:
    raw = f"{ref_type}:{ref_id}:{issue_type}:{analysis_excerpt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _locate_material(
    parts: dict[str, str], needle: str
) -> tuple[str, str, str] | None:
    """在四来源材料中定位命中表述：返回 (excerpt, source, context)，找不到返回 None。

    先整串匹配；失败再退化为命中中的数字序列（容忍空格差异，如 '500亿' vs '500 亿美元'）。
    """
    needle = (needle or "").strip()
    if not needle:
        return None
    digits = re.sub(r"\D", "", needle)
    for source in MATERIAL_SOURCES:
        text = parts.get(source) or ""
        if not text:
            continue
        located = _find_in_text(text, needle)
        if located:
            start, end = located
            excerpt = text[start:end].strip() or needle
            return (excerpt, source, analysis_protocol._sentence_context(text, start, end))
        if digits:
            m = re.search(re.escape(digits), text)
            if m:
                excerpt = text[max(0, m.start() - 15): m.end() + 15].strip()
                return (excerpt, source, analysis_protocol._sentence_context(text, m.start(), m.end()))
    return None


def _insert_item(
    conn: sqlite3.Connection,
    *,
    shadow_item_id: int,
    video_id: int,
    issue_type: str,
    analysis_excerpt: str,
    material_excerpt: str | None,
    material_source: str | None,
    material_context: str | None,
) -> bool:
    """写一行核查项（fingerprint 幂等）；新建返回 True，已存在返回 False。"""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO content_review_items (
          analysis_ref_type, analysis_ref_id, video_id, issue_type,
          analysis_excerpt, material_excerpt, material_source, material_context,
          scanner_version, fingerprint
        ) VALUES ('shadow_item', ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(shadow_item_id),
            int(video_id),
            issue_type,
            analysis_excerpt,
            material_excerpt,
            material_source,
            material_context,
            SCANNER_VERSION,
            _fingerprint("shadow_item", int(shadow_item_id), issue_type, analysis_excerpt),
        ),
    )
    return bool(cur.rowcount)


def build_items_for_shadow_item(conn: sqlite3.Connection, shadow_item_id: int) -> dict[str, Any]:
    """把一个 typed_analysis 影子项的扫描结果转换为核查项（幂等，重复执行零新增）。

    不信任 warnings_json 字符串：取 parsed_json 重新装配材料并重跑六类扫描
    （term_binding 新增结构化扫描；其余五类沿用 v1.4 扫描器）。
    返回 {created, skipped, by_type}。"""
    item = conn.execute(
        "SELECT * FROM shadow_items WHERE id = ?", (int(shadow_item_id),)
    ).fetchone()
    if not item:
        raise ValueError(f"shadow_items 不存在 id={shadow_item_id}")
    video_id = int(item["video_id"])
    try:
        parsed = json.loads(item["parsed_json"] or "{}")
    except json.JSONDecodeError:
        parsed = {}
    scan_texts = [str(parsed.get("analysis_markdown") or "")]
    components = parsed.get("components")
    if isinstance(components, list):
        scan_texts += analysis_protocol._collect_fallback_texts(components)

    materials = assemble_analysis_materials(conn, video_id)
    input_text = materials["input_text"]
    summary_text = materials["summary_text"]
    parts = materials["parts"]
    entity_haystack = "\n".join(p for p in (input_text, summary_text) if p)

    stats: dict[str, Any] = {"created": 0, "skipped": 0, "by_type": {}}

    def _record(issue_type: str, analysis_excerpt: str,
                located: tuple[str, str, str] | None) -> None:
        created = _insert_item(
            conn,
            shadow_item_id=shadow_item_id,
            video_id=video_id,
            issue_type=issue_type,
            analysis_excerpt=analysis_excerpt,
            material_excerpt=located[0] if located else None,
            material_source=located[1] if located else None,
            material_context=located[2] if located else None,
        )
        if created:
            stats["created"] += 1
            stats["by_type"][issue_type] = stats["by_type"].get(issue_type, 0) + 1
        else:
            stats["skipped"] += 1

    # 五类老扫描（v1.4 沿用）：重跑出 warning 字符串再逐条转换
    warnings: list[str] = []
    analysis_protocol._scan_numeric_claims(scan_texts, input_text, summary_text, warnings)
    analysis_protocol._scan_quotes(scan_texts, input_text, warnings)
    analysis_protocol._scan_unsupported_facts(scan_texts, entity_haystack, warnings)
    analysis_protocol._scan_external_citations(scan_texts, entity_haystack or None, warnings)
    for warning in warnings:
        prefix, _, hit = str(warning).partition(":")
        if prefix in STYLE_TYPES:
            continue  # quote_style_suspected 仅 telemetry，不生成核查项
        if prefix not in CONTENT_REVIEW_TYPES:
            continue  # 组件/章节类协议 warning 不属内容核查
        _record(prefix, hit, _locate_material(parts, hit))

    # term_binding_mismatch（v1.5 新增）：逐来源材料结构化扫描，source 直接标注
    for source in MATERIAL_SOURCES:
        text = parts.get(source) or ""
        if not text:
            continue
        for cand in analysis_protocol.scan_term_binding_mismatch(scan_texts, text):
            _record(
                "term_binding_mismatch",
                str(cand["analysis_excerpt"]),
                (str(cand["material_excerpt"]), source, str(cand["material_context"])),
            )
    return stats


def _vote_counts(conn: sqlite3.Connection, item_id: int) -> dict[str, int]:
    rows = conn.execute(
        "SELECT choice, COUNT(*) AS c FROM content_review_votes WHERE item_id = ? GROUP BY choice",
        (int(item_id),),
    ).fetchall()
    counts = {c: 0 for c in VOTE_CHOICES}
    for row in rows:
        counts[str(row["choice"])] = int(row["c"])
    return counts


def vote(conn: sqlite3.Connection, item_id: int, user_id: int, choice: str) -> dict[str, Any]:
    """用户投票：choice∈A/B/C；一人一票（UNIQUE(item_id,user_id)），改选覆盖 updated_at。

    C 达到 ESCALATION_THRESHOLD 个不同 user_id 时：item.status→'escalated' +
    content_review_actions(action='vote_escalated') + admin_review_items 待办
    （kind='content_review_escalation'，INSERT OR IGNORE 幂等不重复创建）。
    返回 {item_id, my_choice, counts, ratios, escalated, status}。"""
    choice = str(choice or "").strip().upper()
    if choice not in VOTE_CHOICES:
        raise ValueError(f"非法投票选项：{choice!r}（可选 A/B/C）")
    item = conn.execute(
        "SELECT * FROM content_review_items WHERE id = ?", (int(item_id),)
    ).fetchone()
    if not item:
        raise ValueError(f"content_review_items 不存在 id={item_id}")
    conn.execute(
        """
        INSERT INTO content_review_votes (item_id, user_id, choice)
        VALUES (?, ?, ?)
        ON CONFLICT(item_id, user_id) DO UPDATE SET
          choice = excluded.choice,
          updated_at = CURRENT_TIMESTAMP
        """,
        (int(item_id), int(user_id), choice),
    )
    counts = _vote_counts(conn, item_id)
    escalated = str(item["status"]) == "escalated"
    if choice == "C" and counts["C"] >= ESCALATION_THRESHOLD and str(item["status"]) == "open":
        conn.execute(
            "UPDATE content_review_items SET status = 'escalated' WHERE id = ?", (int(item_id),)
        )
        conn.execute(
            "INSERT INTO content_review_actions (item_id, action, note, actor) VALUES (?, 'vote_escalated', ?, 'system')",
            (int(item_id), f"C 票达到 {counts['C']} 个不同用户，自动升级为管理员核查"),
        )
        payload = {
            "analysis_excerpt": item["analysis_excerpt"],
            "material_excerpt": item["material_excerpt"],
            "material_source": item["material_source"],
            "material_context": item["material_context"],
            "issue_type": item["issue_type"],
            "scanner_version": item["scanner_version"],
            "escalated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "votes": counts,
        }
        conn.execute(
            """
            INSERT OR IGNORE INTO admin_review_items (
              kind, status, target_type, target_id, video_id, title, reason, payload_json
            ) VALUES ('content_review_escalation', 'pending', 'content_review_item', ?, ?, ?, ?, ?)
            """,
            (
                int(item_id),
                int(item["video_id"]),
                f"内容核查升级 #{item_id}（{item['issue_type']}）",
                f"{counts['C']} 个用户认为分析与材料都不对，需管理员核查",
                json.dumps(payload, ensure_ascii=False),
            ),
        )
        escalated = True
    total = sum(counts.values())
    ratios = {c: (round(counts[c] / total, 4) if total else 0.0) for c in VOTE_CHOICES}
    status = conn.execute(
        "SELECT status FROM content_review_items WHERE id = ?", (int(item_id),)
    ).fetchone()["status"]
    return {
        "item_id": int(item_id),
        "my_choice": choice,
        "counts": counts,
        "ratios": ratios,
        "escalated": escalated,
        "status": status,
    }


def resolve(
    conn: sqlite3.Connection,
    item_id: int,
    action: str,
    note: str | None,
    actor: str | None,
) -> dict[str, Any]:
    """管理员闭环：只写 content_review_actions + item.status='resolved'，
    不覆盖原始 analysis_excerpt/material（历史全留）。"""
    action = str(action or "").strip()
    if action not in RESOLVE_ACTIONS:
        raise ValueError(f"非法处理动作：{action!r}（可选 {RESOLVE_ACTIONS}）")
    item = conn.execute(
        "SELECT id FROM content_review_items WHERE id = ?", (int(item_id),)
    ).fetchone()
    if not item:
        raise ValueError(f"content_review_items 不存在 id={item_id}")
    conn.execute(
        "INSERT INTO content_review_actions (item_id, action, note, actor) VALUES (?, ?, ?, ?)",
        (int(item_id), action, (note or None), (actor or None)),
    )
    conn.execute(
        "UPDATE content_review_items SET status = 'resolved' WHERE id = ?", (int(item_id),)
    )
    return {"ok": True, "item_id": int(item_id), "status": "resolved", "action": action}


def _latest_typed_shadow_item_id(conn: sqlite3.Connection, video_id: int) -> int | None:
    row = conn.execute(
        """
        SELECT si.id FROM shadow_items si
        JOIN shadow_batches sb ON sb.id = si.batch_id
        WHERE si.video_id = ? AND sb.kind = 'typed_analysis' AND si.item_status = 'done'
        ORDER BY si.id DESC LIMIT 1
        """,
        (int(video_id),),
    ).fetchone()
    return int(row["id"]) if row else None


def _attach_votes(conn: sqlite3.Connection, item: dict[str, Any], user_id: int | None) -> dict[str, Any]:
    counts = _vote_counts(conn, int(item["id"]))
    total = sum(counts.values())
    my_choice = None
    if user_id:
        row = conn.execute(
            "SELECT choice FROM content_review_votes WHERE item_id = ? AND user_id = ?",
            (int(item["id"]), int(user_id)),
        ).fetchone()
        my_choice = row["choice"] if row else None
    return {
        **item,
        "votes": counts,
        "ratios": {c: (round(counts[c] / total, 4) if total else 0.0) for c in VOTE_CHOICES},
        "my_choice": my_choice,
    }


def _find_in_text(text: str, needle: str) -> tuple[int, int] | None:
    """原样优先定位；字幕常漏标点/引号，故再做一次保守的宽松定位。"""
    if not text or not needle:
        return None
    start = text.find(needle)
    if start >= 0:
        return start, start + len(needle)
    ignored = set(" \t\r\n“”\"'‘’，。！？!?：:；;、（）()【】[]")
    compact_chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char in ignored:
            continue
        compact_chars.append(char)
        positions.append(index)
    compact_needle = "".join(char for char in needle if char not in ignored)
    compact_text = "".join(compact_chars)
    loose_start = compact_text.find(compact_needle) if compact_needle else -1
    if loose_start >= 0:
        loose_end = loose_start + len(compact_needle) - 1
        return positions[loose_start], positions[loose_end] + 1
    digits = re.sub(r"\D", "", needle)
    if digits:
        matched = re.search(re.escape(digits), text)
        if matched:
            return matched.start(), matched.end()
    return None


def _analysis_display_context(parsed_json: str | None, needle: str) -> dict[str, str | None]:
    """从协议 sections 找到命中所在章节和上下文；旧行无法定位时安全降级。"""
    try:
        parsed = json.loads(parsed_json or "{}")
    except (TypeError, json.JSONDecodeError):
        parsed = {}
    sections = parsed.get("sections") if isinstance(parsed, dict) else None
    if not isinstance(sections, list):
        sections = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        markdown = str(section.get("markdown") or "")
        pos = _find_in_text(markdown, needle)
        if pos:
            return {
                "analysis_section_id": str(section.get("section_id") or "") or None,
                "analysis_section_title": str(section.get("title") or "") or None,
                "analysis_context": analysis_protocol._sentence_context(markdown, *pos)[:700],
            }
    markdown = str(parsed.get("analysis_markdown") or "") if isinstance(parsed, dict) else ""
    pos = _find_in_text(markdown, needle)
    return {
        "analysis_section_id": None,
        "analysis_section_title": None,
        "analysis_context": (analysis_protocol._sentence_context(markdown, *pos)[:700] if pos else None),
    }


def _format_review_timestamp(seconds: float | int | None) -> str | None:
    if seconds is None:
        return None
    try:
        value = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return None
    minutes, sec = divmod(value, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{sec:02d}" if hours else f"{minutes:02d}:{sec:02d}"


def _segment_approximate_match_score(text: str, needle: str) -> tuple[tuple[int, int], int, float] | None:
    """返回近似命中的高亮位置，以及共同词块数与覆盖率，供调用方挑最完整的一句。"""
    ignored = set(" \t\r\n“”\"'‘’，。！？!?：:；;、（）()【】[]")
    target = "".join(char for char in needle if char not in ignored)
    candidate = "".join(char for char in text if char not in ignored)
    if len(target) < 8 or len(candidate) < 8:
        return None
    target_pairs = {target[index:index + 2] for index in range(len(target) - 1)}
    candidate_pairs = {candidate[index:index + 2] for index in range(len(candidate) - 1)}
    shared = target_pairs & candidate_pairs
    coverage = len(shared) / max(1, len(target_pairs))
    # 至少 5 个共同双字词块，且覆盖原句约三分之一；低于此门槛宁可不展示，避免错链。
    if len(shared) < 5 or coverage < 0.32:
        return None
    # 近似项不能只亮一个双字词；找最长连续共同片段（例如“没有害虫”），
    # 再映射回原字幕文本，用户能一眼看出两边重合在哪里。
    best = ""
    for target_start in range(len(target)):
        for candidate_start in range(len(candidate)):
            length = 0
            while (
                target_start + length < len(target)
                and candidate_start + length < len(candidate)
                and target[target_start + length] == candidate[candidate_start + length]
            ):
                length += 1
            if length > len(best):
                best = target[target_start:target_start + length]
    if len(best) < 2:
        return None
    span = _find_in_text(text, best)
    return (span, len(shared), coverage) if span else None


def _segment_approximate_match(text: str, needle: str) -> tuple[int, int] | None:
    """仅用于“引用不逐字”项的字幕回链：两个短句有足够共同中文词块才算近似转述。"""
    scored = _segment_approximate_match_score(text, needle)
    return scored[0] if scored else None


def _subtitle_display_context(conn: sqlite3.Connection, video_id: int, needle: str) -> dict[str, Any]:
    """从字幕取命中句，提供可跳转的时间点。

    B 站的一句口语常被拆成多条很短的字幕分段；这里最多拼接相邻四段，
    仅用于还原那一句本身，不额外带“前后文”。因此界面仍是一行时间戳 + 命中句。
    """
    row = conn.execute(
        "SELECT segments_json FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
        (int(video_id),),
    ).fetchone()
    if not row or not row["segments_json"]:
        return {}
    try:
        segments = json.loads(row["segments_json"])
    except (TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(segments, list):
        return {}
    # 先保留单条字幕；再追加最多四条连续分段的“同一句”候选。
    # 这样“有害虫来的时候 / 我放毒 / 没有害虫 / 我就岁月静好”不会被拆断。
    units: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        if isinstance(segment, dict) and str(segment.get("text") or "").strip():
            units.append({"index": index, "text": str(segment.get("text") or "").strip(), "start": segment.get("start")})
    for size in range(2, 5):
        for index in range(0, len(segments) - size + 1):
            group = segments[index:index + size]
            if not all(isinstance(segment, dict) and str(segment.get("text") or "").strip() for segment in group):
                continue
            # 只拼接时间上连续的字幕块；跨越明显停顿后已是另一句，不能为了相似词硬拼。
            contiguous = True
            for previous, current in zip(group, group[1:]):
                try:
                    if float(current.get("start")) - float(previous.get("end", previous.get("start"))) > 5:
                        contiguous = False
                        break
                except (TypeError, ValueError):
                    # 极少数旧字幕没有时间字段：仍可匹配，但不会凭空生成跳转时间。
                    continue
            if not contiguous:
                continue
            units.append({
                "index": index,
                "text": "".join(str(segment.get("text") or "").strip() for segment in group),
                "start": group[0].get("start"),
            })

    hit_unit: dict[str, Any] | None = None
    hit_span: tuple[int, int] | None = None
    match_kind = ""
    for unit in units:
        span = _find_in_text(str(unit["text"]), needle)
        if span:
            hit_unit = unit
            hit_span = span
            match_kind = "exact" if needle in str(unit["text"]) else "normalized"
            break
    if hit_unit is None:
        for alias in _load_display_aliases().get(str(needle).strip().lower(), []):
            for unit in units:
                span = _find_in_text(str(unit["text"]), alias)
                if span:
                    hit_unit, hit_span, match_kind = unit, span, "alias"
                    break
            if hit_unit is not None:
                break
    if hit_unit is None:
        approximate_candidates: list[tuple[int, float, int, dict[str, Any], tuple[int, int]]] = []
        for unit in units:
            scored = _segment_approximate_match_score(str(unit["text"]), needle)
            if scored:
                span, shared_count, coverage = scored
                # 多段拼出的完整句和某个短分段都能命中时，优先共同词块更多、覆盖更完整的一句。
                approximate_candidates.append((shared_count, coverage, len(str(unit["text"])), unit, span))
        if approximate_candidates:
            _, _, _, hit_unit, hit_span = max(approximate_candidates, key=lambda candidate: candidate[:3])
            match_kind = "approximate"
    if hit_unit is None:
        return {}
    seconds = hit_unit.get("start")
    hit_text = str(hit_unit.get("text") or "").strip()
    matched_text = hit_text[hit_span[0]:hit_span[1]].strip() if hit_span else needle
    note_by_kind = {
        "normalized": "标点归一匹配",
        "alias": "别名匹配",
        "approximate": "近似转述匹配",
    }
    return {
        "material_display_context": hit_text[:700] or None,
        "material_timestamp_seconds": seconds,
        "material_timestamp_label": _format_review_timestamp(seconds),
        "material_highlight_text": matched_text,
        "material_match_kind": match_kind,
        "material_match_note": note_by_kind.get(match_kind),
    }


def _enrich_display_item(conn: sqlite3.Connection, item: dict[str, Any]) -> dict[str, Any]:
    """为前端补充左右对照所需的章节、上下文和字幕时间点（只读派生）。"""
    shadow = conn.execute(
        "SELECT parsed_json FROM shadow_items WHERE id = ?", (int(item["analysis_ref_id"]),)
    ).fetchone()
    analysis = _analysis_display_context(
        shadow["parsed_json"] if shadow else None, str(item.get("analysis_excerpt") or "")
    )
    material: dict[str, Any] = {
        "material_display_context": item.get("material_context") or item.get("material_excerpt"),
        "material_timestamp_seconds": None,
        "material_timestamp_label": None,
        "display_material_source": item.get("material_source"),
        "material_highlight_text": item.get("material_excerpt"),
        "material_match_kind": None,
        "material_match_note": None,
    }
    subtitle_needle = item.get("material_excerpt") or item.get("analysis_excerpt")
    if subtitle_needle and item.get("material_source") in (None, "subtitle"):
        located = _subtitle_display_context(conn, int(item["video_id"]), str(subtitle_needle))
        if located:
            material.update(located)
            material["display_material_source"] = "subtitle"
    return {**item, **analysis, **material}


def list_for_video(
    conn: sqlite3.Connection, video_id: int, user_id: int | None = None
) -> dict[str, Any]:
    """该视频最新 typed_analysis 影子批次关联的核查项 + 每项 A/B/C 计数与比例 +
    当前用户自己的选择（未登录/未投票为 None）。无核查项返回空列表（前端据此整体隐藏区域）。"""
    shadow_item_id = _latest_typed_shadow_item_id(conn, video_id)
    items: list[dict[str, Any]] = []
    if shadow_item_id is not None:
        rows = conn.execute(
            """
            SELECT * FROM content_review_items
            WHERE analysis_ref_type = 'shadow_item' AND analysis_ref_id = ?
            ORDER BY id
            """,
            (shadow_item_id,),
        ).fetchall()
        items = [_enrich_display_item(conn, _attach_votes(conn, dict(r), user_id)) for r in rows]
    return {"video_id": int(video_id), "shadow_item_id": shadow_item_id, "items": items}


def list_items(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    """管理员列表：按 status 过滤（None=全部），每项附票数与视频标题。"""
    sql = """
        SELECT cri.*, v.title AS video_title, v.bvid AS video_bvid
        FROM content_review_items cri
        LEFT JOIN videos v ON v.id = cri.video_id
    """
    params: tuple[Any, ...] = ()
    if status:
        sql += " WHERE cri.status = ?"
        params = (str(status),)
    sql += " ORDER BY cri.id DESC"
    rows = conn.execute(sql, params).fetchall()
    return [_attach_votes(conn, dict(r), None) for r in rows]
