"""其余路由（routes_video 子模块）。bilibili 抓取、byok、merge、relevance、reset-sub-category。"""
from __future__ import annotations

from math import isfinite
from typing import Annotated

from ..shared import *
from app.services.bilibili import BilibiliPageError
from app.services.transcript_guard import transcript_content_hash
from .list_detail import _bybvid_row_for_viewer

router = APIRouter()

@router.get("/bilibili/subtitle")
async def get_bilibili_subtitle(
    bvid: str, page: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    if not extract_bvid(bvid):
        raise HTTPException(status_code=400, detail="missing bvid")
    try:
        return await fetch_video_subtitle(bvid, page)
    except BilibiliPageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@router.get("/bilibili/conclusion")
async def get_bilibili_conclusion(
    bvid: str, cache_only: bool = False, p: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    if not extract_bvid(bvid):
        raise HTTPException(status_code=400, detail="missing bvid")
    # 先读库：批量阶段已抓到的官方总结，即使此刻 B 站接口被封也能返回
    video = _bybvid_row_for_viewer(bvid, _current_user(), p)
    stored = None
    if video and (_is_admin() or not _is_non_knowledge_video(video["id"])):
        stored = _stored_official_conclusion(video["id"])
    if stored:
        return stored
    if cache_only:
        return {"has_conclusion": False, "source": "cache-miss"}
    # 库里没有再实时抓（保持原有行为）
    try:
        return await fetch_video_conclusion(bvid, page_number=p)
    except BilibiliPageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@router.get("/videos/by-bvid/{bvid}/model-summary")
def get_model_summary_by_bvid(
    bvid: str,
    p: Annotated[int | None, Query(ge=1)] = None,
    content_fingerprint: str | None = None,
) -> dict[str, Any]:
    video = _bybvid_row_for_viewer(bvid, _current_user(), p, content_fingerprint)
    if not video:
        return {"exists": False, "analysis": None}
    if _is_non_knowledge_video(int(video["id"])) and not _is_admin():
        return {"exists": False, "analysis": None, "sub_category": video.get("sub_category")}
    formal = _latest_summary(video["id"], "formal")
    if formal:
        formal["video_type"] = "通用类型"
        return {"exists": True, "video_id": video["id"], "analysis": formal, "sub_category": video.get("sub_category"), **_merge_guidance(video["id"])}
    return {"exists": False, "video_id": video["id"], "analysis": None, "sub_category": video.get("sub_category"), **_merge_guidance(video["id"])}

def _parts_for_merge_decision(db, bvid: str, user: dict[str, Any]) -> list[dict[str, Any]]:
    parts = db.execute(
        f"""SELECT v.id, v.page_number, v.part_title, v.duration, v.imported_by,
                   {_pending_merge_part_condition("v")} AS needs_disposition
            FROM videos v WHERE v.bvid=? AND v.source_type!='merged' ORDER BY v.page_number""",
        (bvid,),
    ).fetchall()
    pending = [part for part in parts if part["needs_disposition"]]
    if not _can_manage_multipart(pending or parts, user):
        raise HTTPException(status_code=403, detail="只有待处理分P的导入者或管理员才能决定归宿")
    if not pending and parts:
        raise HTTPException(status_code=409, detail="该 BV 的分P已确认归宿")
    state = db.execute("SELECT declared_page_count FROM bv_merge_state WHERE bvid=?", (bvid,)).fetchone()
    count = (state or {}).get("declared_page_count") or 0
    pages = {part["page_number"] for part in parts}
    if len(pages) < count or any(page not in pages for page in range(1, count + 1)):
        raise HTTPException(status_code=409, detail="请先收齐各分P的字幕")
    if len(parts) < 2:
        raise HTTPException(status_code=400, detail="至少需要两个已收录分P")
    return pending


@router.post("/merge/decline")
def merge_decline(payload: MergeDeclinePayload) -> dict[str, Any]:
    """将本轮待处理原料独立转正。"""
    user = _require_multipart_manager()
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        pages = _parts_for_merge_decision(db, payload.bvid, user)
        db.execute(
            """
            INSERT INTO bv_merge_state (bvid, decision, decided_by) VALUES (?, 'declined', ?)
            ON CONFLICT(bvid) DO UPDATE SET decision='declined', decided_by=excluded.decided_by, decided_at=CURRENT_TIMESTAMP
            WHERE bv_merge_state.decision = 'pending'
            """,
            (payload.bvid, user.get("id")),
        )
        for p in pages:
            db.execute(
                """
                INSERT INTO video_part_dispositions (bvid, page_number, disposition, decided_by)
                VALUES (?, ?, 'standalone', ?)
                """,
                (payload.bvid, p["page_number"], user.get("id")),
            )
    return {"bvid": payload.bvid, "decision": "declined", "standalone_parts": len(pages)}

@router.post("/merge/suggest")
async def merge_suggest(payload: MergeSuggestPayload) -> dict[str, Any]:
    user = _require_multipart_manager()
    with get_db() as db:
        pending = _parts_for_merge_decision(db, payload.bvid, user)
        selected_pages = set(payload.page_numbers)
        parts = [p for p in pending if not selected_pages or p["page_number"] in selected_pages]
        if selected_pages - {part["page_number"] for part in parts}:
            raise HTTPException(status_code=400, detail="选中的分P不属于本轮待处理原料")
        if len(parts) < 2:
            raise HTTPException(status_code=400, detail="至少要选 2 个分P 才能合并")
        # 拼装各分P 的「分段总结」素材（优先 quick 段落总结，没有就用字幕前若干字 + 时长）
        blocks = []
        for p in parts:
            qs = _latest_summary(p["id"], "quick")
            digest = (qs["content_markdown"] if qs else "") or ""
            if not digest:
                saved = db.execute("SELECT content_text FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1", (p["id"],)).fetchone()
                digest = ((saved or {}).get("content_text") or "")[:600]
            mm = int((p["duration"] or 0) // 60)
            blocks.append(f"【P{p['page_number']}｜约{mm}分钟｜{p['part_title'] or ''}】\n{digest[:1500]}")
        material = "\n\n".join(blocks)

    sys_prompt = get_system_prompt("series_merge_suggest") or SERIES_MERGE_SUGGEST_PROMPT
    prompt = sys_prompt.format(parts=material)
    try:
        content, provider = await chat_completion(prompt, task="quick_summary", temperature=0.2)
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    topics = _parse_merge_topics(content, parts)
    return {"bvid": payload.bvid, "topics": topics, "model": provider.model}

@router.post("/merge/commit")
def merge_commit(payload: MergeCommitPayload) -> dict[str, Any]:
    """确认合并后仅公开主题单元，未选中的源分P明确废弃。"""
    user = _require_multipart_manager()
    if not payload.topics or any(not topic.segments for topic in payload.topics):
        raise HTTPException(status_code=400, detail="每个合并主题至少需要一段字幕")
    if payload.unselected_action not in {None, "discard"}:
        raise HTTPException(status_code=400, detail="合并时未选分P只能明确废弃，全部独立发布请使用不合并")
    import time as _time
    created = []
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        all_parts = _parts_for_merge_decision(db, payload.bvid, user)
        page_of = {int(p["id"]): int(p["page_number"]) for p in all_parts}
        covered_pages: set[int] = set()
        for topic in payload.topics:
            for seg in topic.segments:
                if seg.video_id not in page_of:
                    raise HTTPException(status_code=400, detail=f"选段 video_id={seg.video_id} 不属于 {payload.bvid} 的待处理原料")
                covered_pages.add(page_of[seg.video_id])
        if len(covered_pages) < 2:
            raise HTTPException(status_code=400, detail="合并需要选中至少两个分P")
        uncovered = sorted(set(page_of.values()) - covered_pages)
        if uncovered and not payload.unselected_action:
            raise HTTPException(status_code=400, detail=f"还有未纳入的分P {uncovered}。请纳入主题或明确废弃。")
        base = db.execute(
            "SELECT creator_id, category, tags, published_at, cover_url, title FROM videos WHERE bvid=? AND source_type='part' ORDER BY page_number LIMIT 1",
            (payload.bvid,),
        ).fetchone()
        if not base:
            raise HTTPException(status_code=404, detail="找不到该 BV 的分P")
        prefix = (payload.title_prefix or base["title"] or payload.bvid).strip()
        stamp = _time.time_ns()
        for idx, topic in enumerate(payload.topics, start=1):
            merged_segs: list[dict[str, Any]] = []
            offset = 0.0
            map_rows = []
            note_parts = []
            source_ends = {}
            for order, seg in enumerate(topic.segments):
                psegs = _part_segments(db, seg.video_id)
                pv = db.execute("SELECT page_number, part_title, duration FROM videos WHERE id=?", (seg.video_id,)).fetchone()
                fr = float(seg.from_sec)
                end = max((s["end"] for s in psegs), default=0)
                source_end = max(end, pv["duration"] or 0)
                source_ends[seg.video_id] = source_end
                to = float(seg.to_sec) if seg.to_sec is not None else source_end
                if not psegs and fr == 0 and to == source_end and source_end > 0:
                    original = db.execute(
                        "SELECT content_text FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1", (seg.video_id,),
                    ).fetchone()
                    if original and original["content_text"].strip():
                        psegs = [{"start": 0, "end": source_end, "text": original["content_text"]}]
                if not isfinite(fr) or not isfinite(to) or fr < 0 or to <= fr:
                    raise HTTPException(status_code=400, detail="选段起止时间无效")
                before_count = len(merged_segs)
                for s in psegs:
                    if s["end"] <= fr or s["start"] >= to:
                        continue
                    ns = max(s["start"], fr) - fr + offset
                    ne = min(s["end"], to) - fr + offset
                    merged_segs.append({"from": round(ns, 2), "to": round(ne, 2), "content": s["text"]})
                if len(merged_segs) == before_count:
                    raise HTTPException(status_code=400, detail="选段没有可合并的字幕")
                seg_dur = to - fr
                map_rows.append((order, fr, to, offset, pv["page_number"] if pv else None, pv["part_title"] if pv else None, seg.video_id))
                note_parts.append(f"P{pv['page_number'] if pv else '?'}")
                offset += seg_dur
            title = f"{prefix}.{idx:02d} {topic.title}".strip()
            note = f"本主题单元由原分P 合成：{'、'.join(note_parts)}（时间轴已按顺序累加重排）"
            synthetic_bvid = f"{payload.bvid}::m{stamp}{idx}"
            # #3：链接指向首个源分P（带 ?p=），点 B站链接能跳到对应分P
            first_page = map_rows[0][4] if map_rows else 1
            merged_url = f"https://www.bilibili.com/video/{payload.bvid}?p={first_page}"
            cur = db.execute(
                """
                INSERT INTO videos
                (bvid, page_number, part_title, source_type, parent_bvid, aid, cid, title, url,
                 creator_id, cover_url, description, category, tags, published_at, duration, has_subtitle, imported_by)
                VALUES (?, 1, ?, 'merged', ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (synthetic_bvid, topic.title, payload.bvid, title,
                 merged_url, base["creator_id"], base["cover_url"],
                 note, base["category"], base["tags"], base["published_at"], int(offset), user.get("id")),
            )
            merged_id = int(cur.lastrowid)
            content_text = "\n".join(s["content"] for s in merged_segs)
            db.execute(
                "INSERT INTO transcripts (video_id, source, language, content_text, segments_json, content_hash) VALUES (?, 'merged', 'zh-CN', ?, ?, ?)",
                (merged_id, content_text, json.dumps(merged_segs, ensure_ascii=False), transcript_content_hash(content_text)),
            )
            for (order, fr, to, off, pgn, ptitle, svid) in map_rows:
                db.execute(
                    "INSERT INTO video_merge_map (merged_video_id, source_video_id, order_index, src_from_sec, src_to_sec, time_offset_sec, source_page_number, source_part_title) VALUES (?,?,?,?,?,?,?,?)",
                    (merged_id, svid, order, fr, to, off, pgn, ptitle),
                )
            # 段落总结：每个源分P 的段落总结按它的偏移平移时间戳后拼接(#2)，
            # 否则段落里的时间点是各分P 本地的、跳不到合并后的字幕。
            # 7A：同时把结构化 content_json 也合并出来（时间戳同一条时间轴），
            # 不再退化成纯文本——下游/前端都能拿到结构。
            digest_blocks = [note]
            for (order, fr, to, off, pgn, ptitle, svid) in map_rows:
                qs = _latest_summary(svid, "quick")
                if qs and qs.get("content_markdown"):
                    shifted = _shift_summary_timestamps(
                        qs["content_markdown"], fr, to, off,
                        include_untimed=(fr == 0 and to >= source_ends[svid]),
                    )
                    if shifted:
                        head = f"## 原 P{pgn}（{_fmt_ts(off)} 起）" if pgn else ""
                        digest_blocks.append((head + "\n" + shifted).strip())
            merged_content_json = _merge_quick_structured(map_rows, synthetic_bvid, db, source_ends=source_ends)
            db.execute(
                "INSERT INTO summaries (video_id, summary_type, model_provider, model_name, prompt_version, content_markdown, content_json, created_by, is_official) VALUES (?, 'quick', 'merge', 'series-merge', 'v1', ?, ?, ?, 1)",
                (merged_id, "\n\n".join(digest_blocks), json.dumps(merged_content_json, ensure_ascii=False), user.get("id")),
            )
            created.append({"video_id": merged_id, "title": title, "duration": int(offset)})
        db.execute(
            """
            INSERT INTO bv_merge_state (bvid, decision, decided_by) VALUES (?, 'merged', ?)
            ON CONFLICT(bvid) DO UPDATE SET decision='merged', decided_by=excluded.decided_by, decided_at=CURRENT_TIMESTAMP
            WHERE bv_merge_state.decision = 'pending'
            """,
            (payload.bvid, user.get("id")),
        )
        # 合并的原始分P均保持私有。
        for p in all_parts:
            pgn = int(p["page_number"])
            disposition = "merged" if pgn in covered_pages else "discarded"
            db.execute(
                """
                INSERT INTO video_part_dispositions (bvid, page_number, disposition, decided_by)
                VALUES (?, ?, ?, ?)
                """,
                (payload.bvid, pgn, disposition, user.get("id")),
            )
    return {"bvid": payload.bvid, "created": created, "covered_pages": sorted(covered_pages),
            "uncovered_pages": uncovered, "unselected_action": payload.unselected_action}

# ── M11 关联性分析 ────────────────────────────────────────────



@router.post("/admin/videos/{video_key}/reset-sub-category")
def reset_video_sub_category(video_key: str) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    _require_admin()
    with get_db() as db:
        video = db.execute("SELECT id, sub_category, sub_category_status FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        previous = video.get("sub_category")
        previous_status = video.get("sub_category_status")
        db.execute(
            "UPDATE videos SET sub_category = NULL, sub_category_status = NULL, sub_category_status_reason = NULL WHERE id = ?",
            (video_id,),
        )
    return {
        "ok": True,
        "video_id": video_id,
        "previous_sub_category": previous,
        "previous_sub_category_status": previous_status,
    }
