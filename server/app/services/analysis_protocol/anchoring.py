"""候选提取 + 锚定（analysis_protocol 子模块）。

职责：
- 连续列表 / 段落关系候选机械提取（extract_structuring_candidates /
  coalesce_overlapping_relation_candidates）；
- 概念/证据/金句语义候选提取（extract_semantic_candidates）；
- 自然标题目录解析与文章锚点校验/规范化（build_article_heading_index /
  resolve_article_anchor 及 _canonical_anchor_at 等私有 helper）。

对外 I/O 契约与拆分前 analysis_protocol.py 完全一致；文章指纹依赖 .repair.article_fingerprint。
见 docs/development-standards.md §3 文件组织标准。
"""
from __future__ import annotations

import re
from typing import Any

from .repair import article_fingerprint

ARTICLE_ANCHOR_SCHEMA_VERSION = "article-anchor-v1"

_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)

_MARKDOWN_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+).+?\s*$")

_RELATION_SIGNAL_RE = re.compile(
    r"(?:因此|所以|导致|造成|原因|机制|结果|先(?:是|要)|随后|接着|最后|第一(?:步|层|阶段)|第二(?:步|层|阶段)|"
    r"一方面|另一方面|相比|对比|差异|共同|分别|各自|同时|并行|层级|流程|步骤)"
)

# C8：人物/数字信号——把“散落在普通段落里的人名/数字”也提出候选，交 2B 判定
# role_relation / attribute_matrix（不能只靠列表和关系信号词）。
_PEOPLE_SIGNAL_RE = re.compile(r"[\u4e00-\u9fa5]{2,4}(?:指出|认为|表示|强调|宣布|提出|声称|主张|判断)")
_NUMBER_SIGNAL_RE = re.compile(
    r"\d+(?:\.\d+)?(?:万亿|亿|万|千|百)?(?:人|名|元|美元|欧元|吨|公里|千米|米|年|岁|%|％|倍|架|艘|辆|枚|个|次|天|小时)"
)

_CONCEPT_SIGNAL_RE = re.compile(r"(?:所谓|称为|叫做|是指|意味着|可以理解为|定义为)")

# 代码词、中文名（英文缩写）和明确的技术名词，常已在同句完成局部解释；把它们作为
# 2C 的概念候选信号，最终是否入概念集仍由模型根据原句裁决。不能把任意加粗小标题
# 当概念，否则“核心驱动力”“验证与变现”这类章节标签会污染词典。

_TERM_DEFINITION_SIGNAL_RE = re.compile(
    r"(?:`[^`\n]{1,48}`|[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z ]{1,24}（[A-Za-z][A-Za-z0-9 _-]{0,24}）|\*\*(?:[A-Za-z][^*\n]{0,46}|[^*\n]{1,30}(?:函数|模型|机制|向量|网络|算法|架构|协议|掩码|注意力|矩阵|归一化))\*\*)"
)

_EVIDENCE_SIGNAL_RE = re.compile(r"(?:待核验|需核验|存疑|不确定|尚未证实|有待验证|可能存在|需要(?:进一步)?(?:核验|验证|确认)|据(?:称|说|报道)|预计|或许|未必|争议|口径)")

_EVIDENCE_WEAK_SIGNAL_RE = re.compile(r"(?:\d[\d\s,，]*(?:\.\d+)?\s*(?:%|％|万|亿|倍|年|月|日|套|元|人)|[“\"].{4,80}[”\"])")

_QUOTE_SIGNAL_RE = re.compile(r"(?:核心|关键|本质|不是.+而是|意味着|真正|根本)")

# 2A 机械扫描：明确的历史定位词。同一连续列表候选内至少命中两个独立时间标记时，
# 向 2B 提示 "timeline"；代码不直接生成时间线组件。
# 一条完整的“20世纪60年代”必须只算一个标记，不能被“世纪”“年代”拆成两个。

_TIMELINE_HISTORICAL_MARKER_PATTERN = (
    r"(?<!\d)(?:19|20)\d{2}(?:年|年代)?(?!\d)|"
    r"(?:\d{1,2}|[一二三四五六七八九十]+)世纪(?:\d{1,2}年代)?|"
    r"\d{1,2}年代|近\s*\d+[余]?年|二战之?后|战後|战后"
)

_TIMELINE_HISTORICAL_MARKER_RE = re.compile(_TIMELINE_HISTORICAL_MARKER_PATTERN)

