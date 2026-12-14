"""E10-B 独立分析 worker：从 SQLite 持久队列认领并执行分析任务。

与 Web 进程分离：Web 只入队（jobs 表 + payload_json），worker 只执行。
- 原子认领：claim_next_jobs（BEGIN IMMEDIATE + 租约）——双 worker 不会抢同一 job；
- 心跳续租：每个 job 一个心跳线程，防止被 recover_stale_jobs 误判失联；
- 失联恢复：启动与周期巡检调 recover_stale_jobs，把租约过期的 running job 重排回队列；
- 优雅退出：SIGTERM/SIGINT 把当前 running job release 回队列（新 worker 或重启后接管）。

不打印、不读取服务令牌：worker 无 HTTP 面，直接调库执行；任务身份/来源
（user 快照 + service_token_request）已由 Web 入队时持久化在 payload_json。

环境变量（均有默认值）：
  WORKER_CONCURRENCY  并发槽位数，默认 1（2 核机器建议 1；上限受 LLM 与 DB 压力约束）
  WORKER_POLL_INTERVAL  无任务时轮询间隔（秒），默认 2
  WORKER_LEASE_SECONDS  单 job 租约时长（秒），默认 900
  WORKER_STALE_AFTER    租约过期多久判定失联重排（秒），默认 1800
  WORKER_MAX_ATTEMPTS   单 job 最多重试次数，默认 3
"""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from typing import Any

from app.core.database import get_db, init_db
from app.services import jobs

logger = logging.getLogger("analysis-worker")

# 触发全部 handler 注册（routes 聚合各域 router；backfill 有 remediation_backfill handler）
# noqa 注释说明：仅导入以注册 @register_handler 装饰的 handler，worker 不需要直接调用。
import app.api.routes  # noqa: F401

import app.services.backfill  # noqa: F401


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


class Worker:
    def __init__(self) -> None:
        self.worker_id = f"worker-{os.getpid()}"
        self.concurrency = max(1, _int_env("WORKER_CONCURRENCY", 1))
        self.poll_interval = max(0.2, float(_int_env("WORKER_POLL_INTERVAL", 2)))
        self.lease_seconds = max(30, _int_env("WORKER_LEASE_SECONDS", 900))
        self.stale_after = max(60, _int_env("WORKER_STALE_AFTER", 1800))
        self.max_attempts = max(1, _int_env("WORKER_MAX_ATTEMPTS", 3))
        self._stop = threading.Event()
        self._next_library_check = 0.0
        self._active_jobs: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    # ---------- 信号与生命周期 ----------
    def start(self) -> None:
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)
        init_db()
        jobs.ensure_jobs_columns()
        requeued, failed = jobs.recover_stale_jobs(
            stale_after_seconds=self.stale_after, max_attempts=self.max_attempts,
        )
        logger.info("worker %s 启动：并发=%d，恢复重排 %d / 失败 %d", self.worker_id, self.concurrency, requeued, failed)
        threads = [threading.Thread(target=self._slot_loop, name=f"slot-{i}", daemon=True) for i in range(self.concurrency)]
        for t in threads:
            t.start()
        while not self._stop.wait(1.0):
            self._periodic_recover()
            self._periodic_library_reconcile()
        logger.info("worker %s 收到停止信号，等待槽位退出", self.worker_id)

    def _on_signal(self, signum: int, _frame: Any) -> None:
        logger.info("worker %s 收到信号 %s，进入优雅退出", self.worker_id, signum)
        self._stop.set()
        with self._lock:
            # 把仍在 running 且由本 worker 持有的 job 放回队列，交给重启后的 worker 接管
            for job_id, stop_ev in list(self._active_jobs.items()):
                # 先唤醒心跳。否则它会等到下一个 lease/3 才自行发现任务已 release，
                # 这段空窗会留下一个无主的后台续租线程。
                stop_ev.set()
                jobs.release_job(job_id, self.worker_id)

    def _periodic_recover(self) -> None:
        try:
            requeued, failed = jobs.recover_stale_jobs(
                stale_after_seconds=self.stale_after, max_attempts=self.max_attempts,
            )
            if requeued or failed:
                logger.warning("巡检：失联任务重排 %d、标失败 %d", requeued, failed)
        except Exception as exc:  # 巡检失败不致命，下轮再试
            logger.warning("巡检 recover_stale_jobs 失败：%s", exc)

    def _periodic_library_reconcile(self) -> None:
        now = time.monotonic()
        if now < self._next_library_check:
            return
        self._next_library_check = now + 15.0
        try:
            from app.services.library_index import reconcile
            reconcile()
        except Exception:
            logger.exception("视频库索引巡检失败，下轮重试")

    # ---------- 槽位主循环 ----------
    def _slot_loop(self) -> None:
        while not self._stop.is_set():
            try:
                claimed = jobs.claim_next_jobs(
                    self.worker_id, limit=1, lease_seconds=self.lease_seconds,
                )
            except Exception as exc:
                logger.warning("认领任务失败：%s", exc)
                time.sleep(self.poll_interval)
                continue
            if not claimed:
                time.sleep(self.poll_interval)
                continue
            job_row = claimed[0]
            job_id = job_row["id"]
            logger.info("worker %s 认领任务 %s（kind=%s）", self.worker_id, job_id, job_row.get("kind"))
            # 每个 job 独立租约事件：并发槽>1 时，一个 job 租约丢失不得误伤其它 job
            lease_lost = threading.Event()
            stop_ev = threading.Event()
            with self._lock:
                self._active_jobs[job_id] = stop_ev
            hb = threading.Thread(
                target=self._heartbeat_loop, args=(job_id, stop_ev, lease_lost), name=f"hb-{job_id[:8]}", daemon=True,
            )
            hb.start()
            try:
                jobs.execute_job(
                    job_id,
                    lease_ok=lambda ev=lease_lost: not ev.is_set(),
                    worker_id=self.worker_id,
                )
            except Exception as exc:  # execute_job 内部已兜底，这里是最后防线
                logger.exception("执行任务 %s 异常：%s", job_id, exc)
            finally:
                # 正常完成、异常、未知 handler 与 lease 丢失都必须立刻终止心跳；
                # Event 会打断 wait，不依赖 join 的 2 秒超时。
                stop_ev.set()
                hb.join(timeout=2)
                with self._lock:
                    self._active_jobs.pop(job_id, None)
                logger.info("worker %s 完成任务 %s", self.worker_id, job_id)
            # 任务结束后立即尝试下一个（避免长任务后空转）
        logger.info("worker %s 槽位退出", self.worker_id)

    def _heartbeat_loop(self, job_id: str, stop_ev: threading.Event, lease_lost: threading.Event) -> None:
        interval = max(1.0, self.lease_seconds / 3.0)
        while not stop_ev.wait(interval) and not self._stop.is_set():
            try:
                rc = jobs.renew_job_lease(job_id, self.worker_id, self.lease_seconds)
            except Exception as exc:
                logger.warning("续租失败（job %s）：%s", job_id, exc)
                rc = 0
            if rc == 0:
                # 租约被回收：本 job 可能已被 recover_stale_jobs 重排给其它 worker。
                # 标记 lease_lost，execute_job 收尾时不会写 succeeded。
                logger.warning("job %s 租约丢失（可能已被判定失联重排），停止续租", job_id)
                lease_lost.set()
                return


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    worker = Worker()
    worker.start()
    logger.info("worker %s 退出", worker.worker_id)


if __name__ == "__main__":
    main()
