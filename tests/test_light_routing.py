"""隔离路由只返回试读决定，不改正式文章、任务状态或收费。"""
import asyncio
import json
import sqlite3

import pytest

from scripts.reading_pilot import correction_notes, pipeline, routing
from server.app.services import primary_lenses, prompt_modules, taxonomy

NODES = [
    dict(id=1, depth=1, name="政治学"), dict(id=2, depth=1, name="哲学"),
    dict(id=3, depth=2, parent_id=1, name="国际政治"),
]
TYPES = [dict(type_id="event_analysis", name_zh="事件分析"),
         dict(type_id="portfolio_review", name_zh="持仓复盘", limited_domain="金融学")]
ANSWER = dict(keep=True, subject=1, detail=3, form="事件分析", topic="芯片采购限制")


def test_subject_and_type_independent():
    state, row = routing.decide(dict(ANSWER, subject=2), NODES, TYPES, manual=False)
    assert state == "completed" and row["node_id"] == 2 and row["detail_id"] is None
    state, row = routing.decide(dict(ANSWER, form="持仓复盘"), NODES, TYPES, manual=False)
    assert state == "general" and row["review"] == ["解读类型"] and row["detail_id"] == 3
    state, row = routing.decide(dict(ANSWER, subject=0), NODES, TYPES, manual=True)
    assert state == "general" and row["analysis_type_id"] == "event_analysis" and not row["node_id"]
    for bad in (None, {}, dict(ANSWER, subject=True), dict(ANSWER, keep="false"), dict(ANSWER, subject=-1)):
        with pytest.raises(ValueError):
            routing.decide(bad, NODES, TYPES, manual=True)


def test_light_path_skips_only_automatic_and_general_reaches_components(monkeypatch):
    calls = []
    note = dict(kind="uncertain", original="口播未明确机构", explanation="无法确认机构。")
    monkeypatch.setattr(routing, "catalog", lambda conn: (NODES, TYPES))
    monkeypatch.setattr(routing, "writing_prompt", lambda *_args, board: board)

    async def model(step, prompt, temperature):
        calls.append(step)
        if step == "board":
            return json.dumps(dict(theme="主题", logic="逻辑", timeline=[dict(ref=1, label="开头")],
                                   claims=[dict(claim="结论", section=1)],
                                   board=[dict(title="段落", lines=["板书正文"], refs=[1])]))
        if step == "finalroute":
            assert "板书正文" not in prompt and "原声抽样" in prompt
            return json.dumps(dict(ANSWER, subject=0, detail=0, keep=False, form="通用"))
        if step == "topicFinal":
            return "## 文章\n\n内容\n" + correction_notes.SEPARATOR + "\n" + json.dumps([note])
        assert note["explanation"] not in prompt
        return '{}'

    for manual in [True, False]:
        calls.clear()
        source = ["口播未明确机构" + "甲" * 500]
        result = asyncio.run(pipeline.run_light(None, 1, "标题", source, [], model, manual=manual))
        assert calls == ["board", "finalroute"] + (["topicFinal", "rich"] if manual else [])
        assert result["classification_state"] == ("general" if manual else "skipped")
        if manual:
            assert result["classification"]["manual_override"]
            assert result["classification"]["review"] == ["学科", "解读类型"]
            assert result["article"] == "## 文章\n\n内容"
            assert result["structure"]["status"] == "completed"
            assert result["structure"]["correction_notes"] == [note]


def test_prompt_length_and_opening_samples():
    for text, bound in [("甲" * 500, 270), ("请来两位老师" + "甲" * 500, 420)]:
        mat = routing.short_material("讲解", [text])
        assert sum(map(len, mat["原声抽样"])) == bound
        prompt = routing.classification_prompt("标题", mat, NODES, TYPES)
        assert "原片贯穿的组织方式" in prompt
        assert text not in prompt and "分析类型写作心法" not in prompt