# timeline 硬条件（方案 v2 §3.1）：≥2 个节点的 time_or_stage 能被日期/年份正则解析，
# 否则沿降级链下落。只识别明确的年份/日期/世纪/年代/历史定位词形态，不猜语义。

_TIMELINE_TIME_RE = re.compile(
    r"\d{1,2}\s*月|\d{1,2}\s*日|公元前|" + _TIMELINE_HISTORICAL_MARKER_PATTERN
)

def _count_independent_timeline_markers(excerpt: str) -> int:
    """统计 excerpt 中独立的时间标记数量，用于 2A 给 2B 的 timeline signal。

    独立指标：去重后的不重复匹配文本。仅当至少两个不同时间表达（如
    “近200年”与“二战之后”）同时出现时，才提示 timeline，避免单个时间词误报。
    """
    if not excerpt:
        return 0
    matches = set()
    for match in _TIMELINE_HISTORICAL_MARKER_RE.finditer(excerpt):
        text = match.group(0).strip()
        if text:
            matches.add(text)
    return len(matches)

# 写作 pass 的自然标题可能有「一、」「（一）」「1.」「IV.」等编号，模型给出的
# nearby_heading 有时会省略它们。标题只是缩小 quote 搜索范围的辅助，不能因此否定
# 一个在全文中本来唯一的逐字 quote。

_HEADING_NUMBER_PREFIX_RE = re.compile(
    r"^\s*(?:第\s*[一二三四五六七八九十百千万零〇两0-9]+\s*[章节部分]\s*|"
    r"[（(]\s*(?:[一二三四五六七八九十百千万零〇两]+|\d+|[IVXLCDM]+)\s*[）)]\s*|"
    r"(?:[一二三四五六七八九十百千万零〇两]+|\d+|[IVXLCDM]+)\s*[、.．。)]\s*)",
    re.IGNORECASE,
)

