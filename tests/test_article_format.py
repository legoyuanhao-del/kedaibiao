import pytest

from server.app.services.article_format import readable_char_count, strip_leading_article_title


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# 模型另写的标题\n\n## 一、主线\n\n### 条件", "## 一、主线\n\n### 条件"),
        ("\ufeff \r\n  # 改写总标题 ##\r\n\r\n## 章节\r\n正文", "## 章节\r\n正文"),
        ("# 只有标题", ""),
        ("## 章节\n正文", "## 章节\n正文"),
        ("```bash\n# 注释\n```\n\n## 章节", "```bash\n# 注释\n```\n\n## 章节"),
        ("    # 缩进代码\n    next", "    # 缩进代码\n    next"),
        ("正文\n\n# 后文保留", "正文\n\n# 后文保留"),
        ("#NoSpace\n正文", "#NoSpace\n正文"),
    ],
)
def test_strip_only_leading_level_one(source, expected):
    assert strip_leading_article_title(source) == expected


def test_readable_count_ignores_markdown_whitespace_and_punctuation():
    styled = "## **跨项目**\n\n> - **年度**：`AI_2.0`，**90%**！\n\n"
    assert readable_char_count(styled) == readable_char_count("跨项目年度AI2090") == 11
    assert readable_char_count("# > _ - `\n。") == 0
