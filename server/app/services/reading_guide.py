"""把一份板书同时交给正式总结、分类和两端阅读器。无模型、数据库或发布操作。"""
import json
import re


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip().splitlines()) != 1:
        raise ValueError("板书字段须为非空单行文字")
    return value.strip()


def _quote_index(sentences):
    # 阅读器忽略空白，只有整份字幕唯一的短引文才能用于回跳。
    parts = [re.sub(r"\s", "", line) for line in sentences]
    source = "".join(parts)
    offsets = []
    pos = 0
    for part in parts:
        offsets.append(pos)
        pos += len(part)

    def locate(ref):
        if type(ref) is not int or not 1 <= ref <= len(parts) or not parts[ref - 1]:
            return None
        start = offsets[ref - 1]
        for size in (12, 24, 36):
            text = source[start:start + size]
            if len(text) < 6 or len(text.encode("utf-16-le")) > 96:
                continue
            if source.find(text) == source.rfind(text):
                return text
        # 短字幕的开头重复时，在同一条字幕内后移引文起点，借后文消歧。
        # 两端都按起点所在字幕回跳，绝不越到下一条或选择首次出现。
        line = parts[ref - 1]
        if len(line) < 36:
            anchor = start + max(0, len(line) - 6)
            text = source[anchor:anchor + 48]
            while len(text.encode("utf-16-le")) > 96:
                text = text[:-1]
            if len(text) >= 6 and source.find(text) == source.rfind(text):
                return text
        return None

    return locate


def formal_payload(guide, sentences):
    """字幕编号从 1 开始，论点指向网页从 0 开始的节号。缺失定位不猜时间。"""
    sections, timeline, claims = guide["board"], guide["timeline"], guide["claims"]
    if not all(isinstance(items, list) and items for items in (sections, timeline, claims)):
        raise ValueError("板书、结构与论点不能为空")
    locate = _quote_index(sentences)
    titles, sources, markdown = [], [], []
    for section in sections:
        title = _text(section["title"])
        lines = section["lines"]
        if not isinstance(lines, list) or not lines:
            raise ValueError("板书节缺少内容")
        titles.append(title)
        markdown.append("## " + title + "\n\n" + "\n".join("- " + _text(line) for line in lines))
        refs = section.get("refs")
        quotes = [locate(r) for r in refs[:3]] if isinstance(refs, list) else []
        sources.append([q for q in quotes if q])
    targets = []
    for item in claims:
        section = item.get("section")
        targets.append(section - 1 if type(section) is int and 1 <= section <= len(sections) else None)
    labels = [_text(t["label"]) for t in timeline]
    if any("→" in label for label in labels):
        raise ValueError("视频结构的小标题不能包含分隔箭头")
    fields = {
        "主题": _text(guide["theme"]), "逻辑来源": _text(guide["logic"]),
        "视频结构": " → ".join(labels), "核心论点": "\n".join(_text(c["claim"]) for c in claims),
        "reading_guide": {
            "titles": titles, "sources": sources, "claims": targets,
            "structure": [locate(t.get("ref")) for t in timeline],
        },
    }
    return {"content_markdown": "\n\n".join(markdown),
            "content_json": json.dumps(fields, ensure_ascii=False)}