def extract_structuring_candidates(markdown: str) -> list[dict[str, Any]]:
    """机械找出可替换的连续关系候选，绝不判断其组件类型。

    第一类是标题下两项以上的连续 Markdown 列表；第二类是带明显关系信号的连续段落块。
    代码只提供精确范围和信号，是否真正构成因果/步骤/并列/对照仍交给 2B 语义裁决。
    """
    text = markdown or ""
    lines = text.splitlines(keepends=True)
    candidates: list[dict[str, Any]] = []
    current_heading: dict[str, Any] | None = None
    offset = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.rstrip("\r\n")
        heading = _MARKDOWN_HEADING_RE.match(stripped)
        if heading:
            current_heading = {
                "title": heading.group(2).strip().rstrip("#").strip(),
                "start_offset": offset,
            }
            offset += len(line)
            index += 1
            continue
        if not current_heading or not _MARKDOWN_LIST_ITEM_RE.match(stripped):
            offset += len(line)
            index += 1
            continue
        list_start = offset
        list_lines: list[str] = []
        cursor = index
        cursor_offset = offset
        # 列表中允许空行，直到出现非列表正文或下一个标题为止。
        pending_blank: list[str] = []
        while cursor < len(lines):
            candidate_line = lines[cursor]
            candidate_stripped = candidate_line.rstrip("\r\n")
            if _MARKDOWN_LIST_ITEM_RE.match(candidate_stripped):
                list_lines.extend(pending_blank)
                pending_blank = []
                list_lines.append(candidate_line)
                cursor_offset += len(candidate_line)
                cursor += 1
                continue
            if not candidate_stripped.strip():
                pending_blank.append(candidate_line)
                cursor_offset += len(candidate_line)
                cursor += 1
                continue
            break
        item_count = sum(1 for list_line in list_lines if _MARKDOWN_LIST_ITEM_RE.match(list_line.rstrip("\r\n")))
        if item_count >= 2:
            candidate_id = f"candidate_{len(candidates) + 1:02d}"
            excerpt = text[list_start:cursor_offset].strip()
            signals = ["list"]
            if _count_independent_timeline_markers(excerpt) >= 2:
                signals.append("timeline")
            candidates.append({
                "candidate_id": candidate_id,
                "heading": current_heading["title"],
                "start_offset": list_start,
                "end_offset": cursor_offset,
                "excerpt": excerpt,
                "item_count": item_count,
                "kind": "continuous_list",
                "signals": signals,
            })
        consumed = cursor - index
        if consumed:
            offset = cursor_offset
            index = cursor
        else:  # 防御：理论上不会发生，避免异常输入卡住。
            offset += len(line)
            index += 1
    # 不在列表里的段落块也可能是作者写成自然段的对照、递进或因果。仅在同时具备
    # 标题、至少两段连续正文和关系信号时入候选，避免把整篇普通叙述交给模型重判。
    headings = build_article_heading_index(text)
    occupied = [(int(c["start_offset"]), int(c["end_offset"])) for c in candidates]
    # 先处理最内层标题，避免 H1/H2 的大范围把子章节候选抢占为“整篇标题”下的块。
    for heading in sorted(headings, key=lambda item: (int(item["section_end"]) - int(item["content_start"]), -int(item["level"]))):
        body_start, body_end = int(heading["content_start"]), int(heading["section_end"])
        body = text[body_start:body_end]
        # 明确按空行分段；不能用“按行贪婪”的正则，否则标题、列表与相邻段会被意外拼成
        # 一个大候选。子标题仍在父章节 body 中，因此稍后还会检查中间是否夹有 # 标题。
        blocks = list(re.finditer(r"(?:^|\n{2,})(.*?)(?=\n{2,}|\Z)", body, re.DOTALL))
        normal: list[tuple[int, int, str]] = []
        for block in blocks:
            raw_source = block.group(1)
            raw = raw_source.strip()
            if (not raw or raw.startswith("#") or any(_MARKDOWN_HEADING_RE.match(line) for line in raw.splitlines())
                    or all(_MARKDOWN_LIST_ITEM_RE.match(line) for line in raw.splitlines() if line.strip())):
                continue
            left_trim = len(raw_source) - len(raw_source.lstrip())
            start = body_start + block.start(1) + left_trim
            end = start + len(raw)
            if any(start < prev_end and prev_start < end for prev_start, prev_end in occupied):
                continue
            normal.append((start, end, raw))
        for pos in range(len(normal) - 1):
            start, first_end, _first = normal[pos]
            next_start, end, _second = normal[pos + 1]
            if "#" in text[first_end:next_start]:
                continue  # 不跨子标题拼关系块
            excerpt = text[start:end].strip()
            rel_sigs = sorted(set(_RELATION_SIGNAL_RE.findall(excerpt)))[:6]
            has_people = len(set(_PEOPLE_SIGNAL_RE.findall(excerpt))) >= 2
            has_numbers = len(_NUMBER_SIGNAL_RE.findall(excerpt)) >= 2
            if len(excerpt) < 24 or not (rel_sigs or has_people or has_numbers):
                continue
            candidate_id = f"candidate_{len(candidates) + 1:02d}"
            signals = rel_sigs
            if has_people:
                signals.append("people")
            if has_numbers:
                signals.append("numbers")
            candidates.append({
                "candidate_id": candidate_id,
                "heading": str(heading["title"]),
                "start_offset": start,
                "end_offset": end,
                "excerpt": excerpt,
                "item_count": 0,
                "kind": "paragraph_relation",
                "signals": signals,
            })
            occupied.append((start, end))
        # C8：单段也可能散落多个人物/多个数字（没有关系信号词），单独提出候选交 2B
        for _start, _end, _raw in normal:
            excerpt = _raw.strip()
            has_people = len(set(_PEOPLE_SIGNAL_RE.findall(excerpt))) >= 2
            has_numbers = len(_NUMBER_SIGNAL_RE.findall(excerpt)) >= 2
            if len(excerpt) < 24 or not (has_people or has_numbers):
                continue
            if any(_start < e and s < _end for s, e in occupied):
                continue
            candidate_id = f"candidate_{len(candidates) + 1:02d}"
            signals = []
            if has_people:
                signals.append("people")
            if has_numbers:
                signals.append("numbers")
            candidates.append({
                "candidate_id": candidate_id,
                "heading": str(heading["title"]),
                "start_offset": _start,
                "end_offset": _end,
                "excerpt": excerpt,
                "item_count": 0,
                "kind": "paragraph_relation",
                "signals": signals,
            })
            occupied.append((_start, _end))
    # 段落候选由相邻两段机械拼出，滑动窗口天然会在中间段重叠。例如“战略选择”段的
    # 最后一句是“判断失误”，下一候选恰好从这句接到“危机爆发”。若仍把它们分别交给
    # 2B，模型即使识别出完整因果，也只能把 anchor 落到相邻候选外，清洗器只能拒绝。
    # 因此同一标题下真正重叠的 paragraph_relation 合成一个连续候选窗；它不是新的语义
    # 判断，只是把原本已重叠的原文范围收成一块，方便模型在一张卡内表达完整关系。
    return coalesce_overlapping_relation_candidates(candidates, text)

