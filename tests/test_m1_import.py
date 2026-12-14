"""M1 收录写入契约，所有内容、身份和数据目录均为合成。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest


BVID = "BV1M1Import1"
OTHER_BVID = "BV1M1Import2"
TRANSCRIPT = "这是合成字幕。\n用于测试原文收录。"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "server"))
    monkeypatch.setenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "true")
    monkeypatch.delenv("ADMIN_PHONE", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import shared
    from app.api.routes_video import upload
    from app.core import database
    from app.services import library, llm

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "m1.db")
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "library")
    database.init_db()

    async def reject_external(*args, **kwargs):
        pytest.fail("收录不应调用模型或为合成测试访问网络")

    monkeypatch.setattr(upload, "chat_completion", reject_external)
    monkeypatch.setattr(shared, "chat_completion", reject_external)
    monkeypatch.setattr(llm, "chat_completion", reject_external)
    monkeypatch.setattr(shared, "fetch_video_view", reject_external)
    with database.get_db() as db:
        for user_id in (101, 102):
            db.execute(
                "INSERT INTO users (id, username, email_verified) VALUES (?, ?, 1)",
                (user_id, f"fixture{user_id}"),
            )

    app = FastAPI()

    @app.middleware("http")
    async def local_test_identity(request, call_next):
        user_id = request.headers.get("X-Fixture-User")
        shared._set_request_user({"id": int(user_id)} if user_id else None)
        if request.headers.get("X-Fixture-Extension"):
            shared._current_request_extension_scopes.set(frozenset({"extension:write"}))
        return await call_next(request)

    app.include_router(upload.router, prefix="/api")
    return TestClient(app), database


def source(page=1, *, count=1, bvid=BVID, subtitle=TRANSCRIPT):
    metadata = {"title": "合成字幕", "owner": {"mid": 991, "name": "合成 UP"}}
    if count is not None:
        metadata["total_pages"] = count
        metadata["pages"] = [
            {"page": p, "cid": 120 + p, "part": f"测试P{p}", "duration": 120}
            for p in range(1, count + 1)
        ]
    return {
        "bvid": bvid,
        "page_number": page,
        "metadata": metadata,
        "subtitle_text": subtitle,
        "subtitle_segments": [{"start": 0, "end": 2, "text": "合成字幕"}] if subtitle.strip() else [],
    }


def test_exact_identity_and_anon_collection_without_models_or_credits(fixture):
    client, database = fixture
    for route in ("capture", "transcript"):
        path = f"/api/videos/{route}"
        assert client.post(path, json=source(subtitle="  ")).status_code == 400
        assert client.post(path, json=source(page=0)).status_code == 422
        assert client.post(path, json=source(page=2)).status_code == 400
        assert client.post(path, json={**source(), "url": f"https://www.bilibili.com/video/{BVID}?p=2"}).status_code == 400
        assert client.post(path, json={**source(), "url": f"https://www.bilibili.com/video/{OTHER_BVID}"}).status_code == 400
        assert client.post(path, json={**source(), "metadata": {**source()["metadata"], "cid": 122}}).status_code == 400
        for count in (2, None):
            assert client.post(path, json={**source(count=count), "page_number": None}).status_code == 400

    assert client.post("/api/videos/capture", json={
        **source(subtitle=""), "official_conclusion": {"summary": "合成概要"},
    }).status_code == 400
    for kind, bvid in (("capture", BVID), ("transcript", OTHER_BVID)):
        response = client.post(f"/api/videos/{kind}", json=source(bvid=bvid))
        assert response.status_code == 200, response.text
        assert response.json()["video_id"] is not None
        assert response.json()["import_status"] == "created"
        assert response.json()["llm_skipped"]

    supplementary = {**source(subtitle=""), "official_conclusion": {"summary": "合成概要"}}
    for identity in ({"bvid": OTHER_BVID}, {"page_number": 2}, {"cid": 122}):
        wrong = {**supplementary, "official_conclusion": {**supplementary["official_conclusion"], **identity}}
        assert client.post("/api/videos/capture", json=wrong).status_code == 400
    assert client.post("/api/videos/capture", json=supplementary).json()["official_summary_used"]
    assert client.post("/api/videos/capture", json=supplementary).json()["dedupe"]["quick_summary"]
    with database.get_db() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM videos").fetchone()["n"] == 2
        assert db.execute("SELECT COUNT(*) AS n FROM summaries").fetchone()["n"] == 1
        for table in ("jobs", "analyses", "ledger_entries", "ledger_holds", "credit_transactions"):
            assert db.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"] == 0


def test_private_before_second_part_and_distinct_importers(fixture):
    client, database = fixture
    p1 = source(count=2)
    p2 = source(page=2, count=2, subtitle="第二份独立原文")
    route = "/api/videos/capture"
    for body, owner in ((p1, 101), (p2, 102), (p1, 102)):
        reply = client.post(route, json=body, headers={"X-Fixture-User": str(owner)})
        assert reply.status_code == 200, reply.text
        assert reply.json()["merge_required"]
        assert reply.json()["import_status"] == "accepted"
        assert reply.json()["video_id"] is None
        assert reply.json()["transcript_preview"] == ""
        if body is p1:
            with database.get_db() as db:
                assert db.execute("SELECT decision FROM bv_merge_state WHERE bvid=?", (BVID,)).fetchone()["decision"] == "pending"
    conflict = client.post(route, json={**p1, "subtitle_text": "另一个版本"})
    assert conflict.status_code == 409
    assert "fields" not in conflict.json()["detail"]
    with database.get_db() as db:
        rows = db.execute(
            """SELECT v.page_number, v.imported_by, t.content_text FROM videos v
               JOIN transcripts t ON t.video_id=v.id WHERE v.bvid=? ORDER BY v.page_number""", (BVID,),
        ).fetchall()
        assert rows == [
            {"page_number": 1, "imported_by": 101, "content_text": TRANSCRIPT},
            {"page_number": 2, "imported_by": 102, "content_text": "第二份独立原文"},
        ]


def test_unknown_requires_source_confirmation_and_late_part_stays_private(fixture):
    client, database = fixture
    route = "/api/videos/capture"
    assert client.post(route, json=source(count=None)).json()["video_id"] is None
    assert client.post(route, json=source()).json()["video_id"] is not None
    with database.get_db() as db:
        assert not db.execute("SELECT 1 FROM bv_merge_state WHERE bvid=?", (BVID,)).fetchone()

    first = source(count=2, bvid=OTHER_BVID)
    assert client.post(route, json=first).json()["video_id"] is None
    assert client.post(route, json=source(count=3, bvid=OTHER_BVID)).json()["video_id"] is None
    with database.get_db() as db:
        assert db.execute("SELECT declared_page_count FROM bv_merge_state WHERE bvid=?", (OTHER_BVID,)).fetchone()["declared_page_count"] == 3
        db.execute("UPDATE bv_merge_state SET decision='declined', declared_page_count=NULL WHERE bvid=?", (OTHER_BVID,))
    late = source(page=2, count=3, bvid=OTHER_BVID)
    response = client.post(route, json=late)
    assert response.status_code == 200, response.text
    assert response.json()["video_id"] is None
    assert client.post(route, json=first).json()["video_id"] is not None
    with database.get_db() as db:
        assert db.execute(
            "SELECT page_number, disposition FROM video_part_dispositions WHERE bvid=?", (OTHER_BVID,),
        ).fetchall() == [{"page_number": 1, "disposition": "standalone"}]


def test_concurrent_retry_and_content_conflict_keep_original_rows(fixture):
    client, database = fixture
    route = "/api/videos/transcript"
    barrier = Barrier(8)
    request = source()

    def submit(_):
        barrier.wait(timeout=10)
        return client.post(route, json=request)

    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(submit, range(8)))
    assert [reply.status_code for reply in replies] == [200] * 8
    assert sorted(reply.json()["import_status"] for reply in replies) == ["created", *(["existing"] * 7)]
    video_id = replies[0].json()["video_id"]
    assert {reply.json()["video_id"] for reply in replies} == {video_id}
    with database.get_db() as db:
        db.execute("UPDATE videos SET transcript_check_reason='historical-check' WHERE id=?", (video_id,))
        before = db.execute("SELECT * FROM transcripts WHERE video_id=?", (video_id,)).fetchall()

    equivalent = {**request, "subtitle_text": " " + TRANSCRIPT.replace("\n", "\r\n") + "\n"}
    equivalent["subtitle_segments"] = [{"text": "合成字幕", "end": 2, "start": 0}]
    assert client.post(route, json=equivalent).json()["import_status"] == "existing"
    different = client.post(route, json={**request, "subtitle_text": "与原文不一致"})
    assert different.status_code == 409
    assert different.json()["detail"]["fields"] == ["subtitle"]
    with database.get_db() as db:
        from app.services.transcript_guard import transcript_content_hash

        assert db.execute("SELECT * FROM transcripts WHERE video_id=?", (video_id,)).fetchall() == before
        assert len(before) == 1
        assert before[0]["content_hash"] == transcript_content_hash(TRANSCRIPT)
        assert db.execute("SELECT transcript_check_reason FROM videos WHERE id=?", (video_id,)).fetchone()["transcript_check_reason"] == "historical-check"


def test_legacy_rows_survive_schema_upgrade_and_reuse(fixture):
    client, database = fixture
    route = "/api/videos/transcript"
    assert client.post(route, json=source()).status_code == 200
    with database.get_db() as db:
        triggers = db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name GLOB 'library_track_*'").fetchall()
        for row in triggers:
            db.execute(f"DROP TRIGGER {row['name']}")
        db.execute("DROP VIEW library_current")
        for table in ("library_index", "library_index_changes", "library_static_state", "library_transcript_search"):
            db.execute(f"DROP TABLE {table}")
        db.execute("ALTER TABLE transcripts DROP COLUMN content_hash")
        db.execute("ALTER TABLE bv_merge_state DROP COLUMN declared_page_count")
        original = db.execute("SELECT * FROM transcripts").fetchall()
    database.init_db()
    database.init_db()
    response = client.post(route, json=source())
    assert response.status_code == 200, response.text
    assert response.json()["import_status"] == "existing"
    with database.get_db() as db:
        assert db.execute("SELECT * FROM transcripts").fetchall() == [{**original[0], "content_hash": None}]
        assert db.execute("PRAGMA integrity_check").fetchone()["integrity_check"] == "ok"


def test_legacy_save_requires_user_and_never_reuses_other_users_task(fixture):
    client, database = fixture
    for route in ("save", "save-async"):
        assert client.post(f"/api/videos/{route}", json=source()).status_code == 401
        assert client.post(f"/api/videos/{route}", json=source(), headers={
            "X-Fixture-User": "101", "X-Fixture-Extension": "yes",
        }).status_code == 403
    path = "/api/videos/save-async"
    a = client.post(path, json=source(), headers={"X-Fixture-User": "101"})
    b = client.post(path, json=source(), headers={"X-Fixture-User": "102"})
    same = client.post(path, json=source(), headers={"X-Fixture-User": "101"})
    different = client.post(path, json=source(subtitle="另一个提交"), headers={"X-Fixture-User": "101"})
    assert [reply.status_code for reply in (a, b, same, different)] == [200] * 4
    assert a.json()["job_id"] == same.json()["job_id"] != b.json()["job_id"]
    assert a.json()["job_id"] != different.json()["job_id"]
    assert all("job_access_token" not in reply.json() for reply in (a, b, same, different))
    with database.get_db() as db:
        rows = db.execute("SELECT user_id, target_bvid FROM jobs ORDER BY user_id").fetchall()
        assert rows == [{"user_id": user_id, "target_bvid": f"{BVID}::p1"} for user_id in (101, 101, 102)]


def test_out_of_order_and_conflicting_concurrent_collection(fixture):
    client, database = fixture
    route = "/api/videos/capture"
    barrier = Barrier(2)
    page_two = source(page=2, count=3)

    def submit(text):
        barrier.wait(timeout=10)
        return client.post(route, json={**page_two, "subtitle_text": text})

    submissions = ["分 P 二原文甲", "分 P 二原文乙"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, submissions))
    assert sorted(reply.status_code for reply in responses) == [200, 409]
    winner = submissions[next(index for index, reply in enumerate(responses) if reply.status_code == 200)]
    assert client.post(route, json=source(count=3)).json()["video_id"] is None
    with database.get_db() as db:
        records = db.execute(
            """SELECT v.page_number, v.cid, t.content_text
               FROM videos v JOIN transcripts t ON v.id=t.video_id ORDER BY v.page_number"""
        ).fetchall()
        assert records == [
            {"page_number": 1, "cid": 121, "content_text": TRANSCRIPT},
            {"page_number": 2, "cid": 122, "content_text": winner},
        ]
        assert db.execute("SELECT declared_page_count FROM bv_merge_state").fetchone()["declared_page_count"] == 3


def test_retry_repairs_interrupted_transcript_export(fixture, monkeypatch):
    client, database = fixture
    from app.api.routes_video import upload

    exporter = upload.export_transcript_files

    def interrupted(video_id):
        raise OSError("合成导出中断")

    monkeypatch.setattr(upload, "export_transcript_files", interrupted)
    with pytest.raises(OSError, match="合成导出中断"):
        client.post("/api/videos/transcript", json=source())
    with database.get_db() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM transcripts").fetchone()["n"] == 1
    monkeypatch.setattr(upload, "export_transcript_files", exporter)
    response = client.post("/api/videos/transcript", json=source())
    assert response.status_code == 200, response.text
    assert response.json()["import_status"] == "existing"
    with database.get_db() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM transcripts").fetchone()["n"] == 1
        exports = db.execute("SELECT path FROM artifacts WHERE artifact_type='transcript'").fetchall()
        assert len(exports) == 3 and all(Path(row["path"]).is_file() for row in exports)
