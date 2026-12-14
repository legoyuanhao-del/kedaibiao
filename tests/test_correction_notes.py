"""离线覆盖专题正文、附注协议和展示组件之间的边界。"""
import asyncio
import json

import pytest

from scripts.reading_pilot import correction_notes as notes, pipeline


ARTICLE = "## 1. 产量\n\n资料能支持的结论是产量增加。"
SOURCE = ["当期增加率 1.5%，", "全年减少 -15 件。", "另有2万6314万件。", "口播省略机构名。"]


def row(original, explanation="材料只给出了变动方向。", kind="uncertain"):
    return dict(kind=kind, original=original, explanation=explanation)


def output(rows):
    return ARTICLE + "\n\n" + notes.SEPARATOR + "\n" + json.dumps(rows, ensure_ascii=False)


def test_quotes_are_grounded_bounded_plain_and_deduplicated():
    corrected = row("当期增加率1.5%", "1.5% 指的是当期。", "correction")
    uncertain = row("另有2万6314万件")
    missing_name = row("口播省略机构名")
    assert notes.split(output([
        row("当期增加率15%"), row("当期增加率1.5"), row("全年减少15件"),
        row("另有2万6314件"), row("不存在的引文"), row("当期增加率", "<b>解释</b>"),
        row("当期增加率", "超" * 201), row("全年减少", "\n换行"), row("当期增加率", kind="rumor"),
        corrected, row("当期增加率 1.5%，"), uncertain, missing_name, row("全年减少-15件"),
    ]), SOURCE) == (ARTICLE, [corrected, uncertain, missing_name])
    assert notes.split(output([row("1.5%全年减少-15件")]), SOURCE)[1]


@pytest.mark.parametrize("tail", [
    notes.SEPARATOR + '\n[{"kind":"uncertain",',
    notes.SEPARATOR + '\n{"error":true}',
    notes.SEPARATOR[:-4],
    notes.SEPARATOR[:5],
    notes.SEPARATOR + '\n' + "a" * 5001,
])
def test_malformed_and_truncated_protocol_is_never_article_content(tail):
    assert notes.split(ARTICLE + "\n\n" + tail, SOURCE) == (ARTICLE, [])
    assert notes.split(ARTICLE, SOURCE) == (ARTICLE, [])


@pytest.mark.parametrize("raw", [
    "", notes.SEPARATOR + "\n[]", "## 1. 只有标题\n" + notes.SEPARATOR + "\n[]",
    '[{"kind": "uncertain", "original": "不重要"}]',
])
def test_no_article_is_not_a_completed_write(raw):
    async def model(step, prompt, temperature):
        assert step == "topicFinal"
        return raw

    with pytest.raises(ValueError, match="没有返回正文"):
        asyncio.run(pipeline.finish({}, {"content_markdown": "板书"}, SOURCE, "general",
                                    {"knowledge_status": "knowledge"}, lambda *_: "", model))


def test_finish_preserves_the_article_and_suppresses_legacy_evidence_check():
    uncertain = row("另有2万6314万件")
    calls = []

    async def model(step, prompt, temperature):
        calls.append(step)
        if step == "topicFinal":
            return output([uncertain])
        assert uncertain["original"] not in prompt and notes.SEPARATOR not in prompt
        return json.dumps({"extra": [
            {"type": "evidence_check", "items": [{
                "claim": "产量增加", "status": "uncertain", "explanation": "此处只是旧模型的回执。",
            }]},
            {"type": "concept_collection", "items": [{
                "canonical_name": "产量", "context": "衡量产出的数量", "importance_reason": "是正文核心量。",
            }]},
        ]})

    result = asyncio.run(pipeline.finish({}, {"content_markdown": "板书"}, SOURCE, "general",
                                         {"knowledge_status": "knowledge"}, lambda *_: "", model))
    assert calls == ["topicFinal", "rich"]
    assert result["article"] == ARTICLE
    assert result["structure"]["correction_notes"] == [uncertain]
    assert [card["type"] for card in result["structure"]["components"]] == ["concept_collection"]
    assert all(uncertain["original"] not in str(card) for card in result["structure"]["components"])


def test_multiline_quote_is_readable_but_unsupported_diagnoses_are_omitted():
    quote = row("总数为100\n25万元", "数字断裂，缺少可以核实的合计。")
    guess = row("当期增加率", "语音识别将同音字听错了。", "correction")
    assert notes.split(output([guess, quote]), ["当期增加率", "总数为100", "25万元"])[1] == [
        dict(quote, original="总数为100 25万元", explanation="字幕里的数字在此断成两段，无法确认完整数值，也无法据此复算。")
    ]


def test_unresolved_note_does_not_offer_a_speculative_replacement():
    guess = row("名称不清", "根据上下文可能是甲公司。")
    assert notes.split(output([guess]), ["名称不清"]) == (ARTICLE, [])