def coalesce_overlapping_relation_candidates(
    candidates: list[dict[str, Any]], markdown: str,
) -> list[dict[str, Any]]:
    """合并同标题、范围相交的段落关系候选，保留第一个 candidate_id。

    不合并仅仅相邻的段落，避免把同一章节的两个独立话题误拼。若一个合成窗完整包住
    内部列表候选，则该列表随外层窗一并交给 2B：否则外层因果卡和内部时间线/并列卡会
    同时申请同一段 coverage，最后只能取消外层卡的正文替换。member_candidate_ids 只供
    审计/Prompt 说明，模型仍只需对合并后的一个 candidate_id 作一次决定。
    """
    text = markdown or ""
    groups: list[list[dict[str, Any]]] = []
    relation_candidates = sorted(
        (item for item in candidates if isinstance(item, dict) and item.get("kind") == "paragraph_relation"),
        key=lambda item: (str(item.get("heading") or ""), int(item.get("start_offset") or 0), int(item.get("end_offset") or 0)),
    )
    for candidate in relation_candidates:
        start, end = candidate.get("start_offset"), candidate.get("end_offset")
        if not isinstance(start, int) or not isinstance(end, int) or start >= end:
            continue
        if groups:
            previous = groups[-1]
            previous_end = max(int(item["end_offset"]) for item in previous)
            if str(previous[0].get("heading") or "") == str(candidate.get("heading") or "") and start < previous_end:
                previous.append(candidate)
                continue
        groups.append([candidate])

    replacement_by_id: dict[str, dict[str, Any]] = {}
    consumed_ids: set[str] = set()
    for group in groups:
        if len(group) == 1:
            continue
        first = min(group, key=lambda item: (int(item["start_offset"]), str(item.get("candidate_id") or "")))
        start = min(int(item["start_offset"]) for item in group)
        end = max(int(item["end_offset"]) for item in group)
        merged = dict(first)
        merged["start_offset"] = start
        merged["end_offset"] = end
        merged["excerpt"] = text[start:end].strip()
        merged["signals"] = sorted({
            str(signal) for item in group for signal in (item.get("signals") or []) if str(signal)
        })[:8]
        # 外层窗口完全覆盖的列表/子候选是同一条叙事的细节，不能再另起一张顶层卡。
        # 使用闭区间判断，边界正好相同也归外层；跨出窗口的候选仍各自保留。
        enclosed = [
            item for item in candidates
            if isinstance(item, dict)
            and isinstance(item.get("start_offset"), int)
            and isinstance(item.get("end_offset"), int)
            and start <= int(item["start_offset"])
            and int(item["end_offset"]) <= end
        ]
        merged["member_candidate_ids"] = [str(item.get("candidate_id") or "") for item in enclosed]
        replacement_by_id[str(first.get("candidate_id") or "")] = merged
        consumed_ids.update(
            str(item.get("candidate_id") or "") for item in enclosed if item is not first
        )

    result: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "") if isinstance(candidate, dict) else ""
        if candidate_id in consumed_ids:
            continue
        result.append(replacement_by_id.get(candidate_id, candidate))
    return result

