import asyncio
import json

import pytest

from scripts.reading_pilot import decision_notes as notes, pipeline, routing

TEXT = ["大家好", "为什么送电越来越难", "赞助收入是世界杯的重要收入", "电网需要保持平衡",
        "这是变化的起因", "所以下降", "举个例子", "关注投资回报率", "我们下期再见", "完"]


def score(text, questions):
    return {k: {"noul": 0.96 if k in ("s1", "s9") else 0.02} for k in questions}


def test_copy_keeps_original_numbers_and_marketing_example():
    clean, audit = notes.note_material(TEXT, score)
    assert audit["omitted"] == [1, 9] and clean[2] == TEXT[2]
    assert len(clean) == len(TEXT) and clean[0] != TEXT[0] == "大家好"
    assert notes.prepare_prompt("other", TEXT, [1]) == "other"
    assert notes.note_material(["大家好"], score)[0] == ["大家好"]


@pytest.mark.parametrize("value", [None, True, 1.1, -1, float("nan")])
def test_fail_open(value):
    clean, audit = notes.note_material(TEXT, lambda t,q: {k: {"noul": value} for k in q})
    assert clean == TEXT and audit["unavailable"]
    assert notes.note_material(TEXT, lambda t,q: {})[0] == TEXT


def test_light_trial_uses_original_timestamps_and_preserves_results(monkeypatch):
    monkeypatch.setattr(routing, "catalog", lambda conn: ([], []))
    prompts = []

    def judge(t, q):
        if "bad" in q:
            assert "大家好" in t and "电网需要保持平衡" in t
            return {"bad": {"noul": 0.83}, "quality": {"score": 3.8}}
        return score(t, q)

    async def model(step, prompt, temperature):
        prompts.append(prompt)
        if step == "board":
            return json.dumps(dict(theme="主题", logic="逻辑", timeline=[dict(ref=2, label="机制")],
                                   claims=[dict(claim="条件", section=1)],
                                   board=[dict(title="原理", lines=["电网需要保持平衡"], refs=[4])]))
        assert step == "finalroute"
        return json.dumps(dict(keep=False, subject=0, detail=0, form="通用", topic=""))

    def run(fn):
        return asyncio.run(pipeline.run_light(None, 1, "电网", TEXT, [], model, manual=False, decide=fn))

    baseline = run(None)
    result = run(judge)
    assert "1 〔略〕" in prompts[2] and "3 赞助收入" in prompts[2]
    assert result["formal"] == baseline["formal"]
    assert result["board_review"]["bad"] == .83
    down = run(lambda t,q: 1/0)
    assert down["formal"] == baseline["formal"] and down["board_review"]["unavailable"]
    assert prompts[0] == prompts[4]


def test_sponsor_neighbors_and_even_high_scoring_reasoning_must_survive():
    source = ["这是CPI回正的根本原因", "赞助收入增长", "本期节目感谢赞助",
              "评论区领券下单", "主粮的种类"] + ["正文"] * 100
    clean, audit = notes.note_material(source, lambda t,q: {k: {"noul": .99} for k in q})
    assert audit["omitted"] == [3, 4]
    assert clean[:2] == source[:2] and clean[4:] == source[4:]


def test_mac_only_and_budget_no_direct_request(tmp_path, monkeypatch):
    from scripts.reading_pilot import decision_mac as dm
    path = tmp_path / "example.json"
    path.write_text(json.dumps({"google": {"key": "test"}}))
    path.chmod(0o600)
    options = dict(key_file=path, proxy="http://127.0.0.1:7897", token_budget=2000)
    monkeypatch.setattr(dm.sys, "platform", "linux")
    with pytest.raises(ValueError):
        dm.MacDecisions(**options)
    monkeypatch.setattr(dm.sys, "platform", "darwin")
    with pytest.raises(ValueError):
        dm.MacDecisions(**dict(options, proxy=""))
    with dm.MacDecisions(**options) as client:
        def mock_post(url, **kw):
            assert url.endswith("/v1beta/decisions")
            assert kw["headers"]["x-goog-api-key"] == "test"
            return dm.httpx.Response(200, json={"answers":{"a":{"noul":0.82}},
                                                "usage":{"total_input_tokens":60}})
        monkeypatch.setattr(client._http, "post", mock_post)
        assert client("正文", {"a":{}})["a"]["noul"] == .82
        assert client.tokens == 60 and client.remaining == 1940
        with pytest.raises(ValueError):
            client("大" * 1000, {"a":{}})
        path.chmod(0o644)
        with pytest.raises(PermissionError):
            client("正文", {"a":{}})
