"""清洗 + 组件规范化 + 主清洗器（analysis_protocol 子模块）。

职责：
- 结构化 pass 清洗（clean_structuring_output 及 _record_structuring_discard_diagnostic 等）；
- 组件规范化（namespace_structuring_component_ids / merge_concept_collections /
  normalize_stock_holdings_summary / limit_additive_component_density /
  discard_relation_components_outside_candidates / derive_candidate_decisions_from_anchors 等）；
- 关系降级链 / 属性矩阵 / quote 清洗 helper；
- 输出协议 v1.1 主清洗器（clean_analysis_output / clean_cross_section_chain_probe / _Ctx）。

对外 I/O 契约与拆分前 analysis_protocol.py 完全一致；依赖 .repair（JSON/扫描/指纹）、
.anchoring（标题目录/锚点）、.coverage（coverage 解析）。见 docs/development-standards.md §3。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.services.prompt_modules import ALL_COMPONENT_TYPES, EXCLUSIVE_COMPONENT_TYPES

from .anchoring import (
    _canonical_anchor_at,
    _extend_excerpt_to_unique,
    _find_matching_headings,
    _fuzzy_locate_in_scope,
    _insight_heading_fallback_anchor,
    _TIMELINE_TIME_RE,
    build_article_heading_index,
)
from .coverage import COVERAGE_REPLACEABLE_TYPES, COVERAGE_SCHEMA_VERSION, _resolve_structuring_coverage
from .repair import (
    _collect_fallback_texts,
    _extract_json,
    _extract_structuring_json,
    _extract_markdown_body,
    _scan_external_citations,
    _scan_numeric_claims,
    _scan_quotes,
    _scan_term_binding,
    _scan_unsupported_facts,
    article_fingerprint,
)

SCHEMA_VERSION = "1.0"

INLINE_QUOTE_SCHEMA_VERSION = "inline-quote-v1"

def clean_structuring_output(
    raw_text: str,
    article_markdown: str,
    candidates: list[dict[str, Any]] | None = None,
    allowed_types: set[str] | None = None,
    derive_candidate_coverage: bool = False,
    require_candidate_decisions: bool = True,
    analysis_type_id: str | None = None,
) -> dict[str, Any]:
    """清洗结构化 pass：文章不可改，非法组件丢弃并留 warning。

    ``allowed_types`` 用于分段流水线：2B 与 2C 各自只能产出所属类别，不能因为
    单个批次模型越权又回到“全文全类型大杂烩”。``require_candidate_decisions`` 只在
    关系候选需要逐条处置时启用；2C 仍会使用语义候选定位金句，但不应被误报为关系候选漏答。
    ``analysis_type_id`` 用于拒绝专属组件跨类型输出（如 portfolio_review 的
    stock_holdings_summary）。历史单轮调用不传该参数，行为不变。
    """
    data, repair = _extract_structuring_json(raw_text)
    component_array = isinstance(data, list) and repair is None
    if component_array and all(isinstance(component, dict) for component in data):
        data = {"components": data}
    warnings: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("components"), list):
        return {"ok": False, "components": [], "warnings": ["structuring_json_unrecoverable"], "json_repair_applied": repair}
    components: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in data["components"]:
        comp = dict(raw) if isinstance(raw, dict) else {}
        cid = str(comp.get("component_id") or "?")
        # 模型偶发把内容平铺到组件顶层、或放进 items 的别名字段（单条 insight_card 最常见）：
        # 内容本身合格时机械收拢回 items，不因外壳形状丢弃。
        if not isinstance(comp.get("items"), list) or not comp["items"]:
            for alias in ("points", "statements", "entries"):
                if isinstance(comp.get(alias), list) and comp[alias]:
                    comp["items"] = comp.pop(alias)
                    warnings.append(f"items_alias_coerced:{cid}")
                    break
        if not isinstance(comp.get("items"), list) or not comp["items"]:
            required_keys = COMPONENT_REQUIRED_FIELDS.get(str(comp.get("type")), [])
            if required_keys:
                flat = {k: comp.pop(k) for k in list(comp.keys()) if k not in _COMPONENT_SHELL_KEYS}
                if all(_is_filled(flat.get(k)) for k in required_keys):
                    comp["items"] = [flat]
                    warnings.append(f"items_flattened_coerced:{cid}")
        if comp.get("type") == "attribute_matrix":
            _normalize_attribute_matrix_attributes(comp, warnings)
            # columns 缺失时先机械推导（基于 attributes 键并集），再去重冗余列：
            # 先有 columns 才谈得上去重。推导结果同样会经过下方冗余列检查。
            _derive_attribute_matrix_columns(comp, warnings)
            _normalize_attribute_matrix_columns(comp, warnings)
        # 第二遍只读文章，通常没有可验证的时间戳/外部出处；source_refs 只是展示外壳，
        # 不能因为模型把 [] 写成字符串或旧 analysis_section 形式，就连带丢弃语义正确的卡。
        # 机械收敛为空数组，并保留 warning；真正的组件内容和锚点仍走严格校验。
        refs = comp.get("source_refs")
        if (not isinstance(refs, list)
                or any(not isinstance(ref, dict)
                       or ref.get("kind") not in ("transcript_time", "external_source")
                       or not str(ref.get("ref") or "").strip()
                       for ref in refs)):
            comp["source_refs"] = []
            warnings.append(f"source_refs_coerced_empty:{cid}")
        # 仅限 2B：模型漏写 fallback 时，不猜测新内容；只在 anchor.quote 逐字且唯一地
        # 落入一个机械候选块时，才把该候选的原文全文作为降级文本回填。
        if not isinstance(comp.get("fallback_markdown"), str) or not comp["fallback_markdown"].strip():
            _fill_missing_fallback_from_candidate_anchor(comp, candidates or [], article_markdown, warnings)
        # 概念集没有 anchor，无法沿用摘录兜底。模型若只漏写 fallback，不应让已完整
        # 返回的术语条目整张消失；此处只机械串接既有 items，不补充任何定义。
        if comp.get("type") == "concept_collection" and (
            not isinstance(comp.get("fallback_markdown"), str) or not comp["fallback_markdown"].strip()
        ):
            rows = []
            for item in comp["items"] if isinstance(comp.get("items"), list) else []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("canonical_name") or "").strip()
                context = str(item.get("context") or "").strip()
                if name and context:
                    rows.append(f"- **{name}**：{context}")
            if rows:
                comp["fallback_markdown"] = "\n".join(rows)
                warnings.append(f"concept_collection_fallback_from_items:{cid}")
        # D1（方案 v2 §3.2）：insight_card 不再因缺 fallback 被丢弃；缺时用其 statement
        # 文本机械兜底，不编造新内容。
        if comp.get("type") == "insight_card" and (
            not isinstance(comp.get("fallback_markdown"), str) or not comp["fallback_markdown"].strip()
        ):
            statement = next(
                (str(item.get("statement") or "").strip()
                 for item in (comp["items"] if isinstance(comp.get("items"), list) else [])
                 if isinstance(item, dict) and _is_filled(item.get("statement"))),
                "",
            )
            if statement:
                comp["fallback_markdown"] = statement
                warnings.append(f"insight_card_fallback_from_statement:{cid}")
        reason = None
        if cid in seen or cid == "?": reason = "duplicate_or_missing_id"
        elif not isinstance(comp.get("type"), str) or comp["type"] not in ALL_COMPONENT_TYPES: reason = "unknown_type"
        elif _is_exclusive_type_not_allowed(comp.get("type"), analysis_type_id):
            reason = f"exclusive_type_not_allowed:{comp['type']}"
        elif allowed_types is not None and comp.get("type") not in allowed_types: reason = "stage_type_not_allowed"
        elif str(comp.get("schema_version") or "") != SCHEMA_VERSION: reason = "bad_schema_version"
        elif not isinstance(comp.get("items"), list) or not comp["items"]: reason = "items_empty"
        elif not isinstance(comp.get("fallback_markdown"), str) or not comp["fallback_markdown"].strip(): reason = "missing_fallback"
        if not reason and comp.get("type") == "stock_holdings_summary":
            # 股票汇总：未明确字段安全降级，但股票名称必须存在。
            _fill_stock_summary_defaults(comp)
        if not reason:
            required = COMPONENT_REQUIRED_FIELDS.get(str(comp["type"]), [])
            if comp.get("type") == "stock_holdings_summary":
                # 只有 stock_name 是硬必填，其余已填充默认值。
                required = ["stock_name"]
            if any(not isinstance(item, dict) or any(not _is_filled(item.get(key)) for key in required) for item in comp["items"]):
                reason = "missing_item_field"
            elif comp["type"] == "evidence_check" and any(
                not isinstance(item.get("status"), str) or item["status"] not in EVIDENCE_CHECK_STATUSES
                for item in comp["items"]
            ):
                reason = "bad_evidence_status"
            elif comp["type"] == "attribute_matrix" and (
                not isinstance(comp.get("columns"), list) or not comp.get("columns")
                or len(comp["items"]) < 2
            ):
                # 矩阵的语义前提是“至少两个对象按同一组字段比较”。单一对象的
                # 多个角度不是矩阵；过去虽然字段完整，却会在表格中形成误导性空卡。
                # 缺 columns 与对象不足是两个独立原因：前者应已被代码机械推导救回
                # （_derive_attribute_matrix_columns），仍缺说明无任何可推导字段；
                # 这里拆分 reason，避免“不足两个对象”掩盖“缺列”误导排查。
                if not isinstance(comp.get("columns"), list) or not comp.get("columns"):
                    reason = "matrix_missing_columns"
                else:
                    reason = "matrix_requires_two_objects"
            elif comp["type"] == "timeline" and sum(
                1 for item in comp["items"]
                if isinstance(item, dict) and _TIMELINE_TIME_RE.search(str(item.get("time_or_stage") or ""))
            ) < 2:
                # 方案 v2 新增硬条件：≥2 个节点的时间字段能被日期/年份正则解析，
                # 否则它只是普通推进，沿降级链下落而非丢弃。
                reason = "timeline_time_not_parseable"
            elif comp["type"] == "role_relation" and len(comp["items"]) < 2:
                # N2：单角色即不再是角色分析，按内容硬条件试降通用结构，全不符合则丢弃。
                reason = "role_relation_requires_two_roles"
            elif comp["type"] == "generic_parallel" and (
                len(comp["items"]) < 2
                or any(
                    not isinstance(item.get("fields"), list) or not item["fields"]
                    or any(
                        not isinstance(field, dict) or not _is_filled(field.get("label"))
                        or not _is_filled(field.get("content"))
                        for field in item["fields"]
                    )
                    for item in comp["items"]
                )
            ):
                reason = "bad_generic_parallel"
        # 方案 v2 降级链：关系类组件的类型硬条件失败不再直接丢弃，而是沿链下落；
        # 映射不齐丢 item、跌破目标类型下限继续下降，到底仍不合格才按原原因丢弃。
        # 与类型无关的硬失败（duplicate_or_missing_id/unknown_type/bad_schema_version/
        # items_empty/stage_type_not_allowed/missing_fallback）不走降级，直接丢弃。
        if reason and str(comp.get("type")) in (RELATION_COMPONENT_TYPES | GENERIC_RELATION_TYPES):
            if _attempt_relation_downgrade(comp, reason, warnings):
                reason = None
        if not reason:
            # 结构化 pass 的 child 与主清洗器保持同一条产品规则：关系嵌套只能是轻量 generic_*。
            for item in comp["items"]:
                if not isinstance(item, dict) or not isinstance(item.get("children"), list):
                    continue
                kept_children = []
                for child in item["children"]:
                    if not isinstance(child, dict):
                        warnings.append(f"nested_child_discarded:{cid}:not_object")
                        continue
                    child_type = str(child.get("type") or "")
                    if child_type in RELATION_COMPONENT_TYPES:
                        warnings.append(f"nested_relation_requires_generic:{child.get('component_id') or '?'}:{child_type}")
                        continue
                    if "coverage" in child:
                        # 二层轻量关系由顶层卡内部渲染，不能再从 Markdown 二次切除（任务书 §3 规则 3）。
                        child.pop("coverage", None)
                        warnings.append(f"coverage_nested_ignored:{child.get('component_id') or '?'}")
                    kept_children.append(child)
                if kept_children:
                    item["children"] = kept_children
                else:
                    item.pop("children", None)
        if not reason and comp["type"] not in ("concept_collection", "stock_holdings_summary"):
            anchor = comp.get("anchor")
            quote = str(anchor.get("quote") or "").strip() if isinstance(anchor, dict) else ""
            heading = str(anchor.get("nearby_heading") or "").strip() if isinstance(anchor, dict) else ""
            raw_matches = [m.start() for m in re.finditer(re.escape(quote), article_markdown)] if quote else []
            matches = raw_matches
            anchor_warnings: list[str] = []
            if heading:
                headings = _find_matching_headings(build_article_heading_index(article_markdown), heading)
                scoped_matches = [p for p in raw_matches if any(h["content_start"] <= p < h["section_end"] for h in headings)]
                # nearby_heading 是模型的辅助信息：标题找不到，或范围过滤意外筛空时，
                # 必须回退全文 quote，不能把本来唯一的组件误杀。
                if scoped_matches:
                    matches = scoped_matches
                elif raw_matches:
                    anchor_warnings.append(f"anchor_heading_fallback_to_quote:{cid}")
            if len(matches) == 1:
                pos = matches[0]
                # 位置已唯一；把保存的 excerpt 也机械延长到全文唯一（quote 本身唯一时即原样）。
                excerpt = _extend_excerpt_to_unique(article_markdown, pos, quote) or quote
                canonical = _canonical_anchor_at(
                    article_markdown, pos, excerpt,
                    resolution="extended_to_unique" if excerpt != quote else None,
                )
                if not canonical:
                    reason = "anchor_heading_not_found"
                else:
                    comp["anchor"] = canonical
                    warnings.extend(anchor_warnings)
                    if excerpt != quote:
                        warnings.append(f"anchor_extended_to_unique:{cid}")
            elif comp["type"] == "insight_card":
                # insight_card 的 statement 可以是概括提炼，不必强迫它的 quote 精确到
                # 唯一一次命中；它是强调卡而非事实来源，宁可明确标出降级锚定后保留。
                if matches:
                    pos = matches[0]
                    excerpt = quote or article_markdown[pos:pos + 80]
                    canonical = _canonical_anchor_at(
                        article_markdown, pos, excerpt, resolution="first_match_fallback"
                    )
                    if canonical:
                        comp["anchor"] = canonical
                        warnings.extend(anchor_warnings)
                        warnings.append(f"insight_card_anchor_first_match_fallback:{cid}")
                    else:
                        reason = "anchor_heading_not_found"
                else:
                    canonical = _insight_heading_fallback_anchor(article_markdown, heading)
                    if canonical:
                        comp["anchor"] = canonical
                        warnings.extend(anchor_warnings)
                        warnings.append(f"insight_card_anchor_heading_fallback:{cid}")
                    else:
                        reason = "anchor_quote_not_found"
            elif matches:
                # quote 在（缩小范围后的）文章里重复出现：机械地从第一个命中位置向后
                # 扩展成连续原文，直到该片段全文唯一，从而精确定位而非丢弃。
                pos = matches[0]
                extended = _extend_excerpt_to_unique(article_markdown, pos, quote)
                if extended:
                    canonical = _canonical_anchor_at(
                        article_markdown, pos, extended, resolution="extended_to_unique"
                    )
                    if canonical:
                        comp["anchor"] = canonical
                        warnings.extend(anchor_warnings)
                        warnings.append(f"anchor_extended_to_unique:{cid}")
                    else:
                        reason = "anchor_heading_not_found"
                else:
                    reason = "anchor_quote_not_unique"
            else:
                # raw_matches 为空：quote 逐字找不到（模型把摘录改写/概括了）。
                # 兜底：只在 nearby_heading 指明的那一节内做模糊匹配，命中就用文章里的
                # 真实片段做锚点；范围受限 + 高阈值，够不到就丢弃，不做全文猜测。
                fuzzy = None
                if heading and quote:
                    for h in _find_matching_headings(build_article_heading_index(article_markdown), heading):
                        cand = _fuzzy_locate_in_scope(
                            article_markdown, quote, h["content_start"], h["section_end"])
                        if cand and (fuzzy is None or cand[2] > fuzzy[2]):
                            fuzzy = cand
                if fuzzy:
                    pos, real_excerpt, ratio = fuzzy
                    excerpt = _extend_excerpt_to_unique(article_markdown, pos, real_excerpt) or real_excerpt
                    canonical = _canonical_anchor_at(
                        article_markdown, pos, excerpt, resolution="fuzzy_matched")
                    if canonical:
                        comp["anchor"] = canonical
                        warnings.extend(anchor_warnings)
                        warnings.append(f"anchor_fuzzy_matched:{cid}:{ratio:.2f}")
                    else:
                        reason = "anchor_heading_not_found"
                else:
                    reason = "anchor_quote_not_found"
        if reason:
            warnings.append(f"structured_component_discarded:{cid}:{reason}")
            _record_structuring_discard_diagnostic(comp, cid, reason, candidates or [], warnings)
            continue
        if "placement" in comp:
            comp.pop("placement")
            warnings.append(f"legacy_placement_removed:{cid}")
        # v10 起不再让模型承担正文替换范围；旧版本带来的 coverage 仍可读取，
        # 新版本会在候选决定清洗后由代码按候选块的精确范围生成。
        _resolve_structuring_coverage(comp, article_markdown, warnings)
        # 卡片 items 按纯文本渲染：模型从正文搬来的 **强调/反引号/残留编号在此统一剥除。
        # 只清 items 的字符串值；anchor/coverage/fallback 必须逐字，绝不动。
        if isinstance(comp.get("items"), list):
            comp["items"] = _clean_card_item_texts(comp["items"])
        seen.add(cid); components.append(comp)
    raw_candidate_ids = data.get("inline_quote_candidate_ids")
    candidate_quotes = _clean_inline_quote_candidate_ids(
        raw_candidate_ids, candidates or [], article_markdown, warnings
    )
    # 模型已尝试使用新协议时，不能在其 ID 全部无效后又回退旧金句；否则同一批会
    # 混用两套语义来源。空数组仍是合法的“本批不选金句”，历史数据才走旧字段。
    if raw_candidate_ids:
        inline_quotes = candidate_quotes
        if data.get("inline_quotes"):
            warnings.append("inline_quote_legacy_ignored")
    else:
        inline_quotes = _clean_inline_quotes(data.get("inline_quotes"), article_markdown, warnings)
    if derive_candidate_coverage:
        # 2B 的模型只负责“这是不是哪类关系卡”，不能可靠填写 candidate_id→component_id
        # 这类机械关联。组件 anchor 已经经过逐字/范围校验，故由代码在本批连续候选内归属。
        components = discard_relation_components_outside_candidates(components, candidates or [], warnings)
        _audit_2b_candidate_decisions(data.get("candidate_decisions"), candidates or [], warnings)
        candidate_decisions = derive_candidate_decisions_from_anchors(
            components, candidates or [], article_markdown, warnings,
        )
        # 模型明确 keep_text 的标注先于审计与后续强制成卡：它决定候选是“尊重模型只亮灯”
        # 还是“代码默认 keep_text 可强制成卡”，必须在推导 decisions 落定后立刻写好。
        _annotate_model_keep_text(data.get("candidate_decisions"), candidate_decisions)
        # D5/D6 亮灯审计：在锚点归属之后执行，既未被组件认领、也未被模型明确排除的
        # 段落关系候选块只记 warning 进验收报告；连续列表候选改由强制成卡流程统一处置。
        _audit_uncovered_relation_candidates(
            data.get("candidate_decisions"), candidate_decisions, candidates or [], warnings,
        )
    elif require_candidate_decisions:
        candidate_decisions = _clean_candidate_decisions(
            data.get("candidate_decisions"), candidates or [], components, warnings,
        )
        _apply_mechanical_candidate_coverage(components, candidate_decisions, candidates or [], article_markdown, warnings)
    else:
        # 2C 的语义候选用于金句 ID 回填、概念/证据/洞见识别，不是关系组件候选。
        # 它的 Prompt 不要求 candidate_decisions，绝不能把每个候选都统计为“模型漏答”。
        candidate_decisions = []
    # 兼容历史数据与 v10 机械范围：同级替换范围绝不允许相交。
    covered: list[tuple[int, int]] = []
    for comp in sorted((c for c in components if c.get("coverage")), key=lambda c: c["coverage"]["start_offset"]):
        cov = comp["coverage"]
        start, end = cov["start_offset"], cov["end_offset"]
        if any(start < prev_end and prev_start < end for prev_start, prev_end in covered):
            comp.pop("coverage", None)
            warnings.append(f"coverage_overlap:{comp.get('component_id') or '?'}")
        else:
            covered.append((start, end))
    stock_batch = allowed_types == {"stock_holdings_summary"}
    if stock_batch and len(data["components"]) > 1:
        warnings.append("stock_batch_more_than_one_component")
    expect_all_components = component_array or stock_batch
    return {
        "ok": (not expect_all_components or len(components) == len(data["components"]))
        and (not stock_batch or len(data["components"]) <= 1),
        "components": components,
        "inline_quotes": inline_quotes,
        "candidate_decisions": candidate_decisions,
        "warnings": warnings,
        "json_repair_applied": repair,
    }

def _record_structuring_discard_diagnostic(
    component: dict[str, Any], component_id: str, reason: str,
    candidates: list[dict[str, Any]], warnings: list[str],
) -> None:
    """把被清洗器拒绝的 2B 卡留下可审计的最小诊断。

    诊断只进入结构化 warnings（调用方会保存到 structure_meta），绝不混进前端
    ``components``。不保存候选/文章全文，只保留卡 id、type、失败类别、候选 id 和
    缺失形态，供后续针对模型输出做审计。
    """
    comp_type = str(component.get("type") or "?").strip()[:80] or "?"
    item_required = COMPONENT_REQUIRED_FIELDS.get(comp_type, [])
    items = component.get("items")
    if not isinstance(items, list) or not items:
        shape = "items_empty"
    elif reason == "missing_item_field":
        missing = sorted({
            key for item in items if isinstance(item, dict)
            for key in item_required if not _is_filled(item.get(key))
        })
        shape = "missing:" + (",".join(missing[:6]) if missing else "required_item_field")
    elif reason == "bad_generic_parallel":
        shape = "parallel_requires_two_objects_with_nonempty_fields"
    elif reason in {"missing_fallback", "anchor_quote_not_found", "anchor_quote_not_unique", "anchor_heading_not_found"}:
        shape = reason
    else:
        shape = reason

    anchor = component.get("anchor") if isinstance(component.get("anchor"), dict) else {}
    start, end = anchor.get("start_offset"), anchor.get("end_offset")
    quote = str(anchor.get("quote") or "").strip()
    candidate_ids: list[str] = []
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "").strip()
        cand_start, cand_end = candidate.get("start_offset"), candidate.get("end_offset")
        excerpt = str(candidate.get("excerpt") or "")
        contained = (
            isinstance(start, int) and isinstance(end, int)
            and isinstance(cand_start, int) and isinstance(cand_end, int)
            and cand_start <= start and end <= cand_end
        )
        if candidate_id and (contained or (quote and quote in excerpt)):
            candidate_ids.append(candidate_id)
    diagnostic = {
        "id": component_id[:120] or "?",
        "type": comp_type,
        "reason": reason,
        "candidate_ids": candidate_ids[:3],
        "shape": shape,
    }
    warnings.append(
        "structured_component_diagnostic:"
        + json.dumps(diagnostic, ensure_ascii=False, separators=(",", ":"))
    )

def _fill_missing_fallback_from_candidate_anchor(
    component: dict[str, Any], candidates: list[dict[str, Any]], article_markdown: str,
    warnings: list[str],
) -> None:
    """只为 2B 的严格逐字 anchor 回填降级原文，不能模糊猜测。"""
    anchor = component.get("anchor")
    quote = str(anchor.get("quote") or "").strip() if isinstance(anchor, dict) else ""
    if not quote:
        return
    matched: list[dict[str, Any]] = []
    for candidate in candidates:
        start, end = candidate.get("start_offset"), candidate.get("end_offset")
        excerpt = str(candidate.get("excerpt") or "")
        if not isinstance(start, int) or not isinstance(end, int) or end <= start:
            continue
        # 2A 的 range 可覆盖块末尾空行，而 excerpt 经过 strip；只允许这类空白差异，
        # 不能把任何实质文字差异当成可回填来源。
        if article_markdown[start:end].strip() != excerpt.strip():
            continue
        if len([m.start() for m in re.finditer(re.escape(quote), excerpt)]) == 1:
            matched.append(candidate)
    if len(matched) != 1:
        return
    component["fallback_markdown"] = str(matched[0]["excerpt"])
    warnings.append(
        f"fallback_markdown_filled_from_candidate:{component.get('component_id') or '?'}:{matched[0].get('candidate_id') or '?'}"
    )

def _audit_2b_candidate_decisions(
    raw_decisions: Any, candidates: list[dict[str, Any]], warnings: list[str],
) -> None:
    """审计 2B 最小回执；不相信模型的归属，故不参与 coverage 计算。"""
    if not candidates:
        return
    records: set[str] = set()
    candidate_ids = {str(candidate.get("candidate_id") or "") for candidate in candidates}
    if not isinstance(raw_decisions, list):
        warnings.append("candidate_decisions_not_array")
        raw_decisions = []
    for raw in raw_decisions:
        if not isinstance(raw, dict):
            warnings.append("candidate_decision_not_object")
            continue
        candidate_id = str(raw.get("candidate_id") or "").strip()
        if candidate_id not in candidate_ids:
            warnings.append(f"candidate_decision_unknown:{candidate_id or '?'}")
            continue
        if candidate_id in records:
            warnings.append(f"candidate_decision_duplicate:{candidate_id}")
            continue
        records.add(candidate_id)
        decision = str(raw.get("decision") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        if decision not in {"component", "keep_text"} or not reason:
            warnings.append(f"candidate_decision_invalid:{candidate_id}")
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "")
        if candidate_id not in records:
            warnings.append(f"candidate_decision_missing:{candidate_id}")

def discard_relation_components_outside_candidates(
    components: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    """2B 防线：关系卡 anchor 必须完整落在本批一个连续候选内。

    2B prompt 同时带 text/before/after，模型偶尔会把上下文句子当锚点；即使该句在文章中
    合法，也不能让一张“跨块卡”混进本批组件。2C 和洞见不走此函数。
    """
    ranges = [
        (candidate.get("start_offset"), candidate.get("end_offset"))
        for candidate in candidates
        if isinstance(candidate.get("start_offset"), int) and isinstance(candidate.get("end_offset"), int)
    ]
    relation_types = RELATION_COMPONENT_TYPES | GENERIC_RELATION_TYPES
    kept: list[dict[str, Any]] = []
    for component in components:
        if component.get("type") not in relation_types:
            kept.append(component)
            continue
        anchor = component.get("anchor") if isinstance(component.get("anchor"), dict) else {}
        start, end = anchor.get("start_offset"), anchor.get("end_offset")
        component_id = str(component.get("component_id") or "?")
        if not isinstance(start, int) or not isinstance(end, int) or not any(cand_start <= start and end <= cand_end for cand_start, cand_end in ranges):
            reason = "relation_anchor_outside_batch_candidate"
            # N1（方案 v2 §7）：锚点越界不再直接丢弃，先沿降级链下落（如 causal_chain
            # → generic_progression）。降级不改变锚点，因此降后的卡仍落不进本批候选，
            # 自然拿不到 coverage（keep_text），不会污染正文替换；无法降级才丢弃。
            if _attempt_relation_downgrade(component, reason, warnings):
                kept.append(component)
                continue
            warnings.append(f"structured_component_discarded:{component_id}:{reason}")
            _record_structuring_discard_diagnostic(component, component_id, reason, candidates, warnings)
            continue
        kept.append(component)
    return kept

def derive_candidate_decisions_from_anchors(
    components: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    article_markdown: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """用已验证 anchor 把顶层关系卡机械归属到本批连续候选。

    唯一、完整落在候选范围内的 anchor 才能触发正文替换；0 张卡保留正文，多个卡或
    跨边界均拒绝覆盖。这避免模型填漏/填错 candidate_decisions 时让合格关系卡失去 coverage。
    """
    replaceable = [
        component for component in components
        if component.get("type") in COVERAGE_REPLACEABLE_TYPES
        and isinstance(component.get("anchor"), dict)
    ]
    candidate_by_id = {str(candidate.get("candidate_id") or ""): candidate for candidate in candidates}
    component_matches: dict[str, list[str]] = {}
    cross_boundary: dict[str, list[str]] = {}
    for component in replaceable:
        component_id = str(component.get("component_id") or "")
        anchor = component.get("anchor") or {}
        start, end = anchor.get("start_offset"), anchor.get("end_offset")
        if not component_id or not isinstance(start, int) or not isinstance(end, int):
            continue
        for candidate_id, candidate in candidate_by_id.items():
            cand_start, cand_end = candidate.get("start_offset"), candidate.get("end_offset")
            if not isinstance(cand_start, int) or not isinstance(cand_end, int):
                continue
            if cand_start <= start and end <= cand_end:
                component_matches.setdefault(component_id, []).append(candidate_id)
            elif start < cand_end and cand_start < end:
                cross_boundary.setdefault(candidate_id, []).append(component_id)
    # 一个卡若落进多个（理论上重叠的）候选，也不能猜该替换哪段。
    unambiguous_component_to_candidate: dict[str, str] = {}
    for component_id, candidate_ids in component_matches.items():
        if len(candidate_ids) == 1:
            unambiguous_component_to_candidate[component_id] = candidate_ids[0]
        else:
            warnings.append(f"candidate_anchor_multiple_ranges:{component_id}:{','.join(candidate_ids)}")
    by_candidate: dict[str, list[str]] = {}
    for component_id, candidate_id in unambiguous_component_to_candidate.items():
        by_candidate.setdefault(candidate_id, []).append(component_id)
    decisions: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "")
        matched = by_candidate.get(candidate_id, [])
        boundary = cross_boundary.get(candidate_id, [])
        if boundary:
            warnings.append(f"candidate_anchor_cross_boundary:{candidate_id}:{','.join(boundary)}")
        if len(matched) == 1 and not boundary:
            decisions.append({
                "candidate_id": candidate_id,
                "disposition": "top_level_component",
                "reason": "代码按已验证锚点归属连续候选",
                "component_id": matched[0],
            })
        elif len(matched) > 1:
            warnings.append(f"candidate_anchor_ambiguous:{candidate_id}:{','.join(matched)}")
            decisions.append({"candidate_id": candidate_id, "disposition": "keep_text", "reason": "多个顶层关系卡锚点落在同一候选内，保留正文"})
        else:
            decisions.append({"candidate_id": candidate_id, "disposition": "keep_text", "reason": "没有唯一顶层关系卡锚点，保留正文"})
    _apply_mechanical_candidate_coverage(components, decisions, candidates, article_markdown, warnings)
    return decisions

def _annotate_model_keep_text(
    raw_decisions: Any,
    derived_decisions: list[dict[str, Any]],
) -> None:
    """把模型回执里“明确 keep_text 且给了非空 reason”的选择标注到代码推导的 decision 上。

    调用方（shared.py 跨批合并点）只能看到推导后的 candidate_decisions；模型明确排除的
    候选必须与“模型没表态、代码默认 keep_text”区分开——前者仍尊重模型只亮灯，后者由
    audit_unclaimed_continuous_list_candidates 记录 unresolved 警告，不再强制成卡。
    """
    if not isinstance(raw_decisions, list):
        return
    explicit: dict[str, str] = {}
    for raw in raw_decisions:
        if not isinstance(raw, dict):
            continue
        candidate_id = str(raw.get("candidate_id") or "").strip()
        if candidate_id and str(raw.get("decision") or "").strip() == "keep_text" and str(raw.get("reason") or "").strip():
            explicit[candidate_id] = str(raw.get("reason") or "").strip()
    for decision in derived_decisions:
        candidate_id = str(decision.get("candidate_id") or "")
        if decision.get("disposition") == "keep_text" and candidate_id in explicit:
            decision["model_keep_text"] = True
            # 该理由来自模型的最小回执，只做原样保存，不参与任何机械 coverage 推导。
            # 后续人工审计低覆盖率时，必须能区分“合理保留正文”和“模型判定过紧”。
            decision["model_keep_text_reason"] = explicit[candidate_id]

def _audit_uncovered_relation_candidates(
    raw_decisions: Any,
    derived_decisions: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    """D5/D6 亮灯：既没被任何组件 anchor 认领、也没被模型明确排除的候选块记 warning。

    「明确排除」只认模型回执里 decision=keep_text 且给了非空 reason 的条目；模型没提、
    或答了 component 但锚点未能通过校验的候选都算疑似漏判，进验收报告供人工复查。
    本审计只覆盖 paragraph_relation 候选：continuous_list 候选由
    audit_unclaimed_continuous_list_candidates 统一审计（已认领 / 概念豁免 /
    model_keep_text / unresolved 亮灯），代码不再强制成卡，避免同一块既出卡又被记“未覆盖”。
    """
    if not candidates:
        return
    claimed = {
        str(decision.get("candidate_id") or "")
        for decision in derived_decisions
        if decision.get("disposition") == "top_level_component"
    }
    excluded: set[str] = set()
    if isinstance(raw_decisions, list):
        for raw in raw_decisions:
            if not isinstance(raw, dict):
                continue
            candidate_id = str(raw.get("candidate_id") or "").strip()
            if str(raw.get("decision") or "").strip() == "keep_text" and str(raw.get("reason") or "").strip():
                excluded.add(candidate_id)
    for candidate in candidates:
        if candidate.get("kind") == "continuous_list":
            continue
        candidate_id = str(candidate.get("candidate_id") or "")
        if candidate_id and candidate_id not in claimed and candidate_id not in excluded:
            warnings.append(f"uncovered_block_suspected:{candidate_id}")

# ---- 无人认领连续列表候选审计（2026-08-03 保守修复：代码不再替模型猜语义）----

def _concept_item_locator_quotes(components: list[dict[str, Any]]) -> list[str]:
    """从概念集组件中收集可用于定位原文的概念条目字符串。

    只使用条目自身的定位信息：优先 ``anchor.quote``，否则用 ``canonical_name``。
    ``context`` 和 ``importance_reason`` 是模型对概念的概括/评价，往往不会逐字出现在
    被审计的连续列表正文中；把它们也当作命中依据会过宽地豁免本应收束为
    ``unresolved_continuous_list`` 的候选。匹配时由调用方做 ``re.escape`` 处理。
    """
    quotes: list[str] = []
    for comp in components:
        if not isinstance(comp, dict) or comp.get("type") != "concept_collection":
            continue
        for item in comp.get("items") or []:
            if not isinstance(item, dict):
                continue
            anchor = item.get("anchor") if isinstance(item.get("anchor"), dict) else {}
            anchor_quote = str(anchor.get("quote") or "").strip()
            if anchor_quote:
                quotes.append(anchor_quote)
                continue
            canonical_name = str(item.get("canonical_name") or "").strip()
            if canonical_name:
                quotes.append(canonical_name)
    return quotes

def audit_unclaimed_continuous_list_candidates(
    components: list[dict[str, Any]],
    candidate_decisions: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    article_markdown: str,
    warnings: list[str],
) -> None:
    """对无人认领的 ``kind=continuous_list`` 候选只做审计，不再强制生成任何组件。

    处置优先级：
    ① 已被顶层组件认领（decision=top_level_component）→ 不动；
    ② 概念集任一 item 的定位串逐字落在块范围内 → 豁免，记
       ``audit_skip_concept_claimed:<candidate_id>``；
    ③ 模型明确 keep_text 且给了非空 reason（清洗器标注 model_keep_text）→ 尊重模型，
       只亮灯 ``uncovered_block_suspected:<candidate_id>:model_keep_text``；
    ④ 其余（模型漏答、输出非法或未认领）→ 保留正文，不生成 forced 组件，不给 coverage，
       亮灯 ``uncovered_block_suspected:<candidate_id>:unresolved_continuous_list``。
    本函数不修改 ``components``，只追加 warning，避免“代码替模型猜语义并替换正文”。
    """
    text = article_markdown or ""
    decisions_by_id = {
        str(decision.get("candidate_id") or ""): decision
        for decision in candidate_decisions
        if isinstance(decision, dict)
    }
    concept_quotes = _concept_item_locator_quotes(components)
    for candidate in candidates:
        if not isinstance(candidate, dict) or candidate.get("kind") != "continuous_list":
            continue
        candidate_id = str(candidate.get("candidate_id") or "")
        start, end = candidate.get("start_offset"), candidate.get("end_offset")
        if (not candidate_id or not isinstance(start, int) or not isinstance(end, int)
                or not (0 <= start < end <= len(text))):
            continue
        decision = decisions_by_id.get(candidate_id) or {}
        # ① 已认领 → 现状不动。
        if decision.get("disposition") == "top_level_component":
            continue
        # ② 概念通道豁免。
        if any(
            start <= match.start() < end
            for quote in concept_quotes
            for match in re.finditer(re.escape(quote), text)
        ):
            warnings.append(f"audit_skip_concept_claimed:{candidate_id}")
            continue
        # ③ 模型明确 keep_text → 尊重模型，只亮灯。
        if decision.get("model_keep_text"):
            warnings.append(f"uncovered_block_suspected:{candidate_id}:model_keep_text")
            continue
        # ④ 其余未解决：保留正文，只记录 warning。
        warnings.append(f"uncovered_block_suspected:{candidate_id}:unresolved_continuous_list")

def namespace_structuring_component_ids(raw_text: str, prefix: str) -> str:
    """为一个 2B/2C 批次的组件 ID 加命名空间，防止各批都输出 ``comp_01``。

    这是纯机械改名：同时改顶层/子组件和 candidate_decisions 的指向；JSON 不可解析时
    原样返回，仍由常规清洗器报告失败，不能为了改名而掩盖模型格式错误。
    """
    data, _repair = _extract_structuring_json(raw_text)
    components = data if isinstance(data, list) and _repair is None else (
        data.get("components") if isinstance(data, dict) else None
    )
    if not isinstance(components, list):
        return raw_text
    mapping: dict[str, str] = {}

    def rename(component: Any) -> None:
        if not isinstance(component, dict):
            return
        original = str(component.get("component_id") or "").strip()
        if original:
            renamed = original if original.startswith(prefix) else f"{prefix}{original}"
            mapping[original] = renamed
            component["component_id"] = renamed
        items = component.get("items")
        if isinstance(items, list):
            for item in items:
                children = item.get("children") if isinstance(item, dict) else None
                if isinstance(children, list):
                    for child in children:
                        rename(child)

    for component in components:
        rename(component)
    decisions = data.get("candidate_decisions") if isinstance(data, dict) else None
    if isinstance(decisions, list):
        for decision in decisions:
            if isinstance(decision, dict):
                old = str(decision.get("component_id") or "").strip()
                if old in mapping:
                    decision["component_id"] = mapping[old]
    return json.dumps(data, ensure_ascii=False)

def merge_concept_collections(
    components: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """把分段 2C 产出的多个概念集合并为全文唯一的一张卡。

    2C 按候选位置分批，因而每一批都可能合法地产出一张 ``concept_collection``。
    此处不重新判断语义：只保留第一张卡的顺序、ID 和 placement，把后续卡的合法条目
    依出现顺序接入。canonical_name 去掉空白并忽略英文大小写后相同的条目视为同一概念；
    若两批提供了不同的 context 或 importance_reason，则以分号并列保留，不能因为去重
    而丢失解释信息。

    返回的新列表不修改输入对象以外的组件；warning 供调用方写入结构化审计元数据。
    """
    merged_components: list[dict[str, Any]] = []
    warnings: list[str] = []
    primary: dict[str, Any] | None = None
    item_by_key: dict[str, dict[str, Any]] = {}

    def canonical_key(item: dict[str, Any]) -> str:
        return re.sub(r"\s+", "", str(item.get("canonical_name") or "")).casefold()

    def merge_text(existing: Any, incoming: Any) -> Any:
        old = str(existing or "").strip()
        new = str(incoming or "").strip()
        if not old or old == new:
            return new or old
        if new in old.split("；"):
            return old
        return f"{old}；{new}"

    for component in components:
        if component.get("type") != "concept_collection":
            merged_components.append(component)
            continue

        raw_items = component.get("items")
        items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
        if primary is None:
            # 清洗器已保证每项合法；这里复制外壳和 items，避免反向修改各批原始结果。
            primary = dict(component)
            primary["items"] = [dict(item) for item in items]
            merged_components.append(primary)
            for item in primary["items"]:
                key = canonical_key(item)
                if key and key not in item_by_key:
                    item_by_key[key] = item
            continue

        primary_id = str(primary.get("component_id") or "?")
        duplicate_id = str(component.get("component_id") or "?")
        for item in items:
            key = canonical_key(item)
            existing = item_by_key.get(key) if key else None
            if existing is None:
                copied = dict(item)
                primary["items"].append(copied)
                if key:
                    item_by_key[key] = copied
                continue
            # canonical_name 已相同；其余两个展示字段都必须完整保留。
            existing["context"] = merge_text(existing.get("context"), item.get("context"))
            existing["importance_reason"] = merge_text(
                existing.get("importance_reason"), item.get("importance_reason"),
            )
            # 对未来新增的非空字段，第一批缺失时仍补入，避免把模型的合法信息扔掉。
            for field, value in item.items():
                if field not in existing or existing.get(field) in (None, "", [], {}):
                    existing[field] = value
        warnings.append(f"concept_collection_merged:{duplicate_id}:into:{primary_id}")

    return merged_components, warnings

def _sanitize_column_key(label: str) -> str:
    """把字段标签转为稳定的列 key：去空白、小写、用下划线连接。"""
    return re.sub(r"\s+", "_", str(label or "").strip().casefold())

def _extract_parallel_field_labels(comp: dict[str, Any]) -> set[str]:
    """提取 generic_parallel 组件中所有 item 的 field label 集合。"""
    labels: set[str] = set()
    for item in (comp.get("items") or []):
        if not isinstance(item, dict):
            continue
        for field in (item.get("fields") or []):
            if isinstance(field, dict):
                label = str(field.get("label") or "").strip()
                if label:
                    labels.add(label)
    return labels

def _heading_from_anchor(comp: dict[str, Any]) -> str:
    """从组件 anchor 提取 nearby_heading 用于分组。"""
    anchor = comp.get("anchor")
    if isinstance(anchor, dict):
        return str(anchor.get("nearby_heading") or "").strip()
    return ""

# 注：跨批 generic_parallel → attribute_matrix 的后置合并（原 merge_parallel_to_matrix）
# 已于 2026-08-12 移除。它上线以来实测 0 次触发（多样本 6/6、后续重跑同样 0），
# 却因原地修改传入的 warnings 列表导致全库告警整段翻倍。其要解决的问题已在上游
# 解决：2B 识别判据放宽 + columns 缺失改为代码推导后，矩阵可直接产出（实测两条
# 样本 0→4 张、1→5 张）。后置补救不再需要。详见 docs/prd-v8.md §3 C3。

_STOCK_SUMMARY_EXPLICIT_STATUS_RE = re.compile(
    r"主要持有|明确持有|持有|加仓|减仓|清仓|计划买入|计划卖出|准备买入|准备卖出|卖飞|卖出|换入|买入|仅关注|关注|观察|对冲"
)

_STOCK_SUMMARY_BOLD_TOKEN_RE = re.compile(r"\*\*([^*\n]{2,80})\*\*")

_STOCK_SUMMARY_DIRECT_ACTION_RE = re.compile(
    r"计划买入|计划卖出|准备买入|准备卖出|卖飞|卖出|换入|买入|加仓|减仓|清仓"
)

_STOCK_SUMMARY_DIRECT_NAME_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9·.（）()\- ]{2,40}$")

_STOCK_SUMMARY_ACTION_NON_NAME_RE = re.compile(
    r"^(?:压力|信号|意愿|情绪|风险|逻辑|操作|资金|资产|股票|仓位|机会|策略|理由|行为|能力|预期|计划|条件|时机)"
)

_STOCK_SUMMARY_GENERIC_TOKEN_RE = re.compile(r"^(?:账户|资产|标的|股票|公司|仓位|核心资产|离岸账户|大账户|小账户)$")

_STOCK_SUMMARY_NON_ASSET_TOKEN_RE = re.compile(
    r"股息率|市盈率|估值|成本|市值|利润|营收|价格|现金流|收益率|账户|仓位|持仓|条件|前提|操作|资金|风险"
)

# 作者自己的组合/账户/交易软件里出现某标的的分红或盈亏，属于可逐字确认的实际
# 持仓表现。它不依赖公司名、视频或作者，且比泛化的“某股票被提及”窄得多。

_STOCK_SUMMARY_ACCOUNT_PERFORMANCE_RE = re.compile(
    # 中间禁止跨句、跨引号：例如“组合表现为‘一般’。交易软件将‘某股’的
    # 股息计为亏损”只能从“交易软件”重新起匹配，绝不能把“一般”当标的。
    r"(?:作者|其|我的|本人)?(?:组合|账户|交易软件)[^。；;\n\"“]{0,80}?[\"“]([^\"”\n]{2,40})[\"”][^。；;\n]{0,80}?"
    r"(?:股息|分红|盈亏|浮盈|亏损|回撤|持仓表现)"
)

def _stock_summary_explicit_item(name: str, status: str) -> dict[str, str]:
    return {
        "stock_name": name,
        "stock_code": STOCK_SUMMARY_MISSING_DEFAULT,
        "sector": STOCK_SUMMARY_MISSING_DEFAULT,
        "investment_logic": STOCK_SUMMARY_MISSING_DEFAULT,
        "period_change": f"{status}（原文明确）",
        "position_status": _stock_summary_position_status(status),
        "outlook_risk": STOCK_SUMMARY_MISSING_DEFAULT,
    }

def _usable_stock_summary_name(value: str) -> str:
    """只接受可逐字保留的短名称；这里不做任何实体纠错或外部补全。"""
    name = re.sub(r"[`*_]", "", value).strip(" ：:，,。；;、")
    name = re.sub(r"^(?:已|曾|又|再|刚|将|会|要|先|过早|此前|本期)", "", name)
    name = re.sub(r"(?:等(?:资产|股票|公司|标的)?)$", "", name).strip()
    normalized = re.sub(r"\s+", "", name)
    if (
        not normalized
        # 交易动作后紧跟“的/了/着/地”是句法连接，而非资产名称，例如“持续买入的理由”。
        # 这按中文语法过滤，不依赖某个视频、公司名或特定抽象词。
        or normalized.startswith(("的", "了", "着", "地"))
        or not _STOCK_SUMMARY_DIRECT_NAME_RE.fullmatch(name)
        or _STOCK_SUMMARY_ACTION_NON_NAME_RE.search(normalized)
        or _STOCK_SUMMARY_GENERIC_TOKEN_RE.fullmatch(normalized)
        or _STOCK_SUMMARY_NON_ASSET_TOKEN_RE.search(normalized)
    ):
        return ""
    return name

def _explicit_stock_summary_items(article_markdown: str) -> list[dict[str, str]]:
    """机械补回正文逐字写明的资产，防止 2P 把明确交易名单漏成空组件。

    这不是实体识别，更不会猜测名称/代码：只处理两种窄而可验证的写法：
    1) 同一行明确状态词后的 Markdown 加粗名称；
    2) 同一句直接交易动作后的原文名单，如“卖出 A，换入 B、C”。
    3) 作者组合/账户/交易软件中逐字写明的分红、盈亏或回撤标的。
    其它宽泛持仓描述和投资逻辑仍交给 2P 模型判断。
    """
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in str(article_markdown or "").splitlines():
        status_match = _STOCK_SUMMARY_EXPLICIT_STATUS_RE.search(line)
        if not status_match:
            continue
        # 状态词前的“账户持仓”等标题不是标的；只取状态词之后的加粗名称。
        tail = line[status_match.end():]
        for match in _STOCK_SUMMARY_BOLD_TOKEN_RE.finditer(tail):
            name = _usable_stock_summary_name(match.group(1))
            if not name:
                continue
            normalized = re.sub(r"\s+", "", name)
            if normalized in seen:
                continue
            seen.add(normalized)
            found.append(_stock_summary_explicit_item(name, status_match.group(0)))

        # 交易动作后的普通文本名单也能逐字确认，但必须是直接动作（不把“关注/持有
        # 某类资产”等宽泛句子当成名单）。名单只按顿号拆分，避免把说明性短语误当资产。
        plain_line = re.sub(r"[`*_]", "", line)
        for action_match in _STOCK_SUMMARY_DIRECT_ACTION_RE.finditer(plain_line):
            action = action_match.group(0)
            tail = plain_line[action_match.end():]
            # “卖飞：过早卖出 A”中的“卖飞”只是标签，真正可验证的动作是后面的“卖出 A”。
            if tail.lstrip().startswith(("：", ":")):
                continue
            next_action = _STOCK_SUMMARY_DIRECT_ACTION_RE.search(tail)
            if next_action:
                tail = tail[:next_action.start()]
            tail = re.split(r"[。；;\n]", tail, maxsplit=1)[0]
            tail = tail.split("的资金", 1)[0]
            tail = re.split(r"等(?:，|,|。|；|;|$)", tail, maxsplit=1)[0]
            # 单个交易对象的理由常在首个逗号后；有顿号时逗号之前仍是完整名单。
            if "、" not in tail:
                tail = re.split(r"[，,]", tail, maxsplit=1)[0]
            for raw_name in tail.split("、"):
                name = _usable_stock_summary_name(raw_name)
                if not name:
                    continue
                normalized = re.sub(r"\s+", "", name)
                if normalized in seen:
                    continue
                seen.add(normalized)
                found.append(_stock_summary_explicit_item(name, action))

    # 不要求“持有”二字：个人交易软件对某标的的股息/盈亏记录本身就是实际持仓
    # 的可验证表现。只补字段全为“未提供”的最小条目，不猜代码、行业或收益。
    plain_article = re.sub(r"[`*_]", "", str(article_markdown or ""))
    for match in _STOCK_SUMMARY_ACCOUNT_PERFORMANCE_RE.finditer(plain_article):
        name = _usable_stock_summary_name(match.group(1))
        if not name:
            continue
        normalized = re.sub(r"\s+", "", name)
        if normalized in seen:
            continue
        seen.add(normalized)
        found.append(_stock_summary_explicit_item(name, "持有表现"))
    return found

def normalize_stock_holdings_summary(
    components: list[dict[str, Any]],
    last_section_id: str | None,
    warnings: list[str],
    article_markdown: str | None = None,
) -> list[dict[str, Any]]:
    """持仓复盘股票汇总组件：全文只保留一张，缺失字段已安全降级，强制放到文末。

    - 合并多张同类组件的 items（按 stock_name+stock_code 去重，保留出现顺序）。
    - 若该组件没有合法 placement，则固定到最后一个内容章节之后。
    - 返回的新列表不修改输入对象以外的组件。
    """
    merged: list[dict[str, Any]] = []
    primary: dict[str, Any] | None = None
    seen_keys: set[str] = set()

    for component in components:
        if component.get("type") != "stock_holdings_summary":
            merged.append(component)
            continue
        raw_items = component.get("items")
        items = [dict(item) for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
        if primary is None:
            primary = dict(component)
            primary["items"] = []
            merged.append(primary)
        else:
            warnings.append(
                f"stock_holdings_summary_merged:{component.get('component_id') or '?'}:into:{primary.get('component_id') or '?'}"
            )
        for item in items:
            key = f"{str(item.get('stock_name') or '').strip()}|{str(item.get('stock_code') or '').strip()}"
            if key and key in seen_keys:
                continue
            if key:
                seen_keys.add(key)
            primary["items"].append(item)

    # 2P 是语义汇总，仍可能漏掉正文中明说“持有/加仓”等的加粗资产名或直接交易名单。
    # 这里仅做最窄的逐字机械补位，保留模型已有的丰富字段，不改变其余条目范围。
    # ``last_section_id`` 仅由 portfolio_review 传入；其它类型即使出现“持有”字样，
    # 也绝不能凭这条持仓专属兜底创建股票卡。
    explicit_items = _explicit_stock_summary_items(article_markdown or "") if last_section_id else []
    if explicit_items and primary is None:
        primary = {
            "component_id": "stock_holdings_summary_mechanical_explicit",
            "type": "stock_holdings_summary",
            "schema_version": SCHEMA_VERSION,
            "title": "股票信息汇总",
            "items": [],
            "fallback_markdown": "股票信息汇总（仅保留正文明确资产）",
            "source_refs": [],
        }
        merged.append(primary)
        warnings.append("stock_holdings_summary_mechanical_created_from_explicit_mentions")
    for item in explicit_items:
        key = f"{str(item['stock_name']).strip()}|{str(item['stock_code']).strip()}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        primary["items"].append(item)
        warnings.append(f"stock_holdings_summary_explicit_mention_added:{item['stock_name']}")

    if primary is not None and last_section_id:
        placement = primary.get("placement")
        if not isinstance(placement, dict) or str(placement.get("section_id") or "") != last_section_id:
            primary["placement"] = {"section_id": last_section_id, "position": "after"}
            warnings.append("stock_holdings_summary_repositioned_to_end")
    return merged

def _apply_mechanical_candidate_coverage(
    components: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    article_markdown: str,
    warnings: list[str],
) -> None:
    """按“候选块 → 顶层组件”决定机械生成正文替换范围。

    模型只负责语义归类和关联 component_id；连续列表候选的字符范围已经由代码
    解析，因而无需模型重复抄写首尾摘录，更不会出现 coverage 小调用。
    """
    by_component = {str(comp.get("component_id") or ""): comp for comp in components}
    by_candidate = {str(candidate.get("candidate_id") or ""): candidate for candidate in candidates}
    top_level_counts: dict[str, int] = {}
    for decision in decisions:
        if decision.get("disposition") == "top_level_component":
            component_id = str(decision.get("component_id") or "")
            top_level_counts[component_id] = top_level_counts.get(component_id, 0) + 1
    multi_block_ids = {component_id for component_id, count in top_level_counts.items() if component_id and count > 1}
    for component_id in multi_block_ids:
        # 一张卡无法诚实替换多个不连续原文块；保留正文比半替换后复读更安全。
        by_component.get(component_id, {}).pop("coverage", None)
        warnings.append(f"candidate_coverage_multiple_blocks:{component_id}")
    occupied: list[tuple[int, int]] = []
    for decision in decisions:
        if decision.get("disposition") != "top_level_component":
            continue
        component_id = str(decision.get("component_id") or "")
        candidate_id = str(decision.get("candidate_id") or "")
        comp = by_component.get(component_id)
        candidate = by_candidate.get(candidate_id)
        if not comp or not candidate:
            continue
        if component_id in multi_block_ids:
            continue
        if comp.get("type") not in COVERAGE_REPLACEABLE_TYPES:
            warnings.append(f"candidate_coverage_not_replaceable:{component_id}")
            continue
        start = candidate.get("start_offset")
        end = candidate.get("end_offset")
        if not isinstance(start, int) or not isinstance(end, int) or not (0 <= start < end <= len(article_markdown)):
            warnings.append(f"candidate_coverage_bad_range:{component_id}")
            continue
        if any(start < prev_end and prev_start < end for prev_start, prev_end in occupied):
            comp.pop("coverage", None)
            warnings.append(f"candidate_coverage_overlap:{component_id}")
            continue
        # v10 的候选覆盖范围是唯一可信来源，主动覆盖旧模型遗留 coverage。
        comp["coverage"] = {
            "schema_version": COVERAGE_SCHEMA_VERSION,
            "article_sha256": article_fingerprint(article_markdown),
            "start_offset": start,
            "end_offset": end,
            "excerpt": article_markdown[start:end],
            "mode": "replace",
        }
        occupied.append((start, end))
        warnings.append(f"candidate_coverage_resolved:{component_id}:{end - start}")

def _component_ids_with_children(components: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for component in components:
        component_id = str(component.get("component_id") or "").strip()
        if component_id:
            ids.add(component_id)
        for item in component.get("items") or []:
            if not isinstance(item, dict):
                continue
            for child in item.get("children") or []:
                if isinstance(child, dict) and str(child.get("component_id") or "").strip():
                    ids.add(str(child["component_id"]).strip())
    return ids

def _clean_candidate_decisions(
    raw_decisions: Any,
    candidates: list[dict[str, Any]],
    components: list[dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    """把每个机械候选的处置落库；模型漏答必须显式暴露，不能静默消失。"""
    if not candidates:
        return []
    by_id = {str(candidate.get("candidate_id") or ""): candidate for candidate in candidates}
    records: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_decisions, list):
        warnings.append("candidate_decisions_not_array")
        raw_decisions = []
    component_ids = _component_ids_with_children(components)
    for raw in raw_decisions:
        if not isinstance(raw, dict):
            warnings.append("candidate_decision_not_object")
            continue
        candidate_id = str(raw.get("candidate_id") or "").strip()
        if candidate_id not in by_id:
            warnings.append(f"candidate_decision_unknown:{candidate_id or '?'}")
            continue
        if candidate_id in records:
            warnings.append(f"candidate_decision_duplicate:{candidate_id}")
            continue
        disposition = str(raw.get("disposition") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        component_id = str(raw.get("component_id") or "").strip()
        if disposition not in {"top_level_component", "nested_generic", "keep_text"} or not reason:
            warnings.append(f"candidate_decision_invalid:{candidate_id}")
            records[candidate_id] = {"candidate_id": candidate_id, "disposition": "invalid", "reason": "模型处置字段不完整"}
            continue
        if disposition in {"top_level_component", "nested_generic"} and component_id not in component_ids:
            warnings.append(f"candidate_decision_component_missing:{candidate_id}:{component_id or '?'}")
            records[candidate_id] = {"candidate_id": candidate_id, "disposition": "invalid", "reason": "指向的组件不存在"}
            continue
        record = {"candidate_id": candidate_id, "disposition": disposition, "reason": reason}
        if component_id:
            record["component_id"] = component_id
        records[candidate_id] = record
    result: list[dict[str, Any]] = []
    for candidate_id in by_id:
        record = records.get(candidate_id)
        if record is None:
            warnings.append(f"candidate_decision_missing:{candidate_id}")
            record = {"candidate_id": candidate_id, "disposition": "missing", "reason": "模型未处置该候选"}
        result.append(record)
    return result

def _quote_section_key(article_markdown: str, start: int) -> int:
    """金句所属一级章节（## 标题划分，D2）的机械键；第一个 ## 之前的正文共用 -1。"""
    for heading in build_article_heading_index(article_markdown):
        if int(heading["level"]) == 2 and int(heading["section_start"]) <= start < int(heading["section_end"]):
            return int(heading["section_start"])
    return -1

