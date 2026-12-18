from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import datetime
import os
from typing import Any

import httpx

from app.core.config import (
    IMAGE_GEN_VENDORS, VENDOR_WHITELIST, LLMProvider, get_llm_override,
    load_llm_config, load_official_llm_config, resolve_provider, resolve_task_options,
)
from app.services import llm_meter


class LLMError(RuntimeError):
    pass


class LLMEmptyError(LLMError):
    """C9：模型返回空 / 只返回思考过程（可重试失败）。

    与内容风控拒答（LLMSafetyEmpty）同为「换模型/重试即可恢复」的一类，
    与 HTTP 4xx 等真正的协议/配置错误区分——后者重试无意义。
    """


class LLMContextLengthError(LLMError):
    """端点明确拒绝输入长度，允许使用同一材料的更小分块。"""


class LLMOutputLengthError(LLMError):
    """供应商明确表示输出因长度限制而提前结束。"""


class LLMSafetyEmpty(LLMError):
    """一次终止生成的明确内容安全拒答，可携带供应商标识。"""

    def __init__(self, message: str, *, provider: str | None = None, model: str | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model


class LLMUnavailableError(LLMError):
    """服务客观不可用，官方链可按受限规则尝试一次已配置备用模型。"""

    def __init__(self, message: str, fallback_reason: str) -> None:
        super().__init__(message)
        self.fallback_reason = fallback_reason


# C1/E21：正式任务在同一 job 内使用同一份平台主备配置。
_official_config: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "official_llm_config", default=None,
)


def official_model_enabled() -> bool:
    return _official_config.get() is not None


@contextmanager
def official_model_policy():
    """冻结本次官方任务的模型路由，异步子任务继承此配置。"""
    current = _official_config.get()
    token = _official_config.set(current if current is not None else load_official_llm_config())
    try:
        yield
    finally:
        _official_config.reset(token)


@contextmanager
def mimo_strict_mode():
    """现役 worker 的兼容入口，沿用同一套官方主备配置。"""
    from app.services.jobs import active_job_id, append_job_log

    with official_model_policy():
        job_id = active_job_id()
        if job_id:
            append_job_log(job_id, "C1 生效策略：以任务启动时的官方主备配置为准，模型实调用量可核对。")
        yield


def _load_inflight_limit() -> int:
    """读取进程启动时的安全上限；非法值一律回到保守的 3。"""
    raw = os.getenv("LLM_MAX_INFLIGHT", "3").strip()
    try:
        value = int(raw)
    except ValueError:
        return 3
    # 无上限或极大数字会重新制造外层×内层的失控风险，故限定安全区间。
    return min(max(value, 1), 100)


