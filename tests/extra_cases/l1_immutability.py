"""L1 隔离验收：重复导入只能幂等或补缺，不能原位覆盖。"""
from __future__ import annotations

import asyncio
import json
import uuid
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
import httpx

from app.core import database


ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])


def metadata(bvid: str, *, title: str = "原始标题", desc: str = "原始简介", owner_name: str = "原始作者") -> dict:
    return {
        "bvid": bvid,
        "title": title,
        "desc": desc,
        "aid": 1001,
        "cid": 2001,
        "pubdate": 1700000000,
        "duration": 120,
        "tags": ["知识"],
        "owner": {"mid": "owner-1", "name": owner_name, "face": "https://example.test/a.png"},
    }


def snapshot(db, video_id: int) -> dict:
    return {
        "video": db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone(),
        "creator": db.execute(
            "SELECT c.* FROM creators c JOIN videos v ON v.creator_id=c.id WHERE v.id=?", (video_id,)
        ).fetchone(),
        "transcripts": db.execute(
            "SELECT * FROM transcripts WHERE video_id=? ORDER BY id", (video_id,)
        ).fetchall(),
        "summaries": db.execute("SELECT * FROM summaries WHERE video_id=? ORDER BY id", (video_id,)).fetchall(),
        "analyses": db.execute("SELECT * FROM analyses WHERE video_id=? ORDER BY id", (video_id,)).fetchall(),
    }


def expect_conflict(fn, *args, **kwargs) -> list[str]:
    from app.services.library import VideoContentConflictError

    try:
        fn(*args, **kwargs)
    except VideoContentConflictError as exc:
        return exc.fields
    raise AssertionError("预期冲突，但调用成功")


