#!/usr/bin/env python3
"""EA-06 / EA-07 离线验收：租约所有权、收尾诚实与心跳停止。

不读取生产库、不调模型。脚本把 database.DB_PATH 临时指向测试目录的独立 SQLite 文件，并直接用 jobs 的公开队列接口模拟 old/new 两个 worker。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TEMP_REPORT = None if os.environ.get("BILIUP_TEST_REPORT_DIR") else tempfile.TemporaryDirectory(prefix="ea06-ea07-")
REPORT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"] if TEMP_REPORT is None else TEMP_REPORT.name)
DB_FILE = REPORT_DIR / "ea06-ea07-jobs.db"
sys.path.insert(0, str(ROOT / "server"))

from app.core import database  # noqa: E402
from app.core.job_lease import bind_active_job_lease, reset_active_job_lease  # noqa: E402

database.DB_PATH = DB_FILE
database.DATA_DIR = REPORT_DIR
from app.services import credit_ledger, jobs  # noqa: E402
from app.services import library  # noqa: E402
from app.worker import Worker  # noqa: E402
from app.api.routes_analysis import analysis as analysis_routes  # noqa: E402

failures: list[str] = []
checks: list[str] = []


def check(condition: bool, message: str) -> None:
    checks.append(("PASS" if condition else "FAIL") + " " + message)
    if not condition:
        failures.append(message)


def insert_running(job_id: str, kind: str, worker_id: str = "old-worker") -> None:
    with database.get_db() as db:
        db.execute(
            """
            INSERT INTO jobs (
                id, kind, status, worker_id, lease_until, stage, stage_label,
                progress, logs_json, payload_json, attempts
            ) VALUES (?, ?, 'running', ?, ?, 'running', '已认领', 5, '[]', '{}', 0)
            """,
            (job_id, kind, worker_id, jobs._now_iso(300)),
        )


def row(job_id: str) -> dict:
    with database.get_db() as db:
        value = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(value or {})


def takeover(job_id: str, worker_id: str = "new-worker") -> None:
    # 真实接管发生在另一 worker 线程，没有旧 worker 的 ContextVar；测试里要
    # 显式清掉它，避免数据库提交护栏把“新 worker 的接管”误判成旧 worker 写入。
    token = bind_active_job_lease(job_id, None)
    try:
        with database.get_db() as db:
            db.execute(
                """UPDATE jobs
                   SET worker_id=?, lease_until=?, status='running', stage='new-holder',
                       stage_label='新持有者运行中', result_json=NULL, error=NULL
                   WHERE id=?""",
                (worker_id, jobs._now_iso(300), job_id),
            )
    finally:
        reset_active_job_lease(token)


def expire_lease(job_id: str) -> None:
    token = bind_active_job_lease(job_id, None)
    try:
        with database.get_db() as db:
            db.execute(
                "UPDATE jobs SET lease_until=? WHERE id=?",
                (jobs._now_iso(-1), job_id),
            )
    finally:
        reset_active_job_lease(token)


def expect_new_holder(job_id: str, label: str) -> None:
    value = row(job_id)
    check(value.get("status") == "running", f"{label}：旧执行未改写新持有者 status")
    check(value.get("worker_id") == "new-worker", f"{label}：旧执行未清除新持有者 worker_id")
    check(value.get("result_json") is None, f"{label}：旧执行未写入新持有者 result")
    check(value.get("stage") == "new-holder", f"{label}：旧执行未改写新持有者 stage")


def run() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    database.init_db()
    jobs.ensure_jobs_columns()
    jobs._HANDLERS.clear()

    # 进度和阶段是两件事：阶段要忠实反映当前工作，百分比则是同一 job 的
    # 已完成下限，不能因子流程沿用另一把标尺而倒退。
    insert_running("progress-normal", "good")
    jobs.update_job("progress-normal", stage="writing", stage_label="写正文", progress=40)
    jobs.update_job("progress-normal", stage="structuring", stage_label="整理组件", progress=20)
    normal_progress = row("progress-normal")
    check(normal_progress.get("stage") == "structuring", "阶段切到 structuring 时仍如实展示当前阶段")
    check(normal_progress.get("progress") == 40, "writing 40% 后 structuring 20% 不会对外倒退")
    jobs.update_job("progress-normal", "succeeded", stage="completed", stage_label="处理完成", progress=100)
    normal_done = row("progress-normal")
    check(normal_done.get("status") == "succeeded" and normal_done.get("progress") == 100, "成功终态仍可提升到 100%")

    # 已保存正文重试时会跳过/复用写作成果，直接进入结构化；这条也不能让
    # 曾经显示过的较高进度回落。
    insert_running("progress-reused-body", "good")
    jobs.update_job("progress-reused-body", stage="writing", stage_label="已复用保存正文", progress=76)
    jobs.update_job("progress-reused-body", stage="structuring", stage_label="复用正文后整理组件", progress=20)
    reused = row("progress-reused-body")
    check(reused.get("stage") == "structuring" and reused.get("progress") == 76, "复用已保存正文进入结构化时进度不倒退")
    jobs.update_job("progress-reused-body", "succeeded", stage="completed", stage_label="处理完成", progress=100)
    check(row("progress-reused-body").get("progress") == 100, "复用正文任务成功终态为 100%")

    insert_running("progress-failed", "good")
    jobs.update_job("progress-failed", stage="writing", stage_label="写正文", progress=40)
    jobs.update_job("progress-failed", stage="structuring", stage_label="整理组件", progress=20)
    jobs.update_job("progress-failed", "failed", stage="failed", stage_label="任务失败")
    failed_progress = row("progress-failed")
    check(failed_progress.get("status") == "failed" and failed_progress.get("progress") == 40, "失败终态保留已达到进度，不伪造回退或完成")

    # EA-06：同一 job 在 handler 内被新 worker 接管后，旧执行三种收尾都不能覆盖。
    def old_success(job_id: str, _params: dict) -> dict:
        takeover(job_id)
        return {"video_id": 1, "value": "old-success"}

    def old_exception(job_id: str, _params: dict) -> dict:
        takeover(job_id)
        raise RuntimeError("old worker exploded")

    def old_lease_lost(job_id: str, _params: dict) -> dict:
        takeover(job_id)
        return {"video_id": 1, "value": "old-lease-lost"}

    def expired_before_finish(job_id: str, _params: dict) -> dict:
        expire_lease(job_id)
        return {"video_id": 1, "value": "expired-before-finish"}

    jobs._HANDLERS.update({
        "old-success": old_success,
        "old-exception": old_exception,
        "old-lease-lost": old_lease_lost,
        "expired-before-finish": expired_before_finish,
        "good": lambda _job_id, _params: {"video_id": 7, "value": "complete"},
        "broken": lambda _job_id, _params: (_ for _ in ()).throw(RuntimeError("handler boom")),
        "partial": lambda _job_id, _params: {"video_id": 8, "structure_status": "partial"},
        "pending-structure": lambda _job_id, _params: {"video_id": 8, "structure_status": "pending"},
        "nested-partial": lambda _job_id, _params: {"results": {"analysis": {"structure_status": "partial"}}},
        "structure-failed": lambda _job_id, _params: {"video_id": 9, "structure_status": "failed"},
        "empty": lambda _job_id, _params: {},
        "chain-partial": lambda _job_id, _params: {"video_id": 10, "chain": {"overall_status": "partial"}},
        "batch-incomplete": lambda _job_id, _params: {"batch_status": "incomplete", "items": []},
    })

    for job_id, kind, callback in (
        ("takeover-success", "old-success", None),
        ("takeover-exception", "old-exception", None),
        ("takeover-lease", "old-lease-lost", lambda: False),
    ):
        insert_running(job_id, kind)
        jobs.execute_job(job_id, lease_ok=callback, worker_id="old-worker")
        expect_new_holder(job_id, kind)

    # EA-06 的关键不是只保住 jobs 最后一行：用真实官方写 handler
    # generate_quick_summary 模拟“模型跑完后被接管”。旧 worker 随后尝试写
    # summaries 时，数据库提交护栏必须回滚该业务产物，不能留下可见半成品。
    official_video = library.upsert_video(
        {
            "bvid": "BVLEASEWRITE",
            "title": "租约接管隔离视频",
            "owner": {"mid": "lease-test", "name": "隔离作者"},
            "page_number": 1,
            "pages": [{"page": 1, "cid": 1, "part": "正片", "duration": 1}],
        },
        "隔离字幕",
        [],
    )
    # 已预占的旧 worker 失败，必须保住新持有者的候选和账本。
    os.environ["BLIH_PHASE1_PRICES_JSON"] = '{"pricing_version":"lease-test","A":8,"B":22}'
    with database.get_db() as db:
        user_id = db.execute("INSERT INTO users(credits) VALUES (100)").lastrowid
        paid_video = db.execute(
            "INSERT INTO videos(bvid,title,url) VALUES ('BV-LEASE-PAID','隔离付费内容','https://example.invalid')"
        ).lastrowid

    def paid_takeover(job_id: str, _params: dict) -> dict:
        takeover(job_id)
        lease = bind_active_job_lease(job_id, None)
        try:
            with database.get_db() as db:
                db.execute(
                    "INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,publication_status,source_job_id) "
                    "VALUES (?,'formal','新持有者候选',0,'candidate',?)",
                    (paid_video, job_id),
                )
        finally:
            reset_active_job_lease(lease)
        raise RuntimeError("旧执行失败")

    def banned_during_job(job_id: str, _params: dict) -> dict:
        lease = bind_active_job_lease(job_id, None)
        try:
            with database.get_db() as db:
                db.execute("UPDATE users SET banned=1 WHERE id=?", (user_id,))
        finally:
            reset_active_job_lease(lease)
        raise jobs.JobPublicationSuppressed("执行中封禁")

    def billing_status(job_id: str) -> tuple[list[tuple[str, str]], int, int]:
        with database.get_db() as db:
            holds = db.execute("SELECT segment,status FROM ledger_holds WHERE job_id=? ORDER BY segment", (job_id,)).fetchall()
            releases = db.execute("SELECT COUNT(*) AS n FROM ledger_entries WHERE job_id=? AND entry_type='release'", (job_id,)).fetchone()["n"]
            credits = db.execute("SELECT credits FROM users WHERE id=?", (user_id,)).fetchone()["credits"]
        return [(hold["segment"], hold["status"]) for hold in holds], releases, credits

    jobs._HANDLERS.update({"old-paid-takeover": paid_takeover, "paid-ban": banned_during_job})
    paid_job = jobs.create_job("old-paid-takeover", user_id=user_id, billing_segments=["A", "B"])
    assert jobs.claim_next_jobs("old-worker", limit=1)[0]["id"] == paid_job
    jobs.execute_job(paid_job, worker_id="old-worker")
    expect_new_holder(paid_job, "有账失败接管")
    with database.get_db() as db:
        paid_candidate = db.execute("SELECT publication_status FROM summaries WHERE source_job_id=?", (paid_job,)).fetchone()
    check(paid_candidate["publication_status"] == "candidate", "有账失败接管：新持有者的候选未撤下")
    check(billing_status(paid_job) == ([("A", "reserved"), ("B", "reserved")], 0, 70), "有账失败接管：旧执行不退款")
    actual_release = credit_ledger.release_hold

    def fail_b_release(db, *, billing_key: str, reason: str):
        if billing_key.endswith(":B"):
            raise credit_ledger.LedgerError("模拟 B 段账本异常")
        return actual_release(db, billing_key=billing_key, reason=reason)

    lease = bind_active_job_lease(paid_job, "new-worker")
    try:
        with patch.object(credit_ledger, "release_hold", fail_b_release):
            try:
                jobs._release_job_billing(paid_job, "模拟多段退款部分失败", withdraw_candidates=True)
            except credit_ledger.LedgerError:
                check(True, "账本异常向调用方报错")
            else:
                check(False, "账本异常向调用方报错")
    finally:
        reset_active_job_lease(lease)
    check(billing_status(paid_job) == ([("A", "reserved"), ("B", "reserved")], 0, 70), "B 段退款异常会回滚 A 段退款")
    with database.get_db() as db:
        paid_candidate = db.execute("SELECT publication_status FROM summaries WHERE source_job_id=?", (paid_job,)).fetchone()
    check(paid_candidate["publication_status"] == "candidate", "多段退款异常会回滚候选撤下")
    jobs._HANDLERS["old-paid-takeover"] = jobs._HANDLERS["broken"]
    jobs.execute_job(paid_job, worker_id="new-worker")
    jobs._release_job_billing(paid_job, "重复失败回调")
    check(row(paid_job)["status"] == "failed", "新持有者可写入真实失败终态")
    check(billing_status(paid_job) == ([("A", "released"), ("B", "released")], 2, 100), "多段失败重复回调各退一次")

    banned_job = jobs.create_job("paid-ban", user_id=user_id, billing_segments=["B"])
    assert jobs.claim_next_jobs("old-worker", limit=1)[0]["id"] == banned_job
    jobs.execute_job(banned_job, worker_id="old-worker")
    jobs._release_job_billing(banned_job, "重复封禁回调")
    check(row(banned_job)["status"] == "cancelled", "执行中封禁明确写入取消终态")
    check(billing_status(banned_job) == ([("B", "released")], 1, 100), "封禁后重复退款仍只释放一次")

    original_generate = analysis_routes._generate_video_artifact

    async def old_official_generate(video_id: int, artifact_type: str, **_kwargs):
        assert video_id == official_video and artifact_type == "quick_summary"
        takeover("takeover-official-write")
        library.save_summary(
            video_id, "quick", "fake", "fake-model", "旧 worker 不得发布的总结", is_official=True,
        )
        return {"video_id": video_id, "results": {}}

    analysis_routes._generate_video_artifact = old_official_generate
    jobs._HANDLERS["generate_quick_summary"] = analysis_routes._job_generate_artifact
    try:
        insert_running("takeover-official-write", "generate_quick_summary")
        jobs.execute_job(
            "takeover-official-write",
            payload={"params": {"video_id": official_video, "artifact_type": "quick_summary", "force": False}},
            worker_id="old-worker",
        )
    finally:
        analysis_routes._generate_video_artifact = original_generate
    expect_new_holder("takeover-official-write", "真实官方写 handler 被接管")
    with database.get_db() as db:
        summary_count = db.execute(
            "SELECT COUNT(*) AS count FROM summaries WHERE video_id=?", (official_video,)
        ).fetchone()["count"]
    check(summary_count == 0, "真实官方写 handler 丢租约后不提交 summaries 业务产物")

    # 对照：护栏只拦失效执行，仍持有租约的同一个真实 handler 可以正常发布。
    normal_official_video = library.upsert_video(
        {
            "bvid": "BVLEASEOK",
            "title": "租约有效隔离视频",
            "owner": {"mid": "lease-test", "name": "隔离作者"},
            "page_number": 1,
            "pages": [{"page": 1, "cid": 2, "part": "正片", "duration": 1}],
        },
        "隔离字幕",
        [],
    )

    async def active_official_generate(video_id: int, artifact_type: str, **_kwargs):
        assert video_id == normal_official_video and artifact_type == "quick_summary"
        library.save_summary(
            video_id, "quick", "fake", "fake-model", "有效 worker 正常发布的总结", is_official=True,
        )
        return {"video_id": video_id, "results": {}}

    analysis_routes._generate_video_artifact = active_official_generate
    insert_running("active-official-write", "generate_quick_summary")
    jobs.execute_job(
        "active-official-write",
        payload={"params": {"video_id": normal_official_video, "artifact_type": "quick_summary", "force": False}},
        worker_id="old-worker",
    )
    with database.get_db() as db:
        normal_summary_count = db.execute(
            "SELECT COUNT(*) AS count FROM summaries WHERE video_id=?", (normal_official_video,)
        ).fetchone()["count"]
    check(row("active-official-write").get("status") == "succeeded", "有效租约的真实官方写 handler 正常完成")
    check(normal_summary_count == 1, "有效租约的真实官方写 handler 正常提交 summaries")
    analysis_routes._generate_video_artifact = original_generate

    # 即使心跳事件尚未来得及置位，SQL 收尾也必须再核对 lease；过期 job 留给
    # recover_stale_jobs 重排，旧 worker 不得把它写成 completed/failed。
    insert_running("expired-before-finish", "expired-before-finish")
    jobs.execute_job("expired-before-finish", lease_ok=lambda: True, worker_id="old-worker")
    expired = row("expired-before-finish")
    check(expired.get("status") == "running" and expired.get("worker_id") == "old-worker", "到期租约不允许旧 worker 收尾")
    check(expired.get("result_json") is None and expired.get("error") is None, "到期租约不写伪成功或伪失败")
    check(jobs.renew_job_lease("expired-before-finish", "old-worker", 300) == 0, "到期租约不能被旧心跳续活")

    # 正常持有者仍应可成功或失败，不能因为新增门禁让队列停摆。
    insert_running("normal-success", "good")
    jobs.execute_job("normal-success", worker_id="old-worker")
    good = row("normal-success")
    check(good.get("status") == "succeeded", "正常持有者可写入 succeeded")
    check(json.loads(good.get("result_json") or "{}") == {"video_id": 7, "value": "complete"}, "成功结果完整落库")
    check(good.get("worker_id") is None and good.get("lease_until") is None, "成功收尾清理租约")

    insert_running("normal-failed", "broken")
    jobs.execute_job("normal-failed", worker_id="old-worker")
    check(row("normal-failed").get("status") == "failed", "正常持有者异常如实写 failed")

    # EA-07：局部失败、残缺、空结果、前向链/batch 残缺不能伪装 succeeded。
    for job_id, kind in (
        ("partial-direct", "partial"),
        ("pending-structure", "pending-structure"),
        ("partial-nested", "nested-partial"),
        ("failed-structure", "structure-failed"),
        ("empty-result", "empty"),
        ("chain-result", "chain-partial"),
        ("batch-result", "batch-incomplete"),
    ):
        insert_running(job_id, kind)
        jobs.execute_job(job_id, worker_id="old-worker")
        value = row(job_id)
        check(value.get("status") == "failed", f"{kind} 不会被标记 succeeded")
        check(value.get("result_json") is not None, f"{kind} 保留可诊断 result")

    insert_running("unknown-handler", "no-such-handler")
    jobs.execute_job("unknown-handler", worker_id="old-worker")
    check(row("unknown-handler").get("status") == "failed", "未知 handler 由当前持有者如实收尾 failed")

    # Event.wait 会被 set 立即唤醒；不等待下一个 lease/3 周期。
    worker = Worker()
    stop_ev = threading.Event()
    lease_lost = threading.Event()
    heartbeat = threading.Thread(
        target=worker._heartbeat_loop,
        args=("normal-success", stop_ev, lease_lost),
        daemon=True,
    )
    started = time.monotonic()
    heartbeat.start()
    time.sleep(0.05)
    stop_ev.set()
    heartbeat.join(timeout=0.5)
    elapsed = time.monotonic() - started
    check(not heartbeat.is_alive(), "finally stop_ev 立即停止心跳线程")
    check(elapsed < 0.5, "心跳停止不等待下一次 lease/3")


if __name__ == "__main__":
    run()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "expected_failures.txt").write_text("", encoding="utf-8")
    (REPORT_DIR / "observed_failures.txt").write_text("\n".join(sorted(failures)) + ("\n" if failures else ""), encoding="utf-8")
    (REPORT_DIR / "run.log").write_text("\n".join(checks) + "\n", encoding="utf-8")
    summary = {"result": "PASS" if not failures else "FAIL", "checks": len(checks), "failures": failures, "db": str(DB_FILE)}
    (REPORT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    raise SystemExit(0 if not failures else 1)
