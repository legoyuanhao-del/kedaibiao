from __future__ import annotations

import contextvars
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


ROOT_DIR = Path(__file__).resolve().parents[3]
# C5 本地隔离验收可指定独立目录，默认仍是项目 data/，绝不改生产/主库路径。
DATA_DIR = Path(os.getenv("BLIH_DATA_DIR", str(ROOT_DIR / "data")))
LIBRARY_DIR = DATA_DIR / "library"
CONFIG_DIR = ROOT_DIR / "config"
LLM_CONFIG_PATH = CONFIG_DIR / "llm.json"
LLM_EXAMPLE_PATH = CONFIG_DIR / "llm.example.json"
FEATURES_CONFIG_PATH = CONFIG_DIR / "features.json"
FEATURES_EXAMPLE_PATH = CONFIG_DIR / "features.example.json"
BATCH_CONFIG_PATH = CONFIG_DIR / "batch.json"

# 批量分析节流配置默认值（B1：放开数量上限但做并发/节流保护）
DEFAULT_BATCH_CONFIG: dict[str, Any] = {
    "max_batch_size": 100,       # 单批最多条数（原硬编码 50）
    "max_concurrent_items": 1,   # 并发条数上限：1=串行（与 run_batch_new_pipeline 一致），最大 3
}


def load_batch_config() -> dict[str, Any]:
    """读取批量分析节流配置。每次实时读盘，管理员可改 config/batch.json 后立即生效。"""
    config = dict(DEFAULT_BATCH_CONFIG)
    path = BATCH_CONFIG_PATH
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                for key in DEFAULT_BATCH_CONFIG:
                    if key in stored:
                        config[key] = stored[key]
        except (json.JSONDecodeError, OSError):
            pass
    # 数值护栏：批量上限 1..500，并发 1..3
    try:
        config["max_batch_size"] = max(1, min(500, int(config.get("max_batch_size") or 100)))
    except (TypeError, ValueError):
        config["max_batch_size"] = 100
    try:
        config["max_concurrent_items"] = max(1, min(3, int(config.get("max_concurrent_items") or 1)))
    except (TypeError, ValueError):
        config["max_concurrent_items"] = 1
    return config

# 功能开关默认值（知识体系重构 阶段2：新旧分类读取双轨）
# knowledge_v2_read=false 时所有读取走旧链路，旧页面立即恢复（02 号文回退策略）。
# prompt_v2_shadow=false（阶段3）：新组合器/新判定器仅影子运行，不替换任何用户可见结果。
DEFAULT_FEATURES: dict[str, Any] = {
    "knowledge_v2_read": False,
    "prompt_v2_shadow": False,
}


def load_features() -> dict[str, Any]:
    """读取功能开关。每次实时读盘（不缓存），保证开关切换立即生效。"""
    features = dict(DEFAULT_FEATURES)
    path = FEATURES_CONFIG_PATH if FEATURES_CONFIG_PATH.exists() else FEATURES_EXAMPLE_PATH
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                for key in DEFAULT_FEATURES:
                    if key in stored:
                        features[key] = bool(stored[key])
        except (json.JSONDecodeError, OSError):
            pass
    return features


def save_features(features: dict[str, Any]) -> dict[str, Any]:
    """管理员保存功能开关（只接受已知键，值强制布尔）。"""
    cleaned = {key: bool(features.get(key, default)) for key, default in DEFAULT_FEATURES.items()}
    with FEATURES_CONFIG_PATH.open("w", encoding="utf-8") as f:
        json.dump(cleaned, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return cleaned

# M7.4.B: 厂商白名单（厂商id → 显示名/base_url/模型清单）
VENDOR_WHITELIST: dict[str, dict[str, Any]] = {
    "deepseek": {
        "display_name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash"],
    },
    "qwen": {
        "display_name": "阿里通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen3.8-flash", "qwen3.6-flash", "qwen-max", "qwen-plus", "qwen-flash", "qwen-turbo", "text-embedding-v4"],
    },
    "mimo": {
        "display_name": "小米MiMo",
        # 产品方用的是 token-plan 套餐，有专属 Base URL（标准版是 https://api.xiaomimimo.com/v1）
        "base_url": "https://token-plan-cn.xiaomimimo.com/v1",
        "models": ["mimo-v2.6-flash", "mimo-v2.6-pro"],
    },
    "minimax": {
        "display_name": "MiniMax",
        "base_url": "https://api.minimaxi.com/v1",
        "models": ["MiniMax-M3", "MiniMax-M2.7", "MiniMax-M2.7-highspeed"],
    },
    "volcengine": {
        "display_name": "火山方舟(豆包)",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "models": ["doubao-seed-2.1-turbo", "doubao-seed-2.1-pro"],
    },
}

