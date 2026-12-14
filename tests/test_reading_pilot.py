"""离线小样。无正式文章、模型调用或写库。"""
from scripts.reading_pilot import hybrid
from scripts.reading_pilot.prompts import bridge_prompt, merge_board


def test_keep_precedent_and_late_qualification():
    sentences = ["上次延了一个月", "为什么", "因为讨论的是授权", "如果单独提", "难通过",
                 "而如果作为附款", "有空间", "另一个问题", "举例", "补充", "解释", "说不定能过"]
    original = {"board": [{"title": "背景", "lines": ["往事"], "refs": [1]},
                          {"title": "条件", "lines": ["先例", "笼统概括"], "refs": [1, 4]}],
                "claims": [{"claim": "原论点", "section": 2}]}
    change = {"repairs": [{"section": 1, "lines": ["背景", "授权的两种条件", "说不定能过"],
                           "refs": [1, 4, 12]}]}
    out = merge_board(original, change, sentences)
    assert out["board"][1]["lines"] == ["先例", "授权的两种条件", "说不定能过"]
    assert out["board"][1]["refs"] == [1, 2, 12]
    assert original["board"][1]["lines"][1] == "笼统概括"
    assert out["claims"][0]["claim"] == "授权的两种条件"
    assert bridge_prompt([], ["条件不成对"], []) is None
    original["board"][0]["refs"] = [5]
    assert merge_board(original, change, sentences) == original


def test_rules_are_conservative():
    def test_row(s):
        return {"candidate_id": "candidate_01", "heading": "比较", "excerpt": s}
    c = test_row("- **支持方案**：\n    - **甲**：省时\n- **反对方案**：\n    - **乙**：成本高")
    assert hybrid.rule(c) == "contrast"
    assert "成本高" in hybrid.relation(c, "contrast")["items"][0]["right_content"]
    c["excerpt"] += "\n没有字段的后文"
    assert hybrid.rows(c) == []
    assert hybrid.rule(test_row("- **2020年**：开始\n- **2021年**：结束")) == "timeline"
    assert hybrid.rule(test_row("- **2021年**：结束\n- **2020年**：开始")) is None
    mixed = test_row("- **起源**：先例\n- **变化**：扩张\n- **规模**：一百家")
    assert hybrid.apply_choice(mixed, "progression") == "points"


def test_people_use_actual_lines_and_keep_body():
    article = "开头是足以唯一定位的一段介绍文字，后文包含多位参与者的主张。\n\n甲主张讨论。其他人附议。\n乙反对。"
    people = {"type": "role_relation", "items": [
        {"role_name": "甲", "line": 3, "function": "捏造"},
        {"role_name": "乙", "line": 4}, {"role_name": "甲", "line": 3},
        {"role_name": "丙", "line": 4}]}
    card = hybrid.extra_card(people, article)
    assert [i["function"] for i in card["items"]] == ["甲主张讨论。", "乙反对。"]
    assert "coverage" not in card
    assert hybrid.extra_card(people, article.replace("乙", "甲")) is None
    assert hybrid.extra_card(people, article + "\n" + article) is None


def test_cleaner_keeps_supporting_examples():
    article = "## 方案比较\n\n- **支持提议**：可以省下交通时间。\n- **反对提议**：需要修改现有计划。"
    result = hybrid.build(article, {"cards": [], "extra": []}, "event_analysis")
    assert result["ok"]
    card, = result["components"]
    coverage = card["coverage"]
    assert article[coverage["start_offset"]:coverage["end_offset"]] == card["fallback_markdown"]


_OVERVIEW = {"theme": "主题", "logic": "举例", "timeline": [{"label": "开始", "ref": 1}],
             "claims": [{"claim": "判断", "section": 1}]}


def test_no_extra_read_on_simple_text():
    import asyncio
    import json
    from scripts.reading_pilot.pipeline import run

    steps = []

    async def model(step, prompt, temperature):
        steps.append(step)
        if step == "topicFinal":
            assert "## 主题" in prompt
            return "## 正文\n\n仅一项，保留原段。"
        return json.dumps({
            "board": {**_OVERVIEW, "board": [{"title": "主题", "lines": ["一个例子"], "refs": [1]}]},
            "rich": {"cards": [], "extra": []},
        }[step])

    async def classify(markdown):
        assert markdown == "## 主题\n\n- 一个例子"
        return "completed", {"knowledge_status": "knowledge", "node_id": 12, "analysis_type_id": "event_analysis"}

    out = asyncio.run(run("短讲", ["一个例子"], [], classify, lambda md, row: md, model))
    assert out["classification"]["node_id"] == 12
    assert steps == ["board", "topicFinal", "rich"]
    assert out["article"].endswith("保留原段。")
    assert not out["structure"]["components"]


def test_whole_article_has_no_three_list_ceiling():
    parts = [f"## 第{i}节\n\n- **原因{i}**：条件{i}\n- **现象{i}**：表现{i}" for i in range(1, 6)]
    article = "\n\n".join(parts)
    picks = [{"id": f"candidate_{i:02d}", "kind": "points"} for i in range(1, 6)]
    result = hybrid.build(article, {"cards": picks}, "event_analysis")
    assert len(result["components"]) == 5
    assert all(c["title"] == "关键信息" and c["coverage"] for c in result["components"])


def test_first_pair_only_replaces_matching_lines():
    article = "## 选择\n\n- **可控**：准备\n- **不可控**：结果\n- **结论**：采取行动"
    result = hybrid.build(article, {"cards": [{"id": "candidate_01", "kind": "split"}]}, "event_analysis")
    card, = result["components"]
    assert card["type"] == "generic_contrast"
    assert "结论" not in card["coverage"]["excerpt"]
    assert article[card["coverage"]["end_offset"]:].strip() == "- **结论**：采取行动"