def extract_semantic_candidates(markdown: str, *, limit: int = 36) -> list[dict[str, Any]]:
    """从正文抽取概念、证据和金句的短语义候选，供 2C 小批量阅读。

    这不是最终判定：信号词只用于缩小输入，避免 2C 再读取整篇文章。候选保持原文句子
    与精确偏移，概念/证据/金句均为附加型结构，永远不生成正文替换范围。
    """
    text = markdown or ""
    headings = build_article_heading_index(text)
    result: list[dict[str, Any]] = []
    seen: set[tuple[int, int, str]] = set()
    for match in re.finditer(r"(?m)^([^#\n][^\n]*)$", text):
        raw_line = match.group(1)
        line = raw_line.strip()
        if not line or line.startswith((">", "```")):
            continue
        line_start = match.start(1) + (len(raw_line) - len(raw_line.lstrip()))
        # 列表项经常承载“待核验清单”与概念定义：去掉符号只为了让信号词/分句更可靠，
        # 但回传给模型的 excerpt、偏移和锚点仍保留原始 `- ` / `1. `，保证可逐字定位。
        list_prefix = re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", line)
        analysis_line = line[list_prefix.end():] if list_prefix else line
        if not analysis_line:
            continue
        analysis_start = line_start + (list_prefix.end() if list_prefix else 0)
        # 只取句子，避免把整段长文塞进 2C；中文句读保留在摘录内，方便后续逐字定位。
        cursor = 0
        for sentence_match in re.finditer(r"[^。！？；\n]+[。！？；]?", analysis_line):
            sentence = sentence_match.group(0).strip()
            if len(sentence) < 12:
                continue
            kinds: list[str] = []
            if _CONCEPT_SIGNAL_RE.search(sentence) or _TERM_DEFINITION_SIGNAL_RE.search(sentence):
                kinds.append("concept")
            evidence_strong = bool(_EVIDENCE_SIGNAL_RE.search(sentence))
            evidence_weak = bool(_EVIDENCE_WEAK_SIGNAL_RE.search(sentence))
            if evidence_strong or evidence_weak:
                kinds.append("evidence")
            if not list_prefix and _QUOTE_SIGNAL_RE.search(sentence) and len(sentence) <= 120:
                kinds.append("quote")
            # C8：人物信号（人名+表述动词）——交 2C 识别“关键人物”语义组件
            if _PEOPLE_SIGNAL_RE.search(sentence):
                kinds.append("people")
            if not kinds:
                continue
            sentence_start = analysis_start + sentence_match.start() + (len(sentence_match.group(0)) - len(sentence_match.group(0).lstrip()))
            sentence_end = sentence_start + len(sentence)
            # 第一条句子要把列表符号一并放入逐字摘录；后续句子并不包含它。
            start = line_start if list_prefix and sentence_match.start() == 0 else sentence_start
            end = sentence_end
            original_excerpt = text[start:end]
            key = (start, end, ",".join(kinds))
            if key in seen:
                continue
            nearby = next((h["title"] for h in reversed(headings) if h["content_start"] <= start < h["section_end"]), "")
            result.append({
                "candidate_id": f"semantic_{len(result) + 1:02d}",
                "kinds": kinds,
                "heading": nearby,
                "start_offset": start,
                "end_offset": end,
                "excerpt": original_excerpt,
                "analysis_excerpt": sentence,
                # 强信号优先，数字/引语只是防漏索引，额度不够时先让给明确概念和存疑表达。
                "priority": (3 if "concept" in kinds else 0) + (2 if evidence_strong else 0) + (1 if "quote" in kinds else 0) + (1 if "people" in kinds else 0),
            })
            seen.add(key)
    result.sort(key=lambda item: (-int(item["priority"]), int(item["start_offset"])))
    result = result[:limit]
    for index, item in enumerate(result, start=1):
        item["candidate_id"] = f"semantic_{index:02d}"
        item.pop("priority", None)
    return result

def build_article_heading_index(markdown: str) -> list[dict[str, Any]]:
    """把自然 Markdown 标题解析成可定位的目录，不生成也不依赖预定义 section_id。"""
    text = markdown or ""
    matches = list(_MARKDOWN_HEADING_RE.finditer(text))
    entries: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    occurrence_by_path: dict[tuple[str, ...], int] = {}
    for index, match in enumerate(matches):
        level = len(match.group(1))
        title = match.group(2).strip().rstrip("#").strip()
        while stack and int(stack[-1]["level"]) >= level:
            stack.pop()
        path = [str(item["title"]) for item in stack] + [title]
        key = tuple(path)
        occurrence_by_path[key] = occurrence_by_path.get(key, 0) + 1
        # 到下一条同级或更高级标题为止；子标题仍属于本章节范围。
        end_offset = len(text)
        for later in matches[index + 1:]:
            if len(later.group(1)) <= level:
                end_offset = later.start()
                break
        entry = {
            "level": level,
            "title": title,
            "heading_path": path,
            "heading_occurrence": occurrence_by_path[key],
            "section_start": match.start(),
            "content_start": match.end(),
            "section_end": end_offset,
        }
        entries.append(entry)
        stack.append(entry)
    return entries

