import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import motion_topic_selection as motion

VIDEO = "BV1MKbY6JECF_p2"
ARTICLE = "# 标题\n输入建立条件。\n## 中段\n变化引起不同结果。\n## 结尾\n因此形成两个路径。"
ITEM = {"problem": "为什么发生变化？", "objects": ["输入和输出"], "chain": ["输入", "条件变化", "改变输出"],
        "evidence": [1, 3], "gain": "对比变化前后"}


def mock_decisions(pick, backup, *, supported_second=.9):
    return {"a1": {"noul": .81}, "a2": {"noul": .96},
            "safe_a1": {"noul": .89}, "safe_a2": {"noul": supported_second},
            "pick": {"choice": pick}, "backup": {"choice": backup}}


def test_selects_across_sections_and_respects_relative_choice_and_skip():
    second = {**ITEM, "problem": "哪里形成不同路径？", "evidence": [2, 3]}
    calls = []

    def extract(prompt):
        calls.append("Qwen")
        assert "[1] 输入建立条件。" in prompt and "[3] 因此形成两个路径。" in prompt
        assert "## 中段" not in prompt
        return [ITEM, second]

    def decide(text, questions):
        calls.append("Gemini")
        assert "因此形成两个路径。" in text
        assert set(questions) == {"a1", "safe_a1", "a2", "safe_a2", "pick", "backup"}
        return mock_decisions("a1", "a2")

    with closing(sqlite3.connect(":memory:")) as db:
        cache = motion.MonthlyCache(db, "2026-12")
        first = motion.select("article", 2, ARTICLE, VIDEO, cache, extract, decide)
        second = motion.select("article", 2, ARTICLE, VIDEO, cache, extract, decide)
        assert first == second and calls == ["Qwen", "Gemini"]
        assert (first["status"], first["primary"], first["backup"]) == ("recommended", "a1", "a2")
        assert first["evidence"][3] == "因此形成两个路径。"
    items = first["candidates"]
    assert motion.decision_result(mock_decisions("skip", "a2"), items)["primary"] is None
    assert motion.decision_result(mock_decisions("a1", "a2", supported_second=.3), items)["backup"] is None
    assert motion.decision_result(mock_decisions("a2", "a1", supported_second=.3), items)["status"] == "skip"
    assert motion.decision_result(mock_decisions("a1", "a1"), items)["backup"] is None


def test_invalid_evidence_private_facts_and_budget_fall_back():
    for evidence in ([1, True], [1, 4], [1, 1]):
        with pytest.raises(motion.Manual):
            motion.candidates([{**ITEM, "evidence": evidence}], 3)

    def fail():
        raise RuntimeError("响应未知")

    def missing():
        raise motion.Manual("缺凭据")

    with closing(sqlite3.connect(":memory:")) as db:
        cache = motion.MonthlyCache(db, "2026-12", limits={"qwen": 1250})
        with pytest.raises(motion.Manual, match="缺凭据"):
            cache.call("qwen", "first", fail, bool, ready=missing)
        assert db.execute("SELECT count(*) FROM selection").fetchone()[0] == 0
        with pytest.raises(RuntimeError, match="响应未知"):
            cache.call("qwen", "first", fail, bool, ready=lambda: None)
        with pytest.raises(motion.Manual, match="上次判定未完成"):
            cache.call("qwen", "first", fail, bool, ready=lambda: None)
        with pytest.raises(motion.Manual, match="本月额度"):
            cache.call("qwen", "second", fail, bool, ready=lambda: None)
        cache = motion.MonthlyCache(db, "2027-01", offline=True)
        with pytest.raises(motion.Manual, match="离线模式"):
            cache.call("qwen", "third", fail, bool, ready=lambda: None)


