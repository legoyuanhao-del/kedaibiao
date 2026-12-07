#!/usr/bin/env python3
"""L7 正式积分账本的纯 SQLite 可执行验收。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.services.credit_ledger import (  # noqa: E402
    LedgerError,
    adjust_credits,
    migrate_opening_balances,
    price_quote,
    reconcile_user,
    release_hold,
    reserve_hold,
    settle_hold,
)


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE users (id INTEGER PRIMARY KEY, credits INTEGER NOT NULL);
        CREATE TABLE ledger_entries (
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, entry_type TEXT NOT NULL,
          amount INTEGER NOT NULL, balance_after INTEGER NOT NULL, billing_key TEXT NOT NULL,
          job_id TEXT, segment TEXT, price_snapshot_json TEXT NOT NULL, note TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(billing_key, entry_type)
        );
        CREATE TABLE ledger_holds (
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, billing_key TEXT NOT NULL UNIQUE,
          job_id TEXT NOT NULL, segment TEXT NOT NULL, amount INTEGER NOT NULL, price_snapshot_json TEXT NOT NULL,
          status TEXT NOT NULL, settled_amount INTEGER NOT NULL DEFAULT 0, released_amount INTEGER NOT NULL DEFAULT 0,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          settled_at TEXT, released_at TEXT
        );
        """
    )
    conn.commit()


def must(condition: bool, label: str) -> None:
    if not condition:
        raise AssertionError(label)
    print("[PASS]", label)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="biliup-l7-") as tmp:
        path = str(Path(tmp) / "ledger.db")
        conn = connect(path)
        schema(conn)
        conn.executemany("INSERT INTO users(id, credits) VALUES (?, ?)", [(1, 100), (2, 0), (3, 45), (4, 10)])
        conn.commit()
        must(migrate_opening_balances(conn) == {"migrated": 4, "skipped": 0}, "旧余额先形成期初分录再开放扣费")

        # 一期报价以测试配置为准，时长仍保留在价格快照中。
        os.environ["BLIH_PHASE1_PRICES_JSON"] = '{"pricing_version":"test-only","A":8,"B":22,"MOTION":10,"non_knowledge":5}'
        must(price_quote("A", 1800)["amount"] == 8 and price_quote("B", 1800)["amount"] == 22, "30:00 的 A/B 读取隔离配置 8/22")
        must(price_quote("A", 1801)["amount"] == 8 and price_quote("B", 1801)["duration_seconds"] == 1801, "超过 30:00 仍用配置价格并保留时长")
        must(price_quote("A", 20, non_knowledge=True)["amount"] == 5, "非知识 A 使用配置结算 5")

        # A 成功、同键重复、B 失败释放：恰好扣 A 8。
        reserve_hold(conn, user_id=1, billing_key="job-a", job_id="job-a", segment="A", duration_seconds=100)
        duplicate = reserve_hold(conn, user_id=1, billing_key="job-a", job_id="job-a", segment="A", duration_seconds=100)
        must(duplicate["reused"] and conn.execute("SELECT credits FROM users WHERE id=1").fetchone()[0] == 92, "重复预占不重复扣费")
        settle_hold(conn, billing_key="job-a")
        reserve_hold(conn, user_id=1, billing_key="job-b", job_id="job-b", segment="B", duration_seconds=100)
        release_hold(conn, billing_key="job-b", reason="B 失败")
        must(conn.execute("SELECT credits FROM users WHERE id=1").fetchone()[0] == 92, "A 成功 B 失败只保留 A 的 8 积分")
        must(settle_hold(conn, billing_key="job-a")["reused"], "成功回调重复时不重复结算")
        must(release_hold(conn, billing_key="job-b", reason="重复失败回调")["reused"], "失败回调重复时不重复返钱")

        # 非知识：启动按 8 预占，成功仅结算 5，退回 3。
        reserve_hold(conn, user_id=1, billing_key="non-knowledge", job_id="non-knowledge", segment="A", duration_seconds=1800)
        result = settle_hold(conn, billing_key="non-knowledge", non_knowledge=True)
        must(result["settled_amount"] == 5 and result["released_amount"] == 3, "非知识从 8 预占结算为 5 并释放 3")
        must(conn.execute("SELECT credits FROM users WHERE id=1").fetchone()[0] == 87, "非知识后的余额正确")

        # 0 余额不足：不写 hold、不产生负数余额。
        try:
            reserve_hold(conn, user_id=2, billing_key="zero", job_id="zero", segment="A", duration_seconds=1)
            raise AssertionError("0 余额应拒绝")
        except LedgerError:
            pass
        must(conn.execute("SELECT COUNT(*) FROM ledger_holds WHERE billing_key='zero'").fetchone()[0] == 0, "0 余额不会创建预占或负余额")

        # 期初迁移只对从未有账本分录的用户执行，重跑不重复记账。
        conn.execute("INSERT INTO users(id, credits) VALUES (5, 55)")
        conn.commit()
        first = migrate_opening_balances(conn, [5])
        again = migrate_opening_balances(conn, [5])
        must(first == {"migrated": 1, "skipped": 0} and again == {"migrated": 0, "skipped": 1}, "期初迁移一次性且可安全重跑")
        must(reconcile_user(conn, 5)["ok"], "期初余额与账本逐户对账一致")

        # 管理员调整可追溯且幂等。
        adjust_credits(conn, user_id=4, amount=20, billing_key="admin:seed-1", note="测试充值")
        repeat_adjust = adjust_credits(conn, user_id=4, amount=20, billing_key="admin:seed-1", note="重复请求")
        must(repeat_adjust["reused"] and conn.execute("SELECT credits FROM users WHERE id=4").fetchone()[0] == 30, "管理员同键调整仅入账一次")

        # 两个连接并发抢同一 billing_key：只有一次预占，余额不会被扣两次。
        start = threading.Barrier(3)
        outcomes: list[str] = []
        def concurrent_reserve() -> None:
            local = connect(path)
            try:
                start.wait()
                res = reserve_hold(local, user_id=3, billing_key="concurrent", job_id="concurrent", segment="A", duration_seconds=1)
                outcomes.append("reused" if res["reused"] else "created")
            finally:
                local.close()
        threads = [threading.Thread(target=concurrent_reserve) for _ in range(2)]
        for thread in threads:
            thread.start()
        start.wait()
        for thread in threads:
            thread.join()
        must(sorted(outcomes) == ["created", "reused"], "并发同键预占只有一个成功扣款")
        must(connect(path).execute("SELECT credits FROM users WHERE id=3").fetchone()[0] == 37, "并发预占后余额只减少一次 8")

        # 所有测试用户都满足“余额 = 流水金额和”。
        for user_id in (1, 3, 4):
            must(reconcile_user(conn, user_id)["ok"], f"用户 {user_id} 的正式账本可对账")
        conn.close()
    print("L7 credit ledger acceptance: PASS")


if __name__ == "__main__":
    main()
