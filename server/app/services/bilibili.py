from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from app.core.config import ROOT_DIR


BVID_RE = re.compile(r"(BV[a-zA-Z0-9]{10})")
COOKIE_MISSING_MESSAGE = "这个视频的字幕需要 B 站登录 Cookie，请联系管理员配置可用的 Cookie 文件。"


def extract_bvid(value: str) -> str | None:
    match = BVID_RE.search(value)
    return match.group(1) if match else None


async def fetch_video_view(bvid: str) -> dict[str, Any]:
    url = "https://api.bilibili.com/x/web-interface/view"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": f"https://www.bilibili.com/video/{bvid}",
    }
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        resp = await client.get(url, params={"bvid": bvid})
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"Bilibili view API error: {data}")
    return data["data"]


def _read_netscape_cookie_file(path: Path) -> str:
    parts: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        columns = line.split("\t")
        if len(columns) < 7:
            continue
        domain, _flag, cookie_path, _secure, expires, name, value = columns[:7]
        if not (domain == ".bilibili.com" or domain.endswith(".bilibili.com")):
            continue
        if cookie_path != "/":
            continue
        if expires.isdigit() and int(expires) > 0 and int(expires) < int(time.time()):
            continue
        if name and value:
            parts.append(f"{name}={value}")
    return "; ".join(parts)


def bilibili_cookie_header() -> str:
    configured = os.environ.get("BLIH_BILI_COOKIES_FILE")
    if configured:
        cookie = _read_netscape_cookie_file(Path(configured).expanduser())
        if cookie:
            return cookie
    return _read_netscape_cookie_file(ROOT_DIR / "data" / "bilibili_cookies.txt")


def _normalize_subtitle_url(url: str) -> str:
    value = str(url or "").strip()
    if not value or value in {"https:", "http:"}:
        return ""
    if value.startswith("//"):
        return f"https:{value}"
    return value


def _choose_subtitle(subtitles: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = [item for item in subtitles if _normalize_subtitle_url(item.get("subtitle_url", ""))]
    if not candidates:
        return None
    # 中文字幕优先: 覆盖各种可能的语言代码
    ZH_LAN_CODES = {"zh-CN", "zh-Hans", "zh-Hant", "zh-TW", "zh-HK", "zh", "ai-zh", "chi"}
    # 第一优先: 语言代码匹配中文
    zh_by_code = next((item for item in candidates if str(item.get("lan", "")).lower() in ZH_LAN_CODES), None)
    if zh_by_code:
        return zh_by_code
    # 第二优先: lan_doc 字段包含中文
    zh_by_doc = next((item for item in candidates if "中文" in str(item.get("lan_doc", "")) or "Chinese" in str(item.get("lan_doc", ""))), None)
    if zh_by_doc:
        return zh_by_doc
    # 第三优先: subtitle_url 路径里包含 zh 标记
    zh_by_url = next((item for item in candidates if "/zh-" in str(item.get("subtitle_url", "")) or "/zh_" in str(item.get("subtitle_url", ""))), None)
    if zh_by_url:
        return zh_by_url
    # 兜底: 返回第一个可用的
    return candidates[0]


def _subtitle_url_matches_video(url: str, aid: Any, cid: Any) -> bool:
    if not aid or not cid:
        return True
    compact = f"{aid}{cid}"
    return compact in url or str(cid) in url


class BilibiliPageError(RuntimeError):
    """请求缺少已知多 P 视频的分 P，或指定了不在 B 站清单上的分 P。"""


def select_video_page(metadata: dict[str, Any], page_number: int | None) -> tuple[int, dict[str, Any]]:
    pages = metadata.get("pages") or []
    total = int(metadata.get("videos") or 0)
    multipart = total > 1 or len(pages) > 1 or any(page.get("page", 1) != 1 for page in pages)
    if page_number is None:
        if multipart:
            raise BilibiliPageError("多分P视频需要指定分P。")
        page_number = 1
    if type(page_number) is not int or page_number < 1:
        raise BilibiliPageError("分P编号无效。")
    selected = next((page for page in pages if page.get("page") == page_number), None)
    if selected is not None:
        return page_number, selected
    if page_number == 1 and not pages and not multipart:
        return page_number, {"cid": metadata.get("cid")}
    raise BilibiliPageError("B站没有返回指定分P。")


async def fetch_video_subtitle(bvid: str, page_number: int | None = None) -> dict[str, Any]:
    metadata = await fetch_video_view(bvid)
    page_number, selected_page = select_video_page(metadata, page_number)
    cid = selected_page.get("cid")
    if not cid:
        raise RuntimeError("无法读取视频 cid")

    cookie = bilibili_cookie_header()
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": f"https://www.bilibili.com/video/{bvid}",
    }
    if cookie:
        headers["Cookie"] = cookie

    params = {"cid": cid}
    if metadata.get("aid"):
        params["aid"] = metadata["aid"]
    else:
        params["bvid"] = bvid

    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        player_resp = await client.get("https://api.bilibili.com/x/player/v2", params=params)
        player_resp.raise_for_status()
        player = player_resp.json()

        if player.get("code") != 0:
            raise RuntimeError(f"Bilibili player API error: {player.get('message') or player.get('code')}")

        subtitles = player.get("data", {}).get("subtitle", {}).get("subtitles") or []
        selected_subtitle = _choose_subtitle(subtitles)
        subtitle_url = _normalize_subtitle_url((selected_subtitle or {}).get("subtitle_url", ""))
        if not subtitle_url:
            if player.get("data", {}).get("need_login_subtitle") and not cookie:
                raise RuntimeError(COOKIE_MISSING_MESSAGE)
            raise RuntimeError("这个视频没有可下载字幕，已停止处理。")
        if not _subtitle_url_matches_video(subtitle_url, metadata.get("aid"), cid):
            raise RuntimeError("B站接口返回的字幕 URL 与当前视频 aid/cid 不匹配，已停止处理。")

        subtitle_resp = await client.get(subtitle_url)
        subtitle_resp.raise_for_status()
        subtitle = subtitle_resp.json()

    body = subtitle.get("body") or []
    if not isinstance(body, list) or not body:
        raise RuntimeError("字幕文件为空，已停止处理。")

    # 多分P视频里 metadata.duration 是所有分P的总时长，字幕只覆盖当前分P，
    # 这里单独带上当前分P的时长，供前端校验"字幕是否覆盖完整"时使用。
    page_duration = int(selected_page.get("duration") or metadata.get("duration") or 0)

    return {
        "bvid": bvid,
        "cid": cid,
        "page_number": page_number,
        "page_title": selected_page.get("part") or metadata.get("title") or bvid,
        "page_duration": page_duration,
        "metadata": {**metadata, "cid": cid},
        "subtitle_segments": body,
        "subtitle_url": subtitle_url,
        "subtitle_meta": selected_subtitle,
        "subtitle_source": "server-cookie-api" if cookie else "server-api",
        "cookie_used": bool(cookie),
    }


def normalize_segments(segments: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    normalized = []
    lines = []
    for item in segments:
        text = str(item.get("content") or item.get("text") or "").strip()
        if not text:
            continue
        start = item.get("from", item.get("start", 0))
        end = item.get("to", item.get("end", start))
        normalized.append({"start": start, "end": end, "text": text})
        lines.append(text)
    return "\n".join(lines), normalized