# 历史配置中的生图厂商仍须排除在文本回退链之外。
IMAGE_GEN_VENDORS = {"openai-image", "volcengine-image"}

# M7.4.B: 请求级 LLM override（ContextVar，不串号）
_llm_override: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("llm_override", default=None)


def set_llm_override(vendor: str, model: str, api_key: str) -> None:
    """设置本次请求的 LLM override（由中间件调用）"""
    _llm_override.set({"vendor": vendor, "model": model, "api_key": api_key})


def clear_llm_override() -> None:
    _llm_override.set(None)


def get_llm_override() -> dict[str, str] | None:
    """读取本次请求的 BYOK 选择，但不暴露给异步持久化任务保存。"""
    value = _llm_override.get()
    return dict(value) if value else None


@dataclass(frozen=True)
class LLMProvider:
    name: str
    base_url: str
    api_key: str
    model: str
    proxy: str | None = None

    def __repr__(self) -> str:
        key = self.api_key or ""
        if len(key) > 8:
            masked = f"{key[:4]}...{key[-2:]}"
        elif key:
            masked = "***"
        else:
            masked = ""
        return (
            f"LLMProvider(name={self.name!r}, base_url={self.base_url!r}, "
            f"api_key={masked!r}, model={self.model!r}, proxy={self.proxy!r})"
        )


@dataclass(frozen=True)
class LLMTaskOptions:
    timeout_seconds: float
    retries: int
    temperature: float | None = None
    max_tokens: int | None = None
    thinking: bool | None = None


DEFAULT_TASK_OPTIONS: dict[str, dict[str, Any]] = {
    "quick_summary":       {"timeout_seconds": 90,  "retries": 1, "temperature": 0.2},
    "classification":      {"timeout_seconds": 60,  "retries": 1, "temperature": 0},
    "transcript_consistency": {"timeout_seconds": 180, "retries": 1, "temperature": 0, "max_tokens": 300},
    "analysis_consistency": {"timeout_seconds": 180, "retries": 1, "temperature": 0, "max_tokens": 300},
    "formal_summary":      {"timeout_seconds": 180, "retries": 2, "temperature": 0.2},
    "deep_analysis":       {"timeout_seconds": 180, "retries": 2, "temperature": 0.2},
    # M13.R: 拆出的独立任务键（简单走 flash、复杂走 pro）
    "comparison":          {"timeout_seconds": 180, "retries": 2, "temperature": 0.2},
    "knowledge":           {"timeout_seconds": 180, "retries": 2, "temperature": 0.2},
    "embedding":           {"timeout_seconds": 60,  "retries": 1, "temperature": 0},
    "relevance_analysis":  {"timeout_seconds": 180, "retries": 2, "temperature": 0.3},
    "prompts":             {"timeout_seconds": 180, "retries": 2, "temperature": 0.2},
    "image_gen":           {"timeout_seconds": 120, "retries": 1, "temperature": 0},
}


def _normalize_task_options(config: dict[str, Any]) -> None:
    tasks = config.setdefault("tasks", {})
    providers = config.get("providers", {})

    # M13.R: 新键缺省时回退老 deep_analysis/analysis 配置，避免线上断档
    _legacy_fallbacks = {
        "comparison": "deep_analysis",
        "knowledge": "deep_analysis",
        "relevance_analysis": "analysis",
        "prompts": "analysis",
    }
    for new_key, old_key in _legacy_fallbacks.items():
        if new_key not in tasks and old_key in tasks:
            tasks[new_key] = dict(tasks[old_key])

    if "formal_summary" not in tasks:
        tasks["formal_summary"] = dict(tasks.get("deep_analysis") or tasks.get("quick_summary") or {})

    # 字幕归属复核是低复杂度判断，优先走产品方包月的 MIMO，避免占用主力模型额度。
    if "transcript_consistency" not in tasks:
        if "mimo" in providers:
            tasks["transcript_consistency"] = {
                "provider": "mimo",
                "model": providers["mimo"].get("model") or VENDOR_WHITELIST["mimo"]["models"][0],
            }
        elif "classification" in tasks:
            tasks["transcript_consistency"] = dict(tasks["classification"])

    if "analysis_consistency" not in tasks:
        if "mimo" in providers:
            tasks["analysis_consistency"] = {
                "provider": "mimo",
                "model": providers["mimo"].get("model") or VENDOR_WHITELIST["mimo"]["models"][0],
            }
        elif "classification" in tasks:
            tasks["analysis_consistency"] = dict(tasks["classification"])

    for task_name, defaults in DEFAULT_TASK_OPTIONS.items():
        task_config = tasks.setdefault(task_name, {})
        for key, value in defaults.items():
            task_config.setdefault(key, value)


