from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import pytest

from app.services import credit_ledger as ledger, credit_sources
from extra_cases.l7_credit_ledger import connect, schema


@pytest.fixture
def move_clock(monkeypatch):
    current = [datetime.fromisoformat("2026-12-17T12:00:00+08:00")]
    monkeypatch.setattr(credit_sources, "current_time", lambda: current[0])

    def move(value):
        current[0] = datetime.fromisoformat(value)

    return move


@pytest.fixture
def ledger_db(tmp_path):
    conn = connect(str(tmp_path / "ledger.db"))
    schema(conn)
    conn.execute("INSERT INTO users VALUES (1, 45), (2, 0)")
    conn.commit()
    yield conn
    conn.close()


def reserve(conn, key, amount, user_id=1):
    return ledger.reserve_hold(
        conn, user_id=user_id, billing_key=key, job_id=key, segment="A", duration_seconds=None,
        price_snapshot={"segment": "A", "amount": amount},
    )


def redeem(conn, amount):
    return ledger.adjust_credits(conn, user_id=1, amount=amount, billing_key="voucher:synthetic", note="合成兑换")


def test_gift_first_then_other_then_paid_and_partial_refund(ledger_db, move_clock):
    conn = ledger_db
    ledger.grant_signup_bonus(conn, user_id=1, verification_method="phone")
    assert redeem(conn, 500)["available_credits"] == 845

    first = reserve(conn, "hold-1", 100)
    assert first["available_credits"] == 745
    assert reserve(conn, "hold-1", 100)["reused"]
    with pytest.raises(ledger.LedgerError, match="其它用户"):
        reserve(conn, "hold-1", 100, user_id=2)
    assert ledger.wallet_breakdown(conn, 1) == {
        "available": 745, "gift_available": 200, "other_available": 45, "paid_available": 500,
        "expired_credits": 0, "expirations": [{"amount": 200, "expires_at": "2027-03-17T12:00:00+08:00"}],
    }
    assert ledger.release_hold(conn, billing_key="hold-1", reason="系统测试失败")["available_credits"] == 845
    assert ledger.release_hold(conn, billing_key="hold-1", reason="重复回调")["reused"]

    reserve(conn, "hold-2", 360)
    settled = ledger.settle_hold(conn, billing_key="hold-2", actual_amount=330)
    assert (settled["available_credits"], settled["released_amount"]) == (515, 30)
    assert ledger.settle_hold(conn, billing_key="hold-2", actual_amount=330)["reused"]
    result = ledger.wallet_breakdown(conn, 1)
    assert (result["gift_available"], result["other_available"], result["paid_available"]) == (0, 15, 500)
    assert ledger.available_credits(conn, 2) == 0
    assert ledger.reconcile_user(conn, 1)["ok"]


def test_expired_gift_cannot_be_reused_and_held_gift_keeps_original_deadline(ledger_db, move_clock):
    conn = ledger_db
    ledger.grant_signup_bonus(conn, user_id=1)
    move_clock("2027-03-17T11:59:59+08:00")
    assert reserve(conn, "fail", 100)["available_credits"] == 245
    assert reserve(conn, "partial", 75)["available_credits"] == 170
    move_clock("2027-03-17T12:00:00+08:00")
    assert ledger.available_credits(conn, 1) == 45
    with pytest.raises(ledger.LedgerError, match="可用 45"):
        reserve(conn, "after-expiry", 46)
    with pytest.raises(ledger.LedgerError, match="不能超过可用余额"):
        ledger.adjust_credits(conn, user_id=1, amount=-46, billing_key="admin:test-debit", note="合成调账")
    assert ledger.release_hold(conn, billing_key="fail", reason="系统测试失败")["available_credits"] == 45
    assert ledger.release_hold(conn, billing_key="fail", reason="重复失败")["reused"]
    settled = ledger.settle_hold(conn, billing_key="partial", actual_amount=60)
    assert (settled["available_credits"], settled["settled_amount"], settled["released_amount"]) == (45, 60, 15)
    assert ledger.wallet_breakdown(conn, 1)["expired_credits"] == 240
    assert redeem(conn, 500)["available_credits"] == 545
    assert ledger.available_credits(conn, 1) == 545
    assert ledger.reconcile_user(conn, 1)["ledger_total"] == 785


