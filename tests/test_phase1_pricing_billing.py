"""Offline pricing, account verification, and real persisted paragraph jobs."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_phase1_pricing_billing(tmp_path):
    env = dict(PATH=os.environ["PATH"], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               BLIH_DATA_DIR=str(tmp_path / "data"), PYTHONPATH=str(ROOT / "server"),
               BLIH_PUBLIC_ACCOUNTS_ENABLED="true", BLIH_TRUSTED_PROXY_PROOF="test-private-proof")
    process = subprocess.run([sys.executable, "-B", __file__], cwd=ROOT, env=env, capture_output=True,
                             text=True, timeout=60)
    assert process.returncode == 0, process.stdout + process.stderr


def run():
    import json
    import socket
    from unittest.mock import patch

    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.main import create_app
    from app.services import admin_auth, credit_ledger as ledger, jobs, llm, paragraph_summary, mature_auth
    from app.api.routes_video import upload
    from test_safety_refusal import fingerprints

    def deny_network(*args, **kwargs):
        raise AssertionError("测试禁止外部网络和真实模型")

    socket.socket.connect = deny_network
    socket.create_connection = deny_network

    base = dict(pricing_version="phase1-r1", P=5, A=15, B=30, non_knowledge=0)

    def configure(**change):
        os.environ["BLIH_PHASE1_PRICES_JSON"] = json.dumps({**base, **change})

    configure()
    for chars, tier, multiplier in [(0, "standard", 1), (15_000, "standard", 1),
                                    (15_001, "long", 2), (40_000, "long", 2), (40_001, "extra_long", 4)]:
        for step, amount in [("P", 5), ("A", 15), ("B", 30)]:
            q = ledger.price_quote(step, 60, subtitle_chars=chars)
            assert (q["tier"], q["subtitle_chars"], q["multiplier"], q["amount"], q["base_amount"]) == (
                tier, chars, multiplier, amount * multiplier, amount)
    assert ledger.price_quote("A", None, subtitle_chars=40_001, non_knowledge=True)["amount"] == 0
    configure(subtitle_tiers={"standard_max_chars": 2, "long_max_chars": 5,
                              "long_multiplier": 3, "extra_long_multiplier": 6}, MOTION=11)
    assert ledger.price_quote("P", subtitle_chars=3)["amount"] == 15
    assert ledger.price_quote("B", subtitle_chars=6)["amount"] == 180
    assert ledger.price_quote("MOTION", subtitle_chars=50_000)["amount"] == 11
    for bad in ({"P": True}, {"P": 0}, {"subtitle_tiers": {"long_max_chars": 10}},
                {"subtitle_tiers": {"extra_long_multiplier": 1}}, {"pricing_version": None}):
        configure(**bad)
        try:
            ledger.price_quote("P", subtitle_chars=0)
        except ledger.LedgerError:
            pass
        else:
            raise AssertionError(f"错误配置放行: {bad}")
    configure()

    # 固定替身只代替 Core 查身份，真实 FastAPI 门禁、路由、账本与 worker 都保留。
    async def local_identity(request):
        account = request.headers.get("X-Test-Account")
        if account:
            with get_db() as db:
                return db.execute("SELECT * FROM users WHERE id=?", (int(account),)).fetchone()
        return None

    class FakeCoreMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            await self.app(scope, receive, send)

    async def auth_status():
        return {"public_accounts_enabled": True, "login_available": True}

    with patch.object(mature_auth, "configured", return_value=True), \
            patch.object(mature_auth, "initialise"), \
            patch.object(mature_auth, "resolve_user", local_identity), \
            patch.object(mature_auth, "account_service_status", auth_status), \
            patch("supertokens_python.framework.fastapi.get_middleware", return_value=FakeCoreMiddleware):
        app = create_app()
        with TestClient(app) as client:
            exercise(client, configure, fingerprints, ledger, jobs, llm, paragraph_summary, mature_auth, upload, admin_auth)


def exercise(client, configure, fingerprints, ledger, jobs, llm, paragraph, auth, upload, admin_auth):
    from concurrent.futures import ThreadPoolExecutor
    import json
    from types import SimpleNamespace
    from unittest.mock import patch
    from app.core.database import get_db

    users = {u: {"X-Test-Account": str(u)} for u in (1, 2, 3, 4)}
    provider = SimpleNamespace(name="mimo", model="mimo-v2.6-flash")
    valid = "## 概要\n正文回顾。\n\n## 章节\n### 00:00 开始\n- 00:40 主要内容"
    native = json.dumps({"source": "bilibili", "outline": [{"timestamp": 0, "title": "开头",
                        "part_outline": [{"timestamp": 40, "content": "后半段"}]}]}, ensure_ascii=False)

    def put_native(db, vid):
        db.execute("""INSERT INTO summaries(video_id,summary_type,model_provider,content_json,content_markdown,
                     is_official,publication_status) VALUES(?,'quick','bilibili-official',?,'原生概览',1,'published')""", (vid, native))

    def quote(vid, who=1):
        response = client.get(f"/api/videos/{vid}/paragraph-summary/quote", headers=users[who])
        assert response.status_code == 200, response.text
        return response.json()

    def submit(vid, who=1, *, price_key=None, expected=200, **extra):
        response = client.post(f"/api/videos/{vid}/paragraph-summary-async", headers=users[who],
                               json={"quote_key": price_key, **extra})
        assert response.status_code == expected, response.text
        return response.json()

    def balance(who):
        with get_db() as db:
            rc = ledger.reconcile_user(db, who)
            assert rc["ok"], rc
            return rc["available_credits"]

    def finish(job_id, answer=valid):
        picked = jobs.claim_next_jobs("local-test-worker")
        assert len(picked) == 1 and picked[0]["id"] == job_id
        kwargs = {"side_effect": answer} if isinstance(answer, Exception) or callable(answer) else {
            "return_value": (answer, provider)}
        with patch.object(paragraph, "chat_completion", **kwargs) as calls:
            jobs.execute_job(job_id, worker_id="local-test-worker")
        return calls.call_count, jobs.get_job(job_id)

    with get_db() as db:
        db.execute("""INSERT INTO users(id,username,role,email_verified,credits,auth_user_id)
                    VALUES(1,'reader_one','user',1,150,'user-one'),(2,'reader_two','user',1,150,'user-two'),
                          (3,'reader_three','user',1,0,'user-three'),(4,'unverified','user',0,0,'signup-four'),
                          (5,'override_bonus','user',0,0,'signup-five'),(6,'private_admin','admin',1,0,'private-admin')""")
        db.execute("""INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active)
                    VALUES('local-private',6,'stable-private-ip',1)""")
        for vid in range(101, 113):
            db.execute("INSERT INTO videos(id,bvid,url,title,duration) VALUES(?,?,'https://test.invalid','计费夹具',60)",
                       (vid, f"BV1Billng{vid:03d}"))
            size = 15_001 if vid in (101, 111) else 40_001 if vid == 103 else 40
            if vid != 112:
                db.execute("INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)",
                           (vid, "\u3000\n" + "字" * size + "\t\u3000",
                            '[{"start":0,"end":40,"text":"开头"},{"start":40,"end":60,"text":"实测"}]'))
        put_native(db, 106)
        db.execute("""INSERT INTO summaries(video_id,summary_type,model_provider,content_json,content_markdown,
                   is_official,publication_status) VALUES(110,'paragraph_complete','test-model','{}','保留的失效旧时轴',1,'published')""")
        put_native(db, 112)  # 免费复用不要求重做的字幕依然存在。
        db.execute("INSERT INTO concepts(id,name) VALUES(111,'保留历史原字节')")
        ledger.migrate_opening_balances(db, [1, 2])
        before = fingerprints(db)
        catalogue_tables = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'library_*'"
        )}
        assert catalogue_tables == {
            "library_index", "library_index_changes", "library_static_state", "library_transcript_search",
        }
        assert before["tables"] - len(catalogue_tables) == 89, before["tables"]

    auth_status = client.get("/api/auth-status").json()
    assert auth_status["signup_bonus_amount"] == auth_status["signup_bonus_credits"] == 300
    assert not quote(101, 4)["can_apply"]
    assert submit(101, who=4, expected=409)["detail"] == "请先验证邮箱。"
    first = auth.grant_signup_bonus_for_verified_user(auth_user_id="signup-four")
    assert first["amount"] == 300 and not first["reused"]
    os.environ["BLIH_SIGNUP_BONUS_AMOUNT"] = "320"
    auth_status = client.get("/api/auth-status").json()
    assert auth_status["signup_bonus_amount"] == auth_status["signup_bonus_credits"] == 320
    assert auth.grant_signup_bonus_for_verified_user(auth_user_id="signup-four")["reused"]
    assert balance(4) == 300
    assert auth.grant_signup_bonus_for_verified_user(auth_user_id="signup-five")["amount"] == 320
    assert balance(5) == 320
    os.environ.pop("BLIH_SIGNUP_BONUS_AMOUNT")

    offer = quote(101)
    assert (offer["base_amount"], offer["amount"], offer["tier"], offer["subtitle_chars"]) == (5, 10, "long", 15_001)
    for scope, amounts in (("standardize", [30]), ("typed", [30, 60])):
        response = client.get(f"/api/videos/101/analysis-chain/quote?scope={scope}", headers=users[1])
        assert response.status_code == 200, response.text
        assert [p["amount"] for p in response.json()["segments"]] == amounts
    assert quote(103)["amount"] == 20
    assert client.post("/api/videos/101/paragraph-summary-async", json={"quote_key": offer["quote_key"]}).status_code == 401
    assert submit(101, who=3, expected=409)["detail"] == "积分不足。"
    submit(101, price_key="invented", expected=409)
    enqueue = upload.create_job

    def changed_during_admission(*args, **kwargs):
        configure(P=7)
        return enqueue(*args, **kwargs)

    with patch.object(upload, "create_job", side_effect=changed_during_admission):
        submit(101, price_key=offer["quote_key"], expected=409)
    configure(P=None)
    assert not quote(101)["configured"]
    submit(101, price_key=offer["quote_key"], expected=409)
    configure()
    assert balance(1) == 150 and balance(3) == 0

    # 并发提交同一篇，只入队一次、只从一位申请人扣分。
    offers = {n: quote(101, n) for n in (1, 2)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda n: submit(101, n, price_key=offers[n]["quote_key"], amount=1, subtitle_chars=1), (1, 2)))
    held_ids = {r["job_id"] for r in responses if r.get("job_id")}
    assert len(held_ids) == 1
    job_id = held_ids.pop()
    owner = jobs.get_job(job_id)["user_id"]
    other = 3 - owner
    assert quote(101, other)["active_job_id"] is None
    assert client.get(f"/api/jobs/{job_id}", headers=users[other]).status_code == 404
    assert balance(owner) == 140 and balance(other) == 150
    entry = client.get("/api/me/ledger", headers=users[owner]).json()["entries"][0]
    assert entry["billing_key"] == job_id + ":P" and entry["segment"] == "P" and entry["amount"] == -10
    with get_db() as db:
        held = db.execute("SELECT * FROM ledger_holds WHERE job_id=?", (job_id,)).fetchone()
        assert held["status"] == "reserved" and held["amount"] == 10
        assert json.loads(held["price_snapshot_json"])["segment"] == "P"
        assert db.execute("SELECT COUNT(*) n FROM jobs").fetchone()["n"] == 1
        assert db.execute("SELECT COUNT(*) n FROM summaries WHERE video_id=101").fetchone()["n"] == 0

    configure(P=9, pricing_version="next")
    calls, terminal = finish(job_id)
    assert calls == 1 and terminal["status"] == "succeeded", terminal
    assert terminal["result"]["status"] == "generated"
    assert balance(owner) == 140 and balance(other) == 150
    with get_db() as db:
        assert db.execute("SELECT settled_amount FROM ledger_holds WHERE job_id=?", (job_id,)).fetchone()["settled_amount"] == 10
    assert submit(101, who=3)["status"] == "existing"
    assert client.get("/api/videos/101").json()["paragraph_summary"]["has_outline"]
    assert submit(106, who=3)["source"] == "bilibili"
    assert submit(112, who=3)["source"] == "bilibili"
    assert quote(106)["required_credits"] == 0 and balance(3) == 0
    configure()

    for vid, answer in [(102, "invalid timestamps"), (103, llm.LLMSafetyEmpty(
        "private vendor detail", provider="mimo", model="mimo-v2.6-flash")), (105, llm.LLMError("synthetic failure"))]:
        initial = balance(1)
        q = quote(vid)
        jid = submit(vid, price_key=q["quote_key"])["job_id"]
        assert balance(1) == initial - q["amount"]
        _, terminal = finish(jid, answer)
        assert terminal["status"] == "failed", terminal
        assert "private vendor detail" not in str(terminal)
        assert balance(1) == initial
        assert not paragraph.get_paragraph_summary_bundle(vid)["has_outline"]
        with get_db() as db:
            held = db.execute("SELECT * FROM ledger_holds WHERE job_id=?", (jid,)).fetchone()
            assert held["status"] == "released" and held["released_amount"] == q["amount"]
    assert "paragraph" in client.get("/api/videos/103").json()["safety_refusals"]
    assert not quote(103)["can_apply"]
    submit(103, expected=409)
    token, _ = admin_auth.issue(6)
    admin = {"Authorization": "Bearer " + token, "X-BLIH-Proxy-Proof": "test-private-proof",
             "X-BLIH-Verified-Source": "local-private"}
    with patch.object(paragraph, "chat_completion", return_value=(valid, provider)):
        response = client.post("/api/videos/103/paragraph-summary", headers=admin)
    assert response.status_code == 200 and response.json()["status"] == "generated", response.text
    assert quote(103)["existing"] and balance(6) == 0

    # 管理员补跑与付费申请共用同视频的互斥组，读者复用进度，无第二份预占。
    maintenance = jobs.create_job(
        "resume_classified_paragraph", target_bvid="BV1Billng108::p1", user_id=6,
        params={"video_id": 108}, identity={"user": {"id": 6, "role": "admin"}},
        exclusion_group_override=paragraph.PARAGRAPH_EXCLUSION_GROUP,
    )
    assert quote(108)["active"] and quote(108)["active_job_id"] is None
    assert submit(108) == {"status": "processing", "job_id": None, "deduped": True}
    jobs.cancel_queued_jobs_for_user(6, "合成测试清理")
    assert jobs.get_job(maintenance)["status"] == "cancelled"

    # 外部成品先到，即使本次已落候选也只读外部成品，释放而不结算。
    before_race = balance(1)
    race_id = submit(107, price_key=quote(107)["quote_key"])["job_id"]
    finalize = jobs._finalize_successful_job

    def simultaneous_publication(jid, result):
        with get_db() as db:
            assert db.execute("SELECT COUNT(*) n FROM summaries WHERE source_job_id=? AND publication_status='candidate'",
                              (jid,)).fetchone()["n"] == 1
            put_native(db, 107)
        return finalize(jid, result)

    with patch.object(jobs, "_finalize_successful_job", side_effect=simultaneous_publication):
        _, terminal = finish(race_id)
    assert terminal["status"] == "succeeded" and terminal["result"]["status"] == "existing", terminal
    assert balance(1) == before_race and submit(107, who=3)["source"] == "bilibili"

    # 如果排队时更换了字幕，旧确认失效，原预占退回。
    subtitle_change_id = submit(111, price_key=quote(111)["quote_key"])["job_id"]
    with get_db() as db:
        db.execute("UPDATE transcripts SET content_text='更新后的字幕' WHERE video_id=111")
    calls, terminal = finish(subtitle_change_id)
    assert calls == 0 and terminal["status"] == "failed" and "字幕已更新" in terminal["error"], terminal
    assert balance(1) == before_race

    # 失效旧时轴可补成，但原文字和旧行照留。
    jid = submit(110, price_key=quote(110)["quote_key"])["job_id"]
    _, terminal = finish(jid)
    assert terminal["status"] == "succeeded", terminal
    with get_db() as db:
        old = db.execute("SELECT publication_status FROM summaries WHERE content_markdown='保留的失效旧时轴'").fetchone()
        assert old and paragraph.get_paragraph_summary_bundle(110, db=db)["has_outline"]
        ledger.reserve_hold(db, user_id=1, billing_key="non-knowledge:A", job_id="non-knowledge", segment="A",
                            duration_seconds=60, price_snapshot=ledger.price_quote("A", 60, subtitle_chars=40_001))
        result = ledger.settle_hold(db, billing_key="non-knowledge:A", non_knowledge=True)
        assert result["released_amount"] == 60 and result["settled_amount"] == 0
        assert fingerprints(db) == before
        count = db.execute("SELECT COUNT(*) n FROM ledger_entries WHERE billing_key='signup_bonus:4'").fetchone()["n"]
        assert count == 1
    for user in range(1, 7):
        balance(user)
    print("89 张既有表、4 张检索表的结构与 21 张历史表摘要不变，报价、验证赠分、分段预占／结算／退款和账本不变量通过。")


if __name__ == "__main__":
    run()
