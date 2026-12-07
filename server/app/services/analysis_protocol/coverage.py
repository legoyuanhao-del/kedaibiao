"""覆盖（coverage，article-coverage-v1）（analysis_protocol 子模块）。

职责：
- coverage 补全目标挑选（coverage_completion_targets）；
- 补全结果机械接回（apply_coverage_completion_output）；
- 模型 coverage 解析为规范形态（_resolve_structuring_coverage 及 _coverage_anchor_scope /
  _excerpt_positions_in_scope helper）。

对外 I/O 契约与拆分前 analysis_protocol.py 完全一致；依赖 .repair（指纹/JSON）与
.anchoring（锚点校验/标题目录）。见 docs/development-standards.md §3 文件组织标准。
"""
from __future__ import annotations

import re
from typing import Any

from .anchoring import build_article_heading_index, resolve_article_anchor
from .repair import _extract_json, article_fingerprint

# coverage（article-coverage-v1）：组件替换正文的范围契约。
# 分工与 anchor 相同——模型只给逐字摘录，起止偏移与指纹由服务端机械计算，
# 模型给不出 sha256/offset（它不会做全文搜索），因此输入宽容、输出规范：
# 模型可给 coverage.excerpt（整块逐字）或 start_excerpt + end_excerpt（首尾句逐字）。

COVERAGE_SCHEMA_VERSION = "article-coverage-v1"

# 六类正式关系组件 + 三类轻量关系 + insight_card（字面列出，避免与下方常量定义顺序耦合；
# 与 RELATION_COMPONENT_TYPES | GENERIC_RELATION_TYPES | {"insight_card"} 保持一致，改动时需同步）

COVERAGE_REPLACEABLE_TYPES = frozenset({
    "causal_chain", "timeline", "process_steps",
    "attribute_matrix", "role_relation", "paired_cards",
    "generic_progression", "generic_parallel", "generic_contrast",
    "insight_card",
})

