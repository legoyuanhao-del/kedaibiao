"""只读检测、限量核对和失败保护。模型全部为离线回执，不调用供应商。"""
import asyncio
import json
import os
from pathlib import Path

import pytest

from scripts.reading_pilot import local_review as lr, pipeline

TOTAL = "## 类别\n\n共12种，分成三类，具体如下：\n\n* **甲类（4种）**：甲的说明。\n* **乙类（三种）**：乙的说明。\n* **丙类（2种）**：丙的说明。"
SUBS = ["共12种", "分成三类", "甲类四种", "接着说乙类", "三种", "丙类两种"]


def test_three_high_value_kinds_and_chinese_quantity():
    p = lr.plan_local_review(TOTAL, SUBS)
    assert p["checks"][0]["kind"] == "total_parts_mismatch"
    assert p["checks"][0]["arithmetic"] == {"total": "12", "parts": "9", "unit": "种"}
    assert "三种" in p["prompt"]
    p = lr.plan_local_review("本月收益率为2.5%。\n\n年内收益率从5%降至2.5%。", ["收益率现在为2.5%"], title="本月收益率2.5%")
    assert any(c["kind"] == "time_scope_mismatch" and "年内" in c["quotes"][0]["text"] for c in p["checks"])
    p = lr.plan_local_review("| 对象 | 数量 |\n| --- | --- |\n| 样机乙 | 12台 |", ["样机乙库存18台"])
    assert p["checks"][0]["kind"] == "object_number_mismatch"


def test_complete_and_partial_lists_approximate_and_no_evidence_are_conservative():
    assert not lr.plan_local_review(TOTAL.replace("共12种", "共9种"), SUBS)["prompt"]
    assert not lr.plan_local_review(TOTAL.replace("分成三类，具体如下", "举两个例子"), SUBS)["prompt"]
    assert not lr.plan_local_review(TOTAL.replace("4种", "约4种"), SUBS)["prompt"]
    p = lr.plan_local_review(TOTAL, [])
    assert p["review"] and p["review"][0]["status"] == "unlocated" and p["prompt"] is None
    # 汉字/阿拉伯数值相等不应报对象错配。
    assert not lr.plan_local_review("- **样机乙**：库存2台。", ["样机乙库存两台"])["prompt"]


def test_prompt_is_small_local_and_has_hard_limits():
    article = TOTAL + "\n\n" + ("无关背景。" * 4000)
    p = lr.plan_local_review(article, SUBS + ["无关长片字幕" * 3000])
    assert p["prompt"] and "无关背景。" * 50 not in p["prompt"]
    assert len(p["checks"]) <= lr.MAX_CHECKS
    assert len(p["prompt"]) <= lr.MAX_PROMPT
    assert sum(len(q["text"]) for c in p["checks"] for q in c["quotes"]) <= lr.MAX_ARTICLE
    assert sum(len(e["text"]) for c in p["checks"] for e in c["evidence"] if e["source"] == "subtitle") <= lr.MAX_SOURCE
    assert sum(len(e["text"]) for c in p["checks"] for e in c["evidence"] if e["source"] != "subtitle") <= lr.MAX_METADATA


@pytest.mark.parametrize("reply", ["not-json", json.dumps({"checks": "bad"}), RuntimeError("offline failure")])
def test_local_failure_keeps_article_exactly(reply):
    calls = []
    async def call(name, prompt, temperature):
        calls.append(name)
        if isinstance(reply, Exception):
            raise reply
        return reply
    article, review, meta = asyncio.run(lr.review_article(TOTAL, SUBS, call))
    assert calls == ["checkLocal"] and article == TOTAL
    assert meta["status"] == "failed" and meta["before_sha256"] == meta["after_sha256"]
    assert review[0]["status"] == "check_failed"


def test_model_edits_are_never_executed_and_citations_must_be_exact():
    p = lr.plan_local_review(TOTAL, SUBS)
    first = p["checks"][0]; evidence = first["evidence"][0]
    async def call(name, prompt, temperature):
        return json.dumps({"checks": [{"id": first["id"], "status": "confirmed", "old": "甲类", "new": "被篡改", "evidence": [{"id": evidence["id"], "quote": evidence["text"]}], "reason": "存在疑点"}]})
    article, review, meta = asyncio.run(lr.review_article(TOTAL, SUBS, call))
    assert article == TOTAL and review[0]["ignored_edit"]
    assert review[0]["status"] == "confirmed" and meta["reviewed"] == 1
    log = lr.collect_local_answer(p, {"checks": [{"id": first["id"], "status": "dismissed", "evidence": [{"id": evidence["id"], "quote": "原文没有这句"}]}]})
    assert log[0]["status"] == "unverified_response"


def test_no_issue_no_extra_call_and_rich_uses_unchanged_final_article():
    calls = []
    async def call(name, prompt, temperature):
        calls.append(name)
        if name == "topicFinal":
            return TOTAL
        if name == "checkLocal":
            return '{"checks":[]}'
        if name == "rich":
            assert "甲类（4种）" in prompt and "丙类（2种）" in prompt
            return '{}'
        raise AssertionError(name)
    result = asyncio.run(pipeline.finish({}, {"content_markdown": "板书"}, SUBS, "completed", {"knowledge_status": "knowledge", "node_id": 1, "analysis_type_id": "science_explanation"}, lambda *_: "写作输入", call))
    assert calls == ["topicFinal", "checkLocal", "rich"]
    assert result["article"] == TOTAL
    assert result["review_meta"]["before_sha256"] == result["review_meta"]["after_sha256"]
    calls.clear()
    async def simple(name, prompt, temperature):
        calls.append(name)
        return "## 正文\n\n解释一项机制。" if name == "topicFinal" else '{}'
    result = asyncio.run(pipeline.finish({}, {"content_markdown": "板书"}, ["一项机制"], "completed", {"knowledge_status": "knowledge", "node_id": 1, "analysis_type_id": "science_explanation"}, lambda *_: "写作输入", simple))
    assert calls == ["topicFinal", "rich"] and result["review"] == []


@pytest.mark.parametrize("folder,identifier,wants_risk", [
    ("20261214-full-01", "384", True), ("20261214-full-01", "405", True),
    ("20261214-local-02", "384", False), ("20261214-local-02", "405", False),
])
def test_authorized_readonly_real_samples(folder, identifier, wants_risk):
    # 仅引用用户指定现场；文章、字幕与模型成品不复制进Git或任何数据库。
    configured = os.environ.get("BILI_READING_REVIEW_SAMPLES")
    if not configured:
        pytest.skip("设置 BILI_READING_REVIEW_SAMPLES 才运行真实样本只读回放")
    sample_root = Path(configured)
    root = sample_root / folder / identifier
    if not (root / "topicFinal.txt").is_file():
        pytest.skip("指定的只读现场当前不可用")
    source = root / "source.json"
    if not source.is_file():
        source = sample_root / "20261214-full-01" / identifier / "source.json"
    raw = json.loads(source.read_text())
    subs = [row.get("text") or row.get("content", "") for row in json.loads(raw["transcripts"][-1]["segments_json"])]
    original = (root / "topicFinal.txt").read_text()
    plan = lr.plan_local_review(original, subs, base_prompt=(root / "topicFinal.prompt").read_text(), title=raw["video"]["title"])
    assert bool(plan["prompt"]) is wants_risk
    if identifier == "384" and wants_risk:
        assert "total_parts_mismatch" in [c["kind"] for c in plan["checks"]]
        assert any("七种" in e["text"] for c in plan["checks"] for e in c["evidence"])
    assert (root / "topicFinal.txt").read_text() == original
