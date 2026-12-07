#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态账本：小时同步与周备**分开记账**，周备成功不清零小时失败。

PRD 要求"连续两次检查失败提示"，若周备把同一个 consecutiveFailures 清零，
小时同步连续失败会被掩盖 —— 这是复核指出的真实缺陷，所以分 scope 存。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

from mirrorlib import STATUS, GAPS, ensure_dir

STATUS_SCHEMA = 2


@contextlib.contextmanager
def _state_lock(root: Path):
    """状态账本独立锁：小时/周备不同业务锁下也串行读改写。"""
    ensure_dir(root)
    with open(root / ".lock-status", "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _blank_scope(kind: str) -> dict:
    return {
        "lastCheckAt": None, "lastSuccessAt": None,
        "lastContentAt": None, "lastRunKind": None,
        "consecutiveFailures": 0, "lastError": None,
        "sourceWatermark": None, "mirrorWatermark": None,
        "lastBackupWeek": None,
    }


def load_status(root: Path) -> dict:
    p = root / STATUS
    state = {"schemaVersion": STATUS_SCHEMA, "hourly": _blank_scope("hourly"),
             "weekly": _blank_scope("weekly"), "history": []}
    if not p.is_file():
        return state
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return state
    if "hourly" in raw and "weekly" in raw:
        state["hourly"].update(raw["hourly"])
        state["weekly"].update(raw["weekly"])
        state["history"] = raw.get("history", [])
        return state
    # 旧版扁平结构：视为小时状态，避免升级后丢历史
    for k in ("lastCheckAt", "lastSuccessAt", "lastContentAt", "lastRunKind",
              "consecutiveFailures", "lastError", "sourceWatermark", "mirrorWatermark"):
        if k in raw:
            state["hourly"][k] = raw[k]
    state["history"] = raw.get("history", [])
    return state


def save_status(root: Path, state: dict) -> None:
    ensure_dir(root)
    tmp = root / (STATUS + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, root / STATUS)


def record_check(root: Path, *, scope: str, ok: bool, watermark: str | None,
                 content_changed: bool, kind: str, error: str | None = None,
                 week: str | None = None) -> dict:
    if scope not in ("hourly", "weekly"):
        raise ValueError(f"未知 scope: {scope}")
    with _state_lock(root):
        st = load_status(root)
        s = st[scope]
        s["lastCheckAt"] = now_iso()
        s["lastRunKind"] = kind
        if ok:
            s["lastSuccessAt"] = s["lastCheckAt"]
            s["consecutiveFailures"] = 0
            s["lastError"] = None
            if watermark:
                s["sourceWatermark"] = watermark
            if content_changed:
                s["lastContentAt"] = s["lastCheckAt"]
                s["mirrorWatermark"] = watermark
            if scope == "weekly" and week:
                s["lastBackupWeek"] = week
        else:
            s["consecutiveFailures"] = s.get("consecutiveFailures", 0) + 1
            s["lastError"] = error
        hist = st.setdefault("history", [])
        signature = f"{scope}|{kind}|{(error or 'ok')[:120]}"
        if hist and hist[-1].get("signature") == signature:
            hist[-1]["count"] = hist[-1].get("count", 1) + 1
            hist[-1]["at"] = s["lastCheckAt"]
        else:
            hist.append({"signature": signature, "at": s["lastCheckAt"], "count": 1})
        del hist[:-30]
        save_status(root, st)
        return st


def iso_week_key(dt: datetime | date | None = None) -> str:
    if dt is None:
        dt = datetime.now(timezone.utc).astimezone()
    if isinstance(dt, datetime):
        dt = dt.date()
    y, w, _ = dt.isocalendar()
    return f"{y:04d}-W{w:02d}"


def week_index(key: str) -> int:
    """该 ISO 周周一的公历日序号；跨 52/53 周年天然正确。"""
    return monday_of_week(key).toordinal()


def monday_of_week(key: str) -> date:
    y, w = key.split("-W")
    return date.fromisocalendar(int(y), int(w), 1)


def week_from_index(idx: int) -> str:
    return iso_week_key(date.fromordinal(idx))


def prev_week_key(key: str) -> str:
    """上一 ISO 周。2027-W01 → 2026-W53（2026 为 53 周年），不硬编码 52。"""
    return week_from_index(week_index(key) - 7)


def compute_gaps(weekly_root: Path, current_week: str, keep: int = 5) -> dict:
    """列出应保留窗口内的缺失周；不虚构、不假装配齐。"""
    present = set()
    if weekly_root.is_dir():
        for p in weekly_root.iterdir():
            meta = p / "meta.json"
            if p.is_dir() and meta.is_file():
                try:
                    m = json.loads(meta.read_text(encoding="utf-8"))
                    if m.get("status") == "complete":
                        present.add(m.get("week"))
                except (ValueError, OSError):
                    pass
    idx = week_index(current_week)
    window = [week_from_index(idx - 7 * i) for i in range(keep)]
    missing = [w for w in window if w not in present]
    result = {
        "currentWeek": current_week,
        "expectedWindow": window,
        "present": sorted(present),
        "missing": missing,
        "complete": len(missing) == 0,
        "generatedAt": now_iso(),
    }
    if weekly_root.is_dir():
        (weekly_root / GAPS).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
