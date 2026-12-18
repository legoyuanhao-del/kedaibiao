"""按原账本流水恢复积分来源，过期只影响可用金额。"""
from __future__ import annotations

import calendar
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))
GIFT_POLICY_START = datetime(2026, 12, 17, tzinfo=BEIJING)


def current_time() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _gift_expiry(credited_at: datetime) -> datetime:
    local = max(credited_at.astimezone(BEIJING), GIFT_POLICY_START)
    year_delta, month = divmod(local.month - 1 + 3, 12)
    year, month = local.year + year_delta, month + 1
    return local.replace(year=year, month=month, day=min(local.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class Source:
    kind: str
    expires_at: datetime | None = None


OTHER = Source("other")
PAID = Source("paid")
_PRIORITY = {"gift": 0, "other": 1, "paid": 2}


class CreditSources:
    def __init__(self) -> None:
        self.balances: dict[Source, int] = {}

    def add(self, source: Source, amount: int) -> None:
        if amount:
            self.balances[source] = self.balances.get(source, 0) + amount

    def spend(self, amount: int, at: datetime) -> list[tuple[Source, int]]:
        """恢复扣减顺序。过期批次只用于归位旧代码已写入的扣款。"""
        if not amount:
            return []

        def priority(source: Source) -> tuple[bool, int, datetime]:
            expires_at = source.expires_at
            return bool(expires_at and expires_at <= at), _PRIORITY[source.kind], expires_at or at

        allocations = []
        for source in sorted(self.balances, key=priority):
            available = self.balances[source]
            drawn = min(amount, available)
            allocations.append((source, drawn))
            if drawn == available:
                del self.balances[source]
            else:
                self.balances[source] -= drawn
            amount -= drawn
            if not amount:
                break
        return allocations

    def available(self, at: datetime) -> int:
        return sum(amount for source, amount in self.balances.items()
                   if source.expires_at is None or source.expires_at > at)

    def breakdown(self, at: datetime) -> dict:
        totals = dict.fromkeys(_PRIORITY, 0)
        expirations = []
        expired = 0
        for source, amount in self.balances.items():
            if source.expires_at is not None:
                if source.expires_at <= at:
                    expired += amount
                    continue
                expirations.append({"amount": amount, "expires_at": source.expires_at.isoformat()})
            totals[source.kind] += amount
        return {"available": sum(totals.values()), "gift_available": totals["gift"],
                "paid_available": totals["paid"], "other_available": totals["other"],
                "expired_credits": expired, "expirations": sorted(expirations, key=lambda entry: entry["expires_at"])}


def _restore(wallet: CreditSources, reserved: list[tuple[Source, int]], amount: int) -> None:
    # 部分成功仍先花赠分，尾部未结算的积分按原来源退回。
    for source, reserved_amount in reversed(reserved):
        returned = min(amount, reserved_amount)
        wallet.add(source, returned)
        amount -= returned
        if not amount:
            return
    # 旧记录只有退款、缺少预占来源时，仍保留实退金额。
    wallet.add(OTHER, amount)


def available(conn: sqlite3.Connection, user_id: int, at: datetime) -> int | None:
    """没有已到期赠分的账户可以直接读取账面余额。"""
    cursor = conn.cursor()
    cursor.row_factory = None
    row = cursor.execute(
        """
        SELECT u.credits, e.created_at FROM users AS u
        LEFT JOIN ledger_entries AS e ON e.user_id=u.id AND e.billing_key=?
            AND e.entry_type='admin_adjust' AND e.amount>0
        WHERE u.id=?
        """,
        (f"signup_bonus:{int(user_id)}", int(user_id)),
    ).fetchone()
    if row is None:
        return None
    balance, created_at = row
    credited_at = _timestamp(created_at)
    if credited_at is None or _gift_expiry(credited_at) > at or not balance:
        return max(0, int(balance or 0))
    wallet = replay(conn, user_id, at)
    return wallet.available(at) if wallet is not None else None


def replay(conn: sqlite3.Connection, user_id: int, at: datetime) -> CreditSources | None:
    """在一条只读查询内获取整户流水与缓存总额，兼容历史期初余额。"""
    cursor = conn.cursor()
    cursor.row_factory = None
    rows = cursor.execute(
        """
        SELECT u.credits, e.entry_type, e.amount, e.balance_after, e.billing_key, e.created_at
        FROM users AS u LEFT JOIN ledger_entries AS e ON e.user_id=u.id
        WHERE u.id=? ORDER BY e.id
        """,
        (int(user_id),),
    )
    wallet = CreditSources()
    reserved: dict[str, list[tuple[Source, int]]] = {}
    booked = None
    settled_key = None
    signup_key = f"signup_bonus:{int(user_id)}"
    for balance, entry_type, amount, balance_after, key, created_at in rows:
        if entry_type is None:
            booked = int(balance or 0)
            continue
        if booked is None:
            booked = int(balance or 0)
            wallet.add(OTHER, max(0, balance_after - amount))
        if settled_key is not None:
            if entry_type != "release" or key != settled_key:
                reserved.pop(settled_key, None)
            settled_key = None
        if amount < 0:
            allocations = wallet.spend(-amount, _timestamp(created_at) or GIFT_POLICY_START)
            if entry_type == "reserve" and key:
                reserved[key] = allocations
        elif entry_type == "release" and amount > 0:
            _restore(wallet, reserved.pop(key, []), amount)
        elif amount > 0:
            source = OTHER
            if entry_type == "admin_adjust" and key == signup_key:
                credited_at = _timestamp(created_at)
                if credited_at is not None:
                    source = Source("gift", _gift_expiry(credited_at))
            elif entry_type == "admin_adjust" and (key or "").startswith("voucher:"):
                source = PAID
            wallet.add(source, amount)
        elif entry_type == "settle":
            # 有差额的结算分录后紧跟退款，下一条要用到原预占来源。
            settled_key = key
    if booked is None:
        return None
    discrepancy = booked - sum(wallet.balances.values())
    if discrepancy >= 0:
        wallet.add(OTHER, discrepancy)
    else:
        wallet.spend(-discrepancy, at)
    return wallet
