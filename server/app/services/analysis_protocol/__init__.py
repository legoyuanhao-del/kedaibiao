"""知识体系重构 阶段3 阶段A：输出协议 v1.1 清洗器（09 号文 §4–§5 机械校验 + v1.1 收口）。

输入模型原始输出文本 + 该分析类型的完整骨架 dict（sections + component_defaults），
输出清洗后的 {ok, analysis_markdown, sections, components, warnings, debug}：

- JSON 提取容忍 ```json 围栏与前后杂文；彻底失败 → ok=False，尽量保留 Markdown 主体，
  sections/components 为空，warning 'json_unrecoverable'（raw 由调用方另行保存）；
- 顶层 schema_version 必须 "1.0"：缺失/不符 → warning 'schema_version_assumed' 后按 v1 解析
  （顶层不因此失败）；组件级 schema_version != "1.0" → 该组件判非法；
- component_id 在一份分析内必须唯一：重复 → 后出现的组件判非法；
- source_refs 每项必须有合法 kind（analysis_section/transcript_time/external_source）+
  非空 ref：任一项不合法 → 该组件判非法；evidence_check 的 source_refs 当前阶段
  不得使用 external_source（出现即组件判非法，reason=external_source_not_allowed）；
- 顶层组件 placement 走“模型优先，系统确定性兜底”四级链：
  ① 模型给出合法 placement（section_id ∈ 骨架集合；position 缺失/非法默认 after + warning）
     → 直接采用；
  ② 未给/不合法但 source_refs 有 kind=analysis_section 且 ref 是合法骨架 section_id
     → placement={section_id: 该 ref, position: "after"} + warning
     'placement_inferred_from_source_refs'；
  ③ 仍无法确定 → 查骨架 component_defaults（组件 type → 默认 section_id）
     → placement={section_id: 默认节, position: "after"} + warning
     'placement_inferred_from_defaults'；
  ④ 都无法确定 → 组件判非法（bad_placement），走 fallback 并入；
  子组件不需要 placement；顶层 concept_collection 不参与 placement 校验
  （统一规范化到正文最后一个内容章节之后）；
- 非法组件不静默丢弃：fallback_markdown 机械并入对应章节正文（placement.section_id 合法时
  并入该节，否则并入最后一个内容章节）+ warning 'component_fallback_merged'（注明原因：
  unknown_type/missing_field/bad_placement/bad_source_refs/duplicate_id/bad_schema_version/
  external_source_not_allowed 等）；
- 章节以骨架为准：未知 section_id 不作为章节保留，其 markdown 并入前一个合法章节
  （无前置合法章节则并入第一个合法章节）+ warning 'unknown_section_merged'；章节顺序与骨架
  不一致 → 按骨架顺序重排 + warning 'sections_reordered'；骨架章节缺失 → warning
  'section_missing' 继续；analysis_markdown 一律按最终章节重建（与模型给的不一致以重建为准，
  记 debug 'markdown_rebuilt' —— 这是例行行为，进 debug 列表而非 warnings）；
- 外部出处机械扫描（v1.1）：对清洗后的 analysis_markdown 与各组件 fallback_markdown 扫描
  论文式引用（参考资料[n]/参考文献[n]、作者-et al.-年份、机构+年份+论文/研究/报告）；
  命中且命中的出处实体不在本次视频输入文本（v1.4 起 = 硬白名单 input_text + 正式总结
  summary_text）中时，记 warning 'external_citation_suspected:<命中片段>'（只标记不删文）；
- 事实保真机械扫描（v1.3，仅 input_text 提供时启用，与 external_citation_suspected 并列，
  只标记不改写；v1.4 起 input_text 为硬白名单=标题+简介+发布时间+字幕，正式总结走
  summary_text 独立通道）：
  'numeric_claim_unmatched:<命中>'（输出中的年份与带单位数字在硬白名单中找不到、正式总结
  中也没有；去逗号/全半角百分号归一化；无单位小整数与结构数字不扫；两操作数都在硬白名单
  中的比值豁免）、
  'summary_conflict_suspected:<命中>'（v1.4：年份/带单位数字在硬白名单找不到、但能在正式
  总结中找到——总结不是事实优先来源，此类数字疑似总结与字幕/发布时间冲突，
  scanner-v1.5 起生成内容核查项，不阻断分析展示）、
  'quote_not_verbatim:<命中>'（v1.4 收窄为硬约束：仅覆盖带来源性表述的引用——引文周边
  约 50 字含“视频原话/作者原话/原话是/原句/作者说”等标记，或紧跟强来源标记的句读片段，
  且逐字找不到）、
  'quote_style_suspected:<命中>'（v1.4 新增提示类，不生成核查项：其余 ≥6 字中文引号“…”
  逐字找不到——疑似用引号做强调或改写后加引号，仅内部 telemetry）、
  'unsupported_fact_suspected:<命中>'（拉丁实体名不在输入且周边 100 字无“模型补充”标注；
  v1.4 起紧跟中文术语的纯英文 gloss 括注豁免——括号内只有拉丁词/空格/连字符/缩写点、
  不含数字与判断性文字；中文字幕外事实机械扫描不可靠，靠人工复核兜底）；
- 术语绑定核查（v1.5 初版）：输出 markdown 中「数字+单位/倍数+相邻术语」（如"约150倍PE"）
  与 input 材料中同一数字（归一化：去逗号/全半角/约字）附近 ±10 字绑定的术语比较，
  同义词/缩写归一（PE=市盈率、PS=市销率、GDP=国内生产总值，词表 config/term_synonyms.json
  可扩展）后不同 → warning 'term_binding_mismatch:<分析表述>'；相同或都未绑定术语 → 不报；
  纯英文 gloss 括注豁免沿用 v1.4 逻辑。该扫描同时提供结构化候选
  scan_term_binding_mismatch() 供内容核查转换服务使用。
- 保留既有规则：缺必填 item 字段/items 空/未知 type → 非法（走 fallback 并入而非丢弃）；
  第三层拍平入 child fallback + warning；concept_collection 不得嵌套（嵌套 → 拆出为顶层并
  规范化到最后内容章节之后 + warning）；evidence_check status 枚举校验。

纯函数，不读写任何表。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.services.prompt_modules import ALL_COMPONENT_TYPES, EXCLUSIVE_COMPONENT_TYPES, NINE_COMPONENT_TYPES

from .anchoring import (
    ARTICLE_ANCHOR_SCHEMA_VERSION,
    _CONCEPT_SIGNAL_RE,
    _EVIDENCE_SIGNAL_RE,
    _EVIDENCE_WEAK_SIGNAL_RE,
    _HEADING_NUMBER_PREFIX_RE,
    _MARKDOWN_HEADING_RE,
    _MARKDOWN_LIST_ITEM_RE,
    _QUOTE_SIGNAL_RE,
    _RELATION_SIGNAL_RE,
    _TERM_DEFINITION_SIGNAL_RE,
    _TIMELINE_HISTORICAL_MARKER_PATTERN,
    _TIMELINE_HISTORICAL_MARKER_RE,
    _TIMELINE_TIME_RE,
    _canonical_anchor_at,
    _count_independent_timeline_markers,
    _extend_excerpt_to_unique,
    _find_matching_headings,
    _fuzzy_locate_in_scope,
    _insight_heading_fallback_anchor,
    _normalize_heading_for_anchor,
    _snap_to_text_boundary,
    build_article_heading_index,
    coalesce_overlapping_relation_candidates,
    extract_semantic_candidates,
    extract_structuring_candidates,
    resolve_article_anchor,
)

from .cleaning import (
    COMPONENT_REQUIRED_FIELDS,
    EVIDENCE_CHECK_STATUSES,
    GENERIC_RELATION_TYPES,
    INLINE_QUOTE_SCHEMA_VERSION,
    LEGAL_SOURCE_REF_KINDS,
    RELATION_COMPONENT_TYPES,
    SCHEMA_VERSION,
    SHELL_REQUIRED_FIELDS,
    STOCK_SUMMARY_MISSING_DEFAULT,
    STOCK_SUMMARY_POSITION_HELD,
    STOCK_SUMMARY_POSITION_RECOMMENDATION,
    STOCK_SUMMARY_POSITION_UNKNOWN,
    _COMPONENT_SHELL_KEYS,
    _Ctx,
    _LEADING_ENUM_RE,
    _MD_EMPHASIS_RE,
    _MD_INLINE_CODE_RE,
    _RELATION_DOWNGRADE_REASONS,
    _RELATION_DOWNGRADE_TARGETS,
    _STOCK_SUMMARY_ACCOUNT_PERFORMANCE_RE,
    _STOCK_SUMMARY_ACTION_NON_NAME_RE,
    _STOCK_SUMMARY_BOLD_TOKEN_RE,
    _STOCK_SUMMARY_DIRECT_ACTION_RE,
    _STOCK_SUMMARY_DIRECT_NAME_RE,
    _STOCK_SUMMARY_EXPLICIT_STATUS_RE,
    _STOCK_SUMMARY_GENERIC_TOKEN_RE,
    _STOCK_SUMMARY_NON_ASSET_TOKEN_RE,
    _annotate_model_keep_text,
    _apply_mechanical_candidate_coverage,
    _attempt_relation_downgrade,
    _audit_2b_candidate_decisions,
    _audit_uncovered_relation_candidates,
    _clean_candidate_decisions,
    _clean_card_item_texts,
    _clean_card_text,
    _clean_component,
    _clean_inline_quote_candidate_ids,
    _clean_inline_quotes,
    _clean_placement_top,
    _clean_sections,
    _component_ids_with_children,
    _concept_item_locator_quotes,
    _derive_attribute_matrix_columns,
    _downgrade_target_items_valid,
    _explicit_stock_summary_items,
    _extract_parallel_field_labels,
    _fill_missing_fallback_from_candidate_anchor,
    _fill_stock_summary_defaults,
    _flatten_third_level,
    _heading_from_anchor,
    _is_exclusive_type_not_allowed,
    _is_filled,
    _map_relation_items,
    _normalize_attribute_matrix_attributes,
    _normalize_attribute_matrix_columns,
    _quote_section_key,
    _rebuild_markdown,
    _record_structuring_discard_diagnostic,
    _relation_downgrade_targets,
    _relation_item_title_content,
    _sanitize_column_key,
    _stock_summary_explicit_item,
    _stock_summary_position_status,
    _usable_stock_summary_name,
    _validate_shell_and_items,
    audit_unclaimed_continuous_list_candidates,
    clean_analysis_output,
    clean_cross_section_chain_probe,
    clean_structuring_output,
    derive_candidate_decisions_from_anchors,
    discard_relation_components_outside_candidates,
    limit_additive_component_density,
    merge_concept_collections,
    namespace_structuring_component_ids,
    normalize_stock_holdings_summary,
)

from .coverage import (
    COVERAGE_REPLACEABLE_TYPES,
    COVERAGE_SCHEMA_VERSION,
    _coverage_anchor_scope,
    _excerpt_positions_in_scope,
    _resolve_structuring_coverage,
    apply_coverage_completion_output,
    coverage_completion_targets,
)

from .repair import (
    DEFAULT_TERM_SYNONYMS,
    EXTERNAL_CITATION_PATTERNS,
    TERM_SYNONYMS_FILENAME,
    _DISCLAIMER_BOLD_LINE_RE,
    _DISCLAIMER_SECTION_TITLE,
    _FULLWIDTH_TRANS,
    _GLOSS_PAREN_RE,
    _H2_LINE_RE,
    _H2_NUMBERED_RE,
    _H2_NUMBER_PREFIX_RE,
    _LATIN_MULTIWORD_RE,
    _LATIN_ORG_RE,
    _QUOTED_AFTER_MARK_RE,
    _QUOTE_MARK_STRONG_RE,
    _QUOTE_MARK_WINDOW_RE,
    _QUOTE_PATTERNS,
    _RATIO_RE,
    _SIGNIFICANT_LATIN_RE,
    _SIGNIFICANT_SUFFIXES,
    _TERM_NUMBER_RE,
    _TERM_TOKEN_RE,
    _UNIT_NUMBER_RE,
    _YEAR_RE,
    _bound_term,
    _collect_fallback_texts,
    _extract_json,
    _extract_markdown_body,
    _is_significant_term,
    _json_loads_with_single_quote_repair,
    _normalize_number_text,
    _normalize_numeric_text,
    _repair_invalid_single_quote_escape,
    _repair_unescaped_double_quotes,
    _scan_external_citations,
    _scan_numeric_claims,
    _scan_quotes,
    _scan_term_binding,
    _scan_unsupported_facts,
    _sentence_context,
    _synonym_lookup,
    article_fingerprint,
    check_disclaimer_section_malformed,
    load_term_synonyms,
    normalize_disclaimer_section,
    scan_term_binding_mismatch,
)

__all__ = [
    "ALL_COMPONENT_TYPES",
    "ARTICLE_ANCHOR_SCHEMA_VERSION",
    "Any",
    "COMPONENT_REQUIRED_FIELDS",
    "COVERAGE_REPLACEABLE_TYPES",
    "COVERAGE_SCHEMA_VERSION",
    "DEFAULT_TERM_SYNONYMS",
    "EVIDENCE_CHECK_STATUSES",
    "EXCLUSIVE_COMPONENT_TYPES",
    "EXTERNAL_CITATION_PATTERNS",
    "GENERIC_RELATION_TYPES",
    "INLINE_QUOTE_SCHEMA_VERSION",
    "LEGAL_SOURCE_REF_KINDS",
    "NINE_COMPONENT_TYPES",
    "Path",
    "RELATION_COMPONENT_TYPES",
    "SCHEMA_VERSION",
    "SHELL_REQUIRED_FIELDS",
    "STOCK_SUMMARY_MISSING_DEFAULT",
    "STOCK_SUMMARY_POSITION_HELD",
    "STOCK_SUMMARY_POSITION_RECOMMENDATION",
    "STOCK_SUMMARY_POSITION_UNKNOWN",
    "TERM_SYNONYMS_FILENAME",
    "_COMPONENT_SHELL_KEYS",
    "_CONCEPT_SIGNAL_RE",
    "_Ctx",
    "_DISCLAIMER_BOLD_LINE_RE",
    "_DISCLAIMER_SECTION_TITLE",
    "_EVIDENCE_SIGNAL_RE",
    "_EVIDENCE_WEAK_SIGNAL_RE",
    "_FULLWIDTH_TRANS",
    "_GLOSS_PAREN_RE",
    "_H2_LINE_RE",
    "_H2_NUMBERED_RE",
    "_H2_NUMBER_PREFIX_RE",
    "_HEADING_NUMBER_PREFIX_RE",
    "_LATIN_MULTIWORD_RE",
    "_LATIN_ORG_RE",
    "_LEADING_ENUM_RE",
    "_MARKDOWN_HEADING_RE",
    "_MARKDOWN_LIST_ITEM_RE",
    "_MD_EMPHASIS_RE",
    "_MD_INLINE_CODE_RE",
    "_QUOTED_AFTER_MARK_RE",
    "_QUOTE_MARK_STRONG_RE",
    "_QUOTE_MARK_WINDOW_RE",
    "_QUOTE_PATTERNS",
    "_QUOTE_SIGNAL_RE",
    "_RATIO_RE",
    "_RELATION_DOWNGRADE_REASONS",
    "_RELATION_DOWNGRADE_TARGETS",
    "_RELATION_SIGNAL_RE",
    "_SIGNIFICANT_LATIN_RE",
    "_SIGNIFICANT_SUFFIXES",
    "_STOCK_SUMMARY_ACCOUNT_PERFORMANCE_RE",
    "_STOCK_SUMMARY_ACTION_NON_NAME_RE",
    "_STOCK_SUMMARY_BOLD_TOKEN_RE",
    "_STOCK_SUMMARY_DIRECT_ACTION_RE",
    "_STOCK_SUMMARY_DIRECT_NAME_RE",
    "_STOCK_SUMMARY_EXPLICIT_STATUS_RE",
    "_STOCK_SUMMARY_GENERIC_TOKEN_RE",
    "_STOCK_SUMMARY_NON_ASSET_TOKEN_RE",
    "_TERM_DEFINITION_SIGNAL_RE",
    "_TERM_NUMBER_RE",
    "_TERM_TOKEN_RE",
    "_TIMELINE_HISTORICAL_MARKER_PATTERN",
    "_TIMELINE_HISTORICAL_MARKER_RE",
    "_TIMELINE_TIME_RE",
    "_UNIT_NUMBER_RE",
    "_YEAR_RE",
    "_annotate_model_keep_text",
    "_apply_mechanical_candidate_coverage",
    "_attempt_relation_downgrade",
    "_audit_2b_candidate_decisions",
    "_audit_uncovered_relation_candidates",
    "_bound_term",
    "_canonical_anchor_at",
    "_clean_candidate_decisions",
    "_clean_card_item_texts",
    "_clean_card_text",
    "_clean_component",
    "_clean_inline_quote_candidate_ids",
    "_clean_inline_quotes",
    "_clean_placement_top",
    "_clean_sections",
    "_collect_fallback_texts",
    "_component_ids_with_children",
    "_concept_item_locator_quotes",
    "_count_independent_timeline_markers",
    "_coverage_anchor_scope",
    "_derive_attribute_matrix_columns",
    "_downgrade_target_items_valid",
    "_excerpt_positions_in_scope",
    "_explicit_stock_summary_items",
    "_extend_excerpt_to_unique",
    "_extract_json",
    "_extract_markdown_body",
    "_extract_parallel_field_labels",
    "_fill_missing_fallback_from_candidate_anchor",
    "_fill_stock_summary_defaults",
    "_find_matching_headings",
    "_flatten_third_level",
    "_fuzzy_locate_in_scope",
    "_heading_from_anchor",
    "_insight_heading_fallback_anchor",
    "_is_exclusive_type_not_allowed",
    "_is_filled",
    "_is_significant_term",
    "_json_loads_with_single_quote_repair",
    "_map_relation_items",
    "_normalize_attribute_matrix_attributes",
    "_normalize_attribute_matrix_columns",
    "_normalize_heading_for_anchor",
    "_normalize_number_text",
    "_normalize_numeric_text",
    "_quote_section_key",
    "_rebuild_markdown",
    "_record_structuring_discard_diagnostic",
    "_relation_downgrade_targets",
    "_relation_item_title_content",
    "_repair_invalid_single_quote_escape",
    "_repair_unescaped_double_quotes",
    "_resolve_structuring_coverage",
    "_sanitize_column_key",
    "_scan_external_citations",
    "_scan_numeric_claims",
    "_scan_quotes",
    "_scan_term_binding",
    "_scan_unsupported_facts",
    "_sentence_context",
    "_snap_to_text_boundary",
    "_stock_summary_explicit_item",
    "_stock_summary_position_status",
    "_synonym_lookup",
    "_usable_stock_summary_name",
    "_validate_shell_and_items",
    "annotations",
    "apply_coverage_completion_output",
    "article_fingerprint",
    "audit_unclaimed_continuous_list_candidates",
    "build_article_heading_index",
    "check_disclaimer_section_malformed",
    "clean_analysis_output",
    "clean_cross_section_chain_probe",
    "clean_structuring_output",
    "coalesce_overlapping_relation_candidates",
    "coverage_completion_targets",
    "derive_candidate_decisions_from_anchors",
    "discard_relation_components_outside_candidates",
    "extract_semantic_candidates",
    "extract_structuring_candidates",
    "json",
    "limit_additive_component_density",
    "load_term_synonyms",
    "merge_concept_collections",
    "namespace_structuring_component_ids",
    "normalize_disclaimer_section",
    "normalize_stock_holdings_summary",
    "re",
    "resolve_article_anchor",
    "scan_term_binding_mismatch",
]

# 聚合层：子模块名仅作内部载体，不对外暴露，保证 dir() 顶层名集合与拆分前一致。
globals().pop("anchoring", None)
globals().pop("cleaning", None)
globals().pop("coverage", None)
globals().pop("repair", None)
