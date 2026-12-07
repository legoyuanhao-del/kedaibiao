from __future__ import annotations

import hashlib
import time
from typing import Any

import httpx

from app.services.bilibili import bilibili_cookie_header, fetch_video_view, select_video_page


MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_mixin_key: str | None = None
_mixin_key_at = 0.0


def _headers(bvid: str | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": f"https://www.bilibili.com/video/{bvid}" if bvid else "https://www.bilibili.com/",
    }
    cookie = bilibili_cookie_header()
    if cookie:
        headers["Cookie"] = cookie
    return headers


async def _get_mixin_key() -> str:
    global _mixin_key, _mixin_key_at
    if _mixin_key and time.time() - _mixin_key_at < 3600:
        return _mixin_key

    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        resp = await client.get("https://api.bilibili.com/x/web-interface/nav")
        resp.raise_for_status()
        data = resp.json()

    wbi_img = data.get("data", {}).get("wbi_img") or {}
    img_key = str(wbi_img.get("img_url") or "").split("/")[-1].split(".")[0]
    sub_key = str(wbi_img.get("sub_url") or "").split("/")[-1].split(".")[0]
    raw = img_key + sub_key
    if len(raw) < 64:
        raise RuntimeError("无法读取 B站 WBI 签名参数")

    _mixin_key = "".join(raw[index] for index in MIXIN_KEY_ENC_TAB)[:32]
    _mixin_key_at = time.time()
    return _mixin_key


async def _signed_params(params: dict[str, Any]) -> dict[str, Any]:
    signed = dict(params)
    signed["wts"] = int(time.time())
    mixin_key = await _get_mixin_key()
    param_string = "&".join(f"{key}={signed[key]}" for key in sorted(signed))
    signed["w_rid"] = hashlib.md5((param_string + mixin_key).encode("utf-8")).hexdigest()
    return signed


# B站导航菜单关键词, 出现在摘要里说明是垃圾数据
_GARBAGE_PATTERNS = [
    # B站导航菜单关键词
    "首页番剧", "热门番剧", "直播游戏中心", "会员购", "漫画赛事",
    "消息回复", "我的消息", "动态收藏", "历史创作中心",
    "大会员", "下载客户端",
    # 插件页面UI关键词（浏览器扩展DOM混入summary）
    "检测到页面变化", "刷新抓取", "尚未抓取", "暂无字幕",
    "字幕语言", "字幕预览", "复制完整 Markdown", "下载字幕",
    "属性 ", "点击", "加载当前视频", "字幕设置",
]


def _is_valid_conclusion_summary(summary: str) -> bool:
    if not summary or not summary.strip():
        return False
    text = summary.strip()
    if len(text) < 30:
        return False
    # 只要命中任何一个垃圾关键词就判定为无效
    for kw in _GARBAGE_PATTERNS:
        if kw in text:
            return False
    if text.startswith("首页") and len(text) < 300:
        return False
    return True


async def fetch_video_conclusion(bvid: str, *, page_number: int | None = None) -> dict[str, Any]:
    metadata = await fetch_video_view(bvid)
    up_mid = (metadata.get("owner") or {}).get("mid")
    p, page = select_video_page(metadata, page_number)
    cid = int(page.get("cid") or 0)
    cids = [cid] if cid else []
    if not cids or not up_mid:
        raise RuntimeError("无法读取视频 cid 或 UP 主 mid")

    attempts: list[dict[str, Any]] = []
    fallback: dict[str, Any] | None = None
    async with httpx.AsyncClient(timeout=20, headers=_headers(bvid)) as client:
        for cid in cids:
            params = await _signed_params({"bvid": bvid, "cid": cid, "up_mid": up_mid})
            resp = await client.get(
                "https://api.bilibili.com/x/web-interface/view/conclusion/get",
                params=params,
            )
            resp.raise_for_status()
            raw = resp.json()
            data = raw.get("data") or {}
            model_result = data.get("model_result") or {}
            summary = str(model_result.get("summary") or "").strip()
            outline = model_result.get("outline") or []
            outline_list = outline if isinstance(outline, list) else []
            has_conclusion = raw.get("code") == 0 and (_is_valid_conclusion_summary(summary) or bool(outline_list))
            attempts.append({
                "cid": cid,
                "code": raw.get("code"),
                "inner_code": data.get("code"),
                "status": data.get("status"),
                "result_type": model_result.get("result_type"),
                "has_summary": bool(summary or outline_list),
            })
            payload = {
                "bvid": bvid,
                "cid": cid,
                "page_number": p,
                "metadata": {**metadata, "cid": cid},
                "source": "bilibili-official",
                "code": raw.get("code"),
                "inner_code": data.get("code"),
                "message": raw.get("message"),
                "has_conclusion": has_conclusion,
                "summary": summary,
                "outline": outline_list,
                "raw": data,
                "attempts": attempts,
            }
            if has_conclusion:
                return payload
            fallback = payload

    return fallback or {
        "bvid": bvid,
        "metadata": metadata,
        "source": "bilibili-official",
        "has_conclusion": False,
        "summary": "",
        "outline": [],
        "raw": {},
        "attempts": attempts,
    }
