"""JSON 修复 + 术语绑定 + 免责声明 + 指纹 + 事实保真机械扫描（analysis_protocol 子模块）。

职责：
- JSON 提取与窄范围容错（_extract_json / _json_loads_with_single_quote_repair 等）；
- 术语绑定核查（scan_term_binding_mismatch / load_term_synonyms 等）；
- 文末「存疑与需核验」章节校验与格式规范化（check_disclaimer_section_malformed /
  normalize_disclaimer_section）；
- 文章指纹 article_fingerprint；
- 内容核查/事实保真机械扫描（_scan_numeric_claims / _scan_quotes / _scan_unsupported_facts /
  _scan_external_citations / _scan_term_binding / _collect_fallback_texts / _sentence_context）。

对外 I/O 契约与拆分前 analysis_protocol.py 完全一致；本模块不依赖包内其它子模块。
见 docs/development-standards.md §3 文件组织标准。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# S2/C4①：写作要求第 9 条——「存疑与需核验」必须是全文最后一个带编号的 ## 章节

_DISCLAIMER_SECTION_TITLE = "存疑与需核验"

_H2_LINE_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)

_H2_NUMBER_PREFIX_RE = re.compile(r"^[\d一二三四五六七八九十]+[.、．]?\s*")

def check_disclaimer_section_malformed(article_markdown: str) -> str | None:
    """机械校验文末「存疑与需核验」章节是否合规（写作要求第 9 条）。

    要求：它必须是全文最后一个带编号的 `##` 章节，不得只用分隔线或粗体行代替
    （实例 #380：`---` + `**存疑与需核验**` + 编号列表，内容齐全但格式违规）。

    只做可观测性检测，**绝不改写正文**（改写属语义操作）。返回 None=合规；
    不合规返回原因后缀：not_last（存在但不在最后一个 ## 章节）/ missing（全文缺失）。
    """
    text = article_markdown or ""
    h2_titles: list[str] = []
    for m in _H2_LINE_RE.finditer(text):
        title = _H2_NUMBER_PREFIX_RE.sub("", m.group(1).strip()).strip()
        if title:
            h2_titles.append(title)
    has_marker = _DISCLAIMER_SECTION_TITLE in text
    if h2_titles and _DISCLAIMER_SECTION_TITLE in h2_titles[-1]:
        return None  # 合规：最后一个 ## 章节就是存疑与需核验
    return "not_last" if has_marker else "missing"

# 退化形态：分隔线（可选）+ 整行的粗体标题「**存疑与需核验**」。
# 只匹配"整行就是这个粗体标题"，避免误伤正文中提到该词的句子。

_DISCLAIMER_BOLD_LINE_RE = re.compile(
    r"^(?:[-*_]{3,}[ \t]*\n+)?[ \t]*\*\*[ \t]*" + _DISCLAIMER_SECTION_TITLE + r"[ \t]*\*\*[ \t]*$",
    re.MULTILINE,
)

_H2_NUMBERED_RE = re.compile(r"^##\s+(\d+)[.、．]", re.MULTILINE)

def normalize_disclaimer_section(article_markdown: str) -> tuple[str, bool]:
    """把退化成粗体行的「存疑与需核验」提升为合规的编号 ## 章节。

    这是**纯格式规范化，不是语义改写**：一个字都不增删，只把标记从
    `---` + `**存疑与需核验**` 换成 `## N. 存疑与需核验`，编号顺延正文里最后一个
    编号章节。依据 blueprint 总纲第 7 条——"格式是否合规"明确属代码职责。

    边界（刻意保守）：
    - 只处理 not_last 且退化形态能被确定性识别的情况；识别不出就原样返回，
      交给告警，绝不猜测；
    - **绝不为 missing 的文章凭空造章节**——内容不存在时代码造不出来，那是语义问题；
    - 不移动正文位置、不改动列表内容。

    返回 (新正文, 是否发生了修正)。
    """
    text = article_markdown or ""
    if check_disclaimer_section_malformed(text) != "not_last":
        return text, False
    match = _DISCLAIMER_BOLD_LINE_RE.search(text)
    if not match:
        return text, False
    numbers = [int(n) for n in _H2_NUMBERED_RE.findall(text)]
    heading = (
        f"## {max(numbers) + 1}. {_DISCLAIMER_SECTION_TITLE}" if numbers
        else f"## {_DISCLAIMER_SECTION_TITLE}"
    )
    return text[: match.start()] + heading + text[match.end():], True

def article_fingerprint(markdown: str) -> str:
    """文章内容指纹；结构化 pass 只可锚定它实际读到的那一版文章。"""
    import hashlib
    return hashlib.sha256((markdown or "").encode("utf-8")).hexdigest()

# 外部出处机械扫描（v1.1）：命中且出处实体不在视频输入文本中 → external_citation_suspected
# 1) 参考资料[n] / 参考文献[n]；2) 作者-et al.-年份论文式引用；3) 机构/项目 + 年份 + 论文/研究/报告

EXTERNAL_CITATION_PATTERNS = (
    re.compile(r"参考(?:资料|文献)\[\d+\]"),
    re.compile(r"([A-Z][A-Za-z]+)\s+et al\.?[,，]?\s*\(?\d{4}"),
    re.compile(
        r"([A-Za-z][A-Za-z0-9]{2,}|[一-鿿]{2,12}(?:大学|学院|研究院|研究所|实验室))"
        r"\s*(?:的)?\s*(?:19|20)\d{2}\s*年?(?:的|版)?(?:论文|研究|报告)"
    ),
)

# ---- 事实保真机械扫描（v1.3，input_text 提供时启用；只标记不改写）----
# 年份（19xx/20xx）

_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")

# 带单位数字：长单位在前避免“美元”被“元”截胡；无单位数字一律不扫（≤20 小整数天然豁免，
# order/step_no 等结构数字在 JSON 字段里，不在 markdown 扫描面内，也不会误报）

_UNIT_NUMBER_RE = re.compile(
    r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*"
    r"(公斤|美元|公里|千米|万|亿|%|％|倍|艘|匹|人|元|吨|台|辆|个|次|家|种|米)(?![\d.])"
)

# 比值（如 1/20）：两操作数都在输入中则整体豁免

_RATIO_RE = re.compile(r"\d+(?:\.\d+)?\s*/\s*\d+(?:\.\d+)?")

# 中文引号引用（≥6 字才核）

_QUOTE_PATTERNS = (
    re.compile(r"“([^”]{6,})”"),
    re.compile(r"「([^」]{6,})」"),
)

_QUOTED_AFTER_MARK_RE = re.compile(r"[“\"「]([^”\"」]{6,})[”\"」]")

# 来源性表述标记（v1.4）：全集用于引文周边 ±50 字窗口判定（含“作者说”）；
# 强标记子集用于“标记后无引号片段”截取（“作者说”属普通转述，不触发截取）

_QUOTE_MARK_WINDOW_RE = re.compile(r"视频原话|作者原话|原话是|原句|作者说")

_QUOTE_MARK_STRONG_RE = re.compile(r"(?:视频原话|作者原话|原话是|原句)[：:，,\s]*")

# 拉丁实体名：≥2 个单词的英文专名，或 Vaswani/Anthropic/OpenAI 类机构名（首字母大写 ≥5 字符）

_LATIN_MULTIWORD_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:\s+[A-Z][A-Za-z0-9]*)+\b")

_LATIN_ORG_RE = re.compile(r"\b[A-Z][A-Za-z0-9]{4,}\b")

# 英文 gloss 括注豁免（v1.4）：紧跟中文术语的纯拉丁括注——括号内只有拉丁词/空格/连字符/
# 缩写点，不含数字、年份、中文与因果/定义/评价/结论性文字（如“最终需求品（Final Demand Goods）”）

_GLOSS_PAREN_RE = re.compile(r"(?<=[一-鿿])[（(][A-Za-z][A-Za-z .\-]{1,60}[)）]")

# ---- 术语绑定核查（v1.5 初版）：数字+单位/倍数+相邻术语 与材料同数字绑定术语比较 ----
# 与 _UNIT_NUMBER_RE 同一单位集合，另允许「约/大约/≈」前缀（归一化时剥掉）

_TERM_NUMBER_RE = re.compile(
    r"(?<![\d.])(?:约|大约|≈)?\s*(\d[\d,]*(?:\.\d+)?)\s*"
    r"(公斤|美元|公里|千米|万|亿|%|％|倍|艘|匹|人|元|吨|台|辆|个|次|家|种|米)(?![\d.])"
)

# 术语候选 token：连续中文（≥2 字）或拉丁词（≥2 字符，允许多词专名）

_TERM_TOKEN_RE = re.compile(r"[一-鿿]{2,}|[A-Za-z][A-Za-z0-9]*(?:\s+[A-Za-z][A-Za-z0-9]*)*")

# 数字/术语归一化：全角 → 半角

_FULLWIDTH_TRANS = {ord(c): chr(ord(c) - 0xFEE0) for c in
                    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
                    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"}

_FULLWIDTH_TRANS[0x3000] = " "

# 术语同义词/缩写表（内置默认三项；config/term_synonyms.json 存在时读取合并，可扩展）

DEFAULT_TERM_SYNONYMS: dict[str, list[str]] = {
    "市盈率": ["PE"],
    "市销率": ["PS"],
    "国内生产总值": ["GDP"],
}

TERM_SYNONYMS_FILENAME = "term_synonyms.json"

def load_term_synonyms(path: Any | None = None) -> dict[str, list[str]]:
    """加载术语同义词表：内置默认 + config/term_synonyms.json 合并（不存在时用默认）。

    结构：{"市盈率": ["PE"], ...}——key 为规范术语，value 为别名/缩写列表。
    文件损坏/不可读时静默回退默认表（扫描器不因配置问题失败）。"""
    from app.core.config import CONFIG_DIR

    merged = {k: list(v) for k, v in DEFAULT_TERM_SYNONYMS.items()}
    cfg = Path(path) if path else (CONFIG_DIR / TERM_SYNONYMS_FILENAME)
    try:
        if cfg.exists():
            data = json.loads(cfg.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, aliases in data.items():
                    bucket = merged.setdefault(str(key), [])
                    for alias in (aliases if isinstance(aliases, list) else []):
                        if str(alias) not in bucket:
                            bucket.append(str(alias))
    except (OSError, json.JSONDecodeError):
        pass
    return merged

def _synonym_lookup(synonyms: dict[str, list[str]]) -> dict[str, str]:
    """别名（小写归一）→ 规范术语 的查表；规范术语自身也入表。"""
    lookup: dict[str, str] = {}
    for canonical, aliases in synonyms.items():
        lookup[str(canonical).strip().lower()] = str(canonical)
        for alias in aliases:
            lookup[str(alias).strip().lower()] = str(canonical)
    return lookup

def _normalize_number_text(text: str) -> str:
    """数字归一化：全角→半角、去数字内逗号、全角百分号→半角。"""
    return re.sub(r"(?<=\d),(?=\d)", "", (text or "").translate(_FULLWIDTH_TRANS).replace("％", "%"))

# 显著术语：同义词表内（含别名）、全大写拉丁缩写（PE/PS/CPI）、或以 率/指数/倍数 结尾。
# 术语绑定比较要求两侧均为显著术语，避免把"4.2% 上涨""6-8倍为估值底部"这类
# 泛词绑定误报为术语冲突；词表 config 扩充后新术语自然获得显著性。

_SIGNIFICANT_SUFFIXES = ("率", "指数", "倍数")

_SIGNIFICANT_LATIN_RE = re.compile(r"^[A-Z]{2,}$")

def _is_significant_term(term: str | None, lookup: dict[str, str]) -> bool:
    if not term:
        return False
    t = term.strip().lower()
    if t in lookup:
        return True
    # 词表术语的尾缀叙述（"市销率的水平"）同样视为显著术语
    if any(t.startswith(k) or k.startswith(t) for k in lookup if len(k) >= 2):
        return True
    if _SIGNIFICANT_LATIN_RE.match(term.strip()):
        return True
    return term.strip().endswith(_SIGNIFICANT_SUFFIXES)

def _bound_term(
    text: str,
    start: int,
    end: int,
    gloss_spans: list[tuple[int, int]],
    window: int = 10,
) -> tuple[str, int, int] | None:
    """取数字+单位片段附近（优先向后 ±window 字，再向前）绑定的术语 token。

    纯英文 gloss 括注内的 token 豁免（v1.4 逻辑沿用）；返回 (term, tstart, tend) 或 None。"""
    def _in_gloss(s: int, e: int) -> bool:
        return any(gs <= s and e <= ge for gs, ge in gloss_spans)

    for region in ((end, min(len(text), end + window)), (max(0, start - window), start)):
        for m in _TERM_TOKEN_RE.finditer(text, region[0], region[1]):
            if not _in_gloss(m.start(), m.end()):
                return m.group(0), m.start(), m.end()
    return None

def _sentence_context(text: str, start: int, end: int) -> str:
    """截取命中点前后各 1 句（共 1-3 句）作为上下文。"""
    bounds = [0]
    for m in re.finditer(r"[。！？!?]|\n", text):
        bounds.append(m.end())
    bounds.append(len(text))
    idx = next((i for i in range(len(bounds) - 1) if bounds[i] <= start < bounds[i + 1]), 0)
    lo = bounds[max(0, idx - 1)]
    hi = bounds[min(len(bounds) - 1, idx + 2)]
    return text[lo:hi].strip()

def scan_term_binding_mismatch(
    texts: list[str],
    material_text: str,
    synonyms: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """术语绑定核查（v1.5 初版）：输出文本中「数字+单位/倍数+相邻术语」与材料中
    同一数字（去逗号/全半角/约字归一）附近 ±10 字绑定的术语比较；同义词表归一后
    术语不同 → 产出核查候选 {issue_type, analysis_excerpt, material_excerpt,
    material_context}；术语相同或两边都未绑定术语 → 不报。

    纯函数，不写库。material_source 由调用方（知道扫的是哪份材料）标注。"""
    lookup = _synonym_lookup(synonyms if synonyms is not None else load_term_synonyms())

    def _canon(term: str | None) -> str | None:
        if term is None:
            return None
        key = term.strip().lower()
        return lookup.get(key, term.strip())

    def _terms_match(a: str | None, b: str | None) -> bool:
        """归一后相同，或互为前缀（"市销率" vs "市销率的水平"这类尾缀叙述不误报）。"""
        if a is None or b is None:
            return False
        return a == b or a.startswith(b) or b.startswith(a)

    # 材料中 数字+单位 → [(num_norm, unit_norm, term_canon, excerpt, context)]
    material = _normalize_number_text(material_text or "")
    material_hits: dict[tuple[str, str], list[dict[str, Any]]] = {}
    mat_gloss = [m.span() for m in _GLOSS_PAREN_RE.finditer(material)]
    for m in _TERM_NUMBER_RE.finditer(material):
        num = _normalize_number_text(m.group(1))
        unit = m.group(2).replace("％", "%")
        bound = _bound_term(material, m.start(), m.end(), mat_gloss)
        raw_term = bound[0] if bound else None
        material_hits.setdefault((num, unit), []).append({
            "term": _canon(raw_term),
            "significant": _is_significant_term(raw_term, lookup),
            "excerpt": material[m.start():bound[2]].strip() if bound else m.group(0).strip(),
            "context": _sentence_context(material, m.start(), bound[2] if bound else m.end()),
        })

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for text in texts:
        if not text:
            continue
        norm = _normalize_number_text(text)
        out_gloss = [m.span() for m in _GLOSS_PAREN_RE.finditer(norm)]
        for m in _TERM_NUMBER_RE.finditer(norm):
            num = _normalize_number_text(m.group(1))
            unit = m.group(2).replace("％", "%")
            occurrences = material_hits.get((num, unit))
            if not occurrences:
                continue  # 材料中无同数字 → 不归本扫描管（numeric_claim 负责）
            bound = _bound_term(norm, m.start(), m.end(), out_gloss)
            out_raw = bound[0] if bound else None
            out_term = _canon(out_raw)
            if out_term is None:
                continue  # 输出侧未绑定术语 → 不报
            if not _is_significant_term(out_raw, lookup):
                continue  # 输出侧绑定的是泛词（如"上涨""用于衡量"）→ 不报
            # 任一处材料绑定同术语（含前缀截断）→ 一致，不报；全部不同 → 取首处出候选
            if any(_terms_match(o["term"], out_term) for o in occurrences):
                continue
            differing = [o for o in occurrences if o["term"] is not None and o["significant"]]
            if not differing:
                continue  # 材料侧未绑定显著术语 → 不报
            hit = differing[0]
            excerpt = norm[m.start():bound[2]].strip() if bound else m.group(0).strip()
            if not excerpt:
                continue
            dedup_key = (num, unit, str(out_term))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            candidates.append({
                "issue_type": "term_binding_mismatch",
                "analysis_excerpt": excerpt[:200],
                "material_excerpt": str(hit["excerpt"])[:200],
                "material_context": str(hit["context"])[:400],
            })
    return candidates

def _scan_term_binding(
    texts: list[str],
    input_text: str,
    warnings: list[str],
) -> None:
    """clean_analysis_output 集成入口：结构化候选折叠为 warning 字符串（只标记不改写）。"""
    seen: set[str] = set()
    for cand in scan_term_binding_mismatch(texts, input_text):
        hit = str(cand["analysis_excerpt"])
        if hit in seen:
            continue
        seen.add(hit)
        warnings.append(f"term_binding_mismatch:{hit[:80]}")

def _repair_invalid_single_quote_escape(candidate: str) -> tuple[str, bool]:
    """仅修复 JSON 字符串中模型常见的 ``\\'``。

    JSON 只允许 ``\\\"``、``\\\\``、``\\n``、``\\uXXXX`` 等转义，单引号无需转义；
    一些模型却会输出 JavaScript 风格的 ``Women\\'s``，导致整个 JSON 解析失败。
    本函数不尝试修复其他损坏：只在双引号字符串语境内移除 ``\\'`` 中多余的反斜杠，
    并原样跳过所有合法 JSON 转义，避免全局 replace 破坏 ``\\\"``、``\\\\`` 等内容。
    """
    out: list[str] = []
    in_string = False
    changed = False
    i = 0
    while i < len(candidate):
        ch = candidate[i]
        if in_string and ch == "\\" and i + 1 < len(candidate):
            nxt = candidate[i + 1]
            if nxt == "'":
                out.append("'")
                changed = True
            else:
                # 合法/其他转义一律保持原样；并跳过下一字符，防止 \" 错切换字符串状态。
                out.extend((ch, nxt))
            i += 2
            continue
        out.append(ch)
        if ch == '"':
            in_string = not in_string
        i += 1
    return "".join(out), changed

def _repair_unescaped_double_quotes(candidate: str) -> tuple[str, bool]:
    """仅修复 JSON 字符串内部、明显未转义的双引号。

    结构化模型偶尔在中文说明中输出 ``"设计哲学是"缓存优先""``。JSON 的字段
    外壳仍完整，只有值内引号漏了反斜杠。这里依据双引号后的下一个非空字符判断：
    只有后面紧跟 `, } ] :` 或 EOF 时才视为字符串闭合；其余情况作为内部引号转义。
    这比全局替换安全，且仍只作为严格 JSON 失败后的最后容错。
    """
    out: list[str] = []
    in_string = False
    changed = False
    i = 0
    while i < len(candidate):
        ch = candidate[i]
        if ch == "\\" and in_string and i + 1 < len(candidate):
            out.extend((ch, candidate[i + 1]))
            i += 2
            continue
        if ch != '"':
            out.append(ch)
            i += 1
            continue
        if not in_string:
            in_string = True
            out.append(ch)
            i += 1
            continue
        lookahead = i + 1
        while lookahead < len(candidate) and candidate[lookahead].isspace():
            lookahead += 1
        next_char = candidate[lookahead] if lookahead < len(candidate) else ""
        if not next_char or next_char in ",}]:":
            in_string = False
            out.append(ch)
        else:
            out.extend(("\\", ch))
            changed = True
        i += 1
    return "".join(out), changed

def _json_loads_with_single_quote_repair(candidate: str) -> tuple[Any | None, str | None]:
    """严格解析优先；失败时依次尝试两种窄范围 JSON 容错。"""
    try:
        return json.loads(candidate), None
    except json.JSONDecodeError:
        repaired, changed = _repair_invalid_single_quote_escape(candidate)
        if changed:
            try:
                return json.loads(repaired), "invalid_single_quote_escape"
            except json.JSONDecodeError:
                candidate = repaired
        repaired, changed = _repair_unescaped_double_quotes(candidate)
        if changed:
            try:
                return json.loads(repaired), "unescaped_double_quote"
            except json.JSONDecodeError:
                return None, None
        return None, None

def _extract_json(raw_text: str) -> tuple[Any | None, str | None]:
    """从模型输出提取 JSON：整体 → ```json 围栏 → 首个 { 到末个 }。

    返回 ``(data, json_repair_applied)``。解析层容错不改写 raw output；无法恢复仍返回
    ``(None, None)``，由调用方走既有自动重试/失败逻辑。
    """
    text = (raw_text or "").strip()
    if not text:
        return None, None
    data, repair = _json_loads_with_single_quote_repair(text)
    if data is not None:
        return data, repair
    if "```" in text:
        blocks = text.split("```")
        # 围栏块形如 ```json\n...\n```；逐块尝试
        for block in blocks[1::2]:
            candidate = block.strip()
            if candidate.lower().startswith("json"):
                candidate = candidate[4:].strip()
            data, repair = _json_loads_with_single_quote_repair(candidate)
            if data is not None:
                return data, repair
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return _json_loads_with_single_quote_repair(text[start:end + 1])
    return None, None

