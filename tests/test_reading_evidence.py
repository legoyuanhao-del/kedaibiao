from scripts.reading_pilot import prompts, local_review


def test_order_evidence_respects_narrative_boundaries():
    transcript = ["不是两处", "而是两人", "先说另一位", "就是小周", "再回到第一个问题", "小方", "这是头一件事"]
    snippet = prompts.order_evidence(transcript)
    other = next(s for s in snippet.splitlines() if "先讲的另一题" in s)
    assert "小周" in other and "小方" not in other
    assert "而是两人" in snippet and "小方" in snippet
    assert not prompts.order_evidence(["先说另一例", "随便说说"])
    assert not prompts.order_evidence(["先说另一个", *(["过场"] * 32), "回到第一题"])
    assert "小周" in prompts.paragraph_prompt("主题", transcript)
    assert snippet in prompts.board_prompt("主题", transcript, [])
    assert snippet in prompts.topic_prompt("【字幕】\n" + "\n".join(transcript), "")


def test_context_that_denies_a_finding_cannot_confirm_it():
    row = dict(id="local-1", evidence=[dict(id="s-1", text="样机数量12台")])
    plan = dict(checks=[row], review=[row])
    reply = {"checks":[dict(id="local-1", status="confirmed", reason="与草稿一致，疑点不成立。",
                          evidence=[dict(id="s-1",quote="数量12台")])]}
    audit, = local_review.collect_local_answer(plan, reply)
    assert audit["model_status"] == "confirmed"
    assert audit["status"] == "unverified_response"
    assert audit["citations"][0]["quote"] == "数量12台"


def test_opposite_directions_flag_only_related_evidence():
    pairs = [
        ("胸鳍两侧交替用力", "用自己胸鳍两侧一起使劲儿"),
        ("均线按时间顺序自上而下排列", "非常按照时间顺序自下往上排好了"),
        ("各级审批自下而上进行", "各级审批从上往下办理"),
    ]
    for article, voice in pairs:
        plan = local_review.plan_local_review(article, [voice])
        assert plan["checks"][0]["kind"] == "opposite_direction"
        assert plan["checks"][0]["evidence"][0]["text"] == voice
        assert not local_review.plan_local_review(article, [article])["checks"]
    for line in ["树叶自下而上生长", "流水方向不是自下而上", "流水方向自下而上或自上而下"]:
        assert not local_review.plan_local_review("流水方向自上而下", [line])["checks"]


def test_opposite_direction_with_numbers_split_between_subtitles():
    a = "按12厘米、23厘米、45厘米、56厘米自上而下排列"
    lines = ["12厘米", "23厘米", "45厘米", "56厘米", "从下往上排好"]
    issue, = local_review.opposite_directions(a, lines)
    assert {e['ref'] for e in issue['evidence']} == {1,2,3,4,5}
    assert not local_review.opposite_directions(a, ["12厘米", "23厘米", "从下往上排好"])
    assert not local_review.opposite_directions(a, [*lines, "倒过来则从上往下"])
    assert not local_review.opposite_directions(a, list(reversed(lines[:-1])) + [lines[-1]])
