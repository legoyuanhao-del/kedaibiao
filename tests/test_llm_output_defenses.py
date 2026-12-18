"""离线验证协议协商、校正次数、模型绑定、回写前的时间轴门槛。"""
import asyncio
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def modules(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "server"))
    from app.services import llm, llm_output, paragraph_summary

    monkeypatch.setattr(llm_output, "VALIDATION_EVENTS", tmp_path / "llm-output-validation.jsonl")
    monkeypatch.setattr(llm_output, "BAD_OUTPUT_DIR", tmp_path / "bad-output")
    monkeypatch.setattr(llm, "_response_format_unsupported", set())
    monkeypatch.setattr(llm, "_stream_options_unsupported", set())
    monkeypatch.setattr(llm.llm_meter, "record_call", lambda **kwargs: None)
    monkeypatch.setattr(llm, "resolve_task_options", lambda *_: SimpleNamespace(
        temperature=0, max_tokens=None, thinking=False, retries=0, timeout_seconds=5,
    ))
    return llm, llm_output, paragraph_summary


def mock_http(monkeypatch, handle):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))


def sse(text):
    line = json.dumps({"choices": [{"delta": {"content": text}}]})
    return httpx.Response(200, text=f"data: {line}\n\ndata: [DONE]\n\n")


def test_json_request_negotiation_is_scoped_to_endpoint_and_keeps_markdown(modules, monkeypatch):
    llm, _, _ = modules
    posts = []

    def handler(request):
        body = json.loads(request.content)
        posts.append((request.url.host, body))
        if request.url.host == "compat.test" and "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "Unknown request parameter: response_format"}})
        return sse('{"ok":true}')

    mock_http(monkeypatch, handler)

    async def run():
        compat = llm.LLMProvider(name="qwen", base_url="https://compat.test/v1", api_key="test", model="qwen3.8-flash")
        native = llm.LLMProvider(name="qwen", base_url="https://native.test/v1", api_key="test", model="qwen3.8-flash")
        await llm._chat_completion_with_provider("classify", "classification", compat, 0)
        await llm._chat_completion_with_provider("verify", "transcript_consistency", compat, 0)
        await llm._chat_completion_with_provider("verify", "analysis_consistency", native, 0)
        await llm._chat_completion_with_provider("full article", "deep_analysis", native, 0)
        with llm.json_object_response():
            await llm._chat_completion_with_provider("components", "deep_analysis", native, 0)
        await llm._chat_completion_with_provider("full summary", "formal_summary", native, 0)

    asyncio.run(run())
    assert [body.get("response_format") for _, body in posts] == [
        {"type": "json_object"}, None, None, {"type": "json_object"}, None, {"type": "json_object"}, None,
    ]
    assert posts[0][1]["enable_thinking"] is False
    assert posts[0][1]["stream_options"] == posts[1][1]["stream_options"]
    assert "JSON" in posts[1][1]["messages"][0]["content"]
    assert "JSON" not in posts[-1][1]["messages"][0]["content"]


def test_json_negotiation_does_not_cache_unrelated_400(modules, monkeypatch):
    llm, _, _ = modules
    posts = []

    def handler(request):
        posts.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "Invalid value for response_format"}})

    mock_http(monkeypatch, handler)
    provider = llm.LLMProvider("mimo", "https://model.test/v1", "test", "mimo-v2.6-flash")
    for _ in range(2):
        with pytest.raises(llm.LLMError):
            asyncio.run(llm._chat_completion_with_provider("classify", "classification", provider, 0))
    assert len(posts) == 2 and all("response_format" in body for body in posts)


def test_json_negotiation_does_not_mask_safety_rejection(modules, monkeypatch):
    llm, _, _ = modules
    posts = []

    def handler(request):
        posts.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "请求被拒绝，触发内容安全策略，response_format not supported"}})

    mock_http(monkeypatch, handler)
    provider = llm.LLMProvider("mimo", "https://model.test/v1", "test", "mimo-v2.6-flash")
    with pytest.raises(llm.LLMSafetyEmpty):
        asyncio.run(llm._chat_completion_with_provider("classify", "classification", provider, 0))
    assert len(posts) == 1 and not llm._response_format_unsupported


