#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态显示：小时同步与周备分开呈现；周备成功不清零小时连续失败。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mirrorlib import CURRENT_LINK, MANIFEST
from statelib import load_status, compute_gaps, iso_week_key


def build(root: Path, keep: int = 5) -> dict:
    st = load_status(root)
    hourly, weekly = st.get("hourly", {}), st.get("weekly", {})
    mirror = root / "mirror"
    cur = mirror / CURRENT_LINK
    mirror_wm = None
    if cur.is_symlink() and (cur / MANIFEST).is_file():
        _m = json.loads((cur / MANIFEST).read_text(encoding="utf-8"))
        mirror_wm = _m.get("dataWatermark")
    gaps = compute_gaps(root / "weekly", iso_week_key(), keep)
    stale = hourly.get("consecutiveFailures", 0) >= 2
    weekly_bad = weekly.get("consecutiveFailures", 0) > 0
    return {
        "hourly": {
            "lastCheckAt": hourly.get("lastCheckAt"),
            "lastSuccessAt": hourly.get("lastSuccessAt"),
            "lastContentAt": hourly.get("lastContentAt"),
            "consecutiveFailures": hourly.get("consecutiveFailures", 0),
            "lastError": hourly.get("lastError"),
            "sourceWatermark": hourly.get("sourceWatermark"),
        },
        "weekly": {
            "lastCheckAt": weekly.get("lastCheckAt"),
            "lastSuccessAt": weekly.get("lastSuccessAt"),
            "lastBackupWeek": weekly.get("lastBackupWeek"),
            "consecutiveFailures": weekly.get("consecutiveFailures", 0),
            "lastError": weekly.get("lastError"),
        },
        "mirrorWatermark": mirror_wm,
        "needsAttention": stale or weekly_bad or not gaps["complete"],
        "stale": stale,
        "weeklyWindow": {
            "currentWeek": gaps["currentWeek"],
            "present": gaps["present"],
            "missing": gaps["missing"],
            "complete": gaps["complete"],
        },
        "human": _human(hourly, weekly, mirror_wm, gaps, stale, weekly_bad),
    }


def _human(hourly, weekly, mirror_wm, gaps, stale, weekly_bad) -> str:
    lines = [
        "【小时同步】",
        f"  最后检查: {hourly.get('lastCheckAt') or '从未'}",
        f"  最后成功: {hourly.get('lastSuccessAt') or '从未'}",
        f"  最后内容更新: {hourly.get('lastContentAt') or '从未'}",
        f"  镜像水位: {mirror_wm or '无镜像'}",
        f"  连续失败: {hourly.get('consecutiveFailures', 0)}"
        + (f"（{hourly.get('lastError')}）" if hourly.get("lastError") else ""),
        "【周备】",
        f"  最后检查: {weekly.get('lastCheckAt') or '从未'}",
        f"  最近成功周: {weekly.get('lastBackupWeek') or '从未'}",
        f"  连续失败: {weekly.get('consecutiveFailures', 0)}"
        + (f"（{weekly.get('lastError')}）" if weekly.get("lastError") else ""),
        f"  五周窗口 {gaps['currentWeek']}: 有 {len(gaps['present'])} 份，"
        + (f"缺 {len(gaps['missing'])} 周: {', '.join(gaps['missing'])}"
           if gaps["missing"] else "无缺口"),
    ]
    if stale:
        lines.append("⚠ 小时同步连续两次检查失败，需负责人关注")
    if weekly_bad:
        lines.append("⚠ 周备最近一次失败（未生成完整恢复点）")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--keep", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    out = build(Path(args.root), args.keep)
    print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else out["human"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