def test_long_board_rejects_missing_chapter_and_invalid_locator():
    from scripts.reading_pilot.prompts import checked_long_board
    chapters = [{"ref": n, "items": [{"ref": n}]} for n in (1, 10)]
    draft = {"board": [{"refs": [1, 10]}]}
    patch = {"board": [{"title": "对照", "lines": ["两个时间点"], "refs": [1]}],
             "claims": [{"claim": "判断", "section": 1}]}
    assert checked_long_board(draft, patch, chapters) is draft
    patch["board"][0]["refs"] = [1, 99]
    assert checked_long_board(draft, patch, chapters) is draft
    patch["board"][0]["refs"] = [1, 10]
    assert checked_long_board(draft, patch, chapters) == patch


def test_comparisons_have_same_reading_direction_across_examples():
    c = dict(candidate_id="one", heading="比较", excerpt="- **不可控**：天气\n- **可控**：行程")
    item, = hybrid.relation(c, "contrast")["items"]
    assert (item["left_label"], item["left_content"]) == ("可控", "行程")
    assert (item["right_label"], item["right_content"]) == ("不可控", "天气")


def test_colored_marks_keep_exact_unique_lines_and_skip_unsafe_suggestions():
    body = "## 不能直接作为正文的标题\n如果**资源有限**就要保留余地。\n重复出现的句子需要谨慎。\n重复出现的句子需要谨慎。"
    text = "如果资源有限就要保留余地"
    assert hybrid.anchored_marks(body, [
        ["主旨", 1, "不能直接作为正文的标题"], ["小结", 1, text],
        ["主旨", 2, "如果资源有限就要放弃投资"], ["重点", 3, "重复出现的句子需要谨慎"],
        ["小结", False, text], [[], 2, text], ["<script>", 2, text], None,
        ["小结", 2, text], ["重点", 2, text]
    ]) == [{"kind": "summary", "excerpt": text}]
    assert hybrid.anchored_marks(body, {}) == []


def test_classify_final_board_before_topic_without_leaking_subtitles():
    import asyncio
    import json
    from scripts.reading_pilot.pipeline import run

    calls = []
    chapters = [{"ref": 1, "title": "主题", "items": [{"ref": 1, "content": "分段要点"}]}]

    async def model(step, prompt, temperature):
        calls.append(step)
        if step == "topicFinal":
            return "## 标题\n\n分析正文"
        return json.dumps({
            "board": {**_OVERVIEW, "board": [{"title": "旧稿", "lines": ["初稿"], "refs": [1]}]},
            "long": {"board": [{"title": "终稿", "lines": ["补齐条件"], "refs": [1]}],
                     "claims": [{"claim": "论点", "section": 1}]},
            "rich": {"cards": [], "extra": []},
        }[step])

    async def classify(summary):
        calls.append("classify")
        assert summary == "## 终稿\n\n- 补齐条件"
        return "completed", {"knowledge_status": "knowledge", "node_id": 42, "analysis_type_id": "event_analysis"}

    def compose(summary, record):
        assert summary == "## 终稿\n\n- 补齐条件" and record["node_id"] == 42
        return summary

    asyncio.run(run("长片", ["长字幕" * 4000], chapters, classify, compose, model))
    assert calls == ["board", "long", "classify", "topicFinal", "rich"]


def test_incomplete_classification_keeps_board_without_generating_topic():
    import asyncio
    import json
    from scripts.reading_pilot.pipeline import run

    async def model(step, prompt, temperature):
        assert step == "board"
        return json.dumps({**_OVERVIEW, "board": [{"title": "主题", "lines": ["要点"], "refs": [1]}]})

    async def classify(summary):
        return state, row

    for state, row in [("not_started", None), ("failed", None), ("invalid", {}),
                       ("pending", {"knowledge_status": "knowledge", "analysis_type_id": "event_analysis"}),
                       ("completed", {"knowledge_status": "non_knowledge"})]:
        out = asyncio.run(run("短讲", ["要点"], [], classify, None, model))
        assert out["classification_state"] == state and out["guide"]["board"]
        assert "article" not in out and "structure" not in out


def test_evidence_card_title_excludes_markdown_and_repeated_explanation():
    body = '## 待核验\n\n1. **市场份额**：应核查统计口径。'
    row = {'claim': '**市场份额**：应核查统计口径。', 'status': 'uncertain', 'explanation': '缺少统计口径'}
    card = {'type': 'evidence_check', 'items': [row]}
    assert hybrid.extra_card(card, body)['items'][0]['claim'] == '市场份额'
    assert hybrid.extra_card(card, body.replace('核查', '查询')) is None


def test_reader_payload_quotes_are_unambiguous_and_one_based():
    import json
    from server.app.services.reading_guide import formal_payload

    repeated = '重复的开头' * 9
    guide = {**_OVERVIEW, "board": [{"title": "甲", "lines": ["例子"], "refs": [1, 2, 3]}],
             "claims": [{"claim": "真", "section": 1}, {"claim": "误", "section": 0}]}
    result = formal_payload(guide, [repeated, repeated, "实际 可用的句子", "尾声"])
    fields = json.loads(result["content_json"])
    links = fields["reading_guide"]
    assert result["content_markdown"] == "## 甲\n\n- 例子"
    assert links["claims"] == [0, None] and links["structure"] == [None]
    assert links["sources"] == [["实际可用的句子尾声"]]
    assert json.loads(formal_payload(guide, [])["content_json"])["reading_guide"]["sources"] == [[]]
