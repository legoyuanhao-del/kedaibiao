import hashlib
import json
import sys

import pytest

from scripts import reading_board_rollout as rollout
from app.core import database
from app.services.paragraph_summary import get_paragraph_summary_bundle
from app.services.reading_guide import formal_payload
from app.services.transcript_guard import transcript_content_hash


SOURCE = ["第一次讨论强调了原来的约定", "末尾回顾最后决定保留原样"]
SEGMENTS = [
    {"start": time, "end": time + 5, "text": text}
    for time, text in zip((0.86, 220.17), SOURCE)
]
CHAPTERS = [{"title": "回到约定", "ref": 1, "items": [{"ref": 2, "content": "保留原样"}]}]
OLD = "旧版全文"


@pytest.fixture
def fixture_db(tmp_path, monkeypatch):
    path = tmp_path / "isolated.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    database.init_db()
    db = rollout.connect_db(path, readonly=False)
    try:
        yield db, tmp_path
    finally:
        db.close()


def seed(db, *, bvid="BV0000000902", summary=True, quick=None):
    with rollout.transaction(db, write=True):
        vid = db.execute(
            "INSERT INTO videos(bvid,title,url) VALUES (?,?,?)",
            (bvid, "合成旧稿", "https://example.org"),
        ).lastrowid
        text = "\n".join(SOURCE)
        db.execute("INSERT INTO transcripts(video_id,content_text,segments_json,content_hash) VALUES(?,?,?,?)",
                   (vid, text, json.dumps(SEGMENTS), transcript_content_hash(text)))
        if summary:
            db.execute("INSERT INTO summaries(video_id,summary_type,content_markdown,is_official) VALUES(?,'formal',?,1)",
                       (vid, OLD))
        if quick is not None:
            db.execute("""INSERT INTO summaries(video_id,summary_type,model_provider,content_markdown,content_json,is_official)
                         VALUES(?,'quick','bilibili-official','既有总体摘要',?,1)""", (vid, json.dumps(quick)))
        db.execute("""INSERT INTO analyses
                      (video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status)
                      VALUES(?,'通用类型','typed-writing:general','既有专题','{"components":[]}',1,'current')""", (vid,))
        rollout.library_index.refresh_changes(db)
    return vid


def candidate(db, vid, chapters=CHAPTERS):
    with rollout.transaction(db):
        baseline = rollout.read_baseline(db, vid)
    formal = formal_payload({
        "theme": "约定与调整", "logic": "先列约定，再看调整",
        "board": [{"title": "保留约定", "lines": ["比较变化后保留原样"], "refs": [1]}],
        "timeline": [{"label": "回看最后决定", "ref": 2}],
        "claims": [{"claim": "最后保留原样", "section": 1}],
    }, SOURCE)
    return rollout.seal_candidate({
        "video_id": vid, "guard": baseline["guard"], "formal_payload": formal, "chapters": chapters,
    })


def test_apply_verify_retry_and_rollback_keep_formal_id(fixture_db):
    db, folder = fixture_db
    vid = seed(db, quick={})
    new = candidate(db, vid)
    backup = folder / "entry.json"
    with rollout.transaction(db):
        before = rollout._protected_state(db, vid)
        tables = db.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall()
        old_quick = get_paragraph_summary_bundle(vid, db=db)["overview"]
    receipt = rollout.apply_candidate(db, new, backup, "bundle")
    assert receipt["status"] == "applied"
    assert receipt["formal_id"] == new["guard"]["formal_id"]
    assert rollout.verify_candidate(db, new, backup, "bundle")["status"] == "verified"
    assert rollout.apply_candidate(db, new, backup, "bundle")["status"] == "already_applied"
    with rollout.transaction(db):
        assert rollout._protected_state(db, vid) == before
        assert db.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall() == tables
        assert rollout._snapshot(db, vid)[0]["content_markdown"] == new["formal_payload"]["content_markdown"]
        bundle = get_paragraph_summary_bundle(vid, db=db)
        assert bundle["overview"] == old_quick
        assert bundle["outline_summary"]["id"] == receipt["paragraph_id"]
        assert bundle["outline"][0]["timestamp"] == 0.86
        assert bundle["outline"][0]["part_outline"][0]["timestamp"] == 220.17
    assert json.loads(backup.read_text())["formal_before"]["content_markdown"] == OLD
    assert backup.stat().st_mode & 0o777 == 0o600
    assert rollout.rollback_candidate(db, new, backup, "bundle")["status"] == "rolled_back"
    assert rollout.rollback_candidate(db, new, backup, "bundle")["status"] == "already_rolled_back"
    assert rollout.verify_candidate(db, new, backup, "bundle")["status"] == "rolled_back"
    with rollout.transaction(db):
        assert rollout._snapshot(db, vid)[0]["content_markdown"] == OLD
        assert rollout._protected_state(db, vid) == before
        assert not get_paragraph_summary_bundle(vid, db=db)["has_outline"]
        assert db.execute("SELECT publication_status FROM summaries WHERE id=?",
                          (receipt["paragraph_id"],)).fetchone()["publication_status"] == "withdrawn"