# 订阅 Key 与订阅地址配对，BYOK 仍使用上面的厂商白名单地址。
_TOKEN_PLAN = {
    "mimo": (
        "MIMO_TOKEN_PLAN", "https://token-plan-cn.xiaomimimo.com/v1",
        {"token-plan-cn.xiaomimimo.com", "token-plan-sgp.xiaomimimo.com", "token-plan-ams.xiaomimimo.com"},
    ),
    "qwen": (
        "QWEN_TOKEN_PLAN_MAAS", "https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1",
        {"token-plan.maas.qianwenaiapi.com", "token-plan.maas.qwencloudapi.com",
         "token-plan.cn-beijing.maas.aliyuncs.com", "token-plan.ap-southeast-1.maas.aliyuncs.com"},
    ),
}


def _apply_token_plan_env(providers: dict[str, Any], selected: set[str | None]) -> None:
    for vendor, (prefix, default_url, hosts) in _TOKEN_PLAN.items():
        if vendor not in selected:
            continue
        api_key = os.getenv(f"{prefix}_API_KEY")
        if not api_key:
            continue
        url = urlsplit(os.getenv(f"{prefix}_BASE_URL") or default_url)
        if (url.scheme != "https" or url.netloc not in hosts or url.query or url.fragment
                or url.path.rstrip("/") != urlsplit(default_url).path):
            raise ValueError(f"{vendor} 的 Token Plan Base URL 无效")
        settings = providers.setdefault(vendor, {})
        settings.setdefault("type", "openai_compatible")
        settings.setdefault("model", VENDOR_WHITELIST[vendor]["models"][0])
        settings.update(api_key=api_key, base_url=url.geturl().rstrip("/"))


def _normalize_official_route(config: dict[str, Any]) -> None:
    # 旧文件可沿用明确写过的主备中的备用项，主力缺省迁移至现役 MiMo Flash。
    route = config.get("official")
    if route is None:
        route = {
            "fallback_provider": config.get("fallback_provider"),
            "fallback_model": config.get("fallback_model"),
        }
    if not isinstance(route, dict):
        raise ValueError("official 必须是模型路由对象")
    route = dict(route)
    for provider_field, model_field in (("provider", "model"), ("fallback_provider", "fallback_model")):
        provider = os.getenv(f"LLM_OFFICIAL_{provider_field.upper()}")
        model = os.getenv(f"LLM_OFFICIAL_{model_field.upper()}")
        if provider is not None and provider.strip() != route.get(provider_field):
            route[provider_field] = provider.strip()
            route.pop(model_field, None)
        if model is not None:
            route[model_field] = model.strip()
    config["official"] = route


def load_llm_config() -> dict[str, Any]:
    path = LLM_CONFIG_PATH if LLM_CONFIG_PATH.exists() else LLM_EXAMPLE_PATH
    with path.open("r", encoding="utf-8") as f:
        config = json.load(f)

    env_overrides = {
        "deepseek": os.getenv("DEEPSEEK_API_KEY"),
        "qwen": os.getenv("QWEN_API_KEY"),
        "mimo": os.getenv("MIMO_API_KEY") or os.getenv("XIAOMI_MIMO_API_KEY"),
    }
    for provider, api_key in env_overrides.items():
        if not api_key:
            continue
        # mimo：环境变量有 key 但配置里没条目时，按白名单自动补一条
        if provider == "mimo" and provider not in config.get("providers", {}):
            config.setdefault("providers", {})[provider] = {
                "type": "openai_compatible",
                "base_url": VENDOR_WHITELIST[provider]["base_url"],
                "api_key": api_key,
                "model": VENDOR_WHITELIST[provider]["models"][0],
            }
        elif provider in config.get("providers", {}):
            config["providers"][provider]["api_key"] = api_key
    _normalize_task_options(config)
    _normalize_official_route(config)
    # 保留普通文本入口的默认备用厂商。
    if not config.get("fallback_provider"):
        config["fallback_provider"] = "deepseek"
    if not config.get("fallback_model"):
        config["fallback_model"] = "deepseek-flash"
    return config