def test_legacy_balance_and_beijing_leap_month(ledger_db, move_clock):
    conn = ledger_db
    original_changes = conn.total_changes
    conn.execute("PRAGMA query_only=ON")
    assert ledger.wallet_breakdown(conn, 1)["other_available"] == 45
    assert ledger.available_credits(conn, 1) == 45
    assert conn.total_changes == original_changes and not conn.in_transaction
    conn.execute("PRAGMA query_only=OFF")

    move_clock("2024-10-30T13:00:00+08:00")
    ledger.grant_signup_bonus(conn, user_id=1)
    # 老赠分用上线基线保证过渡时间。后续实际到账在北京时间为 11 月 30 日。
    move_clock("2027-11-29T16:20:00+00:00")
    ledger.grant_signup_bonus(conn, user_id=2)
    assert ledger.wallet_breakdown(conn, 2)["expirations"] == [
        {"amount": 300, "expires_at": "2028-02-29T00:20:00+08:00"},
    ]
    move_clock("2027-03-16T23:59:59+08:00")
    assert ledger.wallet_breakdown(conn, 1)["expirations"] == [
        {"amount": 300, "expires_at": "2027-03-17T00:00:00+08:00"},
    ]
    assert ledger.available_credits(conn, 1) == 345
    move_clock("2027-03-17T00:00:00+08:00")
    assert ledger.available_credits(conn, 1) == 45
    move_clock("2028-02-29T00:20:00+08:00")
    assert ledger.available_credits(conn, 2) == 0


def test_concurrent_reservations_cannot_spend_expired_or_same_points(ledger_db, move_clock):
    conn = ledger_db
    ledger.grant_signup_bonus(conn, user_id=1)
    redeem(conn, 55)
    move_clock("2027-03-17T12:00:00+08:00")
    location = conn.execute("PRAGMA database_list").fetchone()["file"]
    barrier = Barrier(2)

    def claim(key):
        local = connect(location)
        try:
            barrier.wait(timeout=5)
            return reserve(local, key, 80)["available_credits"]
        except ledger.LedgerError as exc:
            assert "可用 20" in str(exc)
            return None
        finally:
            local.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("race-1", "race-2")))
    assert results.count(20) == results.count(None) == 1
    assert conn.execute("SELECT COUNT(*) FROM ledger_holds").fetchone()[0] == 1
    assert ledger.wallet_breakdown(conn, 1)["paid_available"] == 20


def test_failed_outer_transaction_rolls_back_reservation(ledger_db, move_clock):
    conn = ledger_db
    ledger.grant_signup_bonus(conn, user_id=1)
    conn.execute("BEGIN IMMEDIATE")
    reserve(conn, "rolled-back", 300)
    assert ledger.wallet_breakdown(conn, 1)["gift_available"] == 0
    conn.rollback()
    assert ledger.wallet_breakdown(conn, 1)["gift_available"] == 300
    assert not conn.execute("SELECT 1 FROM ledger_holds WHERE billing_key='rolled-back'").fetchone()


def test_subtitle_tier_details_follow_quote(monkeypatch):
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", '{"pricing_version":"test","A":15,"subtitle_tiers":{"long_multiplier":3}}')
    tiers = ledger.subtitle_price_tiers()
    assert tiers == {"standard_max_chars": 15000, "long_max_chars": 40000, "long_multiplier": 3, "extra_long_multiplier": 4}
    assert ledger.price_quote("A", subtitle_chars=15001)["amount"] == 45
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", '{"pricing_version":"test","subtitle_tiers":{"long_multiplier":5}}')
    with pytest.raises(ledger.LedgerError):
        ledger.subtitle_price_tiers()