def _extract_structuring_json(raw_text: str) -> tuple[Any | None, str | None]:
    """只为组件包修复一次数组结尾前缺失的对象闭括号。"""
    data, repair = _extract_json(raw_text)
    if data is not None:
        return data, repair
    text = (raw_text or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1)
    if not (text.startswith("{") and text.endswith("}")):
        return None, None

    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        position = error.pos
        if (error.msg != "Expecting ',' delimiter" or text[position:position + 1] != "]"
                or not text[:position].rstrip().endswith("}")):
            return None, None
        try:
            fixed = json.loads(text[:position] + "}" + text[position:])
        except json.JSONDecodeError:
            return None, None
        components = fixed.get("components") if isinstance(fixed, dict) else None
        if isinstance(components, list) and components and all(
            isinstance(component, dict) and isinstance(component.get("items"), list)
            for component in components
        ):
            return fixed, "unclosed_component_object"
    return None, None


def _extract_markdown_body(raw_text: str) -> str:
    """JSON 彻底失败时尽量提取 Markdown 主体：去围栏标记，保留可读文本。"""
    text = (raw_text or "").strip()
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
    return "\n".join(lines).strip()

def _collect_fallback_texts(components: list[dict[str, Any]]) -> list[str]:
    """递归收集所有组件（含第二层子组件）的 fallback_markdown。"""
    texts: list[str] = []

    def _walk(comp: Any) -> None:
        if not isinstance(comp, dict):
            return
        fallback = str(comp.get("fallback_markdown") or "").strip()
        if fallback:
            texts.append(fallback)
        for item in comp.get("items") or []:
            if not isinstance(item, dict):
                continue
            for child in item.get("children") or []:
                _walk(child)

    for comp in components:
        _walk(comp)
    return texts

