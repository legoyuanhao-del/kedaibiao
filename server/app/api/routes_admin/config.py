"""配置路由（routes_admin 子模块）。端点 /config/*。"""
from __future__ import annotations

from ..shared import *

router = APIRouter()

@router.get("/config/public")
def public_config() -> dict[str, Any]:
    from app.core.config import VENDOR_WHITELIST, load_features
    config = load_llm_config()
    tasks = config.get("tasks", {})
    # M7.4.B: 只返回厂商id+显示名+模型清单（base_url 不下发，防篡改）
    vendors = {
        vid: {"display_name": vi["display_name"], "models": vi["models"]}
        for vid, vi in VENDOR_WHITELIST.items()
        if vi.get("base_url") != "TBD"  # 只下发已配置 base_url 的厂商
    }
    return {
        "active_provider": config.get("active_provider"),
        "fallback_provider": config.get("fallback_provider"),
        "fallback_model": config.get("fallback_model"),
        "tasks": tasks,
        "vendors": vendors,
        # 阶段2：新旧分类读取功能开关（默认 OFF=旧读取），实时读盘
        "features": load_features(),
    }

@router.put("/config/features")
def update_features(payload: dict[str, Any]) -> dict[str, Any]:
    """功能开关切换（admin）。body 为开关 dict，只接受已知键，值强制布尔。"""
    _require_admin()
    from app.core.config import save_features
    return {"ok": True, "features": save_features(payload)}

@router.get("/config/llm")
def get_llm_config() -> dict[str, Any]:
    _require_admin()
    return load_llm_config()

@router.put("/config/llm")
def update_llm_config(payload: LLMConfigPayload) -> dict[str, Any]:
    _require_admin()
    config = payload.config
    if "providers" not in config or "tasks" not in config:
        raise HTTPException(status_code=400, detail="config must include providers and tasks")

    # B2 Fix: 对每个有 key 的厂商强制注入白名单 base_url（前端拿不到 base_url，D3/D4）
    from app.core.config import VENDOR_WHITELIST
    for vid, vcfg in config.get("providers", {}).items():
        if vcfg.get("api_key") and vid in VENDOR_WHITELIST:
            vcfg["base_url"] = VENDOR_WHITELIST[vid]["base_url"]

    LLM_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LLM_CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True}

# M6.2: 碰撞设置读写



# M15.4: 系统 Prompt 编辑器（仅 admin 可写，所有人可读）

@router.get("/config/system-prompts")
def get_system_prompts() -> dict[str, Any]:
    """读取系统 prompt 配置（公开读），包含代码内置默认值"""
    from app.services.prompts import (
        PARAGRAPH_SUMMARY_FALLBACK_PROMPT,
        STANDARD_SUMMARY_FULL_PROMPT,
        SUMMARY_FIELD_EXTRACT_PROMPT,
        TRANSCRIPT_CONSISTENCY_AUDIT_PROMPT,
    )

    # 代码内置的默认 prompts（M21 两次调用：standard_summary_full=Pass1全文，summary_and_points=Pass2分段+观点）
    defaults = {
        "paragraph_summary_fallback": {
            "prompt": PARAGRAPH_SUMMARY_FALLBACK_PROMPT,
            "temperature": 0.2,
        },
        "standard_summary_full": {
            "prompt": STANDARD_SUMMARY_FULL_PROMPT,
            "temperature": 0.2,
        },
        "summary_fields": {
            "prompt": SUMMARY_FIELD_EXTRACT_PROMPT,
            "temperature": 0.2,
        },
        "transcript_consistency_audit": {
            "prompt": TRANSCRIPT_CONSISTENCY_AUDIT_PROMPT,
            "temperature": 0,
        },

    }
    
    # 读取用户自定义配置
    user_config = {"prompts": {}}
    if SYSTEM_PROMPTS_PATH.exists():
        try:
            user_config = json.loads(SYSTEM_PROMPTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    
    # 合并：用户自定义优先，为空则用默认
    prompts = user_config.get("prompts", {})
    merged = {}
    for key, default_entry in defaults.items():
        user_entry = prompts.get(key, {})
        merged[key] = {
            "prompt": (user_entry.get("prompt") or "").strip() or default_entry.get("prompt", ""),
            "temperature": user_entry.get("temperature") or default_entry.get("temperature", 0.2),
        }
    
    return {"prompts": merged}

@router.put("/config/system-prompts")
def update_system_prompts(payload: dict[str, Any]) -> dict[str, Any]:
    """保存系统 prompt 配置（仅 admin）"""
    _require_admin()
    SYSTEM_PROMPTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SYSTEM_PROMPTS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True}