def coverage_completion_targets(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回可以补 coverage 的顶层组件。

    这一步只给第二次小调用挑题，绝不修改组件内容。evidence/concept 和嵌套 child
    本来就不允许替换正文，因此不会进入名单。
    """
    return [
        comp for comp in components
        if isinstance(comp, dict)
        and comp.get("type") in COVERAGE_REPLACEABLE_TYPES
        and not isinstance(comp.get("coverage"), dict)
    ]

def apply_coverage_completion_output(
    raw_text: str,
    article_markdown: str,
    components: list[dict[str, Any]],
) -> dict[str, Any]:
    """把“只补 coverage”小调用的结果机械接回既有组件。

    该调用不得增删组件、改 type/items 或给嵌套组件配范围；这里只接受 component_id
    对应的逐字摘录，并继续复用与首轮完全相同的 coverage 校验器。任何不合规项只留
    warning，不猜范围，也不影响原有组件内容。
    """
    data, repair = _extract_json(raw_text)
    warnings: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("coverages"), list):
        return {"ok": False, "completed": 0, "warnings": ["coverage_completion_json_unrecoverable"],
                "json_repair_applied": repair}

    targets = {str(comp.get("component_id")): comp for comp in coverage_completion_targets(components)}
    seen: set[str] = set()
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for entry in data["coverages"]:
        if not isinstance(entry, dict):
            warnings.append("coverage_completion_entry_invalid")
            continue
        cid = str(entry.get("component_id") or "?")
        if cid in seen:
            warnings.append(f"coverage_completion_duplicate_id:{cid}")
            continue
        seen.add(cid)
        original = targets.get(cid)
        if not original:
            warnings.append(f"coverage_completion_unrequested_id:{cid}")
            continue
        # 用副本调用既有校验器；它会移除原始摘录、换成含 offset+fingerprint 的规范 coverage。
        trial = dict(original)
        trial["coverage"] = entry.get("coverage")
        _resolve_structuring_coverage(trial, article_markdown, warnings)
        if not isinstance(trial.get("coverage"), dict):
            warnings.append(f"coverage_completion_rejected:{cid}")
            continue
        candidates.append((original, trial["coverage"]))

    # 与已有合法范围和本次新范围一起做同级重叠校验。后到范围直接拒绝，绝不裁剪。
    occupied: list[tuple[int, int]] = []
    for comp in components:
        cov = comp.get("coverage") if isinstance(comp, dict) else None
        if isinstance(cov, dict) and isinstance(cov.get("start_offset"), int) and isinstance(cov.get("end_offset"), int):
            occupied.append((cov["start_offset"], cov["end_offset"]))
    completed = 0
    for original, cov in sorted(candidates, key=lambda item: item[1]["start_offset"]):
        start, end = cov["start_offset"], cov["end_offset"]
        if any(start < prev_end and prev_start < end for prev_start, prev_end in occupied):
            warnings.append(f"coverage_completion_overlap:{original.get('component_id') or '?'}")
            continue
        original["coverage"] = cov
        occupied.append((start, end))
        completed += 1
        warnings.append(f"coverage_completion_resolved:{original.get('component_id') or '?'}:{end - start}")
    return {"ok": True, "completed": completed, "warnings": warnings, "json_repair_applied": repair}

def _coverage_anchor_scope(comp: dict[str, Any], article_markdown: str) -> tuple[int, int] | None:
    """返回已机械校验的组件章节范围，供 coverage 的重复摘录消歧。

    这不是按模型猜一个“附近段落”：只有组件原有 anchor 已通过标题路径、同路径序号、
    偏移、摘录和文章指纹五项校验时，才允许把范围收窄到那个 Markdown 标题的 section。
    没有这条完整证据链仍按全文唯一性处理。
    """
    anchor = comp.get("anchor")
    if not isinstance(anchor, dict):
        return None
    checked = resolve_article_anchor(article_markdown, anchor)
    if not checked.get("ok"):
        return None
    canonical = checked["anchor"]
    candidates = [
        entry for entry in build_article_heading_index(article_markdown)
        if entry["heading_path"] == canonical["heading_path"]
        and entry["heading_occurrence"] == canonical["heading_occurrence"]
    ]
    if len(candidates) != 1:
        return None
    entry = candidates[0]
    return int(entry["section_start"]), int(entry["section_end"])

def _excerpt_positions_in_scope(text: str, excerpt: str, scope: tuple[int, int] | None) -> list[int]:
    """只返回完全落在已校验标题范围内的逐字摘录位置。"""
    if scope is None:
        return []
    scope_start, scope_end = scope
    return [
        match.start() for match in re.finditer(re.escape(excerpt), text)
        if scope_start <= match.start() and match.end() <= scope_end
    ]

def _resolve_structuring_coverage(
    comp: dict[str, Any], article_markdown: str, warnings: list[str],
) -> None:
    """把模型给出的 coverage 解析为规范形态；任何一步对不上就移除并留 warning，绝不猜测范围。

    规范形态：{schema_version, article_sha256, start_offset, end_offset, excerpt, mode="replace"}。
    """
    cid = str(comp.get("component_id") or "?")
    raw = comp.pop("coverage", None)
    if raw is None:
        return
    if comp["type"] not in COVERAGE_REPLACEABLE_TYPES:
        warnings.append(f"coverage_not_replaceable_type:{cid}")
        return
    if not isinstance(raw, dict):
        warnings.append(f"coverage_invalid:{cid}")
        return
    if str(raw.get("mode") or "replace") != "replace":
        warnings.append(f"coverage_bad_mode:{cid}")
        return
    supplied_fp = str(raw.get("article_sha256") or "")
    if supplied_fp and supplied_fp != article_fingerprint(article_markdown):
        warnings.append(f"coverage_stale_article:{cid}")
        return
    text = article_markdown
    start: int | None = None
    end: int | None = None
    scoped_to_anchor = False
    anchor_scope = _coverage_anchor_scope(comp, text)
    full_excerpt = str(raw.get("excerpt") or "").strip()
    start_q = str(raw.get("start_excerpt") or "").strip()
    end_q = str(raw.get("end_excerpt") or "").strip()
    if full_excerpt:
        matches = [m.start() for m in re.finditer(re.escape(full_excerpt), text)]
        if len(matches) != 1:
            scoped_matches = _excerpt_positions_in_scope(text, full_excerpt, anchor_scope)
            if len(scoped_matches) != 1:
                warnings.append(f"coverage_excerpt_not_unique:{cid}")
                return
            matches = scoped_matches
            scoped_to_anchor = True
        start = matches[0]
        end = start + len(full_excerpt)
    elif start_q and end_q:
        s_matches = [m.start() for m in re.finditer(re.escape(start_q), text)]
        if len(s_matches) != 1:
            scoped_matches = _excerpt_positions_in_scope(text, start_q, anchor_scope)
            if len(scoped_matches) != 1:
                warnings.append(f"coverage_start_not_unique:{cid}")
                return
            s_matches = scoped_matches
            scoped_to_anchor = True
        start = s_matches[0]
        # 仅当开始句已靠已验证的 anchor 消歧时，终点也必须留在同一标题范围；
        # 否则仍沿用旧的全文搜索，以兼容覆盖多个连续小节的正式关系卡。
        end_search_limit = anchor_scope[1] if scoped_to_anchor and anchor_scope else len(text)
        e_match = re.search(re.escape(end_q), text[start:end_search_limit])
        if not e_match:
            warnings.append(f"coverage_end_not_found:{cid}")
            return
        end = start + e_match.start() + len(end_q)
        if end <= start:
            warnings.append(f"coverage_bad_range:{cid}")
            return
    else:
        warnings.append(f"coverage_missing_excerpts:{cid}")
        return
    if scoped_to_anchor:
        warnings.append(f"coverage_scoped_to_anchor:{cid}")
    comp["coverage"] = {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "article_sha256": article_fingerprint(text),
        "start_offset": start,
        "end_offset": end,
        "excerpt": text[start:end],
        "mode": "replace",
    }
    warnings.append(f"coverage_resolved:{cid}:{end - start}")