def _clean_inline_quote_candidate_ids(
    raw_ids: Any,
    candidates: list[dict[str, Any]],
    article_markdown: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """把 2C 返回的语义候选 ID 机械回填为正文金句。

    模型只返回 candidate_id，代码用候选自身的 excerpt、start_offset、end_offset
    生成金句对象，不改写、不猜测。沿用既有护栏：跨行/`==`/标题/列表/引用/代码行
    不通过；同自然段只保留第一条；重复位置去重；D2 限量：每个一级章节最多两条、
    全文最多保留 7 条。
    """
    if raw_ids is None:
        return []
    if not isinstance(raw_ids, list):
        warnings.append("inline_quote_candidate_ids_not_array")
        return []
    candidate_by_id = {
        str(candidate.get("candidate_id") or ""): candidate
        for candidate in candidates
        if candidate.get("candidate_id")
    }
    accepted: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw_id in enumerate(raw_ids):
        candidate_id = str(raw_id) if raw_id is not None else ""
        if not candidate_id:
            warnings.append(f"inline_quote_candidate_empty:{index}")
            continue
        if candidate_id not in candidate_by_id:
            warnings.append(f"inline_quote_candidate_unknown:{candidate_id}")
            continue
        candidate_kinds = candidate_by_id[candidate_id].get("kinds")
        if not isinstance(candidate_kinds, list) or "quote" not in candidate_kinds:
            warnings.append(f"inline_quote_candidate_not_quote:{candidate_id}")
            continue
        if candidate_id in seen_ids:
            warnings.append(f"inline_quote_candidate_duplicate:{candidate_id}")
            continue
        seen_ids.add(candidate_id)
        accepted.append(candidate_by_id[candidate_id])

    cleaned: list[dict[str, Any]] = []
    seen_ranges: set[tuple[int, int]] = set()
    seen_paragraphs: set[tuple[int, int]] = set()
    section_counts: dict[int, int] = {}
    for candidate in accepted:
        excerpt = str(candidate.get("excerpt") or "").strip()
        start = candidate.get("start_offset")
        end = candidate.get("end_offset")
        cid = str(candidate.get("candidate_id") or "?")
        if not excerpt or "\n" in excerpt or "==" in excerpt:
            warnings.append(f"inline_quote_candidate_bad_shape:{cid}")
            continue
        if not isinstance(start, int) or not isinstance(end, int):
            warnings.append(f"inline_quote_candidate_bad_offset:{cid}")
            continue
        line_start = article_markdown.rfind("\n", 0, start) + 1
        line_end = article_markdown.find("\n", start)
        if line_end < 0:
            line_end = len(article_markdown)
        line = article_markdown[line_start:line_end]
        if re.match(r"\s*(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|>|```)", line):
            warnings.append(f"inline_quote_candidate_not_paragraph:{cid}")
            continue
        if (start, end) in seen_ranges:
            warnings.append(f"inline_quote_candidate_duplicate_position:{cid}")
            continue
        paragraph_start = article_markdown.rfind("\n\n", 0, start) + 2
        next_break = article_markdown.find("\n\n", end)
        paragraph_end = len(article_markdown) if next_break < 0 else next_break
        paragraph_key = (paragraph_start, paragraph_end)
        if paragraph_key in seen_paragraphs:
            warnings.append(f"inline_quote_candidate_paragraph_limit:{cid}")
            continue
        # D2：每个一级章节（## 标题划分）最多两条金句。
        section_key = _quote_section_key(article_markdown, start)
        if section_counts.get(section_key, 0) >= 2:
            warnings.append(f"inline_quote_candidate_section_limit:{cid}")
            continue
        seen_ranges.add((start, end))
        seen_paragraphs.add(paragraph_key)
        section_counts[section_key] = section_counts.get(section_key, 0) + 1
        cleaned.append({
            "schema_version": INLINE_QUOTE_SCHEMA_VERSION,
            "article_sha256": article_fingerprint(article_markdown),
            "start_offset": start,
            "end_offset": end,
            "excerpt": excerpt,
        })
        if len(cleaned) >= 7:
            break
    return cleaned

def _clean_inline_quotes(raw_quotes: Any, article_markdown: str, warnings: list[str]) -> list[dict[str, Any]]:
    """把第二遍语义挑出的段落金句机械落成正文偏移。

    金句不是组件，不替换、不隐藏正文；模型只可逐字摘录一句原文。重复、跨行、标题/列表
    或不在正文中的摘录一律不猜测，避免把页面中不该强调的地方圈出来。
    """
    if raw_quotes is None:
        return []
    if not isinstance(raw_quotes, list):
        warnings.append("inline_quotes_not_array")
        return []
    cleaned: list[dict[str, Any]] = []
    seen_ranges: set[tuple[int, int]] = set()
    seen_paragraphs: set[tuple[int, int]] = set()
    section_counts: dict[int, int] = {}
    for index, raw in enumerate(raw_quotes):
        # 金句只有“逐字摘录”这一机械字段。兼容模型偶发的 text/excerpt 或直接字符串，
        # 但随后仍必须通过唯一逐字定位、段落位置和密度三层校验；绝不据此猜测新文字。
        if isinstance(raw, dict):
            quote = str(raw.get("quote") or raw.get("excerpt") or raw.get("text") or "").strip()
            if quote and not raw.get("quote"):
                warnings.append(f"inline_quote_alias_coerced:{index}")
        elif isinstance(raw, str):
            quote = raw.strip()
            if quote:
                warnings.append(f"inline_quote_string_coerced:{index}")
        else:
            quote = ""
        if not quote or "\n" in quote or "==" in quote:
            warnings.append(f"inline_quote_bad_shape:{index}")
            continue
        matches = [match.start() for match in re.finditer(re.escape(quote), article_markdown)]
        if len(matches) != 1:
            warnings.append(f"inline_quote_not_unique:{index}")
            continue
        start = matches[0]
        end = start + len(quote)
        line_start = article_markdown.rfind("\n", 0, start) + 1
        line = article_markdown[line_start:article_markdown.find("\n", start) if article_markdown.find("\n", start) >= 0 else len(article_markdown)]
        # 金句只允许出现在普通段落内，不能把标题、列表项、引用或代码行当成行内强调。
        if re.match(r"\s*(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|>|```)", line):
            warnings.append(f"inline_quote_not_paragraph:{index}")
            continue
        if (start, end) in seen_ranges:
            warnings.append(f"inline_quote_duplicate:{index}")
            continue
        # 同一自然段只保留一条。段落边界用空行划分；这不依赖模型是否自觉遵守，
        # 能防止引言几句连续的话全部被圈成“金句”。
        paragraph_start = article_markdown.rfind("\n\n", 0, start) + 2
        next_break = article_markdown.find("\n\n", end)
        paragraph_end = len(article_markdown) if next_break < 0 else next_break
        paragraph_key = (paragraph_start, paragraph_end)
        if paragraph_key in seen_paragraphs:
            warnings.append(f"inline_quote_paragraph_limit:{index}")
            continue
        # D2：每个一级章节（## 标题划分）最多两条金句，与 candidate_id 通道同一约束。
        section_key = _quote_section_key(article_markdown, start)
        if section_counts.get(section_key, 0) >= 2:
            warnings.append(f"inline_quote_section_limit:{index}")
            continue
        seen_ranges.add((start, end))
        seen_paragraphs.add(paragraph_key)
        section_counts[section_key] = section_counts.get(section_key, 0) + 1
        cleaned.append({
            "schema_version": INLINE_QUOTE_SCHEMA_VERSION,
            "article_sha256": article_fingerprint(article_markdown),
            "start_offset": start,
            "end_offset": end,
            "excerpt": quote,
        })
    return cleaned

def limit_additive_component_density(
    components: list[dict[str, Any]],
    inline_quotes: list[dict[str, Any]],
    article_markdown: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """对附加型组件实行机械限密，关系组件完全不参与。

    2C 按局部候选分批，不能相信每一个批次各自“少给一点”就会自然得到合适的全文密度。
    因此这里在跨批合并后统一执行：精髓全篇最多两张（D4a）、精髓与金句位置重叠时金句
    让位（D4b）、金句每个一级章节最多两条（D2，传入 article_markdown 时对合并后的
    全量金句再强制执行一遍；单批清洗内的同名检查保留）、金句全文最多七条（D2）；
    证据卡全文最多一张、最多四项。
    证据按模型输出/原文候选的既有顺序合并，同 claim 去重，超出四项时保留前四项并记录
    warning。它不重新解释任何内容，也不改变 concept_collection 或任何关系组件。
    """
    warnings: list[str] = []

    # D4a：insight_card 全篇 ≤2，超出按既有顺序保留前两张。
    insight_total = sum(1 for component in components if component.get("type") == "insight_card")
    insight_seen = 0
    limited_components: list[dict[str, Any]] = []
    for component in components:
        if component.get("type") == "insight_card":
            insight_seen += 1
            if insight_seen > 2:
                continue
        limited_components.append(component)
    if insight_total > 2:
        warnings.append(f"insight_card_article_limit:{insight_total}:kept:2")

    # D4b：精髓是高门槛提升——位置与精髓锚点重叠的金句机械让位删除，
    # 不允许同一句既是精髓又是金句。coverage 范围内的 quote 不受影响（D3）。
    insight_ranges: list[tuple[int, int]] = []
    for component in limited_components:
        if component.get("type") != "insight_card":
            continue
        anchor = component.get("anchor") if isinstance(component.get("anchor"), dict) else {}
        start, end = anchor.get("start_offset"), anchor.get("end_offset")
        if isinstance(start, int) and isinstance(end, int) and end > start:
            insight_ranges.append((start, end))
    kept_quotes: list[dict[str, Any]] = []
    for quote in inline_quotes:
        start = int(quote.get("start_offset", -1))
        end = int(quote.get("end_offset", -1))
        if any(start < insight_end and insight_start < end for insight_start, insight_end in insight_ranges):
            warnings.append(f"quote_promoted_to_insight:{start}-{end}")
            continue
        kept_quotes.append(quote)

    # D2：每个一级章节（## 标题划分）最多两条。单批清洗已逐批执行，但两批各自合规的
    # 金句合并后仍可能同章超限；拿到文章原文时对全量金句再强制执行一遍。
    if article_markdown:
        section_counts: dict[int, int] = {}
        section_limited: list[dict[str, Any]] = []
        for quote in sorted(
            kept_quotes,
            key=lambda item: (int(item.get("start_offset", -1)), int(item.get("end_offset", -1))),
        ):
            section_key = _quote_section_key(article_markdown, int(quote.get("start_offset", -1)))
            if section_counts.get(section_key, 0) >= 2:
                warnings.append(
                    f"inline_quote_section_limit:{quote.get('start_offset', -1)}-{quote.get('end_offset', -1)}"
                )
                continue
            section_counts[section_key] = section_counts.get(section_key, 0) + 1
            section_limited.append(quote)
        kept_quotes = section_limited

    # D2：金句全文最多七条。
    kept_quotes.sort(key=lambda quote: (int(quote.get("start_offset", -1)), int(quote.get("end_offset", -1))))
    limited_quotes = kept_quotes[:7]
    if len(kept_quotes) > len(limited_quotes):
        warnings.append(f"inline_quote_article_limit:{len(kept_quotes)}:kept:{len(limited_quotes)}")

    evidence_cards = [component for component in limited_components if component.get("type") == "evidence_check"]
    if not evidence_cards:
        return limited_components, limited_quotes, warnings

    unique_items: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    for card in evidence_cards:
        for item in card.get("items") or []:
            if not isinstance(item, dict):
                continue
            key = re.sub(r"\s+", "", str(item.get("claim") or "")).casefold()
            if not key or key in seen_claims:
                if key:
                    warnings.append("evidence_check_item_merged_duplicate")
                continue
            seen_claims.add(key)
            unique_items.append(dict(item))
    kept_items = unique_items[:4]
    if len(unique_items) > len(kept_items):
        warnings.append(f"evidence_check_article_item_limit:{len(unique_items)}:kept:{len(kept_items)}")

    retained_cards: list[dict[str, Any]] = []
    if kept_items:
        # 单张卡承载全文最重要的四项；沿用最早出现卡的外壳，顺序即文章/批次的既有顺序。
        card = dict(evidence_cards[0])
        card["items"] = kept_items
        retained_cards.append(card)
    if len(evidence_cards) > len(retained_cards):
        warnings.append(f"evidence_check_card_limit:{len(evidence_cards)}:kept:{len(retained_cards)}")

    iterator = iter(retained_cards)
    result: list[dict[str, Any]] = []
    for component in limited_components:
        if component.get("type") != "evidence_check":
            result.append(component)
            continue
        if component is evidence_cards[0]:
            result.extend(iterator)
        # 其余旧 evidence 卡已被合并/截断。
    return result, limited_quotes, warnings

# 09 号文 §5：每类组件的必填 item 字段；attribute_matrix 另需组件级 columns

COMPONENT_REQUIRED_FIELDS: dict[str, list[str]] = {
    "insight_card": ["statement"],
    "causal_chain": ["label", "input_or_cause", "mechanism", "result"],
    "timeline": ["time_or_stage", "title", "description"],
    "process_steps": ["step_no", "title", "action"],
    "attribute_matrix": ["object_name", "attributes"],
    "role_relation": ["role_name", "function"],
    "evidence_check": ["claim", "status", "explanation"],
    "paired_cards": ["left_label", "left_content", "right_label", "right_content", "relation"],
    "concept_collection": ["canonical_name", "context", "importance_reason"],
    "generic_progression": ["title", "content"],
    "generic_parallel": ["object_name", "fields"],
    "generic_contrast": ["left_label", "left_content", "right_label", "right_content", "relation"],
    "stock_holdings_summary": ["stock_name", "stock_code", "sector", "investment_logic", "period_change", "outlook_risk"],
}

# 持仓复盘股票汇总组件：缺失字段的安全默认值。

STOCK_SUMMARY_MISSING_DEFAULT = "未提供"

STOCK_SUMMARY_POSITION_UNKNOWN = "未说明"

STOCK_SUMMARY_POSITION_HELD = "持仓/已操作"

STOCK_SUMMARY_POSITION_RECOMMENDATION = "非持仓建议"

def _stock_summary_position_status(period_change: Any, raw_status: Any = None) -> str:
    """仅由文章给出的状态字段归类，不从公司名或外部知识猜测作者是否持仓。"""
    raw = str(raw_status or "").strip()
    if raw in {STOCK_SUMMARY_POSITION_HELD, STOCK_SUMMARY_POSITION_RECOMMENDATION, STOCK_SUMMARY_POSITION_UNKNOWN}:
        return raw
    text = str(period_change or "")
    if re.search(r"计划买入|计划卖出|准备买入|准备卖出|仅关注|关注|观察|推荐|建议|回避", text):
        return STOCK_SUMMARY_POSITION_RECOMMENDATION
    if re.search(r"持有|加仓|减仓|清仓|卖出|卖飞|换入|买入|对冲", text):
        return STOCK_SUMMARY_POSITION_HELD
    return STOCK_SUMMARY_POSITION_UNKNOWN

def _is_exclusive_type_not_allowed(comp_type: Any, analysis_type_id: str | None) -> bool:
    """专属组件只能出现在指定的分析类型中。"""
    key = str(comp_type or "")
    allowed = EXCLUSIVE_COMPONENT_TYPES.get(key)
    if not allowed:
        return False
    return analysis_type_id not in allowed

def _fill_stock_summary_defaults(comp: dict[str, Any]) -> None:
    """股票汇总组件：未给出的可选字段安全填充为"未提供"，不猜测补全。"""
    if comp.get("type") != "stock_holdings_summary":
        return
    for item in comp.get("items") or []:
        if not isinstance(item, dict):
            continue
        for field in ("stock_code", "sector", "investment_logic", "period_change", "outlook_risk"):
            if not _is_filled(item.get(field)):
                item[field] = STOCK_SUMMARY_MISSING_DEFAULT
        item["position_status"] = _stock_summary_position_status(
            item.get("period_change"), item.get("position_status"),
        )

# 属于三类关系的正式组件。它们若作为第二层 child，会使嵌套重新变成重量级卡片，
# 因此协议只接受对应的 generic_* 轻量结构；证据和洞见等基础内容仍可保留专用形态。

RELATION_COMPONENT_TYPES = {
    "causal_chain", "timeline", "process_steps",
    "attribute_matrix", "role_relation", "paired_cards",
}

GENERIC_RELATION_TYPES = {"generic_progression", "generic_parallel", "generic_contrast"}

# ---- 关系类组件降级链（方案 v2 §2.1/§3.1，全部机械执行）----
# 各类型允许触发降级的失败原因；不在表内的原因（及表内类型的其他原因）仍直接丢弃。
# causal_chain 按方案 §3.1 只有锚点越界（N1）才降级，字段缺直接丢弃。

_RELATION_DOWNGRADE_REASONS: dict[str, set[str]] = {
    "process_steps": {"missing_item_field"},
    "timeline": {"missing_item_field", "timeline_time_not_parseable"},
    "causal_chain": {"relation_anchor_outside_batch_candidate"},
    "attribute_matrix": {"missing_item_field", "matrix_missing_columns", "matrix_requires_two_objects"},
    "role_relation": {"missing_item_field", "role_relation_requires_two_roles"},
    "paired_cards": {"missing_item_field"},
    "generic_progression": {"missing_item_field"},
    "generic_contrast": {"missing_item_field"},
    "generic_parallel": set(),  # 兜底件仍不合格 → 丢弃 + warning（真没结构）
}

# 降级目标顺序（§2.1 图）。attribute_matrix 依赖对象数，见 _relation_downgrade_targets。

_RELATION_DOWNGRADE_TARGETS: dict[str, list[str]] = {
    "process_steps": ["generic_progression", "generic_parallel"],
    "timeline": ["generic_progression", "generic_parallel"],
    "causal_chain": ["generic_progression", "generic_parallel"],
    "paired_cards": ["generic_contrast", "generic_parallel"],
    "role_relation": ["generic_progression", "generic_parallel", "generic_contrast"],
    "generic_progression": ["generic_parallel"],
    "generic_contrast": ["generic_parallel"],
}

def _relation_downgrade_targets(comp: dict[str, Any]) -> list[str]:
    """attribute_matrix 恰好 2 对象时先降成对卡/对照，否则直接降通用并列。"""
    comp_type = str(comp.get("type") or "")
    if comp_type == "attribute_matrix":
        items = [item for item in comp.get("items") or [] if isinstance(item, dict)]
        if len(items) == 2:
            return ["paired_cards", "generic_contrast", "generic_parallel"]
        return ["generic_parallel"]
    return _RELATION_DOWNGRADE_TARGETS.get(comp_type, [])

def _relation_item_title_content(src_type: str, item: dict[str, Any]) -> tuple[Any, Any]:
    """把源类型 item 机械映射为 (title, content)；只搬移真实字段，绝不编造内容。"""
    if src_type == "process_steps":
        return item.get("title"), item.get("action")
    if src_type == "timeline":
        parts = [str(item.get("time_or_stage") or "").strip(), str(item.get("description") or "").strip()]
        return item.get("title"), "：".join(part for part in parts if part)
    if src_type == "causal_chain":
        parts = [str(item.get(key) or "").strip() for key in ("input_or_cause", "mechanism", "result")]
        return item.get("label"), "；".join(part for part in parts if part)
    if src_type == "role_relation":
        return item.get("role_name"), item.get("function")
    return None, None

def _map_relation_items(comp: dict[str, Any], target: str) -> list[dict[str, Any]]:
    """按降级边把源 items 机械重塑为目标类型 items；映射不齐的 item 直接丢弃。"""
    src = str(comp.get("type") or "")
    items = [item for item in comp.get("items") or [] if isinstance(item, dict)]
    if target == "generic_progression":
        mapped: list[dict[str, Any]] = []
        for item in items:
            title, content = _relation_item_title_content(src, item)
            if _is_filled(title) and _is_filled(content):
                mapped.append({"title": str(title).strip(), "content": str(content).strip()})
        return mapped
    if target == "generic_parallel":
        if src == "attribute_matrix":
            mapped = []
            for item in items:
                attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
                fields = [
                    {"label": str(key), "content": str(value).strip()}
                    for key, value in attributes.items() if _is_filled(value)
                ]
                if _is_filled(item.get("object_name")) and fields:
                    mapped.append({"object_name": str(item["object_name"]).strip(), "fields": fields})
            return mapped
        if src in ("paired_cards", "generic_contrast"):
            mapped = []
            for item in items:
                relation = str(item.get("relation") or "").strip() or "说明"
                for name_key, content_key in (("left_label", "left_content"), ("right_label", "right_content")):
                    name, content = item.get(name_key), item.get(content_key)
                    if _is_filled(name) and _is_filled(content):
                        mapped.append({
                            "object_name": str(name).strip(),
                            "fields": [{"label": relation, "content": str(content).strip()}],
                        })
            return mapped
        mapped = []
        for item in items:
            title, content = _relation_item_title_content(src, item)
            if _is_filled(title) and _is_filled(content):
                mapped.append({
                    "object_name": str(title).strip(),
                    "fields": [{"label": "说明", "content": str(content).strip()}],
                })
        return mapped
    # paired_cards / generic_contrast：目标需要恰好双方且字段齐全。
    required = COMPONENT_REQUIRED_FIELDS[target]
    if src == "paired_cards" and target == "generic_contrast":
        return [
            {key: item.get(key) for key in required}
            for item in items
            if all(_is_filled(item.get(key)) for key in required)
        ]
    if src == "attribute_matrix" and len(items) == 2:
        relation = "、".join(
            str(column.get("label") or "").strip()
            for column in comp.get("columns") or []
            if isinstance(column, dict) and str(column.get("label") or "").strip()
        ) or "属性对比"

        def _side(item: dict[str, Any]) -> str:
            attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            return "；".join(
                f"{key}：{str(value).strip()}" for key, value in attributes.items() if _is_filled(value)
            )

        left, right = items
        mapped_item = {
            "left_label": str(left.get("object_name") or "").strip(),
            "left_content": _side(left),
            "right_label": str(right.get("object_name") or "").strip(),
            "right_content": _side(right),
            "relation": relation,
        }
        return [mapped_item] if all(_is_filled(mapped_item.get(key)) for key in required) else []
    if src == "role_relation" and target == "generic_contrast" and len(items) == 2:
        left, right = items
        relation = next(
            (str(item.get(key) or "").strip()
             for item in items for key in ("relation", "relationship")
             if str(item.get(key) or "").strip()),
            "",
        )
        mapped_item = {
            "left_label": str(left.get("role_name") or "").strip(),
            "left_content": str(left.get("function") or "").strip(),
            "right_label": str(right.get("role_name") or "").strip(),
            "right_content": str(right.get("function") or "").strip(),
            "relation": relation,
        }
        return [mapped_item] if all(_is_filled(mapped_item.get(key)) for key in required) else []
    return []

def _downgrade_target_items_valid(target: str, items: list[dict[str, Any]]) -> bool:
    """目标类型的最低硬条件：递进/并列 ≥2 项（映射已保证各项非空），成对/对照字段齐全。"""
    if not items:
        return False
    if target in ("generic_progression", "generic_parallel"):
        return len(items) >= 2
    required = COMPONENT_REQUIRED_FIELDS.get(target, [])
    return all(isinstance(item, dict) and all(_is_filled(item.get(key)) for key in required) for item in items)

def _attempt_relation_downgrade(comp: dict[str, Any], reason: str, warnings: list[str]) -> bool:
    """校验失败的关系卡沿降级链下落一级；成功就地把 comp 改写为目标类型并记 warning。

    每次降级尝试都从原始 items 重新映射（而不是在已降级的结果上再加工），因此一张卡
    只记一条 ``downgraded:<原类型>→<最终类型>:<component_id>:<原因>`` 警告；所有目标
    都不满足时返回 False，调用方按原始原因丢弃。
    """
    comp_type = str(comp.get("type") or "")
    if reason not in _RELATION_DOWNGRADE_REASONS.get(comp_type, set()):
        return False
    for target in _relation_downgrade_targets(comp):
        mapped = _clean_card_item_texts(_map_relation_items(comp, target))
        if not _downgrade_target_items_valid(target, mapped):
            continue
        comp["type"] = target
        comp["items"] = mapped
        comp.pop("columns", None)  # columns 只对 attribute_matrix 有意义
        warnings.append(f"downgraded:{comp_type}→{target}:{comp.get('component_id') or '?'}:{reason}")
        return True
    return False

# 卡片字段在前端按纯文本渲染：机械映射从原文搬来的 markdown 强调符号、行内代码
# 反引号和拼接时漏进来的列表编号会显示成生符号（2026-07-31 生产实测发现）。
# 只剥符号与编号前缀，文字内容一字不改。

_MD_EMPHASIS_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")

_MD_INLINE_CODE_RE = re.compile(r"`([^`]+)`")

_LEADING_ENUM_RE = re.compile(r"^\d{1,2}\s*[：:)、]\s*")

def _clean_card_text(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    cleaned = _MD_EMPHASIS_RE.sub(lambda m: m.group(1) or m.group(2) or "", text)
    cleaned = _MD_INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _LEADING_ENUM_RE.sub("", cleaned.strip())
    return cleaned.strip()

def _clean_card_item_texts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return _clean_card_text(value)
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return [walk(item) for item in items if isinstance(item, dict)]

EVIDENCE_CHECK_STATUSES = ("verified", "supported", "uncertain", "disputed", "opinion")

# 组件外壳层字段：items 为空时，顶层出现的不属于外壳的键按"平铺的单条 item"收拢

_COMPONENT_SHELL_KEYS = {
    "component_id", "type", "schema_version", "items", "source_refs",
    "fallback_markdown", "anchor", "title", "intro_markdown", "columns",
}

# 统一外壳必填字段（09 号文 §4.3）

SHELL_REQUIRED_FIELDS = ("component_id", "type", "schema_version", "items", "source_refs", "fallback_markdown")

# source_refs 每项的合法 kind（09 号文 §4.3）

LEGAL_SOURCE_REF_KINDS = ("analysis_section", "transcript_time", "external_source")

def _is_filled(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}

def _normalize_attribute_matrix_columns(comp: dict[str, Any], warnings: list[str]) -> None:
    """去掉与固定“对象”列逐行完全重复的模型冗余列。

    渲染器已固定把 item.object_name 作为第一列；模型偶尔又生成“层名称/对象/国家”
    之类的 columns，并给每行填回同一个值，造成视觉上的重复行列。这里不猜字段语义，
    只在所有行都逐字等于 object_name 时才机械删列。
    """
    columns = comp.get("columns")
    items = comp.get("items")
    if not isinstance(columns, list) or not isinstance(items, list) or not items:
        return
    redundant_keys: set[str] = set()
    for column in columns:
        if not isinstance(column, dict):
            continue
        key = str(column.get("key") or "").strip()
        if not key:
            continue
        if all(
            isinstance(item, dict)
            and isinstance(item.get("attributes"), dict)
            and str(item["attributes"].get(key) or "").strip()
            and str(item["attributes"].get(key) or "").strip() == str(item.get("object_name") or "").strip()
            for item in items
        ):
            redundant_keys.add(key)
    if not redundant_keys:
        return
    comp["columns"] = [
        column for column in columns
        if not (isinstance(column, dict) and str(column.get("key") or "").strip() in redundant_keys)
    ]
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("attributes"), dict):
            for key in redundant_keys:
                item["attributes"].pop(key, None)
    warnings.append(f"attribute_matrix_redundant_object_column_removed:{comp.get('component_id') or '?'}")

def _normalize_attribute_matrix_attributes(comp: dict[str, Any], warnings: list[str]) -> None:
    """将模型偶发输出的属性格子列表收敛成渲染器使用的键值表。

    协议要求 ``attributes`` 是 ``{column_key: value}``。实际模型有时会沿用
    表格工具常见的 ``[{key, value}]`` 或 ``[{key, content}]`` 形状；旧校验只要
    列表非空就会放行，前端按 key 取值时因此整张矩阵都是空白。

    这一步不推断任何内容，只机械地把已给出的 key 和 value/content/text 对齐；
    缺 key、缺值或重复 key 的条目不补造，留给既有校验/降级链处理。
    """
    items = comp.get("items")
    if not isinstance(items, list):
        return
    cid = comp.get("component_id") or "?"
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("attributes"), list):
            continue
        normalized: dict[str, Any] = {}
        dropped = 0
        for cell in item["attributes"]:
            if not isinstance(cell, dict):
                dropped += 1
                continue
            key = str(cell.get("key") or "").strip()
            value = next((cell[name] for name in ("value", "content", "text") if _is_filled(cell.get(name))), None)
            if not key or not _is_filled(value) or key in normalized:
                dropped += 1
                continue
            normalized[key] = value
        item["attributes"] = normalized
        warnings.append(f"attribute_matrix_attributes_list_normalized:{cid}")
        if dropped:
            warnings.append(f"attribute_matrix_attributes_cell_dropped:{cid}:{dropped}")

def _derive_attribute_matrix_columns(comp: dict[str, Any], warnings: list[str]) -> bool:
    """columns 缺失时从 item.attributes 的键并集机械推导列定义（模型做语义、代码做机械）。

    属性矩阵是数据密集内容最重要的呈现形式；模型偶尔只输出 items（每对象带 attributes）
    却漏写 columns，旧代码会整张降级成项目符号列表且告警误导（"不足两个对象"）。
    从 attributes 的键推出 columns 是纯确定性操作，不应占用模型注意力，也不应成为整张卡
    被丢弃的理由。

    规则（全部确定性）：
    - 列 = 所有 item.attributes 键的**并集**，按**首次出现顺序**排列；
    - 每列 key = 原键；label = 原键（若模型已给出同 key 列的 label 则沿用）；
    - 某对象缺某列 → 该单元格填 "未提供"，不丢弃该对象、不因此降级；
    - 推导成功返回 True 并留 warning matrix_columns_derived:<cid>，便于统计靠推导救回的矩阵。

    仅在 columns 缺失/不可用时触发；已有可用列定义不重复劳动。无任何可推导键（连 attributes
    都没有）时返回 False，交给既有校验/降级链处理。
    """
    cid = str(comp.get("component_id") or "?")
    items = comp.get("items")
    if not isinstance(items, list):
        return False
    existing = comp.get("columns")
    usable = (
        isinstance(existing, list) and bool(existing)
        and all(isinstance(c, dict) and str(c.get("key") or "").strip() for c in existing)
    )
    if usable:
        return False
    # 收集 attributes 键并集，按首次出现顺序
    seen_keys: list[str] = []
    seen: set[str] = set()
    for item in items:
        attrs = item.get("attributes") if isinstance(item, dict) else None
        if not isinstance(attrs, dict):
            continue
        for key in attrs:
            k = str(key).strip()
            if k and k not in seen:
                seen.add(k)
                seen_keys.append(k)
    if not seen_keys:
        return False
    # 模型已给出同 key 列的 label 则沿用，否则 label=原键
    label_by_key: dict[str, str] = {}
    if isinstance(existing, list):
        for col in existing:
            if isinstance(col, dict):
                k = str(col.get("key") or "").strip()
                label = str(col.get("label") or "").strip()
                if k and label:
                    label_by_key[k] = label
    comp["columns"] = [{"key": k, "label": label_by_key.get(k, k)} for k in seen_keys]
    # 对象缺某列 → 该单元格填 "未提供"，不丢对象、不降级
    for item in items:
        attrs = item.get("attributes") if isinstance(item, dict) else None
        if not isinstance(attrs, dict):
            continue
        for k in seen_keys:
            if not str(attrs.get(k) or "").strip():
                attrs[k] = "未提供"
    warnings.append(f"matrix_columns_derived:{cid}")
    return True

def _rebuild_markdown(sections: list[dict[str, Any]]) -> str:
    """按最终章节顺序重建正文；章节标题由系统统一加数字编号 `## {N}. {title}`。

    模型可能在 section markdown 首行自带章节标题（## …），会与系统标题重复——
    这里剥掉首行自带标题，保证每节标题只出现一次、编号由系统保证正确。
    """
    parts: list[str] = []
    for i, s in enumerate(sections, 1):
        md = str(s.get("markdown") or "").strip()
        first_nl = md.find("\n")
        first_line = (md if first_nl < 0 else md[:first_nl]).lstrip()
        if first_line.startswith("## "):  # 剥掉模型自带的章节标题行，避免与系统编号标题重复
            md = "" if first_nl < 0 else md[first_nl + 1:].strip()
        parts.append(f"## {i}. {s['title']}\n\n{md}".strip())
    return "\n\n".join(parts).strip()

class _Ctx:
    """一次清洗的共享状态：骨架集合、默认位置表、component_id 去重、fallback 并入清单、promoted 组件。"""

    def __init__(
        self,
        skeleton_sections: list[dict[str, Any]],
        warnings: list[str],
        debug: list[str],
        component_defaults: dict[str, str] | None = None,
        analysis_type_id: str | None = None,
    ) -> None:
        self.warnings = warnings
        self.debug = debug
        self.skeleton_section_ids = {str(s.get("section_id")) for s in skeleton_sections}
        self.last_section_id = str(skeleton_sections[-1].get("section_id")) if skeleton_sections else None
        self.component_defaults = component_defaults or {}
        self.analysis_type_id = analysis_type_id
        self.seen_component_ids: set[str] = set()
        self.merges: list[dict[str, Any]] = []  # {target_section_id, fallback, comp_id, reason}
        self.promoted: list[dict[str, Any]] = []

    def merge_target(self, placement: Any) -> str | None:
        """fallback 并入目标：placement.section_id 合法时该节，否则最后一个内容章节。"""
        if isinstance(placement, dict):
            sid = placement.get("section_id")
            if sid is not None and str(sid) in self.skeleton_section_ids:
                return str(sid)
        return self.last_section_id

    def record_merge(self, comp: Any, comp_id: str, reason: str, target: str | None) -> None:
        """非法组件不静默丢弃：登记 fallback 并入 + warning 'component_fallback_merged:{id}:{reason}'。"""
        self.warnings.append(f"component_fallback_merged:{comp_id}:{reason}")
        if not isinstance(comp, dict):
            return
        fallback = str(comp.get("fallback_markdown") or "").strip()
        if fallback:
            self.merges.append({
                "target_section_id": target,
                "fallback": fallback,
                "comp_id": comp_id,
                "reason": reason,
            })

def _validate_shell_and_items(comp: dict[str, Any], ctx: _Ctx, comp_id: str) -> str | None:
    """外壳/版本/ID 唯一性/source_refs/items 校验；合法返回 None，非法返回原因串。"""
    missing_shell = [f for f in SHELL_REQUIRED_FIELDS if f not in comp]
    if missing_shell:
        ctx.warnings.append(f"component_shell_incomplete:{comp_id}:{','.join(missing_shell)}")
        return "missing_field"
    if str(comp.get("schema_version") or "") != SCHEMA_VERSION:
        ctx.warnings.append(f"bad_schema_version:{comp_id}:{comp.get('schema_version')!r}")
        return "bad_schema_version"
    cid = str(comp.get("component_id"))
    if cid in ctx.seen_component_ids:
        ctx.warnings.append(f"duplicate_component_id:{cid}")
        return "duplicate_id"
    ctx.seen_component_ids.add(cid)
    refs = comp.get("source_refs")
    if not isinstance(refs, list) or any(
        not isinstance(ref, dict)
        or ref.get("kind") not in LEGAL_SOURCE_REF_KINDS
        or not str(ref.get("ref") or "").strip()
        for ref in refs
    ):
        ctx.warnings.append(f"bad_source_refs:{comp_id}")
        return "bad_source_refs"
    # v1.1：evidence_check 的 source_refs 当前阶段禁用 external_source（出现即组件判非法）
    if comp.get("type") == "evidence_check" and any(
        ref.get("kind") == "external_source" for ref in refs
    ):
        ctx.warnings.append(f"external_source_not_allowed:{comp_id}")
        return "external_source_not_allowed"
    items = comp.get("items")
    if not isinstance(items, list) or not items:
        ctx.warnings.append(f"component_items_empty:{comp_id}")
        return "missing_field"
    comp_type = comp["type"]
    if comp_type == "attribute_matrix":
        columns = comp.get("columns")
        if not isinstance(columns, list) or not columns:
            ctx.warnings.append(f"component_field_missing:{comp_id}:columns")
            return "missing_field"
    required = COMPONENT_REQUIRED_FIELDS.get(comp_type) or []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            ctx.warnings.append(f"component_item_invalid:{comp_id}:{index}")
            return "missing_field"
        missing = [f for f in required if not _is_filled(item.get(f))]
        if missing:
            ctx.warnings.append(f"component_field_missing:{comp_id}:{','.join(missing)}")
            return "missing_field"
        if comp_type == "evidence_check" and item.get("status") not in EVIDENCE_CHECK_STATUSES:
            ctx.warnings.append(f"component_field_missing:{comp_id}:status({item.get('status')!r})")
            return "missing_field"
        if comp_type == "generic_parallel":
            fields = item.get("fields")
            if not isinstance(fields, list) or not fields or any(
                not isinstance(field, dict) or not _is_filled(field.get("label"))
                # 空格仅适用于属性矩阵的“原文未给出”维度；轻量并列卡没有正文会变成空卡。
                or not _is_filled(field.get("content"))
                for field in fields
            ):
                ctx.warnings.append(f"component_field_missing:{comp_id}:fields")
                return "missing_field"
    if comp_type == "generic_parallel" and len(items) < 2:
        ctx.warnings.append(f"generic_parallel_requires_two_objects:{comp_id}")
        return "missing_field"
    return None

def _clean_placement_top(comp: dict[str, Any], ctx: _Ctx, comp_id: str) -> str | None:
    """顶层组件 placement 四级兜底链（v1.1「模型优先，系统确定性兜底」）：

    ① 模型给出合法 placement → 直接采用（position 缺失/非法默认 after + warning）；
    ② 未给/不合法但 source_refs 有 kind=analysis_section 且 ref 为合法骨架 section_id
       → 挂到该章节之后 + warning 'placement_inferred_from_source_refs'；
    ③ 仍无法确定 → 查骨架 component_defaults（组件 type → 默认 section_id）
       → 挂到默认章节之后 + warning 'placement_inferred_from_defaults'；
    ④ 都无法确定 → 'bad_placement'（组件非法，走 fallback 并入）。
    合法/推断成功返回 None。就地规整 comp['placement']。"""
    placement = comp.get("placement")
    if isinstance(placement, dict):
        section_id = placement.get("section_id")
        if section_id is not None and str(section_id) in ctx.skeleton_section_ids:
            position = placement.get("position")
            if position not in ("after", "before"):
                ctx.warnings.append(f"bad_position:{comp_id}:{position}")
                position = "after"
            comp["placement"] = {"section_id": str(section_id), "position": position}
            return None
    # ② 从 source_refs 的 analysis_section 条目推断
    for ref in comp.get("source_refs") or []:
        if isinstance(ref, dict) and ref.get("kind") == "analysis_section":
            sid = str(ref.get("ref") or "")
            if sid in ctx.skeleton_section_ids:
                comp["placement"] = {"section_id": sid, "position": "after"}
                ctx.warnings.append(f"placement_inferred_from_source_refs:{comp_id}")
                return None
    # ③ 从骨架组件默认位置表推断
    default_sid = ctx.component_defaults.get(str(comp.get("type") or ""))
    if default_sid and str(default_sid) in ctx.skeleton_section_ids:
        comp["placement"] = {"section_id": str(default_sid), "position": "after"}
        ctx.warnings.append(f"placement_inferred_from_defaults:{comp_id}")
        return None
    # ④ 都无法确定：维持降级（fallback 并入）
    bad = placement.get("section_id") if isinstance(placement, dict) else placement
    ctx.warnings.append(f"bad_placement:{comp_id}:{bad}")
    return "bad_placement"

def _flatten_third_level(comp: dict[str, Any], ctx: _Ctx) -> None:
    """第二层子组件不得再有非空 children：第三层拍平并入该 child 的 fallback_markdown。"""
    comp_id = comp.get("component_id") or "?"
    for item in comp.get("items") or []:
        if not isinstance(item, dict):
            continue
        children = item.pop("children", None)
        if not children:
            continue
        flattened: list[str] = []
        for grand in children:
            if isinstance(grand, dict):
                piece = grand.get("fallback_markdown") or json.dumps(grand, ensure_ascii=False)
            else:
                piece = str(grand)
            flattened.append(str(piece))
        comp["fallback_markdown"] = (
            str(comp.get("fallback_markdown") or "") + "\n\n" + "\n\n".join(flattened)
        ).strip()
        ctx.warnings.append(f"nested_flattened:{comp_id}")

def _clean_component(
    comp: Any,
    ctx: _Ctx,
    depth: int,
    merge_target: str | None,
) -> dict[str, Any] | None:
    """清洗单个组件；返回清洗后组件或 None（非法 → 已登记 fallback 并入）。

    merge_target：该组件（或其子组件）非法时 fallback 并入的章节 id；
    顶层调用方传 None（用组件自身 placement 决定），子组件传父组件的目标章节。
    concept_collection 子组件不嵌套：拆出为顶层进 ctx.promoted。
    """
    if not isinstance(comp, dict):
        ctx.warnings.append("component_not_object")
        return None
    comp_type = comp.get("type")
    comp_id = str(comp.get("component_id") or "?")
    target = merge_target if merge_target is not None else ctx.merge_target(comp.get("placement"))

    if comp_type not in ALL_COMPONENT_TYPES:
        ctx.warnings.append(f"unknown_component_type:{comp_id}:{comp_type}")
        ctx.record_merge(comp, comp_id, "unknown_type", target)
        return None
    if _is_exclusive_type_not_allowed(comp_type, ctx.analysis_type_id):
        ctx.warnings.append(f"exclusive_type_not_allowed:{comp_id}:{comp_type}")
        ctx.record_merge(comp, comp_id, "exclusive_type_not_allowed", target)
        return None
    # 股票汇总：先填充缺失可选字段，再做必填校验。
    _fill_stock_summary_defaults(comp)
    if depth >= 2 and comp_type == "concept_collection":
        # 不该走到这里（上层已拦截拆出），防御性判非法
        ctx.warnings.append(f"concept_collection_nested_rejected:{comp_id}")
        ctx.record_merge(comp, comp_id, "nested_concept_collection", target)
        return None
    reason = _validate_shell_and_items(comp, ctx, comp_id)
    if reason is not None:
        ctx.record_merge(comp, comp_id, reason, target)
        return None

    if depth >= 2:
        # 子组件：不需要 placement；第三层拍平
        if comp_type in RELATION_COMPONENT_TYPES:
            ctx.warnings.append(f"nested_relation_requires_generic:{comp_id}:{comp_type}")
            ctx.record_merge(comp, comp_id, "nested_relation_requires_generic", target)
            return None
        _flatten_third_level(comp, ctx)
        return comp

    # 顶层组件：placement 必须合法（concept_collection 除外，末尾统一规范化）
    if comp_type != "concept_collection":
        reason = _clean_placement_top(comp, ctx, comp_id)
        if reason is not None:
            ctx.record_merge(comp, comp_id, reason, target)
            return None
        target = ctx.merge_target(comp.get("placement"))
    else:
        target = ctx.last_section_id

    # 清洗 items[].children[]（第二层）
    for item in comp.get("items") or []:
        if not isinstance(item, dict):
            continue
        children = item.get("children")
        if not isinstance(children, list) or not children:
            item.pop("children", None)
            continue
        kept_children: list[dict[str, Any]] = []
        for child in children:
            if isinstance(child, dict) and child.get("type") == "concept_collection":
                # concept_collection 不得作为 child：拒绝嵌套，拆出为顶层组件
                ctx.warnings.append(
                    f"concept_collection_nested_rejected:{child.get('component_id') or '?'}"
                )
                cleaned_child = _clean_component(child, ctx, depth=1, merge_target=ctx.last_section_id)
                if cleaned_child is not None:
                    ctx.promoted.append(cleaned_child)
                continue
            cleaned_child = _clean_component(child, ctx, depth=2, merge_target=target)
            if cleaned_child is not None:
                kept_children.append(cleaned_child)
        if kept_children:
            item["children"] = kept_children
        else:
            item.pop("children", None)
    return comp

def _clean_sections(
    data: dict[str, Any],
    skeleton_sections: list[dict[str, Any]],
    ctx: _Ctx,
) -> tuple[list[dict[str, Any]], str]:
    """章节以骨架为准重建：未知 section 并入相邻合法章节、按骨架重排、缺失告警。"""
    warnings = ctx.warnings
    raw_sections = data.get("sections")
    model_markdown = data.get("analysis_markdown")
    legal: dict[str, dict[str, str]] = {}
    arrival_order: list[str] = []
    pending_prefix: list[str] = []
    last_legal_id: str | None = None
    if isinstance(raw_sections, list) and raw_sections:
        for entry in raw_sections:
            if not isinstance(entry, dict):
                warnings.append("bad_section_entry")
                continue
            section_id = str(entry.get("section_id") or "")
            markdown = str(entry.get("markdown") or "")
            if section_id not in ctx.skeleton_section_ids:
                # 未知 section_id 不作为章节保留：并入前一个合法章节（无前置则暂存，并入第一个合法章节）
                warnings.append(f"unknown_section_merged:{section_id}")
                if last_legal_id is not None and markdown:
                    legal[last_legal_id]["markdown"] = (legal[last_legal_id]["markdown"] + "\n\n" + markdown).strip()
                elif markdown:
                    pending_prefix.append(markdown)
                continue
            if section_id in legal:
                if markdown:
                    legal[section_id]["markdown"] = (legal[section_id]["markdown"] + "\n\n" + markdown).strip()
            else:
                legal[section_id] = {"title": str(entry.get("title") or ""), "markdown": markdown}
                arrival_order.append(section_id)
            last_legal_id = section_id
    if pending_prefix and arrival_order:
        first = legal[arrival_order[0]]
        first["markdown"] = ("\n\n".join(pending_prefix + [first["markdown"]])).strip()

    if legal:
        skeleton_by_id = {str(s.get("section_id")): s for s in skeleton_sections}
        skeleton_order_ids = [str(s.get("section_id")) for s in skeleton_sections]
        ordered = [sid for sid in skeleton_order_ids if sid in legal]
        if arrival_order != ordered:
            warnings.append("sections_reordered")
        sections: list[dict[str, Any]] = []
        for sid in ordered:
            skel = skeleton_by_id.get(sid) or {}
            sections.append({
                "section_id": sid,
                "title": legal[sid]["title"] or str(skel.get("title") or ""),
                "order": int(skel.get("order") or 0),
                "markdown": legal[sid]["markdown"],
            })
        for sid in skeleton_order_ids:
            if sid not in legal:
                warnings.append(f"section_missing:{sid}")
        analysis_markdown = _rebuild_markdown(sections)
        if model_markdown is not None and str(model_markdown).strip() != analysis_markdown:
            # 例行重建（v1.1 起进 debug 而非 warnings：报告/人工异常只看 warnings）
            ctx.debug.append("markdown_rebuilt")
        return sections, analysis_markdown

    if model_markdown:
        warnings.append("sections_missing")
        return [], str(model_markdown)
    warnings.append("sections_missing")
    return [], ""

def clean_analysis_output(
    raw_text: str,
    skeleton: dict[str, Any] | list[dict[str, Any]],
    input_text: str | None = None,
    summary_text: str | None = None,
    analysis_type_id: str | None = None,
) -> dict[str, Any]:
    """按输出协议 v1.1 清洗模型原始输出。

    skeleton：该分析类型的完整骨架 dict（sections + 可选 component_defaults；
    兼容直接传 sections 列表）。input_text：硬白名单输入文本（标题+简介+发布时间+
    字幕，v1.4 起不含正式总结），用于 external_citation_suspected 与事实保真扫描；
    summary_text：正式标准化总结全文（独立通道）——数字核对中只在总结出现的命中记
    'summary_conflict_suspected'，且总结并入出处/字幕外事实扫描的实体豁免面
    （总结属输入材料，但不能为数字与原话核验兜底）。
    不传 input_text 时无法核对实体：出处扫描命中即标记，事实保真扫描整体不启用。
    返回 {ok, analysis_markdown, sections, components, warnings, debug}。"""
    warnings: list[str] = []
    debug: list[str] = []
    if isinstance(skeleton, list):  # 兼容旧调用：直接传 sections 列表
        skeleton = {"sections": skeleton}
    skeleton = skeleton if isinstance(skeleton, dict) else {}
    skeleton_sections = sorted(
        (s for s in (skeleton.get("sections") or []) if isinstance(s, dict)),
        key=lambda s: int(s.get("order") or 0),
    )
    component_defaults = skeleton.get("component_defaults") or {}
    if not isinstance(component_defaults, dict):
        component_defaults = {}
    ctx = _Ctx(skeleton_sections, warnings, debug, component_defaults, analysis_type_id=analysis_type_id)

    data, json_repair_applied = _extract_json(raw_text)
    if not isinstance(data, dict):
        return {
            "ok": False,
            "analysis_markdown": _extract_markdown_body(raw_text),
            "sections": [],
            "components": [],
            "warnings": warnings + ["json_unrecoverable"],
            "debug": debug,
            "json_repair_applied": None,
        }

    if str(data.get("schema_version") or "") != SCHEMA_VERSION:
        warnings.append("schema_version_assumed")

    sections, analysis_markdown = _clean_sections(data, skeleton_sections, ctx)

    # components：可为空数组（正常结果）；逐组件校验，非法组件 fallback 并入章节正文
    components: list[dict[str, Any]] = []
    raw_components = data.get("components") or []
    if isinstance(raw_components, list):
        for comp in raw_components:
            cleaned = _clean_component(comp, ctx, depth=1, merge_target=None)
            if cleaned is not None:
                components.append(cleaned)
    else:
        warnings.append("components_not_array")
    components.extend(ctx.promoted)

    # 顶层 concept_collection：统一规范化到正文最后一个内容章节之后
    if skeleton_sections:
        want = {"section_id": ctx.last_section_id, "position": "after"}
        for comp in components:
            if comp.get("type") != "concept_collection":
                continue
            if comp.get("placement") != want:
                if comp.get("placement") is not None:
                    warnings.append(f"concept_collection_repositioned:{comp.get('component_id')}")
                comp["placement"] = dict(want)

    # 非法组件的 fallback_markdown 机械并入对应章节正文（目标节缺失时并入最后一个内容章节；
    # 没有任何章节时并入 analysis_markdown 主体），并以并入后的章节重建正文
    if ctx.merges:
        section_by_id = {s["section_id"]: s for s in sections}
        for merge in ctx.merges:
            target = merge["target_section_id"]
            if target not in section_by_id:
                target = sections[-1]["section_id"] if sections else None
            if target is not None:
                sec = section_by_id[target]
                sec["markdown"] = (sec["markdown"] + "\n\n" + merge["fallback"]).strip()
            else:
                analysis_markdown = (analysis_markdown + "\n\n" + merge["fallback"]).strip()
        if sections:
            analysis_markdown = _rebuild_markdown(sections)

    # 外部出处机械扫描（v1.1）：清洗后的正文 + 各组件 fallback_markdown；只标记不删文。
    # 实体豁免面 = 硬白名单 + 正式总结（总结属输入材料，实体来自总结不算虚构出处）
    entity_haystack = "\n".join(p for p in (input_text, summary_text) if p) or None
    _scan_external_citations(
        [analysis_markdown] + _collect_fallback_texts(components), entity_haystack, warnings
    )

    # 事实保真机械扫描（v1.3/v1.4，与 external_citation_suspected 并列，只标记不改写）：
    # 仅当 input_text 提供时启用；扫描面同样是清洗后正文 + 各组件 fallback_markdown。
    # 数字核对走双通道（硬白名单 vs 正式总结）；原话核验只对硬白名单逐字核对；
    # 字幕外事实的实体豁免面同出处扫描（含正式总结）。
    if input_text:
        scan_texts = [analysis_markdown] + _collect_fallback_texts(components)
        _scan_numeric_claims(scan_texts, input_text, summary_text, warnings)
        _scan_quotes(scan_texts, input_text, warnings)
        _scan_unsupported_facts(scan_texts, entity_haystack or "", warnings)
        # 术语绑定核查（v1.5）：数字+单位+相邻术语 与硬白名单同数字绑定术语比较
        _scan_term_binding(scan_texts, input_text, warnings)

    return {
        "ok": True,
        "analysis_markdown": analysis_markdown,
        "sections": sections,
        "components": components,
        "warnings": warnings,
        "debug": debug,
        "json_repair_applied": json_repair_applied,
    }

# ---- 实验性 2D：跨章节长逻辑链探测清洗器 ----

def clean_cross_section_chain_probe(
    raw_text: str,
    article_markdown: str,
) -> dict[str, Any]:
    """清洗跨章节长逻辑链探测的模型输出。

    只验证 JSON 形状、环数限制和 source_heading/source_excerpt 是否逐字来自文章；
    本轮不生成组件、不生成 coverage、不改写文章。返回结构供调用方存入
    ``content_json.structure.cross_section_chain_probe``。
    """
    text = article_markdown or ""
    # 逐字验证以“文章实际可读文本”为基准，剥除 Markdown 强调/行内代码标记；
    # 标题与摘录本身不含这些标记时不受影响。
    _md_emphasis_re = re.compile(r"(\*\*|__|\*|_|`)", re.UNICODE)
    norm_text = _md_emphasis_re.sub("", text)
    data, repair = _extract_json(raw_text)
    warnings: list[str] = []

    def fail(reason: str) -> dict[str, Any]:
        return {
            "has_cross_section_chain": False,
            "reason": reason,
            "rings": [],
            "warnings": warnings + [reason],
            "json_repair_applied": repair,
        }

    if not isinstance(data, dict):
        return fail("probe_json_unrecoverable")

    has_chain = bool(data.get("has_cross_section_chain"))
    reason = str(data.get("reason") or "").strip()
    rings_raw = data.get("rings")
    if not isinstance(rings_raw, list):
        warnings.append("probe_rings_not_array")
        return fail("probe_rings_not_array")

    if not has_chain:
        return {
            "has_cross_section_chain": False,
            "reason": reason or "模型判定不存在跨章节长逻辑链",
            "rings": [],
            "warnings": warnings,
            "json_repair_applied": repair,
        }

    if len(rings_raw) < 3:
        warnings.append("probe_ring_count_below_threshold")
        return fail("probe_ring_count_below_threshold")
    if len(rings_raw) > 6:
        warnings.append("probe_ring_count_above_max")
        # 仍尝试保留前六环，但把 has 降 false 作为保守处理
        return fail("probe_ring_count_above_max")

    required = ("order", "title", "claim", "mechanism", "source_heading", "source_excerpt")
    valid_rings: list[dict[str, Any]] = []
    for index, raw_ring in enumerate(rings_raw, start=1):
        if not isinstance(raw_ring, dict):
            warnings.append(f"probe_ring_not_dict:{index}")
            continue
        missing = [k for k in required if not str(raw_ring.get(k) or "").strip()]
        if missing:
            warnings.append(f"probe_missing_field:{index}:{','.join(missing)}")
            continue
        heading = str(raw_ring["source_heading"]).strip()
        excerpt = str(raw_ring["source_excerpt"]).strip()
        norm_heading = _md_emphasis_re.sub("", heading)
        norm_excerpt = _md_emphasis_re.sub("", excerpt)
        if norm_heading not in norm_text:
            warnings.append(f"probe_source_heading_not_found:{index}")
            continue
        if norm_excerpt not in norm_text:
            warnings.append(f"probe_source_excerpt_not_verbatim:{index}")
            continue
        valid_rings.append({
            "order": int(raw_ring["order"]) if isinstance(raw_ring.get("order"), int) else index,
            "title": str(raw_ring["title"]).strip(),
            "claim": str(raw_ring["claim"]).strip(),
            "mechanism": str(raw_ring["mechanism"]).strip(),
            "source_heading": heading,
            "source_excerpt": excerpt,
        })

    if len(valid_rings) < 3:
        warnings.append("probe_valid_rings_below_threshold")
        return fail("probe_valid_rings_below_threshold")

    return {
        "has_cross_section_chain": True,
        "reason": reason,
        "rings": valid_rings,
        "warnings": warnings,
        "json_repair_applied": repair,
    }
