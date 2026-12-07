#!/usr/bin/env python3
"""L4 官方模型回退规则的隔离验收（不读真实 Key、不发网络请求）。"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.core.config import LLMProvider  # noqa: E402
from app.services import llm, llm_meter  # noqa: E402


def provider(name: str, model: str) -> LLMProvider:
    return LLMProvider(name=name, base_url="https://fake.invalid/v1", api_key="fake-key", model=model)


PRIMARY = provider("mimo", "mimo-v2.6-flash")
FALLBACK = provider("deepseek", "deepseek-flash")
BYOK_SAME_MIMO = provider("mimo", "mimo-v2.6-flash")
BYOK_SAME_MIMO = LLMProvider(
    name=BYOK_SAME_MIMO.name,
    base_url=BYOK_SAME_MIMO.base_url,
    api_key="user-owned-mimo-key",
    model=BYOK_SAME_MIMO.model,
)


def platform_config(*, fallback: bool = True) -> dict:
    """刻意与请求级 BYOK 使用不同 Key，验证严格链只取平台配置。"""
    config = {
        "official": {"provider": "mimo", "model": PRIMARY.model},
        "providers": {
            "mimo": {
                "base_url": PRIMARY.base_url,
                "api_key": "platform-mimo-key",
                "model": "some-other-default-mimo-model",
            },
            "deepseek": {
                "base_url": FALLBACK.base_url,
                "api_key": "platform-fallback-key",
                "model": FALLBACK.model,
            },
        },
    }
    if fallback:
        config["official"].update({"fallback_provider": "deepseek", "fallback_model": FALLBACK.model})
    return config


def run_case(
    name: str,
    primary_result: Exception | None,
    *,
    configured_fallback: bool = True,
    fallback_result: Exception | None = None,
    expected_provider: str | None = None,
    expected_error: str | None = None,
) -> list[tuple[str, bool, str | None]]:
    """用调用桩模拟主/备结果，返回真实调用顺序与 fallback 原因。"""
    original_resolve = llm.resolve_provider
    original_config = llm.load_official_llm_config
    original_call = llm._chat_completion_with_provider
    calls: list[tuple[str, bool, str | None]] = []

    async def fake_call(
        prompt: str,
        task: str,
        actual: LLMProvider,
        temperature: float,
        is_fallback: bool = False,
        fallback_reason: str | None = None,
    ) -> tuple[str, LLMProvider]:
        calls.append((actual.name, is_fallback, fallback_reason))
        failure = fallback_result if is_fallback else primary_result
        if failure is not None:
            raise failure
        return f"{actual.name}-ok", actual

    try:
        # 严格官方链不得触发此函数；它模拟请求级 BYOK，即便名称/型号相同也不例外。
        llm.resolve_provider = lambda task: BYOK_SAME_MIMO  # type: ignore[assignment]
        llm.load_official_llm_config = lambda: platform_config(fallback=configured_fallback)  # type: ignore[assignment]
        llm._chat_completion_with_provider = fake_call  # type: ignore[assignment]

        async def invoke() -> tuple[str, LLMProvider]:
            with llm.official_model_policy():
                return await llm.chat_completion("L4 隔离测试", task="deep_analysis")

        if expected_error:
            try:
                asyncio.run(invoke())
            except llm.LLMError as exc:
                assert expected_error in str(exc), (name, str(exc))
            else:
                raise AssertionError(f"{name}: 预期失败却成功")
        else:
            content, actual = asyncio.run(invoke())
            assert actual.name == expected_provider and content == f"{expected_provider}-ok", (name, content, actual)
        return calls
    finally:
        llm.resolve_provider = original_resolve  # type: ignore[assignment]
        llm.load_official_llm_config = original_config  # type: ignore[assignment]
        llm._chat_completion_with_provider = original_call  # type: ignore[assignment]


def verify_policy() -> dict[str, int]:
    # MiMo 正常成功，不碰备用。
    assert run_case("mimo_ok", None, expected_provider="mimo") == [("mimo", False, None)]
    # 明确安全拒答与四种客观不可用，都可使用唯一显式备用模型。
    cases: list[tuple[str, Exception, str]] = [
        ("safety", llm.LLMSafetyEmpty("安全拒答"), "safety_rejection"),
        ("timeout", llm.LLMUnavailableError("超时", "timeout"), "timeout"),
        ("rate_limit", llm.LLMUnavailableError("限流", "rate_limited"), "rate_limited"),
        ("server_error", llm.LLMUnavailableError("服务端故障", "server_error"), "server_error"),
        ("network", llm.LLMUnavailableError("网络不可达", "network_unavailable"), "network_unavailable"),
    ]
    for name, failure, reason in cases:
        calls = run_case(name, failure, expected_provider="deepseek")
        assert calls == [("mimo", False, None), ("deepseek", True, reason)], (name, calls)

    # 空输出/结构解析一类内容结果不能靠换模型掩盖；调用方后续的解析失败也同样不在本函数内回退。
    calls = run_case("empty_no_fallback", llm.LLMEmptyError("空输出"), expected_error="空输出")
    assert calls == [("mimo", False, None)], calls
    calls = run_case("parse_error", llm.LLMError("结构解析失败"), expected_error="结构解析失败")
    assert calls == [("mimo", False, None)], calls
    # 未配置备用与备用再次失败必须如实失败。
    calls = run_case("no_fallback", llm.LLMSafetyEmpty("安全拒答"), configured_fallback=False, expected_error="安全拒答")
    assert calls == [("mimo", False, None)], calls
    calls = run_case(
        "fallback_failed",
        llm.LLMUnavailableError("超时", "timeout"),
        fallback_result=llm.LLMError("备用服务故障"),
        expected_error="也失败",
    )
    assert calls == [("mimo", False, None), ("deepseek", True, "timeout")], calls

    # 即使请求级 BYOK 恰好也是 mimo/mimo-v2.6-flash，官方链也必须使用平台 Key，
    # 且备用模型同样只可取平台显式配置。resolve_provider 若被调用会返回用户 Key。
    original_resolve = llm.resolve_provider
    original_config = llm.load_official_llm_config
    original_call = llm._chat_completion_with_provider
    try:
        calls: list[tuple[str, str, bool]] = []

        llm.resolve_provider = lambda task: BYOK_SAME_MIMO  # type: ignore[assignment]
        llm.load_official_llm_config = lambda: platform_config()  # type: ignore[assignment]

        async def capture_call(
            prompt: str, task: str, actual: LLMProvider, temperature: float,
            is_fallback: bool = False, fallback_reason: str | None = None,
        ) -> tuple[str, LLMProvider]:
            calls.append((actual.name, actual.api_key, is_fallback))
            if not is_fallback:
                raise llm.LLMSafetyEmpty("安全拒答")
            return "platform-fallback-ok", actual

        llm._chat_completion_with_provider = capture_call  # type: ignore[assignment]

        async def same_model_byok() -> tuple[str, LLMProvider, tuple[str, str]]:
            with llm.official_model_policy():
                content, actual = await llm.chat_completion("BYOK 隔离", task="deep_analysis")
                return content, actual, llm.planned_provider("deep_analysis")

        content, actual, planned = asyncio.run(same_model_byok())
        assert content == "platform-fallback-ok" and actual.name == "deepseek"
        assert planned == ("mimo", "mimo-v2.6-flash"), planned
        assert calls == [
            ("mimo", "platform-mimo-key", False),
            ("deepseek", "platform-fallback-key", True),
        ], calls
    finally:
        llm.resolve_provider = original_resolve  # type: ignore[assignment]
        llm.load_official_llm_config = original_config  # type: ignore[assignment]
        llm._chat_completion_with_provider = original_call  # type: ignore[assignment]
    return {"policy_cases": len(cases) + 6}


def verify_meter() -> dict[str, str]:
    """验证独立账本向前兼容并保留厂商/模型/回退原因。"""
    original_path, original_local = llm_meter._db_path, llm_meter._local
    with tempfile.TemporaryDirectory(prefix="l4-fallback-") as temp_dir:
        db_path = Path(temp_dir) / "llm_calls.db"
        try:
            llm_meter._db_path = lambda: db_path  # type: ignore[assignment]
            llm_meter._local = threading.local()
            llm_meter.record_call(
                ts_start="2026-09-08T00:00:00", ts_end="2026-09-08T00:00:01", duration_ms=1000,
                task="deep_analysis", provider="deepseek", model="deepseek-flash", prompt="测试", output="结果",
                usage=None, is_fallback=True, fallback_reason="safety_rejection", is_retry=False, status="ok",
            )
            with sqlite3.connect(db_path) as conn:
                row = conn.execute(
                    "SELECT provider, model, is_fallback, fallback_reason, status FROM llm_calls"
                ).fetchone()
            assert row == ("deepseek", "deepseek-flash", 1, "safety_rejection", "ok"), row
            return {"meter_row": "/".join(str(item) for item in row)}
        finally:
            llm_meter._db_path, llm_meter._local = original_path, original_local  # type: ignore[assignment]


def main() -> int:
    policy = verify_policy()
    meter = verify_meter()
    print(f"PASS L4 official fallback: policy_cases={policy['policy_cases']} meter={meter['meter_row']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