def _normalize_heading_for_anchor(title: str) -> str:
    """用于 nearby_heading 的宽松比较；不改变保存到文章锚点中的原始标题。"""
    normalized = _HEADING_NUMBER_PREFIX_RE.sub("", str(title or "").strip())
    return re.sub(r"\s+", "", normalized).casefold()

def _find_matching_headings(headings: list[dict[str, Any]], nearby_heading: str) -> list[dict[str, Any]]:
    """标题编号、空格有差异也可作为 quote 的辅助范围。"""
    wanted = _normalize_heading_for_anchor(nearby_heading)
    if not wanted:
        return []
    return [
        heading for heading in headings
        if (actual := _normalize_heading_for_anchor(str(heading["title"])))
        and (actual == wanted or actual in wanted or wanted in actual)
    ]

def _canonical_anchor_at(article_markdown: str, position: int, excerpt: str, *, resolution: str | None = None) -> dict[str, Any] | None:
    """把文章内一个确定位置转为保存用的自然标题/偏移量锚点。"""
    containing = [
        heading for heading in build_article_heading_index(article_markdown)
        if heading["content_start"] <= position < heading["section_end"]
    ]
    if not containing:
        return None
    heading = max(containing, key=lambda item: item["level"])
    anchor: dict[str, Any] = {
        "schema_version": ARTICLE_ANCHOR_SCHEMA_VERSION,
        "article_sha256": article_fingerprint(article_markdown),
        "heading_path": heading["heading_path"],
        "nearby_heading": heading["heading_path"][-1],  # 规范化后保留分组用的标题（heading_path 最后一项）
        "heading_occurrence": heading["heading_occurrence"],
        "start_offset": position,
        "end_offset": position + len(excerpt),
        "excerpt": excerpt,
    }
    if resolution:
        anchor["resolution"] = resolution
    return anchor

def _snap_to_text_boundary(article_markdown: str, position: int, max_shift: int = 14) -> int:
    """把位置向前吸附到最近的自然边界（行首或句末标点后），避免摘录从词中间截断。

    模糊匹配的滑动窗口起点是机械步进的，可能落在 `**主张**：` 中间，截出 `张**：…`
    这类半截摘录。向前小幅回溯到最近的换行/句读处，让摘录读起来是完整的一句。
    """
    text = article_markdown
    lower = max(0, position - max_shift)
    for i in range(position, lower - 1, -1):
        if i == 0 or text[i - 1] in "\n。！？；：":
            return i
    return position

