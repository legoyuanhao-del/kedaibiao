"""M11: UP主标签 — B站视频分区聚合 + 月度缓存"""

import json
import logging
from datetime import datetime, timedelta

import httpx

from app.core.database import get_db
from app.services.bilibili_conclusion import _signed_params

logger = logging.getLogger(__name__)

# B站视频分区 ID → 名称映射（精简版，常见分区）
PARTITION_MAP: dict[int, str] = {
    1: "动画", 13: "番剧", 167: "国创", 3: "音乐", 129: "舞蹈", 4: "游戏",
    36: "知识", 188: "科技", 234: "运动", 223: "汽车", 160: "生活",
    211: "美食", 217: "动物圈", 119: "鬼畜", 155: "时尚", 5: "娱乐",
    181: "影视", 177: "纪录片", 23: "电影", 11: "电视剧", 33: "综艺",
    200: "校园", 238: "情感", 233: "人文历史", 235: "科学科普",
    236: "社科法律", 237: "职业职场", 239: "设计创意", 161: "手工",
    187: "搞笑", 255: "资讯", 256: "商业财经", 999: "其他",
}


async def fetch_creator_partitions(mid: int) -> list[str]:
    """调 B站 arc/search 拿 UP主 投稿分区，返回 TOP 3 分区名"""
    try:
        params = {"mid": mid, "ps": 50, "tid": 0, "pn": 1, "order": "pubdate"}
        signed = await _signed_params(params)
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                "https://api.bilibili.com/x/space/wbi/arc/search",
                params=signed,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://space.bilibili.com/"},
            )
            data = resp.json()
            vlist = ((data.get("data") or {}).get("list") or {}).get("vlist") or []
    except Exception as e:
        logger.warning("M11: fetch partitions failed for mid=%d: %s", mid, e)
        return []

    # 统计各分区出现次数
    counts: dict[int, int] = {}
    for v in vlist:
        tid = v.get("typeid") or 0
        counts[tid] = counts.get(tid, 0) + 1

    # 排序取 TOP 3
    sorted_tids = sorted(counts, key=counts.get, reverse=True)[:3]
    return [PARTITION_MAP.get(tid, f"分区{tid}") for tid in sorted_tids if counts[tid] > 0]


def get_cached_creator_tags(creator_id: int) -> list[str]:
    """取缓存的 UP主 标签，过期(>30天)则返回空"""
    with get_db() as db:
        row = db.execute(
            "SELECT tags, updated_at FROM creator_tags WHERE creator_id = ?", (creator_id,)
        ).fetchone()
        if not row:
            return []
        try:
            updated = datetime.fromisoformat(row["updated_at"])
            if datetime.now() - updated > timedelta(days=30):
                return []  # 过期
            return json.loads(row["tags"])
        except Exception:
            return []


async def refresh_creator_tags(creator_id: int, mid: int) -> list[str]:
    """刷新 UP主 标签（调 B站 + 写缓存）"""
    tags = await fetch_creator_partitions(mid)
    if not tags:
        # 请求失败，返回缓存（即使过期）
        cached = get_cached_creator_tags(creator_id)
        return cached if cached else ["未分类"]

    with get_db() as db:
        db.execute(
            """INSERT INTO creator_tags (creator_id, tags, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(creator_id) DO UPDATE SET tags = ?, updated_at = ?""",
            (creator_id, json.dumps(tags, ensure_ascii=False), datetime.now().isoformat(),
             json.dumps(tags, ensure_ascii=False), datetime.now().isoformat()),
        )
    return tags


async def get_creator_tags(creator_id: int, creator_mid: int | None = None) -> list[str]:
    """获取 UP主 标签（优先缓存，无缓存则刷新）"""
    cached = get_cached_creator_tags(creator_id)
    if cached:
        return cached
    if creator_mid:
        return await refresh_creator_tags(creator_id, creator_mid)
    return ["未分类"]
