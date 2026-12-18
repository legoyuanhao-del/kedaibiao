"""正式板书与分段的离线回归，不访问模型或数据库。"""
import asyncio
import json

import pytest

from app.services import reading_board


def draft():
    return {
        "board": [{"title": "初稿只有一个话题", "lines": ["讲话开头的理由"], "refs": [1]}],
        "theme": "为什么要这样做",
        "logic": "用示例说明先后顺序",
        "timeline": [{"label": "开场", "ref": 1}],
        "claims": [{"claim": "试读要保留前提", "section": 1}],
    }


def test_short_reading_uses_one_call_for_overview_and_board():
    async def call(step, prompt, temperature):
        assert step == "board"
        assert "任务三，基于同一材料写速览" in prompt
        return json.dumps(draft(), ensure_ascii=False)

    result = asyncio.run(reading_board.generate_reading_board(
        "片名", ["这条字幕足够长而且没有重复，随后讲者说明这个事例成立的前提"], [], call,
    ))
    assert result["content_markdown"].startswith("## 初稿只有一个话题")
    data = json.loads(result["content_json"])
    assert data["主题"] == "为什么要这样做"
    assert data["reading_guide"]["sources"] == [["这条字幕足够长而且没有重"]]
    assert data["reading_guide"]["claims"] == [0]


def test_overview_reorders_only_anchored_timeline_labels_in_pairs():
    repeated = "重复内容无法独立定位" * 8
    sentences = [
        "开头先确认观察条件再界定论证范围", repeated, repeated,
        "结尾说明新的适用场景和必须满足的限制",
    ]
    guide = draft()
    guide["timeline"] = [
        {"label": "片尾甲", "ref": 4},
        {"label": "超界", "ref": 99},
        {"label": "片初", "ref": 1},
        {"label": "重复", "ref": 2},
        {"label": "片尾乙", "ref": 4},
        {"label": "布尔", "ref": True},
    ]

    async def call(step, prompt, temperature):
        assert step == "board"
        return json.dumps(guide, ensure_ascii=False)

    original = reading_board.formal_payload(guide, sentences)
    result = asyncio.run(reading_board.generate_reading_board("片名", sentences, [], call))
    data = json.loads(result["content_json"])
    assert data.pop("视频结构") == "片初 → 超界 → 片尾甲 → 重复 → 片尾乙 → 布尔"
    opening, outside, closing, ambiguous, tied, boolean = data["reading_guide"].pop("structure")
    assert opening.startswith("开头先确认")
    assert closing.startswith("结尾说明新")
    assert closing == tied
    assert (outside, ambiguous, boolean) == (None, None, None)

    original_data = json.loads(original["content_json"])
    original_data.pop("视频结构")
    original_data["reading_guide"].pop("structure")
    assert data == original_data
    assert result["content_markdown"] == original["content_markdown"]


def test_long_reading_reuses_existing_sections_and_validates_real_coverage():
    sentences = [f"第{index}段开始的文本有唯一开头" + "原字幕内容" * 400 for index in range(1, 8)]
    segments = [{"start": i * 100 + 0.3, "end": i * 100 + 1, "text": text}
                for i, text in enumerate(sentences)]
    # 已有分段的末条不是视频最后一句，也无需再花一次模型调用重做分段。
    outline = [{"timestamp": row["start"], "title": f"章节{i}", "part_outline": [
        {"timestamp": row["start"], "content": f"本段保留的事实{i}"},
    ]} for i, row in enumerate(segments[:5], 1)]
    chapters = reading_board.chapters_from_outline(outline, sentences, segments)
    assert [chapter["ref"] for chapter in chapters] == [1, 2, 3, 4, 5]
    delivery = {
        "board": [{"title": f"正式板书第{i}节", "lines": [f"原话中的独立问题{i}"], "refs": [i]}
                  for i in range(1, 6)],
        "claims": [{"claim": "结尾有条件", "section": 5}],
    }
    calls = []

    async def call(step, prompt, temperature):
        calls.append(step)
        if step == "board":
            return json.dumps(draft())
        assert step == "long"
        assert "首章和末章各保留" in prompt
        return json.dumps(delivery)

    formal = asyncio.run(reading_board.generate_reading_board("题名", sentences, chapters, call))
    assert calls == ["board", "long"]
    sources = json.loads(formal["content_json"])["reading_guide"]["sources"]
    assert len(sources) == 5 and all(sources)
    assert "正式板书第5节" in formal["content_markdown"]

    # 一节重复使用相同的锚点，无法让缺章的初稿通过。
    delivery["board"][-1]["refs"] = [4]
    with pytest.raises(ValueError, match="章节覆盖"):
        asyncio.run(reading_board.generate_reading_board("题名", sentences, chapters, call))
    assert calls[-3:] == ["board", "long", "long"]

    async def repair_call(step, prompt, temperature):
        if step == "long" and "上一版的校验结果" in prompt:
            assert "5 章节5" in prompt
            assert "程序已核实以下编号能唯一回到原字幕：[1, 2, 3, 4, 5]" in prompt
            delivery["board"][-1]["refs"] = [5]
        return await call(step, prompt, temperature)

    repaired = asyncio.run(reading_board.generate_reading_board("题名", sentences, chapters, repair_call))
    assert repaired == formal