async def http_post(app: FastAPI, path: str, payload: dict) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    db_path = REPORT_DIR / f"isolated-{uuid.uuid4().hex[:12]}.db"
    database.DB_PATH = db_path
    database.DATA_DIR = REPORT_DIR
    database.init_db()
    # 当前主线的 jobs 基表由兼容迁移补齐这些列；隔离库直接初始化时显式模拟该兼容状态。
    with database.get_db() as db:
        job_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)").fetchall()}
        if "payload_json" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN payload_json TEXT")
        if "access_token_hash" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN access_token_hash TEXT")
        if "attempts" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")

    from app.core.database import get_db
    from app.services import library
    from app.api.routes_video import upload

    outcomes: dict[str, object] = {"database": str(db_path), "cases": []}

    # 新视频；随后添加正式内容，保证冲突导入不会动到字幕以外的正式资产。
    initial_outcome: dict[str, object] = {}
    video_id = library.upsert_video(metadata("BV1L1NEW0001"), "原始字幕", [{"from": 0, "content": "原始字幕"}], outcome=initial_outcome)
    assert initial_outcome["status"] == "created"
    with get_db() as db:
        library.save_summary(video_id, "formal", "test", "v1", "既有标准化分析")
        library.save_analysis(video_id, "通用类型", "test", "v1", "既有类型化分析")
        before = snapshot(db, video_id)
    outcomes["cases"].append("新视频创建")

    # 已有且完全相同：所有数据库记录逐字段相同。
    exact_outcome: dict[str, object] = {}
    assert library.upsert_video(metadata("BV1L1NEW0001"), "原始字幕", [{"from": 0, "content": "原始字幕"}], outcome=exact_outcome) == video_id
    with get_db() as db:
        assert snapshot(db, video_id) == before
    assert exact_outcome["status"] == "existing"
    outcomes["cases"].append("已有完全相同幂等，视频/作者/字幕/正式产物字节不变")

    # 已有但不同：标题和字幕均拒绝，且事务回滚后没有任何副作用。
    changed = metadata("BV1L1NEW0001", title="试图覆盖的标题")
    fields = expect_conflict(library.upsert_video, changed, "被替换的字幕", [{"from": 0, "content": "被替换的字幕"}])
    assert {"title", "subtitle"}.issubset(fields)
    with get_db() as db:
        assert snapshot(db, video_id) == before
    outcomes["cases"].append("已有不同标题/字幕拒绝，所有既有记录不变")

    # 只补当前确实缺失的字段，不能带动其它字段重写。
    partial_id = library.upsert_video(metadata("BV1L1PART001", desc=""), "", [])
    with get_db() as db:
        db.execute("UPDATE videos SET description=NULL WHERE id=?", (partial_id,))
        partial_before = db.execute("SELECT * FROM videos WHERE id=?", (partial_id,)).fetchone()
    partial_outcome: dict[str, object] = {}
    library.upsert_video(metadata("BV1L1PART001", desc="补上的简介"), "", [], outcome=partial_outcome)
    with get_db() as db:
        partial_after = db.execute("SELECT * FROM videos WHERE id=?", (partial_id,)).fetchone()
    assert partial_after["description"] == "补上的简介"
    assert {key: partial_after[key] for key in partial_before if key != "description"} == {key: partial_before[key] for key in partial_before if key != "description"}
    assert partial_outcome["status"] == "supplemented"
    outcomes["cases"].append("部分缺失字段只追加缺项")

    # 旧空字幕行不可改写；新增字幕以新记录追加。已有非空字幕则不能替换。
    empty_id = library.upsert_video(metadata("BV1L1EMPTY01"), "", [])
    with get_db() as db:
        db.execute("INSERT INTO transcripts (video_id, source, language, content_text, segments_json) VALUES (?, 'legacy', 'zh-CN', '', '[]')", (empty_id,))
        empty_before = snapshot(db, empty_id)
    empty_outcome: dict[str, object] = {}
    library.upsert_video(metadata("BV1L1EMPTY01"), "补充字幕", [{"from": 0, "content": "补充字幕"}], outcome=empty_outcome)
    with get_db() as db:
        empty_after = snapshot(db, empty_id)
    assert empty_after["transcripts"][0] == empty_before["transcripts"][0]
    assert len(empty_after["transcripts"]) == 2 and empty_after["transcripts"][1]["content_text"] == "补充字幕"
    assert empty_outcome["status"] == "supplemented"
    nonempty_fields = expect_conflict(library.upsert_video, metadata("BV1L1EMPTY01"), "另一份字幕", [])
    assert "subtitle" in nonempty_fields
    outcomes["cases"].append("已有空字幕追加；已有非空字幕拒绝覆盖")

    # HTTP 入口：真实 ASGI 请求得到可处理的 409，且无须依赖前端按钮。
    app = FastAPI()
    app.include_router(upload.router)
    response = asyncio.run(http_post(app, "/videos/transcript", {
        "bvid": "BV1L1NEW0001", "page_number": 1, "metadata": metadata("BV1L1NEW0001", title="HTTP覆盖标题"),
        "subtitle_text": "HTTP覆盖字幕", "subtitle_segments": [],
    }))
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "existing_video_content_conflict" and {"title", "subtitle"}.issubset(detail["fields"])
    with get_db() as db:
        assert snapshot(db, video_id) == before
    outcomes["cases"].append("HTTP /videos/transcript 冲突返回 409，正式内容不变")

    # M1 接线回归：匿名可以直收字幕，但老异步入口不能入队。
    async_response = asyncio.run(http_post(app, "/videos/save-async", {
        "bvid": "BV1L1ASYNC01", "metadata": metadata("BV1L1ASYNC01"),
        "subtitle_text": "异步新字幕", "subtitle_segments": [],
    }))
    assert async_response.status_code in (401, 403), async_response.text
    outcomes["cases"].append("匿名 save-async 拒绝入队")

    # 异步 worker 的最终写入处也走同一道服务闸门；即使请求已入队，仍不能覆盖。
    worker_payload = {
        "bvid": "BV1L1NEW0001",
        "page_number": 1,
        "metadata": metadata("BV1L1NEW0001", title="Worker覆盖标题"),
        "subtitle_text": "Worker覆盖字幕",
        "subtitle_segments": [],
    }
    try:
        asyncio.run(upload._job_save_video("l1-worker-test", {"payload": worker_payload}))
    except HTTPException as exc:
        assert exc.status_code == 409
        assert exc.detail["code"] == "existing_video_content_conflict"
    else:
        raise AssertionError("异步 worker 未拒绝覆盖")
    with get_db() as db:
        assert snapshot(db, video_id) == before
    outcomes["cases"].append("save_video worker 最终写入拒绝覆盖")

    expected = [
        "新视频创建", "已有完全相同幂等，视频/作者/字幕/正式产物字节不变", "已有不同标题/字幕拒绝，所有既有记录不变",
        "部分缺失字段只追加缺项", "已有空字幕追加；已有非空字幕拒绝覆盖",
        "HTTP /videos/transcript 冲突返回 409，正式内容不变", "匿名 save-async 拒绝入队", "save_video worker 最终写入拒绝覆盖",
    ]
    assert outcomes["cases"] == expected
    (REPORT_DIR / "expected_cases.txt").write_text("\n".join(expected) + "\n", encoding="utf-8")
    (REPORT_DIR / "failed_cases.txt").write_text("", encoding="utf-8")
    (REPORT_DIR / "result.json").write_text(json.dumps(outcomes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, **outcomes}, ensure_ascii=False))


if __name__ == "__main__":
    main()