def _scan_external_citations(
    texts: list[str],
    input_text: str | None,
    warnings: list[str],
) -> None:
    """外部出处机械扫描：命中引用模式且出处实体不在本次视频输入文本中 →
    warning 'external_citation_suspected:<命中片段>'。只标记不删文。"""
    haystack = input_text or ""
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        for pattern in EXTERNAL_CITATION_PATTERNS:
            for match in pattern.finditer(text):
                snippet = match.group(0).strip()
                entity = match.group(1).strip() if match.re.groups else snippet
                if entity and entity in haystack:
                    continue  # 出处实体在视频输入中确实出现过 → 非虚构，不标记
                if snippet in seen:
                    continue
                seen.add(snippet)
                warnings.append(f"external_citation_suspected:{snippet[:80]}")

def _normalize_numeric_text(text: str) -> str:
    """数字核对归一化：全角百分号→半角；去掉数字内逗号（1,000 → 1000）。"""
    return re.sub(r"(?<=\d),(?=\d)", "", (text or "").replace("％", "%"))

def _scan_numeric_claims(
    texts: list[str],
    input_text: str,
    summary_text: str | None,
    warnings: list[str],
) -> None:
    """数字保真扫描（v1.4 双通道）：输出中的年份（19xx/20xx）与带单位数字在硬白名单
    input_text（标题+简介+发布时间+字幕，不含正式总结）中找不到时——
    能在 summary_text（正式总结全文）中找到 → 'summary_conflict_suspected:<命中>'
    （总结不是事实优先来源，疑似与字幕/发布时间冲突）；两边都找不到 →
    'numeric_claim_unmatched:<命中>'。只标记不改写。

    防误报：无单位数字不扫（≤20 小整数与 order/step_no 等结构数字天然豁免）；
    比值（如 1/20）两操作数都在硬白名单中则整体豁免；调用方把视频发布时间并入
    input_text，因此发布时间年份本身天然合法。
    """
    haystack = _normalize_numeric_text(input_text)
    summary_haystack = _normalize_numeric_text(summary_text or "")
    seen: set[str] = set()

    def _record(hit: str, lookup: str) -> None:
        if hit in seen:
            return
        seen.add(hit)
        if lookup in summary_haystack:
            warnings.append(f"summary_conflict_suspected:{hit[:80]}")
        else:
            warnings.append(f"numeric_claim_unmatched:{hit[:80]}")

    for text in texts:
        if not text:
            continue
        norm = _normalize_numeric_text(text)
        # 比值豁免：两操作数都在硬白名单中 → 从扫描面抹掉，避免 "1/2023" 之类误报年份
        norm = _RATIO_RE.sub(
            lambda m: "" if all(p in haystack for p in re.split(r"\s*/\s*", m.group(0))) else m.group(0),
            norm,
        )
        for match in _YEAR_RE.finditer(norm):
            year = match.group(0)
            if year not in haystack:
                _record(year, year)
        for match in _UNIT_NUMBER_RE.finditer(norm):
            num, unit = match.group(1), match.group(2)
            if num not in haystack:
                _record(f"{num}{unit}", num)