@pytest.mark.parametrize(("first_output", "second_output"), [
    ("truncated", "valid"), ("truncated", "truncated"), ("truncated", "missing_fields"), ("length", "valid"),
])
def test_long_reading_restarts_an_incomplete_initial_json_once(first_output, second_output):
    # 用合成材料重现线上末尾刚打开引号的断法，无需真实字幕或模型。
    partial = '{\n' + ' ' * 1267 + '\n' * 73 + '    "claims":  "'
    with pytest.raises(json.JSONDecodeError) as error:
        reading_board.read_json(partial)
    assert (error.value.lineno, error.value.colno, error.value.pos) == (75, 16, 1357)
    sentences = [f"第{ref}段独立证据和前置条件" + "材料" * 2_400 for ref in range(1, 6)]
    chapters = [
        {"title": f"章节{ref}", "ref": ref, "items": [{"ref": ref, "content": f"原话要点{ref}"}]}
        for ref in range(1, 6)
    ]
    delivery = {
        "board": [{"title": f"板书第{ref}节", "lines": [f"原话要点{ref}"], "refs": [ref]} for ref in range(1, 6)],
        "claims": [{"claim": "片尾给出适用限制", "section": 5}],
    }
    calls = []

    async def call(step, prompt, temperature):
        calls.append(step)
        if len(calls) == 1:
            if first_output == "length":
                raise reading_board.LLMOutputLengthError("测试模型达到输出长度限制")
            return partial
        if step == "board":
            assert "重新生成完整" in prompt and "单行" in prompt
            assert partial not in prompt
            assert sentences[-1] in prompt
            return {"valid": json.dumps(draft()), "truncated": partial, "missing_fields": '{}'}[second_output]
        assert step == "long"
        return json.dumps(delivery)

    if second_output == "valid":
        formal = asyncio.run(reading_board.generate_reading_board("约两万四千字长片", sentences, chapters, call))
        assert calls == ["board", "board", "long"]
        assert "板书第5节" in formal["content_markdown"]
        assert all(json.loads(formal["content_json"])["reading_guide"]["sources"])
    else:
        kind = json.JSONDecodeError if second_output == "truncated" else KeyError
        with pytest.raises(kind):
            asyncio.run(reading_board.generate_reading_board("约两万四千字长片", sentences, chapters, call))
        assert calls == ["board", "board"]


@pytest.mark.parametrize("case", ["already_covered", "missing_tail", "duplicate_refs", "ambiguous_tail"])
def test_long_reading_selects_real_extra_refs_before_asking_model_again(case):
    sentences = [f"口播第{ref:02}段的独立开头和第一句原话" + "逐字原录" * 180 for ref in range(1, 17)]
    if case == "ambiguous_tail":
        sentences[14] = sentences[13]
    chapters = [
        {"title": f"章节{ref}", "ref": ref, "items": [
            {"ref": ref, "content": f"真实要点{ref}"}, {"ref": ref + 1, "content": f"真实要点{ref + 1}"},
        ]}
        for ref in range(1, 17, 2)
    ]
    refs = [[1, 2, 3, 4], [5], [7], [9], [1, 3, 5, 15]]
    if case == "already_covered":
        refs[-1] = [1, 3, 15, 5]
    elif case == "duplicate_refs":
        refs = [[1, 1, 1, ref] for ref in (3, 5, 7, 9, 15)]
    revision = {
        "board": [{"title": f"板书第{i}节", "lines": [f"原字幕的独立信息{i}"], "refs": row_refs}
                  for i, row_refs in enumerate(refs, 1)],
        "claims": [{"claim": "结果的适用范围", "section": 5}],
    }
    calls = []

    async def call(step, prompt, temperature):
        calls.append(step)
        if step == "board":
            return json.dumps(draft())
        if calls.count("long") == 2:
            assert "首章可用编号：[1, 2]。末章可用编号：[16]" in prompt
            assert "至少交付 5 节，每节保留 1 至 3 个" in prompt
            assert "不要把回看点只放在开头" in prompt
        return json.dumps(revision)

    if case == "ambiguous_tail":
        with pytest.raises(ValueError, match="章节覆盖"):
            asyncio.run(reading_board.generate_reading_board("长片", sentences, chapters, call))
        assert calls == ["board", "long", "long"]
        return

    result = asyncio.run(reading_board.generate_reading_board("长片", sentences, chapters, call))
    assert calls == ["board", "long"]
    data = json.loads(result["content_json"])
    guide = data["reading_guide"]
    assert guide["claims"] == [4]
    assert all(1 <= len(anchors) <= 3 for anchors in guide["sources"])
    assert any("第15段" in anchor for anchor in guide["sources"][-1])
    if case == "already_covered":
        assert [anchor[3:5] for anchor in guide["sources"][-1]] == ["01", "03", "15"]


def test_chapter_items_cannot_cross_into_the_next_chapter():
    rows = [{"title": "第一章", "ref": 1, "items": [{"ref": 19, "content": "更晚才出现"}]},
            {"title": "第二章", "ref": 3, "items": [{"ref": 3, "content": "按顺序"}]}]
    with pytest.raises(ValueError, match="前一章重叠"):
        reading_board.read_chapters(json.dumps({"chapters": rows}), 20)
