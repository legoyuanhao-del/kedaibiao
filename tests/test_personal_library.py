"""Synthetic personal-library fixtures using the same SQLite schema as the site."""
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_personal_library(tmp_path):
    env = {
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
        "BLIH_DATA_DIR": str(tmp_path / "data"), "BLIH_STATIC_MOTION_DIR": str(tmp_path / "static"),
        "BLIH_PUBLIC_ACCOUNTS_ENABLED": "false", "PYTHONPATH": str(ROOT / "server"),
    }
    result = subprocess.run([sys.executable, "-B", __file__], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=50)
    assert result.returncode == 0, result.stdout + result.stderr


def run():
    import json
    import sqlite3
    from unittest.mock import patch

    from app.core.database import get_db, init_db
    from app.services import library_motion
    from app.services.personal_library import list_articles

    init_db()
    alice, bob, charlie, ambiguous = 100, 200, 300, 400
    multipart = "BV0000000001"

    def add_video(db, video_id, title, *, bvid=None, page=1, creator=1, imported=None):
        db.execute("""INSERT INTO videos(id,bvid,page_number,title,url,creator_id,imported_by)
            VALUES(?,?,?,?, '',?,?)""", (video_id, bvid or f"BV{video_id:010d}", page, title, creator, imported))

    def add_job(db, job_id, user, video_id, kind, status="succeeded", *, target=None, payload=None, progress=100):
        db.execute("""INSERT INTO jobs(id,kind,status,user_id,video_id,target_bvid,payload_json,progress,error)
            VALUES(?,?,?,?,?,?,?,?,?)""", (job_id, kind, status, user, video_id, target, payload, progress, "私有诊断详情"))

    def add_hold(db, key, job_id, user, segment, status, *, released=0, settled=0):
        db.execute("""INSERT INTO ledger_holds
            (billing_key,job_id,user_id,segment,amount,price_snapshot_json,status,released_amount,settled_amount)
            VALUES(?,?,?,?,30,'{}',?,?,?)""", (key, job_id, user, segment, status, released, settled))

    def add_formal(db, video_id, job, *, publication="published", official=1, creator=None):
        db.execute("""INSERT INTO summaries
            (video_id,summary_type,content_markdown,is_official,publication_status,source_job_id,created_by)
            VALUES(?,'formal','大段正文',?,?,?,?)""", (video_id, official, publication, job, creator))

    def add_analysis(db, analysis_id, video_id, job, *, version="current", publication="published"):
        db.execute("""INSERT INTO analyses
            (id,video_id,video_type,prompt_template_id,content_markdown,is_official,version_status,publication_status,source_job_id)
            VALUES(?,?,'知识','typed-writing:fixture','大段专题正文',?,?,?,?)""",
                   (analysis_id, video_id, int(version == "current"), version, publication, job))

    def add_motion(db, task, user, video_id, analysis_id, when, *, status="integrated", held=True):
        key = f"motion:{task}"
        binding = json.dumps({"analysisId": analysis_id, "articleSha256": "test", "components": []})
        artifact = f"artifact-{task}" if status == "integrated" else None
        db.execute("""INSERT INTO motion_tasks(id,video_id,bvid,page_number,agent_id,mode,input_json,input_sha256,
            binding_json,status,available_at,create_key,request_hash,created_by,artifact_id,created_at,updated_at)
            SELECT ?,id,bvid,page_number,'synthetic','manual','{}','test',?,?,1,?,'test',?,?,?,?
            FROM videos WHERE id=?""", (task, binding, status, key, user, artifact, when, when, video_id))
        if artifact:
            db.execute("""INSERT INTO motion_artifacts(id,task_id,package_sha256,manifest_json,binding_json,
                storage_key,title,status,created_at) VALUES(?,?,'test','{}',?,?,'合成动画','integrated',?)""",
                       (artifact, task, binding, artifact, when))
        if held:
            billing_status = {"integrated": "settled", "failed": "released"}.get(status, "reserved")
            add_hold(db, key, key, user, "MOTION", billing_status, released=30 if status == "failed" else 0)

    with get_db() as db:
        db.executemany("INSERT INTO users(id,email) VALUES(?,?)", [(alice, "alice@example.test"),
                       (bob, "bob@example.test"), (charlie, "charlie@example.test"),
                       (ambiguous, "ambiguous@example.test")])
        db.executemany("INSERT INTO creators(id,mid,name) VALUES(?,?,?)", [(1, "101", "例子作者"), (2, "202", "隐藏作者")])
        db.execute("INSERT INTO motion_agents(id,name,token_hash,expires_at,created_by,created_at) VALUES('synthetic','合成','test',1,?,1)", (alice,))
        add_video(db, 1, "双分P样片 第一节", bvid=multipart)
        add_video(db, 2, "双分P样片 第二节", bvid=multipart, page=2)
        db.executemany("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES(?,?,'standalone')",
                       [(multipart, 1), (multipart, 2)])
        add_job(db, "alice-formal", alice, 1, "analysis_chain_standardize")
        add_hold(db, "alice-formal:A", "alice-formal", alice, "A", "settled", settled=15)
        add_formal(db, 1, "alice-formal")
        add_job(db, "bob-borrows-a", bob, 1, "analysis_chain_typed")
        add_hold(db, "bob-borrows-a:A", "bob-borrows-a", bob, "A", "released", released=15)
        add_hold(db, "bob-borrows-a:B", "bob-borrows-a", bob, "B", "settled", settled=30)
        add_analysis(db, 10, 1, "bob-borrows-a")
        add_motion(db, "charlie-integration", charlie, 1, 10, 100)
        add_job(db, "retry-no-new-output", alice, 1, "analysis_chain_typed")
        add_hold(db, "retry-no-new-output:B", "retry-no-new-output", alice, "B", "released", released=30)
        db.execute("INSERT INTO transcripts(video_id,content_text) VALUES(1,'字幕内容')")
        db.execute("""INSERT INTO summaries(video_id,summary_type,content_markdown,content_json,is_official)
            VALUES(1,'quick','要点速览','{}',1)""")

        add_job(db, "alice-legacy-paragraph", alice, None, "paragraph_summary", target=f"{multipart}::p2")
        add_job(db, "alice-pending-b", alice, None, "analysis_chain_typed", "running", progress=52,
                target=f"{multipart}::p2", payload=json.dumps({"params": {"video_id": 2}}))
        add_job(db, "bob-mixed", bob, 2, "analysis_chain_typed", "failed")
        add_formal(db, 2, "bob-mixed")
        add_hold(db, "bob-mixed:A", "bob-mixed", bob, "A", "settled", settled=15)
        add_hold(db, "bob-mixed:B", "bob-mixed", bob, "B", "released", released=30)
        add_analysis(db, 20, 2, "bob-mixed", version="superseded", publication="withdrawn")

        add_video(db, 3, "专题后来换版")
        add_job(db, "alice-old-b", alice, 3, "analysis_chain_typed")
        add_analysis(db, 30, 3, "alice-old-b", version="superseded")
        add_motion(db, "alice-on-old-analysis", alice, 3, 30, 100)
        add_job(db, "bob-new-b", bob, 3, "analysis_chain_typed")
        add_analysis(db, 31, 3, "bob-new-b")
        add_motion(db, "bob-on-new-analysis", bob, 3, 31, 200)

        add_video(db, 4, "封禁作者的旧项目", creator=2, imported=alice)
        add_job(db, "alice-hidden", alice, 4, "analysis_chain_standardize")
        db.execute("INSERT INTO creator_blocks(mid,status,updated_by) VALUES('202','blocked',?)", (alice,))
        add_video(db, 5, "未转正的原料", bvid="BV0000000005", page=2, imported=alice)
        add_job(db, "alice-raw", alice, 5, "analysis_chain_standardize")
        add_video(db, 6, "非知识视频")
        add_job(db, "alice-non-knowledge", alice, 6, "analysis_chain_standardize")
        add_formal(db, 6, "alice-non-knowledge")
        db.execute("UPDATE videos SET sub_category='非知识类',sub_category_status='not_recommended' WHERE id=6")

        add_video(db, 7, "旧申请可核对")
        add_job(db, "alice-legacy-formal", alice, None, "generate_formal_summary", target="BV0000000007")
        add_formal(db, 7, "alice-legacy-formal")
        add_video(db, 8, "旧稿缺少发起出处")
        add_job(db, "alice-legacy-unknown", alice, 8, "generate_formal_summary")
        add_formal(db, 8, None, creator=alice)
        add_video(db, 9, "只收录未发起分析", imported=alice)
        add_job(db, "alice-upload", alice, 9, "save_video")
        add_job(db, "ambiguous-target", ambiguous, None, "paragraph_summary", target=multipart)
        add_job(db, "alice-custom", alice, 9, "run_custom_analysis")
        add_motion(db, "admin-unbilled", alice, 9, 77, 100, held=False)

        add_video(db, 10, "我已完成当前动画")
        add_analysis(db, 100, 10, None)
        add_motion(db, "alice-integrated", alice, 10, 100, 100)
        add_motion(db, "charlie-integrated-old", charlie, 10, 100, 50)
        add_motion(db, "alice-delivery-failed", alice, 10, 100, 200, status="failed")
        add_motion(db, "alice-delivery-retry", alice, 10, 100, 201, status="retry_wait")
        add_video(db, 11, "仅有未交付候选")
        add_job(db, "alice-candidate-failed", alice, 11, "analysis_chain_typed", "failed")
        add_analysis(db, 110, 11, "alice-candidate-failed", version="superseded", publication="withdrawn")
        add_formal(db, 11, "alice-candidate-failed", official=0, publication="candidate")
        add_video(db, 12, "100% 字面搜索")
        add_job(db, "alice-literal", alice, 12, "analysis_chain_standardize", status="queued", progress=0)
        add_video(db, 13, "另一条可见记录")
        add_job(db, "charlie-lagging", charlie, 13, "analysis_chain_standardize", status="queued", progress=0)
        add_video(db, 14, "回退静态动画")
        add_analysis(db, 140, 14, None)
        add_motion(db, "charlie-static-ambiguous", charlie, 14, 140, 100)

    # These synthetic motions have no on-disk packages. Simulate the verdict
    # already written by the real catalogue publisher, and prove reads use it.
    with get_db() as db:
        db.execute("UPDATE library_index SET has_motion=1 WHERE id IN (1,3,10,14)")
        db.execute("UPDATE library_static_state SET video_ids='[14]' WHERE singleton=1")
        db.execute("UPDATE library_index SET has_quick_summary=1 WHERE id=1")
        db.execute("INSERT INTO library_index_changes VALUES(13,0)")
        assert list_articles(db, charlie)["counts"]["all"] == 3  # Dirty catalogue row is excluded.
        db.execute("DELETE FROM library_index_changes WHERE video_id=13")

    def by_video(result):
        return {item["video_id"]: item for item in result["items"]}

    with get_db() as db:
        with patch.object(library_motion, "playable_video_ids", side_effect=AssertionError("read-time validation")), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("read-time file read")), \
             patch.object(Path, "lstat", side_effect=AssertionError("read-time file inspection")):
            metadata_reads = []

            def allowed(action, table, column, *_):
                if action == sqlite3.SQLITE_READ and (
                    table in {"transcripts", "library_transcript_search"}
                    or table in {"summaries", "analyses"} and column in {"content_markdown", "content_json"}
                    or table == "motion_artifacts" and column == "manifest_json"
                    or table == "motion_tasks" and column == "input_json"
                ):
                    return sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_SELECT:
                    metadata_reads.append(action)
                return sqlite3.SQLITE_OK

            db.set_authorizer(allowed)
            a = list_articles(db, alice)
            assert metadata_reads
            db.set_authorizer(None)
        b = list_articles(db, bob)
        c = list_articles(db, charlie)
        items_a, items_b, items_c = by_video(a), by_video(b), by_video(c)

        assert set(items_a) == {1, 2, 3, 6, 7, 8, 10, 11, 12}
        assert a["counts"] == {"all": 9, "formal": 2, "analysis": 1, "motion": 2}
        assert set(items_b) == {1, 2, 3}
        assert items_b[1]["mine"] == ["analysis"]
        assert items_b[2]["mine"] == ["formal"]
        assert items_b[3]["mine"] == ["analysis", "motion"]
        assert items_c[1]["mine"] == ["motion"]
        assert items_c[10]["previous"] == ["motion"]
        assert items_c[14]["has_motion"] is True and items_c[14]["mine"] == []
        assert items_a[1]["mine"] == ["formal"]
        assert all(items_a[1][key] for key in ("has_quick_summary", "has_transcript", "has_formal_summary", "has_analysis", "has_motion"))
        assert items_a[2]["video_key"] == f"{multipart}_p2" and items_a[1]["video_key"] == f"{multipart}_p1"
        assert items_a[2]["mine"] == [] and items_a[2]["has_formal_summary"] is True
        assert items_a[2]["pending"] == [{"id": "alice-pending-b", "kind": "analysis", "status": "running", "progress": 52, "refunded_credits": 0}]
        assert items_a[2]["failed"] == [] and items_b[2]["pending"] == []
        assert items_b[2]["failed"][0]["refunded_credits"] == 30 and "error" not in items_b[2]["failed"][0]
        assert items_a[3]["previous"] == ["analysis", "motion"] and items_a[3]["mine"] == []
        assert items_a[6]["has_formal_summary"] is False and items_a[6]["mine"] == []
        assert items_a[7]["mine"] == ["formal"]
        assert items_a[8]["mine"] == [] and items_a[8]["has_formal_summary"] is True
        assert items_a[10]["mine"] == ["motion"]
        assert items_a[10]["pending"][0]["status"] == "retry_wait" and items_a[10]["pending"][0]["progress"] is None
        assert items_a[10]["failed"][0]["refunded_credits"] == 30
        assert items_a[11]["mine"] == [] and items_a[11]["previous"] == []
        assert items_a[11]["has_formal_summary"] is False and items_a[11]["has_analysis"] is False
        assert list_articles(db, alice, q="% ")["items"][0]["video_id"] == 12
        assert list_articles(db, alice, q="找不到")["counts"] == {"all": 0, "formal": 0, "analysis": 0, "motion": 0}
        assert set(by_video(list_articles(db, alice, q=" 双分P样片 "))) == {1, 2}
        assert list_articles(db, alice, q="例子作者")["total"] == 9
        assert list_articles(db, alice, scope="analysis")["items"][0]["video_id"] == 3
        assert list_articles(db, alice, scope="formal", page=3, page_size=1)["total"] == 2
        assert list_articles(db, alice, scope="formal", page=3, page_size=1)["items"] == []
        assert list_articles(db, ambiguous)["items"] == []
        assert list_articles(db, 9999)["items"] == []

        # Older distinct videos survive many newer retries. Page/count by part,
        # even if one video represents most of the account's recent requests.
        for n in range(125):
            add_job(db, f"later-retry-{n}", alice, 1, "analysis_chain_standardize", "failed")
        read = [list_articles(db, alice, page=n, page_size=2) for n in range(1, 6)]
        assert all(part["total"] == 9 and part["counts"] == a["counts"] for part in read)
        seen = [item["video_id"] for part in read for item in part["items"]]
        assert len(seen) == len(set(seen)) == 9
        assert set(seen) == set(items_a)
        db.rollback()


if __name__ == "__main__":
    run()