def _scan_quotes(
    texts: list[str],
    input_text: str,
    warnings: list[str],
) -> None:
    """原话/引号扫描（v1.4 收窄为双档，只标记不改写）：

    - 'quote_not_verbatim:<命中>'（生成内容核查项，硬约束）：仅覆盖带来源性表述的引用——
      中文引号“…”/「…」内 ≥6 字引文，其周边约 50 字含“视频原话/作者原话/原话是/
      原句/作者说”等来源标记，且引文在硬白名单 input_text 中逐字找不到；或紧跟
      强来源标记（视频原话/作者原话/原话是/原句）的无引号句读片段逐字找不到。
    - 'quote_style_suspected:<命中>'（提示类，不生成核查项）：其余 ≥6 字中文引号引用
      逐字找不到——疑似用引号做强调或改写后加引号，仅内部 telemetry，不进入用户端核查提示区。
    """
    squash = lambda s: re.sub(r"\s+", "", s or "")
    haystack = squash(input_text)
    seen_hard: set[str] = set()
    seen_style: set[str] = set()
    for text in texts:
        if not text:
            continue
        for pattern in _QUOTE_PATTERNS:
            for match in pattern.finditer(text):
                quote = match.group(1)
                if len(squash(quote)) < 6 or squash(quote) in haystack:
                    continue
                window = text[max(0, match.start() - 50):match.end() + 50]
                if _QUOTE_MARK_WINDOW_RE.search(window):
                    if quote not in seen_hard:
                        seen_hard.add(quote)
                        warnings.append(f"quote_not_verbatim:{quote[:80]}")
                elif quote not in seen_style:
                    seen_style.add(quote)
                    warnings.append(f"quote_style_suspected:{quote[:80]}")
        # 强来源标记后无引号的片段（如“视频原话是：……。”）：取标记后第一个句读片段
        for mark in _QUOTE_MARK_STRONG_RE.finditer(text):
            seg = text[mark.end():mark.end() + 200]
            qm = _QUOTED_AFTER_MARK_RE.search(seg)
            cand = qm.group(1) if qm else re.split(r"[。\n]", seg, maxsplit=1)[0]
            cand = cand.strip(" ：:，,。\"“”「」")
            if not cand or len(squash(cand)) < 6 or squash(cand) in haystack:
                continue
            if cand not in seen_hard:
                seen_hard.add(cand)
                warnings.append(f"quote_not_verbatim:{cand[:80]}")

