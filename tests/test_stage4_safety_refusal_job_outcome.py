from pathlib import Path

import pytest


@pytest.fixture
def result_outcome(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "server"))
    from app.services.jobs import _result_outcome
    return _result_outcome


def test_mimo_508_safety_filter_leaves_no_topic_and_marks_job_failed(result_outcome):
    # BV1gXpZeAEDH 的实际 generate_analysis 返回值中无 analysis_id。
    result = {
        "video_id": 508,
        "bvid": "BV1gXpZeAEDH",
        "artifact_type": "analysis",
        "results": {
            "analysis": {"content": "", "video_type": "", "empty": True, "safety_empty": True,
                         "reason": "流式响应触发内容安全限制"},
            "markdown_path": None,
        },
    }
    assert result_outcome(result) == ("failed", "流式响应触发内容安全限制")


def test_formal_safety_refusal_fails_but_deliberate_skip_remains_valid(result_outcome):
    assert result_outcome({"results": {"formal_summary": {"empty": True, "safety_empty": True}}}) == (
        "failed", "模型因内容安全策略拒答",
    )
    assert result_outcome({"results": {"analysis": {"skipped": True, "reason": "not_recommended"}}}) == (
        "completed", None,
    )
    assert result_outcome({"results": {"analysis": {"structure_status": "partial"}}}) == (
        "partial", "组件结构化不完整（partial）",
    )
