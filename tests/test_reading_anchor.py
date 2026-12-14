"""摘要引文回到原字幕行，重复片段不能跳到另一处。"""
from server.app.services.reading_guide import _quote_index


def test_short_repeat_can_use_later_context_without_moving_to_next_segment():
    intro = "重复出现的采访开场白一行"
    rest = "甲乙丙丁戊" * 8
    lines = [intro, rest, "开场", intro, rest, "正文"]
    locate = _quote_index(lines)
    source = "".join(lines)
    for ref, start in [(1, 0), (4, len(intro + rest + "开场"))]:
        quote = locate(ref)
        assert quote and len(quote.encode("utf-16-le")) <= 96
        assert source.index(quote) == source.rindex(quote)
        assert start <= source.index(quote) < start + len(intro)


def test_unresolved_repeats_stay_unlinked_even_if_next_segment_is_unique():
    lines = ["同一个开场", "再说一遍" * 18, "前", "同一个开场", "再说一遍" * 18, "后"]
    assert _quote_index(lines)(1) is None
    assert _quote_index(lines)(4) is None