def load_official_llm_config(*, extra_provider: str | None = None) -> dict[str, Any]:
    """加载官方任务专用的订阅凭证，普通配置和后台编辑器继续使用各自的来源。"""
    config = load_llm_config()
    route = config["official"]
    selected = {route.get("provider") or "mimo", route.get("fallback_provider"), extra_provider}
    providers = config.setdefault("providers", {})
    _apply_token_plan_env(providers, selected)
    if "deepseek" in selected and "deepseek" not in providers and (key := os.getenv("DEEPSEEK_API_KEY")):
        vendor = VENDOR_WHITELIST["deepseek"]
        providers["deepseek"] = {
            "type": "openai_compatible", "base_url": vendor["base_url"],
            "api_key": key, "model": vendor["models"][0],
        }
    return config


def resolve_provider(task: str | None = None) -> LLMProvider:
    # M7.4.B: 先查请求级 override（模式 A：BYOK）
    override = _llm_override.get()
    if override:
        vendor_id = (override.get("vendor") or "").strip()
        api_key = (override.get("api_key") or "").strip()
        # override 存在就必须合法，否则报错（绝不给匿名回落平台 Key）
        if not vendor_id or vendor_id not in VENDOR_WHITELIST:
            raise ValueError(f"不支持的厂商: {vendor_id or '(空)'}")
        vendor_info = VENDOR_WHITELIST[vendor_id]
        if vendor_info.get("base_url") == "TBD":
            raise ValueError(f"厂商 {vendor_info['display_name']} 暂未配置服务地址")
        if not api_key:
            raise ValueError("BYOK 模式必须提供 API Key")
        models = vendor_info.get("models", [])
        if not override.get("model") and not models:
            raise ValueError(f"厂商 {vendor_info['display_name']} 暂无可选模型")
        return LLMProvider(
            name=vendor_id,
            base_url=vendor_info["base_url"],
            api_key=api_key,
            model=override.get("model") or (models[0] if models else ""),
        )

    config = load_llm_config()
    provider_name = config.get("active_provider", "deepseek")
    model_override = None

    if task and task in config.get("tasks", {}):
        task_config = config["tasks"][task]
        provider_name = task_config.get("provider", provider_name)
        model_override = task_config.get("model")

    providers = config.get("providers", {})
    if provider_name not in providers:
        raise KeyError(f"LLM provider '{provider_name}' is not configured")

    provider_config = providers[provider_name]
    return LLMProvider(
        name=provider_name,
        base_url=provider_config["base_url"].rstrip("/"),
        api_key=provider_config["api_key"],
        model=model_override or provider_config["model"],
    )


def resolve_task_options(task: str, temperature: float | None = None) -> LLMTaskOptions:
    config = load_llm_config()
    task_config = config.get("tasks", {}).get(task, {})
    defaults = DEFAULT_TASK_OPTIONS.get(task, DEFAULT_TASK_OPTIONS["quick_summary"])

    timeout_seconds = float(task_config.get("timeout_seconds", defaults["timeout_seconds"]))
    retries = int(task_config.get("retries", defaults["retries"]))
    resolved_temperature = task_config.get("temperature", defaults.get("temperature"))
    if temperature is not None:
        resolved_temperature = temperature

    max_tokens = task_config.get("max_tokens")
    return LLMTaskOptions(
        timeout_seconds=max(10.0, min(timeout_seconds, 900.0)),
        retries=max(0, min(retries, 5)),
        temperature=float(resolved_temperature) if resolved_temperature is not None else None,
        max_tokens=int(max_tokens) if max_tokens else None,
        thinking=task_config.get("thinking") if isinstance(task_config.get("thinking"), bool) else None,
    )