def test_formal_board_json_length_limit_is_not_a_successful_completion(modules, monkeypatch):
    llm, _, _ = modules
    recorded = []
    monkeypatch.setattr(llm.llm_meter, "record_call", lambda **kwargs: recorded.append(kwargs))

    def handler(_request):
        # 即使凑巧在对象末尾触发长度限制，供应商仍明确将这次生成标为未完成。
        events = [
            {"choices": [{"delta": {"content": '{"board": []}'}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            {"choices": [], "usage": {"prompt_tokens": 28, "completion_tokens": 6}},
        ]
        stream = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, text=stream + "data: [DONE]\n\n")

    mock_http(monkeypatch, handler)
    provider = llm.LLMProvider("qwen", "https://model.test/v1", "test", "qwen3.8-flash")
    with llm.json_object_response(), pytest.raises(llm.LLMOutputLengthError):
        asyncio.run(llm._chat_completion_with_provider("board", "formal_summary", provider, 0))
    assert len(recorded) == 1
    assert recorded[0]["status"] == "error" and recorded[0]["error_kind"] == "output_length"
    assert recorded[0]["error_detail"] == "finish_reason=length"
    assert recorded[0]["usage"]["completion_tokens"] == 6


@pytest.mark.parametrize("event_stream", [True, False])
def test_qwen_data_inspection_failure_is_classified_as_safety(modules, monkeypatch, event_stream):
    llm, _, _ = modules
    meter = []
    monkeypatch.setattr(llm.llm_meter, "record_call", lambda **kwargs: meter.append(kwargs))
    # id=513 现役千问端点返回的 HTTP 400 错误体。普通 JSON 也会保留同一拒答含义。
    payload = {"error": {"code": "data_inspection_failed", "param": None,
                         "message": "Input text data may contain inappropriate content.",
                         "type": "data_inspection_failed"}}

    def handler(_request):
        if event_stream:
            return httpx.Response(400, text=f"data: {json.dumps(payload)}\n\n")
        return httpx.Response(400, json=payload)

    mock_http(monkeypatch, handler)
    provider = llm.LLMProvider("qwen", "https://model.test/v1", "test", "qwen3.8-flash")
    with pytest.raises(llm.LLMSafetyEmpty, match="安全风控拒答"):
        asyncio.run(llm._chat_completion_with_provider("components", "deep_analysis", provider, 0))
    assert [entry["error_kind"] for entry in meter] == ["safety"]
    assert not llm._response_format_unsupported


def test_four_outcomes_report_without_payload_or_credentials(modules, monkeypatch):
    llm, output, _ = modules
    calls = []
    origin = llm.LLMProvider("backup", "https://original.test/v1", "secret-in-test", "original")
    wrong = llm.LLMProvider("primary", "https://other.test/v1", "wrong-in-test", "different")
    monkeypatch.setattr(llm, "_official_route", lambda *_: (wrong, origin))
    monkeypatch.setattr(llm, "load_official_llm_config", lambda: {})

    def handler(request):
        body = json.loads(request.content)
        calls.append((request.url.host, body))
        if "最终失败测试" in body["messages"][-1]["content"]:
            return sse('{"value":null}')
        return sse('{"value":"corrected"}')

    mock_http(monkeypatch, handler)

    def validate(raw):
        data = output.parse_llm_json_sync(raw, dump_on_fail=False)
        if not isinstance(data, dict) or not isinstance(data.get("value"), str):
            return output.OutputCheck(error="value 必须为字符串")
        return output.OutputCheck(data["value"], cleaned=not output.raw_json_is_object(raw))

    async def run():
        with llm.official_model_policy():
            for prompt, original, expected in (
                ("直接通过", '{"value":"plain"}', "plain"),
                ("围栏恢复", '```json\n{"value":"wrapped"}\n```', "wrapped"),
                ("模型校正", '{"value":123}', "corrected"),
                ("最终失败测试", '{"value":false}', None),
            ):
                async def request(text):
                    return await llm.chat_completion(text, task="formal_summary")
                result = await output.calibrate_structured_output(
                    original, origin, prompt=prompt, stage="summary_points",
                    validate=validate, request=request, video_id=7, job_id="test-job",
                )
                assert result.value == expected
                assert (result.error is None) == (expected is not None)

    asyncio.run(run())
    assert len(calls) == 2 and {host for host, _ in calls} == {"original.test"}
    assert all(body["model"] == "original" and body["response_format"] == {"type": "json_object"} for _, body in calls)
    correction = calls[0][1]["messages"][-1]["content"]
    assert 'value 必须为字符串' in correction and '{"value":123}' in correction
    log = output.VALIDATION_EVENTS.read_text()
    assert "secret-in-test" not in log and "value" not in log and "最终失败测试" not in log
    assert [json.loads(line)["outcome"] for line in log.splitlines()] == [
        "first_pass", "l1_recovered", "l2_recovered", "failed",
    ]
    result = subprocess.check_output(
        [sys.executable, str(ROOT / "scripts" / "report_llm_output_validation.py"), str(output.VALIDATION_EVENTS)],
        text=True,
    )
    row = next(csv.DictReader(io.StringIO(result)))
    assert [row[key] for key in ("total", "first_pass", "l1_recovered", "l2_recovered", "failed")] == ["4", "1", "1", "1", "1"]


def test_chunk_downshift_and_tail_append_preserve_real_timestamps(modules, monkeypatch):
    llm, _, paragraph = modules
    monkeypatch.setattr(paragraph, "_FULL_TIMELINE_CHAR_LIMIT", 180)
    monkeypatch.setattr(paragraph, "_REDUCED_TIMELINE_CHAR_LIMIT", 85)
    monkeypatch.setattr(paragraph, "build_paragraph_summary_prompt", lambda *, transcript, **_: transcript)
    segments = [
        {"start": second, "end": second + 5, "text": f"字幕{index}" + "合" * 53}
        for index, second in enumerate((0, 10, 20, 30, 300))
    ]
    provider = llm.LLMProvider("mimo", "https://testing.test", "test", "mimo-v2.6-flash")
    seen = []

    def outline(stamp):
        return f"## 章节\n### {stamp} 章节\n- {stamp} 可点击小节"

    async def fake_chat(prompt, *, task):
        assert task == "quick_summary"
        stamps = [line[1:line.index("]")] for line in prompt.splitlines() if line.startswith("[")]
        seen.append((stamps, "未覆盖的尾段" in prompt))
        if stamps == ["00:00", "00:10"]:
            raise llm.LLMContextLengthError("maximum context length")
        markdown = outline(stamps[0])
        if stamps == ["00:20", "00:30"]:
            markdown += "\n### 00:30 第二章\n- 00:30 小节"
        return markdown, provider

    monkeypatch.setattr(paragraph, "chat_completion", fake_chat)
    content, _ = asyncio.run(paragraph._generate_paragraph_outline(
        paragraph.timestamped_subtitle("", segments), segments, {}, 9,
    ))
    parsed = paragraph._parse_generated_markdown(content)
    assert [c["timestamp"] for c in parsed["outline"]] == [0, 10, 20, 30, 300]
    assert seen[-1] == (["05:00"], False)
    assert (["00:00"], False) in seen and (["00:10"], False) in seen

    monkeypatch.setattr(paragraph, "_FULL_TIMELINE_CHAR_LIMIT", 20_000)
    a = [{**segments[0]}, {**segments[-1]}]
    seen.clear()
    content, _ = asyncio.run(paragraph._generate_paragraph_outline(paragraph.timestamped_subtitle("", a), a, {}, 9))
    assert seen == [(["00:00", "05:00"], False), (["05:00"], True)]
    assert [c["timestamp"] for c in paragraph._parse_generated_markdown(content)["outline"]] == [0, 300]


def test_tail_rejects_a_time_before_its_source_range(modules, monkeypatch):
    llm, _, paragraph = modules
    monkeypatch.setattr(paragraph, "build_paragraph_summary_prompt", lambda *, transcript, **_: transcript)
    segments = [{"start": 0, "end": 5, "text": "开场"}, {"start": 240, "end": 250, "text": "尾部"}]
    prompts = []

    async def fake_chat(prompt, **kwargs):
        prompts.append(prompt)
        return "## 章节\n### 00:00 开场\n- 00:00 内容", llm.LLMProvider("mimo", "https://testing.test", "test", "flash")

    monkeypatch.setattr(paragraph, "chat_completion", fake_chat)
    with pytest.raises(paragraph.ParagraphSummaryFormatError, match="早于当前字幕块"):
        asyncio.run(paragraph._generate_paragraph_outline(paragraph.timestamped_subtitle("", segments), segments, {}, 2))
    assert len(prompts) == 3
    assert "未覆盖的尾段" in prompts[1] and "[00:00]" not in prompts[1]
    assert "原输出" in prompts[2]


def test_paragraph_correction_names_the_conflicting_time_boundary(modules, monkeypatch):
    llm, _, paragraph = modules
    # id=547 的实际失败形状，上一章小节与下一章起点都落在 06:48。
    chapter1 = "## 章节\n### 05:14 广告植入\n- 05:14 说明\n"
    boundary_part = "- 06:48 历史对照\n"
    chapter2 = "### 06:48 三大特征\n- 06:48 时代变迁\n"
    original = chapter1 + boundary_part + chapter2
    corrected = chapter1 + chapter2 + boundary_part
    prompts = []
    provider = llm.LLMProvider("qwen", "https://testing.test", "test", "qwen3.8-flash")

    async def fake_chat(prompt, *, task):
        assert task == "quick_summary"
        prompts.append(prompt)
        return (original if len(prompts) == 1 else corrected), provider

    monkeypatch.setattr(paragraph, "chat_completion", fake_chat)
    with pytest.raises(paragraph.ParagraphSummaryFormatError, match="06:48.*06:48.*不能相同"):
        paragraph._parse_generated_markdown(original)
    result, _ = asyncio.run(paragraph._generate_parseable_paragraph_summary("字幕", []))
    assert result == corrected
    assert len(prompts) == 2
    assert "下一大章起点 06:48 必须晚于上一章最后一个时间点 06:48" in prompts[1]
    assert original in prompts[1]


def test_reading_qwen_route_disables_thinking_and_keeps_response_shapes(modules, monkeypatch):
    llm, _, _ = modules
    calls = []
    monkeypatch.setattr(llm, "load_official_llm_config", lambda *, extra_provider: {
        "official": {"provider": "mimo"},
        "providers": {extra_provider: {"api_key": "isolated", "base_url": "https://qwen.test/v1"}},
    })
    monkeypatch.setattr(llm, "resolve_task_options", lambda *_: SimpleNamespace(
        temperature=0.15, max_tokens=None, thinking=True, retries=0, timeout_seconds=5,
    ))

    def handler(request):
        calls.append((request.url.host, json.loads(request.content)))
        return sse('{"ok":true}')

    mock_http(monkeypatch, handler)

    async def run():
        with llm.json_object_response():
            await llm.reading_qwen_completion("生成板书", task="formal_summary")
        await llm.reading_qwen_completion("生成分段 Markdown", task="quick_summary")

    asyncio.run(run())
    assert all(host == "qwen.test" and body["enable_thinking"] is False for host, body in calls)
    assert calls[0][1]["response_format"] == {"type": "json_object"}
    assert "response_format" not in calls[1][1]


def test_reading_qwen_route_preserves_byok_without_using_platform_key(modules, monkeypatch):
    from app.core import config

    llm, _, _ = modules
    calls = []

    def forbidden(**kwargs):
        raise AssertionError("用户自带模型请求不能回退平台 Key")

    def handler(request):
        calls.append((request.url.host, request.headers["Authorization"]))
        return httpx.Response(403, json={"error": {"message": "test denied"}})

    monkeypatch.setattr(llm, "load_official_llm_config", forbidden)
    mock_http(monkeypatch, handler)
    config.set_llm_override("deepseek", "deepseek-v4-flash", "isolated-byok")
    try:
        with pytest.raises(llm.LLMError):
            asyncio.run(llm.reading_qwen_completion("生成板书", task="formal_summary"))
    finally:
        config.clear_llm_override()
    assert calls == [("api.deepseek.com", "Bearer isolated-byok")]


def test_new_paragraph_rejects_unanchored_time_without_breaking_old_outlines(modules, monkeypatch):
    llm, _, paragraph = modules
    segments = [{"start": 0.3, "end": 3.9, "text": "开头"}, {"start": 12.9, "end": 15, "text": "片末"}]
    floating = "## 章节\n### 00:00 开场\n- 00:02 内容"
    fixed = "## 章节\n### 00:00 开场\n- 00:12 内容"
    previous = paragraph._parse_generated_markdown(floating)
    paragraph._validate_outline_in_current_timeline(previous, segments)
    requests = []

    async def fake_chat(prompt, *, task):
        requests.append(prompt)
        return (floating if len(requests) == 1 else fixed), llm.LLMProvider("qwen", "https://test.invalid", "test", "flash")

    monkeypatch.setattr(paragraph, "chat_completion", fake_chat)
    result, _ = asyncio.run(paragraph._generate_parseable_paragraph_summary("字幕", segments))
    assert result == fixed
    assert "00:02 不对应当前字幕的起点" in requests[1]


def test_upper_timeout_records_cancellation_without_supplier_timeout(modules, monkeypatch):
    llm, _, _ = modules
    calls = []
    monkeypatch.setattr(llm.llm_meter, "record_call", lambda **record: calls.append(record))

    async def stalled_response(request):
        await asyncio.Future()

    mock_http(monkeypatch, stalled_response)
    provider = llm.LLMProvider("mimo", "https://model.test/v1", "test-key", "mimo-v2.6-flash")

    async def run():
        # 线上 id=516 是外层组件总时限取消，底层 HTTP 自身未报告连接超时。
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                llm._chat_completion_with_provider("组件", "deep_analysis", provider, 0),
                timeout=0.05,
            )

    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0]["status"] == "error"
    assert calls[0]["error_kind"] == "cancelled"
    assert calls[0]["error_detail"] == "模型请求被调用方取消"
    assert not calls[0]["is_fallback"]