def test_conflicts_keep_different_subtitles_hidden_assets_and_newer_edits(fixture_db):
    db, folder = fixture_db
    vid = seed(db)
    new = candidate(db, vid)
    path = folder / "entry.json"
    db.execute("UPDATE transcripts SET segments_json='[]' WHERE video_id=?", (vid,))
    with pytest.raises(rollout.Conflict, match="original_summary_or_source_changed"):
        rollout.apply_candidate(db, new, path, "bundle")
    assert not path.exists()
    db.execute("UPDATE transcripts SET segments_json=? WHERE video_id=?", (json.dumps(SEGMENTS), vid))
    db.execute("UPDATE videos SET sub_category='非知识类',sub_category_status='not_recommended' WHERE id=?", (vid,))
    with pytest.raises(rollout.Conflict, match="not_public_readable"):
        rollout.read_baseline(db, vid)
    db.execute("UPDATE videos SET sub_category=NULL,sub_category_status=NULL WHERE id=?", (vid,))
    receipt = rollout.apply_candidate(db, new, path, "bundle")
    db.execute("UPDATE summaries SET content_markdown='稍后人工修改' WHERE id=?", (receipt["formal_id"],))
    with pytest.raises(rollout.Conflict, match="later_summary_changes_preserved"):
        rollout.rollback_candidate(db, new, path, "bundle")
    assert rollout._snapshot(db, vid)[0]["content_markdown"] == "稍后人工修改"


def test_existing_chapter_is_selected_and_seal_rejects_tampering(fixture_db):
    db, folder = fixture_db
    vid = seed(db, quick={"outline": [{"title": "官方章节", "timestamp": 0, "part_outline": [
        {"timestamp": 220, "content": "旧版段落"},
    ]}]})
    assert rollout.read_baseline(db, vid)["chapters"][0]["items"][0]["ref"] == 2
    with pytest.raises(rollout.Conflict, match="existing_paragraph_outline"):
        rollout.apply_candidate(db, candidate(db, vid), folder / "conflict.json", "bundle")
    new = candidate(db, vid, chapters=None)
    receipt = rollout.apply_candidate(db, new, folder / "entry.json", "bundle")
    assert receipt["paragraph_id"] is None
    assert get_paragraph_summary_bundle(vid, db=db)["outline_source"] == "bilibili"
    raw = {key: value for key, value in new.items() if key != "sha256"}
    path = folder / "sealed.json"
    rollout._atomic_json(path, rollout.seal_bundle("fixture", [raw]))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert rollout._load_bundle(path, digest)["candidates"] == [new]
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(rollout.Conflict, match="bundle_sha256_mismatch"):
        rollout._load_bundle(path, digest)


def test_interrupted_apply_and_receipt_are_recoverable(fixture_db, monkeypatch):
    db, folder = fixture_db
    vid = seed(db)
    new = candidate(db, vid)
    path = folder / "entry.json"
    write = rollout._write_summaries

    def fail_after_write(*args):
        write(*args)
        raise OSError("simulate interruption")

    with monkeypatch.context() as patch:
        patch.setattr(rollout, "_write_summaries", fail_after_write)
        with pytest.raises(OSError):
            rollout.apply_candidate(db, new, path, "bundle")
    assert rollout.verify_candidate(db, new, path, "bundle")["status"] == "not_applied"
    assert db.execute("SELECT count(*) AS n FROM summaries WHERE video_id=?", (vid,)).fetchone()["n"] == 1

    atomic = rollout._atomic_json

    def fail_after_commit(target, state):
        if state.get("state") == "applied":
            raise OSError("simulate interruption")
        atomic(target, state)

    with monkeypatch.context() as patch:
        patch.setattr(rollout, "_atomic_json", fail_after_commit)
        with pytest.raises(OSError):
            rollout.apply_candidate(db, new, path, "bundle")
    assert rollout.verify_candidate(db, new, path, "bundle")["status"] == "verified"
    assert rollout.apply_candidate(db, new, path, "bundle")["status"] == "already_applied"
    assert db.execute("SELECT count(*) AS n FROM summaries WHERE video_id=?", (vid,)).fetchone()["n"] == 2

    def fail_after_rollback(target, state):
        if state.get("state") == "rolled_back":
            raise OSError("simulate interruption")
        atomic(target, state)

    with monkeypatch.context() as patch:
        patch.setattr(rollout, "_atomic_json", fail_after_rollback)
        with pytest.raises(OSError):
            rollout.rollback_candidate(db, new, path, "bundle")
    assert rollout.verify_candidate(db, new, path, "bundle")["status"] == "rolled_back"
    assert rollout.rollback_candidate(db, new, path, "bundle")["status"] == "rolled_back"


