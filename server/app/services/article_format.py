"""全文梳理与专题正文的机械格式规则。"""
from __future__ import annotations

import re


_LEADING_TITLE = re.compile(
    r"\A\ufeff?(?:[ \t]*(?:\r\n|\n|\r))*[ ]{0,3}#(?:[ \t]+[^\r\n]*)?"
    r"(?=\r\n|\n|\r|\Z)(?:\r\n|\n|\r|\Z)(?:[ \t]*(?:\r\n|\n|\r))*"
)


def strip_leading_article_title(markdown: str) -> str:
    """仅去除首个正文行的 ATX 一级标题，保留其后的原文与缩进。"""
    return _LEADING_TITLE.sub("", markdown, count=1)


def readable_char_count(text: str) -> int:
    """统计可读字母及数字；标题、列表、强调与标点符号不占篇幅。"""
    return sum(char.isalnum() for char in text)
