"""L7 正式积分账本（纯 SQLite 服务）。

本模块不打开数据库、不依赖 HTTP 或当前请求身份；调用方必须把同一个 SQLite
连接传进来。这样 worker 在最终发布事务里调用 ``settle_hold`` 时，积分结算、
正式产物发布和 jobs 终态可以作为同一笔提交落库。

所需表契约（由数据库迁移创建）：

``ledger_entries``
  id, user_id, entry_type, amount, balance_after, billing_key, job_id, segment,
  price_snapshot_json, note, created_at,
  UNIQUE(billing_key, entry_type)

``ledger_holds``
  id, user_id, billing_key, job_id, segment, amount, price_snapshot_json, status,
  settled_amount, released_amount, created_at, updated_at, settled_at, released_at,
  UNIQUE(billing_key)

``users.credits`` 是原账本总额。预占时先从它扣掉；成功结算只是把
预占定性为实际消费（不再二次扣款），失败/取消或非知识差额才加回余额。
因此 ``SUM(ledger_entries.amount)`` 始终应等于 ``users.credits``；有效可用额
由 ``available_credits`` 从同一账本扣除已过期部分。
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from . import credit_sources


SEGMENT_A = "A"
SEGMENT_B = "B"
ARTICLE_SEGMENTS = ("P", SEGMENT_A, SEGMENT_B)
SIGNUP_BONUS_AMOUNT = 300
_DEFAULT_SUBTITLE_TIERS = {
    "standard_max_chars": 15_000, "long_max_chars": 40_000,
    "long_multiplier": 2, "extra_long_multiplier": 4,
}
_MAX_INTEGER = 2**63 - 1


class LedgerError(RuntimeError):
    """账本动作不合法（余额不足、键冲突或终态不允许再变更）。"""


def normalize_duration_seconds(value: int | float | None) -> int | None:
    """未知时长保持未知；已知值只接受非负整数秒，不按时长推断价格。"""
    if value is None:
        return None
    try:
        duration = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LedgerError("视频时长必须是非负整数秒或未知") from exc
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()) or duration < 0:
        raise LedgerError("视频时长必须是非负整数秒或未知")
    return duration


def stored_subtitle_chars(conn: sqlite3.Connection, video_id: int) -> int:
    """按服务端最新入库的纯文本，用 Python Unicode 字符和 strip 计数。"""
    row = conn.execute(
        "SELECT content_text FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1",
        (video_id,),
    ).fetchone()
    return len(str(_row_value(row, "content_text") or "").strip())


def _validated_subtitle_tiers(config: dict[str, Any]) -> dict[str, int]:
    overrides = config.get("subtitle_tiers", {})
    if not isinstance(overrides, dict) or overrides.keys() - _DEFAULT_SUBTITLE_TIERS.keys():
        raise LedgerError("字幕字数档位配置无效，暂不可申请")
    tiers = {**_DEFAULT_SUBTITLE_TIERS, **overrides}
    if any(type(value) is not int or value <= 0 for value in tiers.values()):
        raise LedgerError("字幕字数档位配置无效，暂不可申请")
    if (tiers["standard_max_chars"] >= tiers["long_max_chars"]
            or not 1 < tiers["long_multiplier"] < tiers["extra_long_multiplier"]):
        raise LedgerError("字幕字数档位配置无效，暂不可申请")
    return tiers


def _price_config() -> dict[str, Any]:
    try:
        config = json.loads(os.environ.get("BLIH_PHASE1_PRICES_JSON", ""))
    except (ValueError, TypeError):
        raise LedgerError("尚未配置一期价格，暂不可申请") from None
    version = config.get("pricing_version") if isinstance(config, dict) else None
    if not isinstance(version, str) or not version.strip():
        raise LedgerError("尚未配置有效价格版本，暂不可申请")
    return config


def subtitle_price_tiers() -> dict[str, int]:
    """返回报价使用的字幕字数档位。"""
    return _validated_subtitle_tiers(_price_config())


def _subtitle_tier(config: dict[str, Any], chars: int) -> tuple[str, int]:
    tiers = _validated_subtitle_tiers(config)
    if chars <= tiers["standard_max_chars"]:
        return "standard", 1
    if chars <= tiers["long_max_chars"]:
        return "long", tiers["long_multiplier"]
    return "extra_long", tiers["extra_long_multiplier"]


def price_quote(
    segment: str, duration_seconds: int | float | None = None, *,
    subtitle_chars: int = 0, non_knowledge: bool = False,
) -> dict[str, Any]:
    """读取明确配置的价格，正式请求的字幕字数由服务端读取。"""
    duration_seconds = normalize_duration_seconds(duration_seconds)
    normalized = str(segment).upper()
    if normalized not in (*ARTICLE_SEGMENTS, "MOTION"):
        raise LedgerError("未知计费项目")
    if type(subtitle_chars) is not int or not 0 <= subtitle_chars <= _MAX_INTEGER:
        raise LedgerError("字幕字数无效")
    config = _price_config()
    version = config["pricing_version"]
    base_amount = config.get(normalized)
    if type(base_amount) is not int or base_amount <= 0:
        raise LedgerError("申请价格必须明确配置为正整数积分，暂不可申请")
    non_amount = config.get("non_knowledge", 0)
    if (type(non_amount) is not int or not 0 <= non_amount <= _MAX_INTEGER
            or (normalized == "A" and non_amount > base_amount)):
        raise LedgerError("非知识结算策略无效，暂不可申请")
    if non_knowledge and normalized != "A":
        raise LedgerError("非知识结算仅适用于全文项目")
    tier, multiplier = _subtitle_tier(config, subtitle_chars) if normalized in ARTICLE_SEGMENTS else ("configured", 1)
    amount = non_amount if non_knowledge else base_amount * multiplier
    if amount > _MAX_INTEGER:
        raise LedgerError("申请价格超出积分账本范围，暂不可申请")
    return {"segment": normalized, "duration_seconds": duration_seconds, "base_amount": base_amount,
            "multiplier": multiplier, "tier": tier, "subtitle_chars": subtitle_chars, "amount": amount,
            "currency": "site_credits", "pricing_version": version, "non_knowledge_amount": non_amount}


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _json(value: dict[str, Any] | None) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def _atomic(conn: sqlite3.Connection) -> Iterator[None]:
    """只在调用方尚未开启事务时负责 BEGIN IMMEDIATE/提交。

    SQLite 同时只能有一个写者。BEGIN IMMEDIATE 让余额检查和扣减之间没有竞态；
    若上层（例如 worker 发布收尾）已开启事务，则加入它，保持所有事实同生共死。
    """
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise
    else:
        if owns_transaction:
            conn.commit()


def _user_credits(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute("SELECT credits FROM users WHERE id=?", (int(user_id),)).fetchone()
    if row is None:
        raise LedgerError("用户不存在")
    return int(_row_value(row, "credits", 0))


def _available_credits_at(conn: sqlite3.Connection, user_id: int, at: datetime) -> int:
    available = credit_sources.available(conn, user_id, at)
    if available is None:
        raise LedgerError("用户不存在")
    return available


def available_credits(conn: sqlite3.Connection, user_id: int) -> int:
    """给报价、余额显示使用的有效余额。"""
    return _available_credits_at(conn, user_id, credit_sources.current_time())


def wallet_breakdown(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """只读查询可用积分来源、下一批到期时间及已过期余额。"""
    now = credit_sources.current_time()
    wallet = credit_sources.replay(conn, user_id, now)
    if wallet is None:
        raise LedgerError("用户不存在")
    return wallet.breakdown(now)


def _entry_exists(conn: sqlite3.Connection, billing_key: str, entry_type: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM ledger_entries WHERE billing_key=? AND entry_type=?",
        (billing_key, entry_type),
    ).fetchone() is not None


def _insert_entry(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    entry_type: str,
    amount: int,
    balance_after: int,
    billing_key: str,
    job_id: str | None,
    segment: str | None,
    price_snapshot: dict[str, Any] | None,
    note: str | None,
    created_at: datetime | None = None,
) -> None:
    timestamp = created_at.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ") if created_at else None
    conn.execute(
        """
        INSERT INTO ledger_entries
        (user_id, entry_type, amount, balance_after, billing_key, job_id, segment, price_snapshot_json, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))
        """,
        (int(user_id), entry_type, int(amount), int(balance_after), billing_key, job_id, segment,
         _json(price_snapshot), note, timestamp),
    )


def reserve_hold(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    billing_key: str,
    job_id: str,
    segment: str,
    duration_seconds: int | float | None,
    note: str | None = None,
    price_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """原子预占本任务正常价；同一 billing_key 永远只扣一次。

    返回 ``reused=True`` 表示重复点击/worker 恢复，调用方必须继续使用原 hold，
    不能再尝试另外扣点。
    """
    if not billing_key or not job_id:
        raise LedgerError("billing_key 和 job_id 均不能为空")
    # 两张现役账本的 SQLite CHECK 只收 A/B/MOTION。P 在既有正文类别下存储，
    # 独立身份由冻结快照和任务的 :P 键记录，结算与退款始终按完整操作键进行。
    storage_segment = "A" if segment == "P" else segment
    with _atomic(conn):
        existing = conn.execute("SELECT * FROM ledger_holds WHERE billing_key=?", (billing_key,)).fetchone()
        if existing is not None:
            if int(_row_value(existing, "user_id")) != int(user_id):
                raise LedgerError("billing_key 已被其它用户占用")
            snapshot = json.loads(_row_value(existing, "price_snapshot_json") or "{}")
            if (_row_value(existing, "job_id") != job_id
                    or _row_value(existing, "segment") != storage_segment
                    or snapshot.get("segment", storage_segment) != segment):
                raise LedgerError("billing_key 已绑定其它任务或计费项目")
            return {
                "billing_key": billing_key,
                "hold_status": _row_value(existing, "status"),
                "reserved_amount": int(_row_value(existing, "amount", 0)),
                "reused": True,
            }
        quote = dict(price_snapshot) if price_snapshot is not None else price_quote(segment, duration_seconds)
        amount = quote.get("amount")
        if quote.get("segment") != segment or isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise LedgerError("无效价格快照")
        now = credit_sources.current_time()
        available = _available_credits_at(conn, user_id, now)
        if available < amount:
            raise LedgerError(f"积分不足：需要 {amount}，可用 {available}")
        balance = _user_credits(conn, user_id)
        if balance:
            migrate_opening_balances(conn, [user_id])
        balance_after = balance - amount
        conn.execute("UPDATE users SET credits=? WHERE id=?", (balance_after, int(user_id)))
        conn.execute(
            """
            INSERT INTO ledger_holds
            (user_id, billing_key, job_id, segment, amount, price_snapshot_json, status, settled_amount, released_amount)
            VALUES (?, ?, ?, ?, ?, ?, 'reserved', 0, 0)
            """,
            (int(user_id), billing_key, job_id, storage_segment, amount, _json(quote)),
        )
        _insert_entry(
            conn, user_id=user_id, entry_type="reserve", amount=-amount,
            balance_after=balance_after, billing_key=billing_key, job_id=job_id,
            segment=storage_segment, price_snapshot=quote, note=note or "任务启动预占", created_at=now,
        )
        return {"billing_key": billing_key, "hold_status": "reserved", "reserved_amount": amount, "available_credits": available - amount, "reused": False}


def settle_hold(
    conn: sqlite3.Connection,
    *,
    billing_key: str,
    non_knowledge: bool = False,
    actual_amount: int | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """将有效预占结算一次；非知识按预占时的策略退回差额。

    预占已从可用余额减去，所以 ``settle`` 分录金额为 0，只标记“这笔预占已
    成为消费”。这样成功路径不会二次扣款，且失败释放后无法再成功结算。
    """
    with _atomic(conn):
        hold = conn.execute("SELECT * FROM ledger_holds WHERE billing_key=?", (billing_key,)).fetchone()
        if hold is None:
            raise LedgerError("找不到待结算预占")
        status = str(_row_value(hold, "status"))
        reserved = int(_row_value(hold, "amount", 0))
        user_id = int(_row_value(hold, "user_id"))
        if status == "settled":
            return {"billing_key": billing_key, "hold_status": "settled", "settled_amount": int(_row_value(hold, "settled_amount", 0)), "reused": True}
        if status != "reserved":
            raise LedgerError(f"预占当前为 {status}，不能结算")
        segment = str(_row_value(hold, "segment") or "")
        snapshot = json.loads(_row_value(hold, "price_snapshot_json", "{}") or "{}")
        if non_knowledge:
            if snapshot.get("segment", segment) != "A":
                raise LedgerError("非知识结算仅适用于全文项目")
            target_amount = int(snapshot.get("non_knowledge_amount", 0))
        else:
            target_amount = reserved if actual_amount is None else int(actual_amount)
        if target_amount < 0 or target_amount > reserved:
            raise LedgerError("结算金额必须在 0 到预占金额之间")
        now = credit_sources.current_time()
        # 同一事务先插零额结算标记；唯一键同时守住 worker 恢复的重复回调。
        if not _entry_exists(conn, billing_key, "settle"):
            balance = _user_credits(conn, user_id)
            _insert_entry(
                conn, user_id=user_id, entry_type="settle", amount=0, balance_after=balance,
                billing_key=billing_key, job_id=_row_value(hold, "job_id"), segment=segment,
                price_snapshot=snapshot, note=note or "正式产物发布，预占转为结算", created_at=now,
            )
        refund = reserved - target_amount
        balance_after = _user_credits(conn, user_id)
        if refund:
            if _entry_exists(conn, billing_key, "release"):
                raise LedgerError("结算差额释放分录已存在，账本状态异常")
            balance_after += refund
            conn.execute("UPDATE users SET credits=? WHERE id=?", (balance_after, user_id))
            _insert_entry(
                conn, user_id=user_id, entry_type="release", amount=refund, balance_after=balance_after,
                billing_key=billing_key, job_id=_row_value(hold, "job_id"), segment=segment,
                price_snapshot=snapshot, note="非知识结算差额释放" if non_knowledge else "结算差额释放",
                created_at=now,
            )
        conn.execute(
            """
            UPDATE ledger_holds
            SET status='settled', settled_amount=?, released_amount=?, settled_at=CURRENT_TIMESTAMP,
                updated_at=CURRENT_TIMESTAMP
            WHERE billing_key=? AND status='reserved'
            """,
            (target_amount, refund, billing_key),
        )
        return {"billing_key": billing_key, "hold_status": "settled", "settled_amount": target_amount,
                "released_amount": refund, "available_credits": _available_credits_at(conn, user_id, now),
                "reused": False}


def release_hold(conn: sqlite3.Connection, *, billing_key: str, reason: str) -> dict[str, Any]:
    """按原来源与有效期完整释放，重复回调不重复退款。"""
    with _atomic(conn):
        hold = conn.execute("SELECT * FROM ledger_holds WHERE billing_key=?", (billing_key,)).fetchone()
        if hold is None:
            raise LedgerError("找不到待释放预占")
        status = str(_row_value(hold, "status"))
        if status == "released":
            return {"billing_key": billing_key, "hold_status": "released", "released_amount": int(_row_value(hold, "released_amount", 0)), "reused": True}
        if status != "reserved":
            raise LedgerError(f"预占当前为 {status}，不能释放")
        amount = int(_row_value(hold, "amount", 0))
        user_id = int(_row_value(hold, "user_id"))
        if _entry_exists(conn, billing_key, "release"):
            raise LedgerError("释放分录已存在，账本状态异常")
        now = credit_sources.current_time()
        balance_after = _user_credits(conn, user_id) + amount
        conn.execute("UPDATE users SET credits=? WHERE id=?", (balance_after, user_id))
        _insert_entry(
            conn, user_id=user_id, entry_type="release", amount=amount, balance_after=balance_after,
            billing_key=billing_key, job_id=_row_value(hold, "job_id"), segment=_row_value(hold, "segment"),
            price_snapshot=json.loads(_row_value(hold, "price_snapshot_json", "{}") or "{}"),
            note=reason, created_at=now,
        )
        conn.execute(
            """
            UPDATE ledger_holds SET status='released', released_amount=?, released_at=CURRENT_TIMESTAMP,
                updated_at=CURRENT_TIMESTAMP WHERE billing_key=? AND status='reserved'
            """,
            (amount, billing_key),
        )
        return {"billing_key": billing_key, "hold_status": "released", "released_amount": amount,
                "available_credits": _available_credits_at(conn, user_id, now), "reused": False}


def adjust_credits(conn: sqlite3.Connection, *, user_id: int, amount: int, billing_key: str, note: str) -> dict[str, Any]:
    """管理员增减积分；负数不得把可用余额扣成负数，重复键只执行一次。"""
    if not billing_key:
        raise LedgerError("管理员调整必须有可追溯 billing_key")
    amount = int(amount)
    with _atomic(conn):
        existing = conn.execute(
            "SELECT user_id, amount FROM ledger_entries WHERE billing_key=? AND entry_type='admin_adjust'",
            (billing_key,),
        ).fetchone()
        if existing is not None:
            if int(_row_value(existing, "user_id")) != int(user_id) or int(_row_value(existing, "amount")) != amount:
                raise LedgerError("操作键已绑定其它账号或积分金额")
            return {"billing_key": billing_key, "amount": int(_row_value(existing, "amount", 0)),
                    "available_credits": available_credits(conn, user_id), "reused": True}
        now = credit_sources.current_time()
        balance = _user_credits(conn, user_id)
        balance_after = balance + amount
        if balance_after < 0:
            raise LedgerError("管理员调整不能让余额为负")
        if amount < 0 and _available_credits_at(conn, user_id, now) < -amount:
            raise LedgerError("管理员调整不能超过可用余额")
        if balance:
            migrate_opening_balances(conn, [user_id])
        conn.execute("UPDATE users SET credits=? WHERE id=?", (balance_after, int(user_id)))
        _insert_entry(
            conn, user_id=user_id, entry_type="admin_adjust", amount=amount, balance_after=balance_after,
            billing_key=billing_key, job_id=None, segment=None, price_snapshot=None, note=note, created_at=now,
        )
        return {"billing_key": billing_key, "amount": amount,
                "available_credits": _available_credits_at(conn, user_id, now), "reused": False}


def signup_bonus_amount() -> int:
    raw = os.environ.get("BLIH_SIGNUP_BONUS_AMOUNT")
    if raw is not None:
        try:
            value = int(raw)
            if 0 < value <= _MAX_INTEGER:
                return value
        except ValueError:
            pass
    return SIGNUP_BONUS_AMOUNT


# 账单输出使用逻辑分项，即使现役账本列的受限值仍是 A。
LEDGER_DISPLAY_SEGMENT = "CASE WHEN segment='A' AND substr(billing_key, -2)=':P' THEN 'P' ELSE segment END AS segment"


def signup_bonus_billing_key(user_id: int) -> str:
    """同一用户终身只对应一个赠送操作键。"""
    return f"signup_bonus:{int(user_id)}"


def grant_signup_bonus(conn: sqlite3.Connection, *, user_id: int, verification_method: str = "email") -> dict[str, Any]:
    """身份首次验证赠分，复用不可变 admin_adjust 分录及用户专属操作键。"""
    amount = signup_bonus_amount()
    billing_key = signup_bonus_billing_key(user_id)
    with _atomic(conn):
        existing = conn.execute(
            "SELECT amount FROM ledger_entries WHERE billing_key=? AND user_id=? AND entry_type='admin_adjust'",
            (billing_key, user_id),
        ).fetchone()
        if existing is not None:
            # 老用户按当时的金额领取过，配置变动也视为已完成。
            amount = int(_row_value(existing, "amount"))
        method_label = "手机号" if verification_method == "phone" else "邮箱"
        return adjust_credits(
            conn, user_id=int(user_id), amount=amount, billing_key=billing_key,
            note=f"{method_label}验证通过赠送{amount}站内积分",
        )


def has_signup_bonus(conn: sqlite3.Connection, user_id: int) -> bool:
    """查询该用户是否已写入赠送分录（只读，不修账）。"""
    return conn.execute(
        "SELECT 1 FROM ledger_entries WHERE billing_key=? AND entry_type='admin_adjust'",
        (signup_bonus_billing_key(user_id),),
    ).fetchone() is not None


def migrate_opening_balances(conn: sqlite3.Connection, user_ids: Iterable[int] | None = None) -> dict[str, int]:
    """把旧 users.credits 固化成一次期初分录；已有真实分录的用户绝不补写。"""
    requested = tuple(int(user_id) for user_id in user_ids) if user_ids is not None else ()
    with _atomic(conn):
        if requested:
            placeholders = ",".join("?" for _ in requested)
            users = conn.execute(f"SELECT id, credits FROM users WHERE id IN ({placeholders})", requested).fetchall()
        else:
            users = conn.execute("SELECT id, credits FROM users ORDER BY id").fetchall()
        migrated = skipped = 0
        for user in users:
            user_id = int(_row_value(user, "id"))
            has_any = conn.execute("SELECT 1 FROM ledger_entries WHERE user_id=? LIMIT 1", (user_id,)).fetchone()
            if has_any:
                skipped += 1
                continue
            balance = int(_row_value(user, "credits", 0))
            key = f"opening:{user_id}"
            _insert_entry(
                conn, user_id=user_id, entry_type="opening", amount=balance, balance_after=balance,
                billing_key=key, job_id=None, segment=None,
                price_snapshot={"migration": "L7-opening-balance"}, note="L7 上线时旧余额期初迁移",
            )
            migrated += 1
        return {"migrated": migrated, "skipped": skipped}


def reconcile_user(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """返回余额与流水和的可审计对账结果，不修账、不掩盖差异。"""
    row = conn.execute(
        """
        SELECT credits,
            (SELECT COALESCE(SUM(amount), 0) FROM ledger_entries WHERE user_id=u.id) AS ledger_total,
            (SELECT COUNT(*) FROM ledger_entries WHERE user_id=u.id) AS entry_count,
            (SELECT COALESCE(SUM(amount), 0) FROM ledger_holds WHERE user_id=u.id AND status='reserved') AS pending
        FROM users AS u WHERE id=?
        """,
        (int(user_id),),
    ).fetchone()
    if row is None:
        raise LedgerError("用户不存在")
    balance = int(row["credits"])
    ledger_total = int(row["ledger_total"])
    return {
        "user_id": int(user_id), "available_credits": balance, "ledger_total": ledger_total,
        "entry_count": int(row["entry_count"]),
        "pending_holds": int(row["pending"]),
        "ok": balance == ledger_total,
        "difference": balance - ledger_total,
    }
