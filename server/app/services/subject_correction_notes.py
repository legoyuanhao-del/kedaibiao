"""从专题输出剥离并校验文末附注。"""

import json
import re
import unicodedata


SEPARATOR = "<<<CORRECTION_NOTES>>>"
MAX_NOTES = 3
MAX_PAYLOAD = 5000
SPLIT_NUMBER = re.compile(r"(?<![\d.])\d{2,6}[ \t]*\r?\n[ \t]*\d{1,4}(?:\.\d+)?[万亿千百](?:台|元|家|人|件|吨|个|户)")
PLAIN_MARKUP = re.compile(r"[<>`]|\*\*|__|!?(?:\[[^\]]*\])\(")


def quote_key(text):
    chars = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        # 数字标记有实义，不能把 1.5%、-15 和 15 当成同一句。
        if (not unicodedata.category(char).startswith("P") or char in "%％-－−+＋/／"
                or (char in ".．,，" and text[index + 1:index + 2].isdigit())):
            chars.append(char)
    return "".join(chars)


def plain_text(value, minimum, maximum):
    return (isinstance(value, str) and minimum <= len(value) <= maximum
            and not PLAIN_MARKUP.search(value)
            and not any(unicodedata.category(char).startswith("C") for char in value))


def has_article(markdown):
    return bool(
        re.search(r"(?m)^(?![ \t]*#).*\w", markdown)
        and not re.match(r'^\s*(?:\[\s*\{|\{\s*"(?:kind|original|explanation)")', markdown)
    )


def split(topic, sentences):
    """旧纯正文可直读，错误协议尾部丢弃，避免进入正文及下游锚点。"""
    for match in re.finditer(r"(?m)^[ \t]*<{1,3}[^\r\n]*", topic):
        marker = match[0].strip()
        if marker.startswith("<<<CORRECTION") or (
            SEPARATOR.startswith(marker) and not topic[match.end():].strip()
        ):
            article = topic[:match.start()].rstrip()
            payload = topic[match.start():].lstrip().removeprefix(SEPARATOR).strip()
            if not marker.startswith(SEPARATOR):
                return article, []
            break
    else:
        return topic, []

    if len(payload) > MAX_PAYLOAD:
        return article, []
    try:
        rows = json.loads(payload)
    except (ValueError, RecursionError):
        return article, []
    if not isinstance(rows, list):
        return article, []

    raw_source = "\n".join(sentences)
    source = quote_key(raw_source)
    broken = {" ".join(fragment.split()) for fragment in SPLIT_NUMBER.findall(raw_source)}
    notes, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, original, explanation = (row.get(key) for key in ("kind", "original", "explanation"))
        if isinstance(original, str):
            # 连续字幕可能跨行。显示时以空格分开，数值不能被拼成新数字。
            original = re.sub(r"[\r\n]+", " ", original)
        if (kind not in ("correction", "uncertain") or not plain_text(original, 2, 100)
                or not plain_text(explanation, 1, 200) or not explanation.strip()):
            continue
        # 只拿到了字幕，不能断言是哪一步听错、识别错或说错。
        if kind == "correction" and re.search(
            r"口误|误听|听错|误识别|错听|同音字|(?:ASR|语音识别|转写).{0,8}(?:错|误)|"
            r"推测|可能是|无法确|不强行|暂按|或类似", explanation, re.I
        ):
            continue
        # 对真实断行且被标为存疑的数值，只呈现缺口，不展示模型猜出来的拼法。
        if kind == "uncertain" and any(fragment in " ".join(original.split()) for fragment in broken):
            explanation = "字幕里的数字在此断成两段，无法确认完整数值，也无法据此复算。"
        # 存疑卡只交代疑点。避免把未经核实的候选答案写进附页。
        if kind == "uncertain" and re.search(
            r"应为|应指|通常为|可能是|修正为|猜测为|不影响(?:核心|结论|理解)", explanation
        ):
            continue
        quote = quote_key(original)
        if len(quote) < 2 or quote in seen:
            continue
        # 引语可截短句子，但不能从百分数中裁掉 %，或从负数中裁掉负号。
        start = r"(?<![\d.．+＋－−-])" if quote[0].isdigit() else ""
        end = r"(?![\d.%．％])" if quote[-1].isdigit() else ""
        if not re.search(start + re.escape(quote) + end, source):
            continue
        seen.add(quote)
        notes.append(dict(kind=kind, original=original.strip(), explanation=explanation.strip()))
        if len(notes) == MAX_NOTES:
            break
    return article, notes