def test_crossed_chapter_references_are_rejected_even_when_in_range(fixture_db):
    db, folder = fixture_db
    vid = seed(db)
    chapters = CHAPTERS + [{"title": "越章", "ref": 1, "items": [{"ref": 2, "content": "后续字幕"}]}]
    with pytest.raises(rollout.Conflict, match="invalid_chapter_order"):
        rollout.apply_candidate(db, candidate(db, vid, chapters), folder / "entry.json", "bundle")
    assert not (folder / "entry.json").exists()
    assert rollout._snapshot(db, vid)[0]["content_markdown"] == OLD


def test_cli_rolls_back_batch_on_final_article_conflict(fixture_db, monkeypatch, capsys):
    db, folder = fixture_db
    good = seed(db)
    stale = seed(db, bvid="BV0000000903")
    candidates = [candidate(db, vid) for vid in (good, stale)]
    db.execute("UPDATE summaries SET content_json='{}' WHERE video_id=?", (stale,))
    raw = folder / "candidates.json"
    raw.write_text(json.dumps([{k: v for k, v in entry.items() if k != "sha256"} for entry in candidates]))
    bundle = folder / "sealed.json"
    monkeypatch.setattr(sys, "argv", ["rollout", "seal", "--batch", "fixture", "--candidates", str(raw),
                                     "--output", str(bundle)])
    assert rollout.main() == 0
    sha = json.loads(capsys.readouterr().out)["bundle_sha256"]
    arguments = ["--db", str(folder / "isolated.db"), "--bundle", str(bundle), "--sha256", sha,
                 "--backup-dir", str(folder / "external")]
    def cli(command, code, counts):
        monkeypatch.setattr(sys, "argv", ["rollout", command, *arguments])
        assert rollout.main() == code
        assert json.loads(capsys.readouterr().out)["counts"] == counts

    cli("preflight", 1, {"ready": 1, "conflict": 1})
    cli("apply", 1, {"batch_aborted": 1, "conflict": 1})
    cli("verify", 1, {"not_applied": 2})
    assert rollout._snapshot(db, good)[0]["content_markdown"] == OLD
    assert rollout._snapshot(db, stale)[0]["content_json"] == "{}"
    assert db.execute("SELECT count(*) AS n FROM summaries").fetchone()["n"] == 2

    db.execute("UPDATE summaries SET content_json=NULL WHERE video_id=?", (stale,))
    cli("apply", 0, {"applied": 2})
    cli("apply", 0, {"already_applied": 2})
    cli("verify", 0, {"verified": 2})
    db.execute("UPDATE summaries SET content_markdown='之后人工改稿' WHERE video_id=? AND summary_type='formal'",
               (stale,))
    cli("rollback", 1, {"batch_aborted": 1, "conflict": 1})
    assert rollout._snapshot(db, good)[0]["content_markdown"] == candidates[0]["formal_payload"]["content_markdown"]
    assert rollout._snapshot(db, stale)[0]["content_markdown"] == "之后人工改稿"


def test_missing_chapters_unknown_fields_and_motion_lease(fixture_db):
    db, folder = fixture_db
    vid = seed(db)
    new = candidate(db, vid, chapters=None)
    with pytest.raises(rollout.Conflict, match="missing_chapter_candidate"):
        rollout.apply_candidate(db, new, folder / "no-chapters.json", "bundle")
    manual = {key: value for key, value in new.items() if key != "sha256"}
    with pytest.raises(rollout.Conflict, match="invalid_candidate_fields"):
        rollout.seal_candidate({**manual, "analysis": "禁止从此入口写专题"})
    with pytest.raises(rollout.Conflict, match="not_public_readable"):
        rollout.read_baseline(db, 999999)

    new = candidate(db, vid)
    db.execute("""INSERT INTO motion_agents(id,name,token_hash,enabled,expires_at,created_by,created_at)
                  VALUES('agent','fixture','fixed',1,99999999999,1,0)""")
    db.execute(
        """INSERT INTO motion_tasks (id,video_id,bvid,page_number,agent_id,mode,input_json,input_sha256,binding_json,
             status,lease_expires_at,available_at,create_key,request_hash,created_by,created_at,updated_at)
           VALUES ('fixture',?,'BV0000000902',1,'agent','manual','{}','immutable-hash','{}','producing',99999999999,
                   0,'fixture','fixture',1,0,0)""", (vid,),
    )
    backup = folder / "entry.json"
    with pytest.raises(rollout.Conflict, match="active_motion_task"):
        rollout.apply_candidate(db, new, backup, "bundle")
    db.execute("UPDATE motion_tasks SET lease_expires_at=1 WHERE id='fixture'")
    before = db.execute("SELECT * FROM motion_tasks").fetchall()
    assert rollout.apply_candidate(db, new, backup, "bundle")["status"] == "applied"
    assert db.execute("SELECT * FROM motion_tasks").fetchall() == before