def _fuzzy_locate_in_scope(
    article_markdown: str, quote: str, scope_start: int, scope_end: int,
    threshold: float = 0.72,
) -> tuple[int, str, float] | None:
    """在指定章节范围内滑动窗口找与 quote 最相似的原文片段（模型改写摘录时的兜底）。

    只在 nearby_heading 命中的章节内找，不做全文模糊匹配——把范围限定在作者本来
    就指明的那一节，挂错风险极低。相似度低于 threshold 一律放弃（宁可丢弃不猜）。
    返回 (起点, 文章中的真实片段, 相似度)；找不到返回 None。
    """
    from difflib import SequenceMatcher

    span = article_markdown[scope_start:scope_end]
    qlen = len(quote)
    if qlen < 8 or len(span) < qlen:  # 太短的 quote 模糊匹配没有意义
        return None
    best: tuple[int, str, float] | None = None
    step = max(1, qlen // 4)
    for offset in range(0, len(span) - qlen + 1, step):
        window = span[offset:offset + qlen]
        ratio = SequenceMatcher(None, quote, window).ratio()
        if ratio >= threshold and (best is None or ratio > best[2]):
            best = (scope_start + offset, window, ratio)
    if best is None:
        return None
    # 起点吸附到自然边界后重新取等长片段，避免截出 `张**：…` 这类半截摘录
    pos, window, ratio = best
    snapped = _snap_to_text_boundary(article_markdown, pos)
    if snapped != pos:
        window = article_markdown[snapped:snapped + len(window)]
        pos = snapped
    return (pos, window, ratio)

def _extend_excerpt_to_unique(
    article_markdown: str, position: int, base_quote: str, max_len: int = 240
) -> str | None:
    """从 position 处的 base_quote 起，向后逐字延长成连续原文，返回全文唯一的最短摘录。

    机械环节：唯一性判定不交给模型估计，由代码用字符串搜索确定。base_quote 在 position
    处逐字命中（调用方保证），这里把 article[position:position+n] 逐步加长，直到该连续片段
    在全文只出现一次；延长到 max_len 或文章末尾仍不唯一则返回 None（不猜位置，交回丢弃）。
    """
    text = article_markdown
    limit = min(len(text) - position, max_len)
    n = max(len(base_quote), 1)
    while n <= limit:
        excerpt = text[position:position + n]
        if text.count(excerpt) == 1:
            return excerpt
        n += 4  # 每轮多纳入几字，逐步扩到唯一
    return None

def _insight_heading_fallback_anchor(article_markdown: str, nearby_heading: str) -> dict[str, Any] | None:
    """强调卡无法逐字定位时，保守挂到指定标题的正文开头；再不行挂文章末尾。"""
    headings = build_article_heading_index(article_markdown)
    matched = _find_matching_headings(headings, nearby_heading)
    target = matched[0] if matched else (headings[-1] if headings else None)
    if target:
        start = int(target["content_start"])
        end = min(int(target["section_end"]), start + 80)
    elif article_markdown:
        start = max(0, len(article_markdown) - 1)
        end = len(article_markdown)
    else:
        return None
    excerpt = article_markdown[start:end] or " "
    if target:
        return {
            "schema_version": ARTICLE_ANCHOR_SCHEMA_VERSION,
            "article_sha256": article_fingerprint(article_markdown),
            "heading_path": target["heading_path"],
            "nearby_heading": target["heading_path"][-1] if target["heading_path"] else "",  # 规范化后保留分组用的标题
            "heading_occurrence": target["heading_occurrence"],
            "start_offset": start,
            "end_offset": end,
            "excerpt": excerpt,
            "resolution": "nearby_heading_fallback",
        }
    return {
        "schema_version": ARTICLE_ANCHOR_SCHEMA_VERSION,
        "article_sha256": article_fingerprint(article_markdown),
        "heading_path": [],
        "nearby_heading": "",
        "heading_occurrence": 0,
        "start_offset": start,
        "end_offset": end,
        "excerpt": excerpt,
        "resolution": "article_end_fallback",
    }

def resolve_article_anchor(markdown: str, anchor: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化结构化 pass 给出的文章锚点。

    契约 = 标题路径 + 同路径第几次出现 + 正文位置 + 附近原文摘录 + 文章指纹。位置和摘录
    共同防止同名标题或标题微调时把组件贴错；不能可靠定位就拒绝该组件，但绝不改写文章。
    """
    text = markdown or ""
    if not isinstance(anchor, dict):
        return {"ok": False, "reason": "article_anchor_missing"}
    path = anchor.get("heading_path")
    if not isinstance(path, list) or not path or not all(isinstance(part, str) and part.strip() for part in path):
        return {"ok": False, "reason": "article_anchor_bad_heading_path"}
    occurrence = anchor.get("heading_occurrence", 1)
    if not isinstance(occurrence, int) or occurrence < 1:
        return {"ok": False, "reason": "article_anchor_bad_heading_occurrence"}
    candidates = [entry for entry in build_article_heading_index(text)
                  if entry["heading_path"] == path and entry["heading_occurrence"] == occurrence]
    if len(candidates) != 1:
        return {"ok": False, "reason": "article_anchor_heading_not_found"}
    entry = candidates[0]
    start = anchor.get("start_offset")
    end = anchor.get("end_offset")
    excerpt = str(anchor.get("excerpt") or "").strip()
    if not isinstance(start, int) or not isinstance(end, int) or start < entry["content_start"] or end <= start or end > entry["section_end"]:
        return {"ok": False, "reason": "article_anchor_bad_offsets"}
    if not excerpt or excerpt not in text[start:end]:
        return {"ok": False, "reason": "article_anchor_excerpt_mismatch"}
    supplied_fingerprint = str(anchor.get("article_sha256") or "")
    if supplied_fingerprint and supplied_fingerprint != article_fingerprint(text):
        return {"ok": False, "reason": "article_anchor_stale_article"}
    return {
        "ok": True,
        "anchor": {
            "schema_version": ARTICLE_ANCHOR_SCHEMA_VERSION,
            "article_sha256": article_fingerprint(text),
            "heading_path": path,
            "nearby_heading": path[-1],  # 规范化后保留分组用的标题（heading_path 最后一项）
            "heading_occurrence": occurrence,
            "start_offset": start,
            "end_offset": end,
            "excerpt": excerpt,
        },
    }
