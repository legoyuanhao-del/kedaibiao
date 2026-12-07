from pathlib import Path


def test_official_browser_conclusion_gets_native_heading(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "server"))
    from app.api.shared import _official_conclusion_to_markdown, _shift_summary_timestamps

    # BV1XQySzdEDr 的 B 站响应形状与首两个真实章节时间点。
    first = {"timestamp": 1, "title": "年轻一代转向实用价值消费", "part_outline": [
        {"timestamp": 1, "content": "消费决策更关注实际收益。"},
    ]}
    second = {"timestamp": 120, "title": "年轻人拒绝长期投资虚幻价值", "part_outline": []}
    conclusion = {"source": "bilibili-official-browser", "summary": "年轻一代转向实用价值消费。",
                  "outline": [first, second], "raw": {"model_result": {"result_type": 2}}}
    text = _official_conclusion_to_markdown(conclusion)
    assert text.startswith("# B站官方摘要\n\n")
    assert "模拟段落摘要" not in text
    assert "### 00:01 年轻一代转向实用价值消费" in text
    assert "### 02:00 年轻人拒绝长期投资虚幻价值" in text
    merged_text = _shift_summary_timestamps(text, 0, None, 120)
    assert "# B站官方摘要" not in merged_text
    assert "### 02:01 年轻一代转向实用价值消费" in merged_text