def test_frozen_manifest_rechecks_last_article_before_first_write(fixture_db, monkeypatch, capsys):
    db, folder = fixture_db
    ids = [seed(db), seed(db, bvid="BV0000000903")]
    candidates = [candidate(db, vid) for vid in ids]
    package = folder / "sealed.json"
    bundle = {"schema": rollout.SCHEMA, "batch_id": "fixture", "candidates": candidates}
    rollout._atomic_json(package, bundle)
    package_sha = hashlib.sha256(package.read_bytes()).hexdigest()
    manifest = {"batch_id": "fixture", "bundle": {"sha256": package_sha, "bytes": package.stat().st_size}, "videos": []}
    for vid, entry in zip(ids, candidates):
        baseline = rollout.read_baseline(db, vid, include_protected=True)
        manifest["videos"].append({
            "id": vid, "bvid": baseline["bvid"], "page": baseline["page_number"],
            "formal_id": baseline["formal_id"], "guard": baseline["guard"],
            "protected": baseline["protected"], "segments_sha256": rollout.digest(baseline["segments"]),
            "candidate_sha256": entry["sha256"], "adds_paragraph": True,
        })
    path = folder / "manifest.json"
    rollout._atomic_json(path, manifest)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    args = ["--db", str(folder / "isolated.db"), "--bundle", str(package), "--sha256", package_sha,
            "--backup-dir", str(folder / "external")]
    manifest_args = ["--manifest", str(path), "--manifest-sha256", sha]

    def cli(action, code, *, frozen=True):
        monkeypatch.setattr(sys, "argv", ["rollout", action, *args, *(manifest_args if frozen else [])])
        assert rollout.main() == code
        return json.loads(capsys.readouterr().out)

    assert cli("preflight", 0)["counts"] == {"ready": 2}
    db.execute("UPDATE analyses SET content_markdown='正在人工复核的专题' WHERE video_id=?", (ids[-1],))
    assert rollout.read_baseline(db, ids[-1])["guard"] == candidates[-1]["guard"]
    assert cli("preflight", 1)["videos"][-1]["reason"] == "manifest_protected_changed:analyses"

    def forbid_write(*_args):
        pytest.fail("发现清单冲突前写入了首篇")

    with monkeypatch.context() as patch:
        patch.setattr(rollout, "_write_summaries", forbid_write)
        patch.setattr(rollout, "_save_backup", forbid_write)
        rejected = cli("apply", 1)
    assert rejected["counts"] == {"batch_aborted": 1, "conflict": 1}
    assert rejected["videos"][-1]["reason"] == "manifest_protected_changed:analyses"
    assert all(rollout._snapshot(db, vid)[0]["content_markdown"] == OLD for vid in ids)
    assert not list((folder / "external").rglob("*.json"))

    db.execute("UPDATE analyses SET content_markdown='既有专题' WHERE video_id=?", (ids[-1],))
    assert cli("apply", 0)["counts"] == {"applied": 2}
    assert cli("apply", 0)["counts"] == {"already_applied": 2}
    assert cli("verify", 0, frozen=False)["counts"] == {"verified": 2}
    assert cli("rollback", 0, frozen=False)["counts"] == {"rolled_back": 2}

    cases = [
        (lambda m: m.update(batch_id="other"), "manifest_batch_mismatch"),
        (lambda m: m["bundle"].update(sha256="0" * 64), "manifest_bundle_mismatch"),
        (lambda m: m["videos"].reverse(), "manifest_video_list_mismatch"),
        (lambda m: m["videos"][0].update(candidate_sha256="0" * 64), "manifest_candidate_mismatch"),
        (lambda m: m["videos"][0]["protected"].pop("analyses"), "invalid_manifest_protected"),
    ]
    for alter, reason in cases:
        modified = json.loads(json.dumps(manifest))
        alter(modified)
        rollout._atomic_json(path, modified)
        with pytest.raises(rollout.Conflict, match="manifest_sha256_mismatch"):
            rollout._load_manifest(path, sha, bundle, package_sha, package.stat().st_size)
        with pytest.raises(rollout.Conflict, match=reason):
            rollout._load_manifest(path, hashlib.sha256(path.read_bytes()).hexdigest(),
                                   bundle, package_sha, package.stat().st_size)
