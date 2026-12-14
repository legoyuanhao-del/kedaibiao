from scripts.reading_pilot.local_review import plan_local_review


def test_equal_sum_can_still_have_values_swapped():
    original = ["北方园区有12台", "南方园区有8台"]
    draft = "北方园区有8台，南方园区有12台。"
    plan = plan_local_review(draft, original)
    assert plan["prompt"] and plan["checks"][0]["kind"] == "object_number_mismatch"
    assert not plan_local_review("，".join(original), original)["prompt"]
    assert not plan_local_review(draft.replace("8台", "8人"), original)["prompt"]
    assert not plan_local_review(draft, [original[0], "统计年度变更", original[1]])["prompt"]
    assert not plan_local_review(draft, original + [draft])["prompt"]


def test_equivalent_ten_thousand_formats_do_not_trigger():
    text = "- **科技园区**：累计提供1.5万个工作岗位。"
    assert not plan_local_review(text, ["科技园区", "累计提供1万5000个工作岗位"])["prompt"]
    assert plan_local_review(text, ["科技园区", "累计提供1万6000个工作岗位"])["prompt"]
