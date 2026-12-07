"""M1 阅读与归宿契约，真实路由配合隔离 SQLite。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def test_m1_reading_and_multipart_decision(tmp_path):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "BLIH_DATA_DIR": str(tmp_path / "data"),
        "BLIH_TRUSTED_PROXY_PROOF": "m1-test-proxy-proof",
        "BLIH_PUBLIC_ACCOUNTS_ENABLED": "false",
        "PYTHONPATH": str(ROOT / "server"),
    }
    result = subprocess.run(
        [sys.executable, "-B", __file__], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def check_http():
    from fastapi.testclient import TestClient
    from app.main import app, create_app
    from app.core.database import get_db
    from app.services.extension_authorizations import create_authorization
    from app.services.transcript_guard import transcript_content_hash

    admin_password = "m1-only-validation"
    salt = b"m1-test-salt"
    digest = hashlib.pbkdf2_hmac("sha256", admin_password.encode(), salt, 100000)
    with get_db() as db:
        for user_id, role in [(1, "admin"), (2, "user"), (3, "user")]:
            db.execute(
                "INSERT INTO users(id,email,username,password_hash,role,credits,banned,email_verified) VALUES(?,?,?,?,?,0,0,1)",
                (user_id, f"{user_id}@example.test", f"m1_{user_id}", f"{salt.hex()}:{digest.hex()}", role),
            )
        db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('m1-test',1,'stable-private-ip',1)")
        creator = db.execute("INSERT INTO creators(mid,name) VALUES('99','私有测试UP')").lastrowid
    proxy = {"X-BLIH-Proxy-Proof": "m1-test-proxy-proof", "X-BLIH-Verified-Source": "m1-test"}
    client = TestClient(app)
    login = client.post("/api/admin/session/login", json={"identifier": "1@example.test", "password": admin_password}, headers=proxy)
    assert login.status_code == 200, login.text
    admin = {**proxy, "Authorization": "Bearer " + login.json()["token"]}
    anonymous = {}
    multi, other, merged, single = "BV1234567890", "BV1234567891", "BV1234567892", "BV1234567893"

    def seed_part(bvid, page, owner):
        part_text = f"私有测试数据{bvid}P{page}"
        with get_db() as db:
            video_id = db.execute(
                "INSERT INTO videos(bvid,page_number,title,url,creator_id,imported_by) VALUES(?,?,?,?,?,?)",
                (bvid, page, part_text, "https://example.invalid", creator, owner),
            ).lastrowid
            db.execute("INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)",
                       (video_id, part_text, json.dumps([{"from": 0, "to": 10, "content": part_text}])))
            db.execute(
                "INSERT INTO summaries(video_id,summary_type,content_markdown,content_json,is_official) VALUES (?,'quick',?,?,1)",
                (video_id, part_text, json.dumps({"has_conclusion": True, "summary": part_text})),
            )
        return video_id, transcript_content_hash(part_text)

    def detail(bvid, page=None, headers=anonymous, fingerprint=None):
        params = {}
        if page is not None:
            params["p"] = page
        if fingerprint is not None:
            params["content_fingerprint"] = fingerprint
        return client.get(f"/api/videos/by-bvid/{bvid}/detail", params=params, headers=headers)

    def status(bvid, page, headers=anonymous):
        return client.get(f"/api/videos/by-bvid/{bvid}/status", params={"p": page}, headers=headers)

    def parts(bvid, headers=anonymous):
        return client.get("/api/videos/parts-status", params={"bvid": bvid}, headers=headers).json()

    def decline(bvid, headers=anonymous):
        return client.post("/api/merge/decline", json={"bvid": bvid}, headers=headers)

    with get_db() as db:
        db.execute("INSERT INTO bv_merge_state(bvid, declared_page_count) VALUES (?,2)", (multi,))
    first, first_hash = seed_part(multi, 1, 2)
    assert status(multi, 1).status_code == 404
    assert status(multi, 1, admin).json()["content_fingerprint"] == first_hash
    assert decline(multi, admin).status_code == 409
    assert client.get("/api/videos", params={"include_parts": True, "q": "私有", "deep_search": True}).json() == []
    assert all(item["video_count"] == 0 for item in client.get("/api/dashboard").json()["video_types"])
    assert client.get("/api/creators").json() == []
    assert client.get(f"/api/creators/{creator}/home").json()["groups"] == []
    assert client.get(f"/api/videos/{first}").status_code == 404
    assert client.get(f"/api/knowledge/videos/{first}/classification").status_code == 404
    assert client.get("/api/bilibili/conclusion", params={"bvid": multi, "p": 1, "cache_only": True}).json()["source"] == "cache-miss"
    second, second_hash = seed_part(multi, 2, 3)
    seed_part(other, 1, 2)
    seed_part(other, 2, 2)

    async def resolve_test_user(request):
        user_id = request.headers.get("x-m1-test-viewer")
        return {"id": int(user_id)} if user_id else None

    with patch.dict(os.environ, {"BLIH_PUBLIC_ACCOUNTS_ENABLED": "true"}), \
         patch("app.services.mature_auth.initialise"), \
         patch("app.services.mature_auth.configured", return_value=False) as configured, \
         patch("app.services.mature_auth.resolve_user", new=resolve_test_user):
        original_client = client
        client = TestClient(create_app())
        configured.return_value = True
        owner = {"X-M1-Test-Viewer": "2"}
        outsider = {"X-M1-Test-Viewer": "3"}
        assert detail(multi, 1, owner).json()["video"]["id"] == first
        assert detail(multi, 2, owner).status_code == 404
        assert detail(multi, 1, outsider).status_code == 404
        assert detail(multi, 2, outsider).json()["video"]["id"] == second
        assert set(parts(multi, owner)) == {"1"}
        assert decline(multi, owner).status_code == 403
        assert decline(other, outsider).status_code == 403
        assert decline(other, owner).status_code == 200

        limited = create_authorization(2, "m1-test")["token"]
        response = client.post("/api/merge/decline", json={"bvid": multi},
                               headers={**proxy, "Authorization": "Bearer " + limited})
        assert response.status_code == 403
        assert detail(multi, 1, {"Authorization": "Bearer " + limited}).status_code == 404

    client = original_client
    assert decline(multi).status_code == 403
    assert decline(multi, admin).status_code == 200
    assert set(parts(multi)) == {"1", "2"}
    assert detail(multi).status_code == 404
    assert detail(multi, 1, fingerprint=second_hash).status_code == 404
    assert detail(multi, 2, fingerprint=second_hash).json()["video"]["id"] == second
    assert status(multi, 0).status_code == 422
    assert client.get(f"/api/videos/{multi}::p2").json()["video"]["id"] == second
    exists = client.post("/api/videos/exists", json={
        "bvids": [multi, "BV0000000000"],
        "parts": [{"bvid": multi, "page_number": 1, "content_fingerprint": second_hash},
                  {"bvid": multi, "page_number": 2, "content_fingerprint": second_hash}],
    })
    assert exists.json() == {multi: False, "BV0000000000": False, f"{multi}:1": False, f"{multi}:2": True}
    single_id, _ = seed_part(single, 1, None)
    assert detail(single).json()["video"]["id"] == single_id

    first, _ = seed_part(merged, 1, 2)
    second, _ = seed_part(merged, 2, None)
    third, _ = seed_part(merged, 3, None)
    path = "/api/merge/commit"
    topics = [{"title": "两段主题", "segments": [{"video_id": first}, {"video_id": second}]}]
    payload = {"bvid": merged, "topics": topics, "unselected_action": "discard"}
    assert client.post(path, headers=admin, json={"bvid": merged, "topics": topics}).status_code == 400
    invalid_topics = topics + [{"title": "无字幕", "segments": [{"video_id": first, "from_sec": 20, "to_sec": 30}]}]
    rollback = client.post(path, headers=admin, json={**payload, "topics": invalid_topics})
    assert rollback.status_code == 400, rollback.text
    with get_db() as db:
        assert not db.execute("SELECT 1 FROM videos WHERE parent_bvid=?", (merged,)).fetchone()
        assert not db.execute("SELECT 1 FROM video_part_dispositions WHERE bvid=?", (merged,)).fetchone()

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(lambda _: client.post(path, headers=admin, json=payload), range(2)))
    assert sorted(r.status_code for r in outcomes) == [200, 409], [r.text for r in outcomes]
    assert decline(merged, admin).status_code == 409
    created = next(r for r in outcomes if r.status_code == 200).json()["created"][0]["video_id"]
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM videos WHERE parent_bvid=?", (merged,)).fetchone()["n"] == 1
        assert [p["disposition"] for p in db.execute(
            "SELECT disposition FROM video_part_dispositions WHERE bvid=? ORDER BY page_number", (merged,)
        )] == ["merged", "merged", "discarded"]
    for private_id in (first, second, third):
        assert client.get(f"/api/videos/{private_id}").status_code == 404
    assert parts(merged) == {}
    composite = client.get(f"/api/videos/{created}").json()
    assert composite["video"]["content_fingerprint"]
    assert len(composite["merge_map"]) == 2


    from app.services.library import upsert_video

    def import_late(bvid, page, total):
        text = f"新到的分P {page}"
        return upsert_video(
            {"bvid": bvid, "page_number": page, "total_pages": total,
             "owner": {"mid": "99"}, "page_duration": 10},
            text, [{"from": 0, "to": 10, "content": text}], imported_by=3,
        )

    # 已合并的旧归宿与合成内容持续有效，新到分P可单独确认不合并。
    fourth = import_late(merged, 4, 4)
    assert detail(merged, 4).status_code == 404
    assert decline(merged, admin).json()["standalone_parts"] == 1
    assert detail(merged, 4).json()["video"]["id"] == fourth
    assert client.get(f"/api/videos/{created}").json()["video"]["content_fingerprint"] == composite["video"]["content_fingerprint"]
    assert detail(merged, 1).status_code == 404

    # 历史独立组无逐项记录，也要保留旧两分P的公开状态。
    legacy = "BV1234567894"
    legacy_first, _ = seed_part(legacy, 1, None)
    legacy_second, _ = seed_part(legacy, 2, None)
    with get_db() as db:
        db.execute("INSERT INTO bv_merge_state(bvid, decision) VALUES (?, 'declined')", (legacy,))
    late_fourth = import_late(legacy, 4, 4)
    import_late(legacy, 5, 5)
    assert set(parts(legacy)) == {"1", "2"}
    # P3 缺失，P5 不能代替它。
    assert decline(legacy, admin).status_code == 409
    late_third = import_late(legacy, 3, 5)
    edited = {"bvid": legacy, "topics": [{"title": "裁切与整段组合", "segments": [
        {"video_id": late_third, "to_sec": 5}, {"video_id": late_fourth},
    ]}], "unselected_action": "discard"}
    with get_db() as db:
        quick = {"summary": "私有总览", "outline": [{"title": "分段", "part_outline": [
            {"timestamp": 1, "content": "保留片段"},
            {"timestamp": 8, "content": "私有片段"},
        ]}]}
        db.execute(
            "INSERT INTO summaries(video_id,summary_type,content_markdown,content_json,is_official) VALUES (?,'quick',?,?,1)",
            (late_third, "私有总览\n[00:01] 保留片段\n[00:08] 私有片段", json.dumps(quick)),
        )
    assert client.post(path, headers=admin, json={**edited, "topics": [
        {"title": "尝试动旧决定", "segments": [{"video_id": legacy_first}, {"video_id": late_third}]},
    ]}).status_code == 400
    response = client.post(path, headers=admin, json=edited)
    assert response.status_code == 200, response.text
    new_unit = response.json()["created"][0]["video_id"]
    public_result = client.get(f"/api/videos/{new_unit}").json()
    output = json.dumps(public_result, ensure_ascii=False)
    assert "保留片段" in output
    assert "私有总览" not in output and "私有片段" not in output
    assert detail(legacy, 1).json()["video"]["id"] == legacy_first
    assert detail(legacy, 2).json()["video"]["id"] == legacy_second
    assert set(parts(legacy)) == {"1", "2"}


if __name__ == "__main__":
    check_http()
