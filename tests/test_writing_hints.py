from scripts.reading_pilot.prompts import source_hints, topic_prompt


def test_hints_use_metadata_only():
    ordinary = "【视频标题】\n如何看报表（UP主：本月100万）\n【视频简介】\n记录\n【字幕】\n本月提高30%，分成三类，甲、乙、丙"
    assert source_hints(ordinary) == ""
    assert "逐位对齐" not in topic_prompt(ordinary, "")
    listed = "【视频简介】\n样本分成三组，北部、中部、南部。"
    assert "逐位对齐" in topic_prompt(listed, "")
    assert "统计期，正文" not in source_hints(listed)
    measured = "【视频标题】\n本季度销量环比增长12%"
    assert "统计期，正文" in topic_prompt(measured, "")
    assert "逐位对齐" not in source_hints(measured)