class _ProcessInflightGate:
    """跨 event loop / worker 槽线程共用的进程内请求闸门。

    不能用 asyncio.Semaphore：worker 槽可能各有 event loop。这里的 threading.Semaphore
    用非阻塞轮询取得，不会把 async event loop 卡住，也避免取消时后台 acquire 成功却
    无人释放的泄漏问题。
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._semaphore = threading.BoundedSemaphore(limit)
        self._lock = threading.Lock()
        self._inflight = 0

    async def acquire(self) -> tuple[int, int]:
        started = time.perf_counter()
        while not self._semaphore.acquire(blocking=False):
            await asyncio.sleep(0.01)
        waited_ms = int((time.perf_counter() - started) * 1000)
        with self._lock:
            self._inflight += 1
            return self._inflight, waited_ms

    def release(self) -> None:
        with self._lock:
            self._inflight -= 1
            if self._inflight < 0:  # 防御性保护：不允许观测值变成负数。
                self._inflight = 0
                raise RuntimeError("LLM 在途闸门重复释放")
        self._semaphore.release()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {"limit": self.limit, "inflight": self._inflight}


_process_inflight_gate = _ProcessInflightGate(_load_inflight_limit())


def mimo_inflight_snapshot() -> dict[str, int]:
    """返回本进程模型请求闸门的上限和当前在途数，供 job/监测层只读观测。"""
    return _process_inflight_gate.snapshot()


@asynccontextmanager
async def mimo_inflight_gate():
    """取得一次实际文本 HTTP 请求的全局槽位；异常/取消时保证归还。"""
    inflight_at_start, wait_ms = await _process_inflight_gate.acquire()
    try:
        yield inflight_at_start, wait_ms
    finally:
        _process_inflight_gate.release()


def _headers(provider: LLMProvider) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {provider.api_key}",
        "Content-Type": "application/json",
    }


def _safe_response_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("code") or error
                return json.dumps(message, ensure_ascii=False)[:500]
            return json.dumps(data, ensure_ascii=False)[:500]
    except json.JSONDecodeError:
        pass
    return resp.text[:500]


def _should_retry_status(status_code: int) -> bool:
    return status_code in (408, 429) or status_code >= 500


def _is_safety_rejection(status_code: int, detail: str) -> bool:
    if status_code == 429 or status_code < 400 or status_code >= 500:
        return False
    lowered = detail.lower()
    # 百炼兼容端点会把内容拦截回成 SSE 格式的 HTTP 400，普通 JSON 则可能只留下 message。
    if "data_inspection_failed" in lowered or any(message in lowered for message in (
        "input text data may contain inappropriate content",
        "input data may contain inappropriate content",
        "output data may contain inappropriate content",
        "input or output data may contain inappropriate content",
    )):
        return True
    return _is_content_safety_rejection(detail)


# 内容风控拒答识别（如 deepseek/mimo 等国产模型对时政/敏感内容的处理）。
# ⚠️ 关键：正常的时政/金融/内容审核类分析长文里会正常出现"高风险/风控/内容涉及"等词，
# 绝不能只要命中关键词就判拒答，否则会把大量正常长分析误杀。所以分两档：
# ① 无歧义的整句拒答特征——任意长度都判为拒答；
# ② 泛化风控提示词——仅当"整篇正文都很短"（正常分析都是长文，只有拒答才是几十字短串）时才判。
_HARD_REJECTION_PATTERNS = [
    "rejected because it was considered high risk",
    "the request was rejected",
    "request was rejected because",
    "请求被拒绝",
    "违反内容安全",
    "违反相关政策",
    "触发内容安全",
    "触发安全策略",
]
_SOFT_REJECTION_HINTS = [
    "considered high risk",
    "content policy",
    "content filter",
    "safety filter",
    "risk control",
    "high risk",
    "风控拦截",
]
# 拒答串通常只有几十字；正常分析动辄数百上千字。超过这个长度即认为是正常正文。
_SOFT_REJECTION_MAX_LEN = 160


def _is_content_safety_rejection(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if any(pattern in lowered for pattern in _HARD_REJECTION_PATTERNS):
        return True
    if len(text.strip()) <= _SOFT_REJECTION_MAX_LEN and any(
        hint in lowered for hint in _SOFT_REJECTION_HINTS
    ):
        return True
    return False


def _retry_delay(attempt: int) -> float:
    return min(2.0 * attempt, 8.0)


# R1/E20：provider 级能力记忆——某 provider 一旦以 400 拒绝 stream_options，就记住它，
# 后续调用直接不带该字段，不再每次试错（否则每次调用都先发一次必失败的请求，白烧套餐额度）。
# key = (provider.name, base_url)；进程内缓存（worker/server 是长驻进程），锁保证多槽并发安全。
_stream_options_unsupported: set[tuple[str, str]] = set()
_response_format_unsupported: set[tuple[str, str]] = set()
_capabilities_lock = threading.Lock()

_JSON_OBJECT_TASKS = frozenset({
    "classification", "analysis_consistency", "transcript_consistency",
    "political_review", "cross_section_chain_probe", "json_parse",
})
_json_object_override: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "llm_json_object_override", default=None,
)
_correction_provider: contextvars.ContextVar[LLMProvider | None] = contextvars.ContextVar(
    "llm_correction_provider", default=None,
)


@contextmanager
def json_object_response(enabled: bool = True):
    """同一 task 既写 Markdown 又抽字段时，由调用处声明本轮输出形状。"""
    token = _json_object_override.set(enabled)
    try:
        yield
    finally:
        _json_object_override.reset(token)


@contextmanager
def same_model_correction(provider: LLMProvider):
    """格式校正只回到返回原输出的端点、凭据和模型。"""
    token = _correction_provider.set(provider)
    try:
        yield
    finally:
        _correction_provider.reset(token)


def _response_format_rejected(provider: LLMProvider) -> bool:
    with _capabilities_lock:
        return _stream_options_key(provider) in _response_format_unsupported


def _mark_response_format_rejected(provider: LLMProvider) -> None:
    with _capabilities_lock:
        _response_format_unsupported.add(_stream_options_key(provider))


def _rejects_json_object_format(detail: str) -> bool:
    detail = detail.lower()
    return "response_format" in detail and any(
        marker in detail for marker in (
            "not support", "unsupported", "unrecognized", "unknown", "not allowed", "not permitted",
            "extra_forbidden", "extra inputs", "unexpected", "不支持", "不允许", "未知参数",
        )
    )


def _stream_options_key(provider: LLMProvider) -> tuple[str, str]:
    return (provider.name, provider.base_url.rstrip("/"))


def _stream_options_rejected(provider: LLMProvider) -> bool:
    with _capabilities_lock:
        return _stream_options_key(provider) in _stream_options_unsupported


def _mark_stream_options_rejected(provider: LLMProvider) -> None:
    with _capabilities_lock:
        _stream_options_unsupported.add(_stream_options_key(provider))


def _has_valid_key(provider_config: dict[str, Any]) -> bool:
    api_key = str(provider_config.get("api_key") or "").strip()
    return bool(api_key) and not api_key.startswith("YOUR_")


def _fallback_providers(task: str, primary: LLMProvider, explicit_model: str | None) -> list[LLMProvider]:
    if get_llm_override() is not None:
        return [primary]
    config = load_llm_config()
    providers_config = config.get("providers", {}) or {}
    task_config = (config.get("tasks", {}) or {}).get(task, {}) or {}
    primary_config = providers_config.get(primary.name)
    if not primary_config:
        return [primary]

    configured_primary = LLMProvider(
        name=primary.name,
        base_url=str(primary_config.get("base_url") or "").rstrip("/"),
        api_key=str(primary_config.get("api_key") or ""),
        model=str(task_config.get("model") if task_config.get("provider") == primary.name else primary_config.get("model") or ""),
    )
    # BYOK / 请求级 override 不自动回落到平台 Key，避免用户自带模型请求被偷偷换到服务器模型。
    if primary.api_key != configured_primary.api_key or primary.base_url.rstrip("/") != configured_primary.base_url:
        return [primary]

    candidates: list[LLMProvider] = []

    # 1) 主模型
    primary_model = (
        explicit_model
        if explicit_model
        else (
            task_config.get("model")
            if task_config.get("provider") == primary.name and task_config.get("model")
            else primary_config.get("model")
        )
    )
    if primary_model and not str(primary_model).startswith("YOUR_"):
        candidates.append(
            LLMProvider(
                name=primary.name,
                base_url=primary_config["base_url"].rstrip("/"),
                api_key=str(primary_config.get("api_key") or ""),
                model=primary_model,
            )
        )

    # 调用方可以明确关闭回退。深度分析默认保留候选模型：其后仅在 MiMo
    # 明确触发内容安全风控时才允许进入备用模型，网络/配额类失败不会静默换模型。
    if task_config.get("allow_fallback") is False:
        return candidates or [primary]

    # 2) 备用模型（配置中显式指定；默认 deepseek-v4-flash）
    fallback_provider = config.get("fallback_provider")
    fallback_model = config.get("fallback_model")
    if fallback_provider and fallback_provider != primary.name:
        fb = _build_provider_from_config(fallback_provider, fallback_model, config)
        if fb:
            candidates.append(fb)

    # 3) 其它已配置厂商作为最后兜底（避免主备都失效时无模型可用）
    seen = {p.name for p in candidates}
    for name in providers_config:
        if name in seen or name in IMAGE_GEN_VENDORS or name == primary.name:
            continue
        provider_config = providers_config.get(name) or {}
        if not _has_valid_key(provider_config):
            continue
        base_url = str(provider_config.get("base_url") or "").rstrip("/")
        provider_model = str(
            task_config.get("model")
            if task_config.get("provider") == name and task_config.get("model")
            else provider_config.get("model") or ""
        )
        if not base_url or not provider_model or provider_model.startswith("YOUR_"):
            continue
        candidates.append(
            LLMProvider(
                name=name,
                base_url=base_url,
                api_key=str(provider_config.get("api_key") or ""),
                model=provider_model,
            )
        )

    return candidates or [primary]


def _build_provider_from_config(
    provider_name: str,
    explicit_model: str | None,
    config: dict[str, Any],
) -> LLMProvider | None:
    providers_config = config.get("providers", {}) or {}
    provider_config = providers_config.get(provider_name)
    if not provider_config:
        return None
    if not _has_valid_key(provider_config):
        return None
    base_url = str(provider_config.get("base_url") or "").rstrip("/")
    model = explicit_model or str(provider_config.get("model") or "")
    if not base_url or not model or model.startswith("YOUR_"):
        return None
    return LLMProvider(
        name=provider_name,
        base_url=base_url,
        api_key=str(provider_config.get("api_key") or ""),
        model=model,
    )


def _official_route(
    config: dict[str, Any], task: str, explicit_model: str | None,
) -> tuple[LLMProvider, LLMProvider | None]:
    route = config.get("official") or {}
    name = route.get("provider") or "mimo"
    model = route.get("model") or (config.get("providers", {}).get(name) or {}).get("model")
    if name == "mimo" and (not model or model in ("mimo-v2.5", "mimo-v2.5-pro")) and not route.get("model"):
        model = VENDOR_WHITELIST[name]["models"][0]
    primary = _build_provider_from_config(name, model, config)
    if primary is None or name in IMAGE_GEN_VENDORS:
        raise LLMError(f"官方主模型 {name} 缺少有效的服务地址、模型或平台 API Key。")
    if explicit_model and explicit_model != primary.model:
        raise LLMError(f"官方任务使用已配置的主模型 {primary.name} / {primary.model}。")

    backup = route.get("fallback_provider")
    allow_fallback = config.get("tasks", {}).get(task, {}).get("allow_fallback", True)
    fallback = None
    if allow_fallback is not False and backup and backup != name and backup not in IMAGE_GEN_VENDORS:
        fallback = _build_provider_from_config(backup, route.get("fallback_model"), config)
    return primary, fallback


_THINKING_MODELS = {
    "mimo": {"mimo-v2.6-flash", "mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed"},
    "qwen": {"qwen3.8-flash", "qwen3.6-flash"},
    "deepseek": {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"},
}


def _thinking_payload(provider: LLMProvider, configured: bool | None) -> dict[str, Any]:
    if provider.model not in _THINKING_MODELS.get(provider.name, ()):
        return {}
    enabled = configured is True
    if provider.name == "qwen":
        return {"enable_thinking": enabled}
    return {"thinking": {"type": "enabled" if enabled else "disabled"}}


async def _chat_completion_with_provider(
    prompt: str,
    task: str,
    provider: LLMProvider,
    temperature: float,
    is_fallback: bool = False,
    fallback_reason: str | None = None,
    thinking: bool | None = None,
) -> tuple[str, LLMProvider]:
    options = resolve_task_options(task, temperature)
    if not provider.api_key or provider.api_key.startswith("YOUR_"):
        raise LLMError(f"模型服务 {provider.name} 没有配置有效 API Key，请先在模型设置里填写。")

    payload: dict[str, Any] = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": "请用严谨、简洁的中文回答，直接给内容、不要自我介绍或寒暄。"},
            {"role": "user", "content": prompt},
        ],
        # 用流式请求：长文本分析时持续吐字，避免被网关 60 秒空闲超时掐断连接
        "stream": True,
    }
    # R1/E20：请厂商在流末尾回 usage（token 数）。厂商不支持会以 400 拒绝——
    # 被拒一次即记入 provider 级能力记忆，之后该 provider 的调用直接不带此字段，
    # 不再每次试错（避免每次调用都先发一次必失败的请求）。
    if not _stream_options_rejected(provider):
        payload["stream_options"] = {"include_usage": True}
    json_object = _json_object_override.get()
    if json_object is None:
        json_object = task in _JSON_OBJECT_TASKS
    if json_object:
        payload["messages"][0]["content"] += " 请返回 JSON 对象。"
        if not _response_format_rejected(provider):
            payload["response_format"] = {"type": "json_object"}
    if options.temperature is not None:
        payload["temperature"] = options.temperature
    if options.max_tokens:
        field = "max_completion_tokens" if provider.name == "mimo" and provider.model in _THINKING_MODELS["mimo"] else "max_tokens"
        payload[field] = options.max_tokens
    payload.update(_thinking_payload(provider, options.thinking if thinking is None else thinking))

    # 官方备用仅发一次请求，普通入口保留原有重试。
    one_shot = fallback_reason is not None or _correction_provider.get() is not None
    attempts = 1 if one_shot else options.retries + 1
    last_error = ""
    content_parts: list[str] = []
    send_payload = payload

    async def _send_once(pl: dict[str, Any], attempt: int) -> str:
        """发一次真实 HTTP 请求并独立计量，返回 resend / retry / ok。"""
        nonlocal last_error, send_payload
        m_status = "error"
        m_kind: str | None = None
        m_detail: str | None = None
        m_output = ""
        m_usage: dict[str, Any] | None = None
        output_length_reached = False
        m_ts_start = ""
        m_t0 = 0.0
        inflight_at_start: int | None = None
        inflight_wait_ms = 0
        try:
            # 闸门必须紧贴真实 HTTP 请求。无论外层 worker、结构化 batch 或普通调用，
            # 都在这里汇合，因此不会出现外层并发和内层并发无界相乘。
            async with mimo_inflight_gate() as (inflight_at_start, inflight_wait_ms):
                m_ts_start = datetime.now().isoformat(timespec="milliseconds")
                m_t0 = time.perf_counter()
                async with httpx.AsyncClient(timeout=options.timeout_seconds) as client:
                    async with client.stream(
                        "POST",
                        f"{provider.base_url}/chat/completions",
                        headers=_headers(provider),
                        json=pl,
                    ) as resp:
                        if resp.status_code >= 400:
                            await resp.aread()
                            detail = _safe_response_text(resp).replace(provider.api_key, "[已隐藏]")
                            if (resp.status_code == 400 and "stream_options" in pl
                                    and fallback_reason is None and "stream_options" in detail.lower()
                                    and not _is_safety_rejection(resp.status_code, detail)):
                                # 厂商不认识 include_usage：本次去字段再发，两个真实 HTTP 请求各记一行。
                                _mark_stream_options_rejected(provider)
                                send_payload = {k: v for k, v in pl.items() if k != "stream_options"}
                                m_kind = "http_400"
                                m_detail = f"HTTP 400: {detail}（stream_options 协商重发）"
                                return "resend"
                            if (resp.status_code == 400 and "response_format" in pl
                                    and _rejects_json_object_format(detail)
                                    and not _is_safety_rejection(resp.status_code, detail)):
                                _mark_response_format_rejected(provider)
                                send_payload = {k: v for k, v in pl.items() if k != "response_format"}
                                m_kind = "http_400"
                                m_detail = f"HTTP 400: {detail}（response_format 协商重发）"
                                return "resend"
                            last_error = f"HTTP {resp.status_code}: {detail}"
                            m_kind = f"http_{resp.status_code}"
                            m_detail = last_error
                            if _is_safety_rejection(resp.status_code, detail):
                                m_kind = "safety"
                                m_detail = "供应商拒绝处理该内容"
                                raise LLMSafetyEmpty(
                                    f"模型 {provider.name} / {provider.model} 因安全风控拒答",
                                    provider=provider.name, model=provider.model,
                                )
                            if resp.status_code == 413 or (resp.status_code == 400 and any(
                                phrase in detail.lower() for phrase in (
                                    "context_length_exceeded", "maximum context length", "context window",
                                    "input is too long", "input length exceeds", "上下文长度", "输入长度超",
                                )
                            )):
                                m_kind = "context_length"
                                raise LLMContextLengthError(last_error)
                            if attempt < attempts and _should_retry_status(resp.status_code):
                                return "retry"
                            unavailable_reason = {408: "timeout", 429: "rate_limited"}.get(
                                resp.status_code, "server_error",
                            )
                            message = (
                                f"模型请求失败：{provider.name} / {provider.model} 返回 {last_error}。"
                                f"请检查模型名、Base URL、API Key 或账号权限。"
                            )
                            if _should_retry_status(resp.status_code):
                                raise LLMUnavailableError(message, unavailable_reason)
                            raise LLMError(message)

                        async for line in resp.aiter_lines():
                            line = line.strip()
                            if not line or not line.startswith("data:"):
                                continue
                            data_str = line[len("data:"):].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except json.JSONDecodeError:
                                continue
                            usage_obj = chunk.get("usage") if isinstance(chunk, dict) else None
                            if isinstance(usage_obj, dict):
                                m_usage = usage_obj
                            try:
                                choice = chunk["choices"][0]
                                delta = choice.get("delta") or {}
                            except (KeyError, IndexError, TypeError):
                                continue
                            finish_reason = choice.get("finish_reason")
                            if finish_reason == "content_filter" or delta.get("refusal"):
                                m_kind = "safety"
                                m_detail = "流式响应触发内容安全限制"
                                raise LLMSafetyEmpty(m_detail, provider=provider.name, model=provider.model)
                            if finish_reason == "length":
                                output_length_reached = True
                            piece = delta.get("content")
                            if piece:
                                content_parts.append(piece)

                m_output = "".join(content_parts).strip()
                if _is_content_safety_rejection(m_output):
                    m_kind = "safety"
                    m_detail = "正文显示内容风控拒答"
                    raise LLMSafetyEmpty(f"模型 {provider.name} / {provider.model} 因内容风控拒答", provider=provider.name, model=provider.model)
                if output_length_reached and task == "formal_summary" and json_object:
                    m_kind = "output_length"
                    m_detail = "finish_reason=length"
                    raise LLMOutputLengthError("模型返回的速览与板书 JSON 达到输出长度限制")
                if not m_output:
                    m_kind = "empty"
                    m_detail = f"模型 {provider.name} / {provider.model} 返回为空"
                    raise LLMEmptyError(
                        f"模型 {provider.name} / {provider.model} 返回为空（可能被截断或只返回了思考过程），请重试或更换模型。"
                    )
                m_status = "ok"
                return "ok"
        except asyncio.CancelledError:
            m_kind = "cancelled"
            m_detail = "模型请求被调用方取消"
            raise
        except httpx.TimeoutException:
            m_kind = "timeout"
            last_error = f"请求超过 {options.timeout_seconds:g} 秒仍未返回"
            m_detail = last_error
            if attempt < attempts:
                return "retry"
            raise LLMUnavailableError(last_error, "timeout")
        except httpx.HTTPError as exc:
            m_kind = "network"
            last_error = f"网络连接异常：{exc.__class__.__name__}"
            m_detail = last_error
            if attempt < attempts:
                return "retry"
            raise LLMUnavailableError(last_error, "network_unavailable")
        finally:
            # 打点是旁观者：record_call 内部吞一切异常，主链路行为不受影响。
            if m_ts_start:
                llm_meter.record_call(
                    ts_start=m_ts_start,
                    ts_end=datetime.now().isoformat(timespec="milliseconds"),
                    duration_ms=int((time.perf_counter() - m_t0) * 1000),
                    task=task,
                    provider=provider.name,
                    model=provider.model,
                    prompt=prompt,
                    output=m_output,
                    usage=m_usage,
                    is_fallback=is_fallback,
                    fallback_reason=fallback_reason,
                    is_retry=attempt > 1,
                    status=m_status,
                    error_kind=m_kind,
                    error_detail=m_detail,
                    inflight_at_start=inflight_at_start,
                    inflight_wait_ms=inflight_wait_ms,
                )

    for attempt in range(1, attempts + 1):
        # 网络中断时不能把上一次半截流式正文与重试结果拼到一起。
        content_parts.clear()
        while True:
            outcome = await _send_once(send_payload, attempt)
            if outcome != "resend":
                break
        if outcome == "ok":
            return "".join(content_parts).strip(), provider
        if outcome == "failed":
            break
        # outcome == retry：退避不计入 HTTP duration，也不占闸门。
        if attempt < attempts:
            await asyncio.sleep(_retry_delay(attempt))

    retry_text = f"，已重试 {options.retries} 次" if options.retries else ""
    raise LLMError(
        f"模型请求失败：{provider.name} / {provider.model}{retry_text}。"
        f"最后错误：{last_error or '未知错误'}。"
    )


async def classification_second_opinion(
    prompt: str, *, primary: tuple[str, str] | None = None,
) -> tuple[str, LLMProvider] | None:
    """指定平台模型独立复核一次，沿用计量和并发闸门。"""
    vendor = os.getenv("LLM_CLASSIFICATION_SECOND_OPINION_PROVIDER", "deepseek").strip()
    model = os.getenv("LLM_CLASSIFICATION_SECOND_OPINION_MODEL", "deepseek-v4-pro").strip()
    if not vendor or model not in VENDOR_WHITELIST.get(vendor, {}).get("models", ()) or (vendor, model) == primary:
        return None
    config = load_official_llm_config(extra_provider=vendor)
    provider = _build_provider_from_config(vendor, model, config)
    if provider is None:
        return None
    with same_model_correction(provider), json_object_response():
        return await asyncio.wait_for(
            _chat_completion_with_provider(prompt, "classification", provider, 0, thinking=False),
            timeout=45,
        )


async def reading_qwen_completion(
    prompt: str, task: str, temperature: float = 0.2,
) -> tuple[str, LLMProvider]:
    """正式速览、板书和项目分段共用通义的轻量路由。"""
    provider = _correction_provider.get()
    if provider is None and get_llm_override() is not None:
        provider = resolve_provider(task)
    if provider is None:
        config = load_official_llm_config(extra_provider="qwen")
        provider = _build_provider_from_config("qwen", VENDOR_WHITELIST["qwen"]["models"][0], config)
    if provider is None:
        raise LLMError("通义千问缺少有效的服务地址、模型或平台 API Key。")
    return await _chat_completion_with_provider(prompt, task, provider, temperature, thinking=False)


async def chat_completion(prompt: str, task: str, temperature: float = 0.2, model: str | None = None) -> tuple[str, LLMProvider]:
    correction = _correction_provider.get()
    if correction is not None:
        return await _chat_completion_with_provider(prompt, task, correction, temperature)

    official = _official_config.get()
    if official is not None:
        primary, fallback = _official_route(official, task, model)
        try:
            return await _chat_completion_with_provider(prompt, task, primary, temperature)
        except (LLMSafetyEmpty, LLMUnavailableError) as primary_error:
            reason = primary_error.fallback_reason if isinstance(primary_error, LLMUnavailableError) else "safety_rejection"
            if fallback is None:
                raise
            try:
                return await _chat_completion_with_provider(
                    prompt, task, fallback, temperature, is_fallback=True, fallback_reason=reason,
                )
            except LLMSafetyEmpty as fallback_error:
                if isinstance(primary_error, LLMSafetyEmpty):
                    raise
                raise LLMSafetyEmpty(
                    f"官方主模型服务不可用（{reason}），备用模型也触发安全拒答。",
                    provider=fallback_error.provider, model=fallback_error.model,
                ) from None
            except LLMError as fallback_error:
                if isinstance(primary_error, LLMSafetyEmpty):
                    raise LLMSafetyEmpty(
                        "官方主模型触发安全拒答，备用模型未能完成。",
                        provider=primary_error.provider, model=primary_error.model,
                    ) from None
                raise LLMError(
                    f"官方主模型 {primary.name} / {primary.model} 调用失败（{reason}），"
                    f"备用模型 {fallback.name} / {fallback.model} 也失败：{fallback_error}"
                ) from fallback_error

    primary = resolve_provider(task)
    if model:
        primary = replace(primary, model=model)
    providers = _fallback_providers(task, primary, model)
    safety_errors: list[str] = []
    retryable_errors: list[str] = []
    for index, provider in enumerate(providers):
        try:
            return await _chat_completion_with_provider(prompt, task, provider, temperature, is_fallback=index > 0)
        except LLMSafetyEmpty as exc:
            safety_errors.append(str(exc))
            if index < len(providers) - 1:
                continue
            raise LLMSafetyEmpty("所有可用模型都因安全风控拒答，本次结果判为空。" + "；".join(safety_errors[-3:]),
                                 provider=exc.provider, model=exc.model) from exc
        except LLMEmptyError as exc:
            # C9：空响应/截断是可重试失败——继续尝试备用模型（如 deepseek 空 → 换 mimo），
            # 全部模型都空才抛错（批次循环会再外层重试并显式告警）。
            retryable_errors.append(str(exc))
            if index < len(providers) - 1:
                continue
            raise LLMEmptyError(
                "所有可用模型都返回空（截断/只返回思考过程）。" + "；".join(retryable_errors[-3:])
            ) from exc


def planned_provider(task: str, model: str | None = None) -> tuple[str, str]:
    """C7：本次调用「原计划」的主 provider/model（回退可见性的对照基线）。

    与 chat_completion 同源取 resolve_provider(task)，调用方拿它和实际返回的
    provider 比较即可判定「是否发生回退」。只读、不改回退策略。
    """
    official = _official_config.get()
    if official is not None:
        primary, _ = _official_route(official, task, model)
        return primary.name, primary.model
    primary = resolve_provider(task)
    if model:
        primary = replace(primary, model=model)
    return primary.name, primary.model