def test_lens_install_preserves_manual_versions_and_category_cap():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = lambda cur, row: dict(zip([col[0] for col in cur.description], row))
    conn.executescript("""
        CREATE TABLE taxonomy_versions(id INTEGER, status TEXT);
        INSERT INTO taxonomy_versions VALUES(1, 'published');
        CREATE TABLE taxonomy_nodes(id INTEGER PRIMARY KEY, node_key TEXT, version_id INTEGER,
           depth INTEGER, name TEXT, content_status TEXT, parent_id INTEGER, slug TEXT, definition TEXT);
        CREATE TABLE prompt_modules(id INTEGER PRIMARY KEY, layer TEXT, module_key TEXT, version INTEGER,
           content TEXT, status TEXT, source TEXT, note TEXT);
        INSERT INTO prompt_modules VALUES(1,'domain_lens','other',1,'{}','draft','manual','');
        INSERT INTO taxonomy_nodes VALUES(42,'other',1,1,'法学','active',NULL,NULL,NULL);
    """)
    for i, name in enumerate(primary_lenses.SUPPLEMENTS, 1):
        conn.execute("INSERT INTO taxonomy_nodes VALUES(?,?,1,1,?,'active',NULL,NULL,NULL)", (i, str(i), name))
    assert len(primary_lenses.install_missing(conn)) == 8
    assert not primary_lenses.install_missing(conn)
    assert not prompt_modules.get_published(conn, "domain_lens", "other")
    for i in range(1, 9):
        assert all(prompt_modules.merge_domain_lens(conn, i)["merged"].values())
    for i in range(5):
        child = taxonomy.add_content_cluster(conn, 1, f"类别{i}")
    with pytest.raises(ValueError, match="最多"):
        taxonomy.add_content_cluster(conn, 1, "多余")
    assert taxonomy.add_content_cluster(conn, child, "细分", depth=3)


@pytest.mark.parametrize("cue", [
    "今天请到一位产品负责人，接下来由我提问，请您介绍经验。",
    "这是视频播客，我是主持人。请您谈谈接手后的变化。",
    "本人账户目前持仓三成，这次卖出后我记录了盈亏。",
    "这里是生产线，沿作业流程可以看到各岗位如何配合。",
    "这组数据需要统一统计口径，再比较同比与环比。",
    "这套学说的思想脉络从概念的定义展开。",
    "现在进行现场演示，操作步骤可以跟着复做。",
])
def test_form_evidence_after_opening_survives_short_sampling(cue):
    text = "片头预告。" + "甲" * 400 + cue + "乙" * 900
    mat = routing.short_material("整理者写了一些结论", [text])
    assert len(mat["原声抽样"]) == 3
    assert sum(map(len, mat["原声抽样"])) <= 420
    assert any(cue in clip for clip in mat["原声抽样"])
    assert all(clip in text for clip in mat["原声抽样"])
    assert text not in routing.classification_prompt("普通标题", mat, NODES, TYPES)


def test_short_and_empty_original_are_not_repeated_or_invented():
    assert routing.short_material("速览", []) == {"速览": "速览", "原声抽样": []}
    short = "先关电，再拆面板。这里演示第一步。"
    assert routing.short_material("步骤概述", [short])["原声抽样"] == [short]
    # 独白回答观众不触发嘉宾开场加长，也不由代码强制变成访谈。
    solo = "今天回答大家常问我的几个问题，聊一聊这一年的感受。" + "甲" * 600
    assert sum(map(len, routing.short_material("问答", [solo])["原声抽样"])) == 270


def test_form_hints_separate_claims_from_explanation_and_personal_records():
    types = [dict(type_id=k, name_zh=k) for k in routing.TYPE_HINTS]
    prompt = routing.classification_prompt("主题", {"速览": "有结论", "原声抽样": ["讲清原因"]}, NODES, types)
    assert "有争议的主张" in prompt and "普通有结论不算" in prompt
    assert "本人账户" in prompt and "夹带市场评论" in prompt
    assert "单人答观众不算" in prompt and "机制、原理" in prompt
    assert "口径、变化" in prompt and "真实现场" in prompt and "思想脉络" in prompt
    assert "分析类型写作心法" not in prompt
    assert len(prompt) < 1500  # 仍为短选择提示，未塞入整套写作模板。


def test_dialogue_can_be_personal_history_after_a_preview_but_not_solo_audience_qa():
    cue = "一开始你是怎么选定方向的？我最初也没有计划，是后来慢慢摸索的。"
    material = routing.short_material("个人经验整理", ["预告" + "甲" * 430 + cue + "乙" * 1000])
    assert any(cue in clip for clip in material["原声抽样"])
    prompt = routing.classification_prompt("创业经历", material, NODES, TYPES)
    assert "核对实际多人问答" in prompt
    assert "嘉宾亲历" in prompt
    solo = routing.short_material("独白答疑", ["今天回答观众留言，分享我这一年的经验。" + "甲" * 500])
    assert "原声有对话线索" not in routing.classification_prompt("年度回顾", solo, NODES, TYPES)
    assert sum(map(len, material["原声抽样"])) <= 420


def test_data_is_a_body_of_evidence_and_event_requires_an_actual_occurrence():
    prompt = routing.choices(NODES, [dict(type_id=k, name_zh=k) for k in routing.TYPE_HINTS])
    for phrase in ["系列统计", "行业财报", "调查", "多期趋势", "整篇推论", "具体发生的事", "行动方", "一般社会现象不算事件"]:
        assert phrase in prompt
