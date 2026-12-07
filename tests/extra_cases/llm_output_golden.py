#!/usr/bin/env python3
"""公共 LLM 输出健全层 golden。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from app.services import llm_output
from app.services.analysis_consistency_harness import parse_analysis_review_result
from app.services.transcript_consistency_harness import parse_review_result


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="llm-output-golden-") as temp:
        old_dir = llm_output.BAD_OUTPUT_DIR
        llm_output.BAD_OUTPUT_DIR = Path(temp)
        try:
            cases = [
                ('{"a": 1}', {"a": 1}),
                ('```json\n{"a": 1}\n```', {"a": 1}),
                ('模型说明：\n{"a": 1}\n以上。', {"a": 1}),
                ('{"a": 1,}', {"a": 1}),
                ('{“a”: 1}', {"a": 1}),
                ('[1, 2, 3]', [1, 2, 3]),
                ('{"a":', None),
                ('我不能完成这个请求。', None),
                ('', None),
            ]
            for raw, expected in cases:
                actual = llm_output.parse_llm_json_sync(raw, task="golden")
                assert actual == expected, (raw, actual, expected)
            assert llm_output.check_free_text_sane("这是正常的分析正文。") == (True, "正常")
            assert not llm_output.check_free_text_sane("")[0]
            assert not llm_output.check_free_text_sane("请求被拒绝")[0]
            assert not llm_output.check_free_text_sane("分析正文……")[0]
            review = parse_review_result('说明：```json {"verdict":"正常","confidence":0.9} ```')
            assert review["verdict"] == "正常" and review["confidence"] == 0.9
            analysis_review = parse_analysis_review_result('{"verdict":"跑题","confidence":0.8}')
            assert analysis_review["verdict"] == "疑似跑题"
            assert any(Path(temp).iterdir()), "解析失败应留档"
        finally:
            llm_output.BAD_OUTPUT_DIR = old_dir
    print("LLM 输出健全层 golden PASS：JSON 脏输入、失败留档、自由文本信号均符合预期")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