def test_readonly_exact_public_projection_and_frozen_production_binding(tmp_path):
    mirror = tmp_path / "mirror"
    gen = mirror / "gen-test"
    gen.mkdir(parents=True)
    (mirror / "current").symlink_to(gen)
    source = gen / "app.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
        CREATE TABLE library_current(id,bvid,page_number,public_visible,creator_allowed,non_knowledge,
                                     has_analysis,has_formal_summary);
        CREATE TABLE analyses(id,video_id,is_official,version_status,publication_status,content_markdown,prompt_template_id);
        CREATE TABLE summaries(id,video_id,is_official,publication_status,summary_type,content_markdown);
        INSERT INTO library_current VALUES
            (1,'BV1MKbY6JECF',1,0,1,0,1,1), (2,'BV1MKbY6JECF',2,1,1,0,1,1),
            (3,'BV1MKbY6JECF',3,1,1,0,0,1), (4,'BV1MKbY6JECF',4,1,1,1,1,1),
            (5,'BV1MKbY6JECF',5,1,0,0,1,1);
        INSERT INTO analyses VALUES
            (1,1,1,'current','published','私人P1','typed-writing:x'),
            (9,2,1,'current','draft','草稿','typed-writing:x'),
            (10,2,1,'current','published','用户稿','user-custom:x'),
            (11,2,1,'superseded','published','旧版','typed-writing:x');
        INSERT INTO summaries VALUES
            (3,2,1,'published','formal','有专题不发板书'), (4,3,1,'published','formal','公开板书'),
            (5,3,0,'published','formal','私人板书'), (6,3,1,'draft','formal','待发板书');
        """)
        db.execute("INSERT INTO analyses VALUES (12,2,1,'current','published',?,'typed-writing:x')", (ARTICLE,))
        db.commit()
    before = source.read_bytes()
    assert motion.read_public_source(mirror, VIDEO) == ("article", 12, ARTICLE)
    assert motion.read_public_source(mirror, "BV1MKbY6JECF_p3") == ("board", 4, "公开板书")
    for key in ("BV1MKbY6JECF", "BV1MKbY6JECF_p1", "BV1MKbY6JECF_p4", "BV1MKbY6JECF_p5"):
        with pytest.raises(motion.Manual):
            motion.read_public_source(mirror, key)
    assert source.read_bytes() == before
    package = tmp_path / "input.json"
    package.write_text(json.dumps({"video": {"bvid": "BV1MKbY6JECF", "page_number": 2},
                                   "analysis": {"id": 12, "content_markdown": ARTICLE},
                                   "binding": {"analysisId": 12, "articleSha256": motion.digest(ARTICLE)}}))
    motion.validate_binding(package, "article", 12, ARTICLE, VIDEO)
    with pytest.raises(motion.Manual, match="版本不同"):
        motion.validate_binding(package, "article", 12, ARTICLE + "末尾有新字。", VIDEO)


def test_offline_cli_reports_manual_without_reading_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(motion.sys, "platform", "darwin")
    monkeypatch.setattr(motion, "read_public_source", lambda *args: ("article", 8, ARTICLE))

    def unexpected(*args):
        pytest.fail("离线不读取凭据或调用模型")

    monkeypatch.setattr(motion, "preflight", unexpected)
    monkeypatch.setattr(motion, "qwen_request", unexpected)
    output = tmp_path / "out.json"
    args = ["--video", VIDEO, "--mirror", str(tmp_path), "--state-dir", str(tmp_path / "state"),
            "--out", str(output), "--offline"]
    assert motion.main(args) == 0
    result = json.loads(output.read_text())
    assert result["status"] == "manual" and "离线" in result["reason"]
    assert output.stat().st_mode & 0o777 == 0o600
    assert motion.main(args) == 0 and json.loads(output.read_text()) == result


def test_qwen_uses_light_mode_without_live_request(monkeypatch):
    import httpx

    endpoint = "https://example.invalid/chat/completions"
    observed = []

    def reply(request):
        observed.append(json.loads(request.content))
        assert request.url == endpoint
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps({"items": [ITEM]})}}]})

    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    assert motion.qwen_request("公开材料", endpoint, "fixture-only") == [ITEM]
    assert observed[0]["model"] == "qwen3.8-flash"
    assert observed[0]["enable_thinking"] is False
    assert observed[0]["stream"] is False