def _scan_unsupported_facts(
    texts: list[str],
    input_text: str,
    warnings: list[str],
) -> None:
    """字幕外事实扫描：拉丁实体名（≥2 个单词的英文专名，或 Vaswani/Anthropic/OpenAI
    类机构名模式）在输出中出现但不在输入材料中、且周边 100 字内无「模型补充」标注时，
    记 warning 'unsupported_fact_suspected:<命中>'。只标记不改写。

    v1.4 括注豁免：紧跟中文术语的纯英文 gloss 括注（括号内只有拉丁词/空格/连字符/
    缩写点，不含数字、年份与判断性文字，如“最终需求品（Final Demand Goods）”）不
    单独视为字幕外事实；括注带新事实（如“（Final Demand Goods 2015）”）不豁免。

    已知盲区：中文字幕外事实（如“武刚车”这类中文专有名词）机械扫描不可靠——中文
    没有大小写与分词边界，专名无法与普通叙述区分，靠人工复核兜底；本扫描只覆盖
    拉丁字母实体名这一可机械识别的子集。"""
    haystack = input_text or ""
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        gloss_spans = [m.span() for m in _GLOSS_PAREN_RE.finditer(text)]
        for pattern in (_LATIN_MULTIWORD_RE, _LATIN_ORG_RE):
            for match in pattern.finditer(text):
                entity = match.group(0).strip()
                if not entity or entity in haystack or entity in seen:
                    continue
                if any(s <= match.start() and match.end() <= e for s, e in gloss_spans):
                    continue  # 纯英文 gloss 括注豁免
                window = text[max(0, match.start() - 100):match.end() + 100]
                if "模型补充" in window:
                    continue
                seen.add(entity)
                warnings.append(f"unsupported_fact_suspected:{entity[:80]}")
