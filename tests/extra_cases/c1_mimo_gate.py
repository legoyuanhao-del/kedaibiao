#!/usr/bin/env python3
"""C1 官方模型切换与全局在途闸门的离线验收。

不读取真实 llm 配置、不调用网络、不输出任何 Key。用假的 OpenAI 兼容流响应验证：
1) 官方任务从同一份配置解析主模型，切换只影响新任务；
2) 非严格调用仍按旧的 provider 候选逻辑执行；
3) 两个线程、各四个协程同时请求时，进程级在途数不超过闸门上限；
4) 每一次真实请求的在途数、等待时间和缓存 token 都真实写入独立临时监测库。
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import httpx  # noqa: E402

from app.core import config as platform_config  # noqa: E402
from app.core.config import LLMProvider, LLMTaskOptions, clear_llm_override, set_llm_override  # noqa: E402
from app.services import llm, llm_meter  # noqa: E402


def _provider(name: str = "mimo", model: str = "mimo-v2.6-flash") -> LLMProvider:
    return LLMProvider(name=name, base_url="https://fake.invalid/v1", api_key="fake-key", model=model)


def _official_config(name: str = "mimo", model: str = "mimo-v2.6-flash") -> dict:
    return {
        "official": {"provider": name},
        "providers": {name: {"base_url": "https://fake.invalid/v1", "api_key": "fake-key", "model": model}},
    }


def verify_policy() -> None:
    calls: list[tuple[str, str, str]] = []
    config = _official_config()

    async def fake_call(prompt, task, provider, temperature, is_fallback=False):
        calls.append((provider.name, provider.model, provider.api_key))
        return "ok", provider

    async def checks():
        nonlocal config
        set_llm_override("deepseek", "deepseek-flash", "user-key")
        try:
            with llm.mimo_strict_mode():
                assert llm.planned_provider("deep_analysis") == ("mimo", "mimo-v2.6-flash")
                config = _official_config("qwen", "qwen3.8-flash")
                await asyncio.create_task(llm.chat_completion("旧任务继续用原配置", task="deep_analysis"))
                try:
                    await llm.chat_completion("请求指定别家", task="deep_analysis", model="deepseek-flash")
                except llm.LLMError as exc:
                    assert "官方任务使用已配置的主模型" in str(exc)
                else:
                    raise AssertionError("请求绕过了官方模型选择")
            with llm.official_model_policy():
                assert llm.planned_provider("deep_analysis") == ("qwen", "qwen3.8-flash")
                await llm.chat_completion("新任务走千问", task="deep_analysis")
            await llm.chat_completion("私有任务使用用户自己的密钥", task="deep_analysis")
        finally:
            clear_llm_override()

    with patch.object(llm, "load_official_llm_config", side_effect=lambda: config), \
         patch.object(llm, "_chat_completion_with_provider", side_effect=fake_call):
        asyncio.run(checks())
    assert calls == [
        ("mimo", "mimo-v2.6-flash", "fake-key"),
        ("qwen", "qwen3.8-flash", "fake-key"),
        ("deepseek", "deepseek-flash", "user-key"),
    ]


def verify_config_and_http() -> None:
    """实际加载文件/环境，在 HTTP 边界核对密钥配对、失败条件和备用请求次数。"""
    token_plan = "https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1"
    environment = {
        "LLM_OFFICIAL_PROVIDER": "qwen",
        "QWEN_TOKEN_PLAN_MAAS_API_KEY": "synthetic-qwen-platform",
        "QWEN_TOKEN_PLAN_MAAS_BASE_URL": token_plan,
        "DEEPSEEK_API_KEY": "synthetic-deepseek-platform",
    }
    outcomes: list[int | str] = []
    sent: list[tuple[str, dict, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.host, json.loads(request.content), request.headers["Authorization"]))
        outcome = outcomes.pop(0)
        if outcome == "safety":
            return httpx.Response(200, text='data: {"choices":[{"finish_reason":"content_filter"}]}\n\ndata: [DONE]\n')
        if outcome == "empty":
            return httpx.Response(200, text="data: [DONE]\n")
        if outcome == 200:
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n')
        return httpx.Response(outcome, json={"error":{"message":"synthetic HTTP error"}})

    real_client = httpx.AsyncClient
    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    with tempfile.TemporaryDirectory(prefix="c1-official-config-") as temp:
        path = Path(temp) / "llm.json"
        path.write_text(json.dumps({
            "active_provider": "mimo",
            "official": {"provider": "mimo", "model": "mimo-v2.6-flash", "fallback_provider": "deepseek"},
            "providers": {},
            "tasks": {"formal_summary": {"retries": 2}},
        }))
        with patch.dict(os.environ, environment, clear=True), \
             patch.object(platform_config, "LLM_CONFIG_PATH", path), \
             patch.object(llm.httpx, "AsyncClient", side_effect=client), \
             patch.object(llm_meter, "record_call"):
            assert "qwen" not in platform_config.load_llm_config()["providers"]
            set_llm_override("qwen", "qwen3.8-flash", "synthetic-qwen-byok")
            try:
                byok = platform_config.resolve_provider("formal_summary")
                assert byok.base_url != token_plan and byok.api_key == "synthetic-qwen-byok"
                with llm.official_model_policy():
                    assert llm.planned_provider("formal_summary") == ("qwen", "qwen3.8-flash")
                    outcomes[:] = ["safety", 200]
                    content, provider = asyncio.run(llm.chat_completion("safety", "formal_summary"))
                    assert content == "ok" and provider.model == "deepseek-flash"
                    assert sent[0][0] == "token-plan.maas.qianwenaiapi.com"
                    assert sent[0][1]["enable_thinking"] is False
                    assert sent[0][2] == "Bearer synthetic-qwen-platform"
                    assert sent[1][1]["thinking"] == {"type": "disabled"}

                    for statuses, error in (([401], llm.LLMError), (["empty"], llm.LLMEmptyError),
                                            (["safety", 503], llm.LLMError)):
                        outcomes[:] = statuses
                        before = len(sent)
                        try:
                            asyncio.run(llm.chat_completion("failure", "formal_summary"))
                        except error:
                            pass
                        else:
                            raise AssertionError("预期模型调用失败")
                        assert not outcomes and len(sent) - before == len(statuses)
            finally:
                clear_llm_override()


def verify_gate_and_meter() -> dict[str, int]:
    """真走 chat_completion 的 HTTP 边界，但用本地假流来验证跨线程共享闸门。"""
    original_resolve = llm.resolve_provider
    original_official = llm.load_official_llm_config
    original_options = llm.resolve_task_options
    original_client = llm.httpx.AsyncClient
    original_db_path = llm_meter._db_path
    original_local = llm_meter._local
    observed: list[int] = []
    observed_lock = threading.Lock()
    thread_errors: list[BaseException] = []

    class FakeResponse:
        status_code = 200
        text = ""

        async def __aenter__(self):
            with observed_lock:
                observed.append(llm.mimo_inflight_snapshot()["inflight"])
            await asyncio.sleep(0.05)
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def aread(self):
            return b""

        def json(self):
            return {}

        async def aiter_lines(self):
            yield 'data: {"usage":{"prompt_tokens":11,"completion_tokens":5,"cached_tokens":7},"choices":[]}'
            yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
            yield "data: [DONE]"

    class FakeClient:
        def __init__(self, timeout: float):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method: str, url: str, headers: dict[str, str], json: dict[str, Any]):
            assert method == "POST"
            assert json["model"] == "mimo-v2.6-flash"
            assert json["thinking"] == {"type": "disabled"}
            assert json["max_completion_tokens"] == 300
            return FakeResponse()

    with tempfile.TemporaryDirectory(prefix="c1-mimo-gate-") as temp_dir:
        db_path = Path(temp_dir) / "llm_calls.db"
        try:
            llm.resolve_provider = lambda task: _provider()  # type: ignore[assignment]
            llm.load_official_llm_config = _official_config  # type: ignore[assignment]
            llm.resolve_task_options = lambda task, temperature: LLMTaskOptions(  # type: ignore[assignment]
                retries=0, timeout_seconds=2, max_tokens=300,
            )
            llm.httpx.AsyncClient = FakeClient  # type: ignore[assignment]
            llm_meter._db_path = lambda: db_path  # type: ignore[assignment]
            llm_meter._local = threading.local()

            async def one_call(index: int) -> None:
                with llm.official_model_policy():
                    content, provider = await llm.chat_completion(f"并发 {index}", task="deep_analysis")
                    assert (content, provider.name, provider.model) == ("ok", "mimo", "mimo-v2.6-flash")

            def runner(offset: int) -> None:
                async def all_calls() -> None:
                    await asyncio.gather(*(one_call(offset + i) for i in range(4)))

                try:
                    asyncio.run(all_calls())
                except BaseException as exc:
                    with observed_lock:
                        thread_errors.append(exc)

            threads = [threading.Thread(target=runner, args=(n * 10,)) for n in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                assert not thread.is_alive(), "并发验收线程超时"
            assert not thread_errors, f"并发验收线程失败：{thread_errors!r}"

            conn = sqlite3.connect(db_path)
            try:
                rows = conn.execute(
                    "SELECT inflight_at_start, inflight_wait_ms, usage_cached_tokens, status, provider, model "
                    "FROM llm_calls ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
            limit = llm.mimo_inflight_snapshot()["limit"]
            assert len(rows) == 8, f"应记录 8 次真实请求，实际 {len(rows)}"
            assert observed and max(observed) <= limit, (observed, limit)
            assert all(1 <= row[0] <= limit for row in rows), rows
            assert any(row[1] > 0 for row in rows), rows
            assert all(row[2:] == (7, "ok", "mimo", "mimo-v2.6-flash") for row in rows), rows
            return {"limit": limit, "max_inflight": max(observed), "meter_rows": len(rows)}
        finally:
            llm.resolve_provider = original_resolve  # type: ignore[assignment]
            llm.load_official_llm_config = original_official  # type: ignore[assignment]
            llm.resolve_task_options = original_options  # type: ignore[assignment]
            llm.httpx.AsyncClient = original_client  # type: ignore[assignment]
            llm_meter._db_path = original_db_path  # type: ignore[assignment]
            llm_meter._local = original_local


def main() -> int:
    verify_policy()
    verify_config_and_http()
    result = verify_gate_and_meter()
    print(
        "PASS C1 mimo gate: "
        f"official_switch=ok byok=ok wire=ok meter_rows={result['meter_rows']} "
        f"limit={result['limit']} max_inflight={result['max_inflight']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
