#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第七轮定点收口验收：只验本轮复核点名的三处 + 两处互斥。

对应《第六轮独立复核与收口要求》（返修9bfb复核与最后收口.md）：
  A 坏清单不得覆盖旧缓存（清单提交前校验 + 整组提交，失败保全旧组）
  B 同周恢复点必须比对**完整恢复集合**（不只 contentId）
  C 真实领取状态 leased / retry_wait / execution_unknown 不得触发传输
  D 远端入口与共用缓存的互斥边界
  E 任务状态集合与现役状态机一致（不是照测试样本枚举）

原则：不重跑已通过的整轮动画制作验收；只跑本轮的定点反例。
远端仍用 fixture_remote（只替换 ssh/rsync 传输），执行器 `sync_once._run` 与
入口 `remote_entry.sh` 都是真实的；并发用例真的起两个进程。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parents[1]
SYNC = ROOT / "scripts" / "sync"
sys.path.insert(0, str(SYNC))
OUT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])
WORK = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "work"
BASELINE_ROOT = Path(os.environ.get("BILIUP_REPO") or ROOT).resolve()

import datalib                     # noqa: E402
import export_bundle               # noqa: E402
import mirrorlib as ml             # noqa: E402
import transfer                    # noqa: E402
import weekly_backup               # noqa: E402
from fixture_remote import ENTRY, EXPORT_SCRIPT, LocalRemote, mount_point_of  # noqa: E402
from fixture_base import Env, build_source, get_baseline                     # noqa: E402

RESULTS = []


def record(case: str, ok: bool, detail: str) -> None:
    RESULTS.append({"case": case, "pass": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {case} — {detail}")


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def edit(db: Path, sql: str, params=()) -> None:
    con = sqlite3.connect(db)
    with con:
        con.execute(sql, params)
    con.close()


def cache_state(cache: Path) -> dict:
    """缓存"库 + 文件 + 清单 + meta"的指纹，用于判断失败后有没有被动过。"""
    out = {"db": {}, "files": {}, "bundle": None, "authority": None, "meta": None}
    for name in ("app.db", "llm_calls.db"):
        p = cache / name
        out["db"][name] = sha(p) if p.is_file() else None
    for p in sorted(cache.rglob("*")):
        if p.is_file() and p.name not in ("app.db", "llm_calls.db", "bundle.json",
                                          "authority.json", ".bundle-meta.json"):
            out["files"][str(p.relative_to(cache))] = sha(p)
    for name, key in (("bundle.json", "bundle"), ("authority.json", "authority"),
                      (".bundle-meta.json", "meta")):
        p = cache / name
        out[key] = sha(p) if p.is_file() else None
    return out


def leftovers(cache: Path) -> list[str]:
    return sorted(p.name for p in cache.parent.glob(transfer._stage_prefix(cache) + "*"))


def weekly_point(root: Path, week: str) -> Path:
    return Path(root) / "weekly" / week


# ---------------------------------------------------------------------------
# A 坏清单不得覆盖旧缓存
# ---------------------------------------------------------------------------
def _ready_env(base: Path) -> Env:
    env = Env(base)
    build_source(env.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    env.refresh()
    env.sync()
    return env


def _refresh_with(base: Path, mutate) -> tuple[bool, str, dict, dict]:
    """把源端清单刷新一次（内容一个字节不变），让 mutate 破坏 authority。

    返回 (是否拒绝, 错误摘要, 之前缓存状态, 之后缓存状态)。
    """
    env = _ready_env(base)
    before = cache_state(env.cache)
    # 源端重新导出：内容不变，只是清单时间戳刷新（这正是"长期无变化"的现场）
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    auth = json.loads((env.export / "authority.json").read_text(encoding="utf-8"))
    mutate(auth)
    (env.export / "authority.json").write_text(
        json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    try:
        transfer.run(env.export, env.cache)
        rejected, msg = False, "未抛错"
    except RuntimeError as exc:
        rejected, msg = True, str(exc)[:120]
    return rejected, msg, before, cache_state(env.cache)


def case_bad_manifest() -> None:
    def bad_rule(a):
        a["ruleFingerprint"] = "deadbeef" * 8

    rejected, msg, before, after = _refresh_with(WORK / "a1", bad_rule)
    record("A1 坏规则指纹的新清单在提交前被拒，旧缓存三件+库+文件一字未动",
           rejected and after == before and "ruleFingerprint" in msg,
           f"{msg[:80]}；缓存未动={after == before}")

    def bad_binding(a):
        a["bindingByArtifact"] = {k: '{"tampered":true}' for k in a["bindingByArtifact"]}
        a["selected"] = list(a["selected"]) + ["ghost-artifact"]

    rejected, msg, before, after = _refresh_with(WORK / "a2", bad_binding)
    record("A2 坏作品绑定/库内不存在的选中件在提交前被拒，旧缓存不动",
           rejected and after == before and ("绑定" in msg or "不存在" in msg),
           f"{msg[:90]}；缓存未动={after == before}")

    # A3 第二步提交失败注入：整组换入失败必须回到旧组，不留混批
    env = _ready_env(WORK / "a3")
    before = cache_state(env.cache)
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst, *a, **kw):
        # 只打断"暂存目录 → 正式缓存"这一步（提交的第二步）
        if Path(dst) == env.cache and Path(src).name.startswith(transfer.STAGE_PREFIX):
            calls["n"] += 1
            raise OSError("模拟提交中途失败（I/O）")
        return real_replace(src, dst, *a, **kw)

    os.replace = flaky
    try:
        transfer.run(env.export, env.cache)
        failed, msg = False, "未抛错"
    except OSError as exc:
        failed, msg = True, str(exc)[:60]
    finally:
        os.replace = real_replace
    after = cache_state(env.cache)
    record("A3 清单/库整组换入第二步失败 → 旧组完整恢复，不留新清单或残留暂存",
           failed and calls["n"] == 1 and after == before and not leftovers(env.cache),
           f"{msg}；注入次数={calls['n']} 旧组完整={after == before} "
           f"残留={leftovers(env.cache)}")


# ---------------------------------------------------------------------------
# B 同周恢复点：完整恢复集合
# ---------------------------------------------------------------------------
def case_weekly_identity() -> None:
    env = _ready_env(WORK / "b1")
    w1 = env.weekly(week="2026-W48")
    point = weekly_point(env.root, "2026-W48")
    meta_before = sha(point / "meta.json")
    db_before = sha(point / "app.db")

    # B1 同一份恢复集合重跑（源端清单时间戳刷新，内容不变）→ 复核通过
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    transfer.run(env.export, env.cache, force_db=True, allow_expired_manifests=True)
    w2 = env.weekly(week="2026-W48")
    record("B1 同周同一份恢复集合再跑 → existing/reverified（不重建、不改动）",
           w1["result"] == "created" and w2["result"] == "existing"
           and w2.get("reverified") is True
           and w2.get("recoverySet") == w1.get("recoverySet")
           and sha(point / "meta.json") == meta_before,
           f"w1={w1['result']} w2={w2['result']} 复核={w2.get('reverified')} "
           f"恢复集合一致={w2.get('recoverySet') == w1.get('recoverySet')}")

    # B2 只加一行 motion_attempts：contentId 相同，但恢复集合是另一份 → 必须冲突
    edit(env.source / "app.db",
         "INSERT INTO motion_attempts(id,task_id,status) VALUES('att-extra','art-1','succeeded')")
    ex = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    transfer.run(env.export, env.cache, force_db=True, allow_expired_manifests=True)
    same_cid = ex["contentId"] == json.loads(
        (point / "meta.json").read_text(encoding="utf-8"))["contentId"]
    try:
        env.weekly(week="2026-W48")
        conflict, cmsg = False, "未抛错"
    except weekly_backup.WeekConflict as exc:
        conflict, cmsg = True, str(exc)[:110]
    except Exception as exc:                       # noqa: BLE001
        conflict, cmsg = False, f"{type(exc).__name__}: {exc}"[:110]
    record("B2 同 contentId 但恢复集合不同（多一行尝试记录）→ 报冲突并保旧点",
           same_cid and conflict and sha(point / "meta.json") == meta_before
           and sha(point / "app.db") == db_before,
           f"contentId 相同={same_cid} 冲突={conflict} {cmsg[:80]}")

    # B3 正文变化（contentId 也变）→ 仍然冲突，且旧点一个字节没动
    edit(env.source / "app.db",
         "UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    transfer.run(env.export, env.cache, force_db=True, allow_expired_manifests=True)
    try:
        env.weekly(week="2026-W48")
        conflict3, cmsg3 = False, "未抛错"
    except weekly_backup.WeekConflict as exc:
        conflict3, cmsg3 = True, str(exc)[:90]
    except Exception as exc:                       # noqa: BLE001
        conflict3, cmsg3 = False, f"{type(exc).__name__}: {exc}"[:90]
    record("B3 同周不同内容 → 冲突、旧恢复点（含 meta 与库）保持不动",
           conflict3 and sha(point / "meta.json") == meta_before
           and sha(point / "app.db") == db_before,
           f"冲突={conflict3} {cmsg3[:70]}")

    # B4 升级前的老周点（manifest 未记规则指纹/恢复集合）→ 同一份数据不得误判冲突
    env_b4 = _ready_env(WORK / "b4")
    env_b4.weekly(week="2026-W47")
    p4 = weekly_point(env_b4.root, "2026-W47")
    mani_path = p4 / "manifest.json"
    mani = json.loads(mani_path.read_text(encoding="utf-8"))
    mani.pop("recoverySet", None)
    mani.pop("ruleFingerprint", None)
    mani_path.write_text(json.dumps(mani, ensure_ascii=False), encoding="utf-8")
    meta4 = json.loads((p4 / "meta.json").read_text(encoding="utf-8"))
    meta4.pop("recoverySet", None)
    meta4.pop("ruleFingerprint", None)
    (p4 / "meta.json").write_text(json.dumps(meta4, ensure_ascii=False), encoding="utf-8")
    export_bundle.build(env_b4.source, env_b4.export, allow_partial_schema=True)
    transfer.run(env_b4.export, env_b4.cache, force_db=True, allow_expired_manifests=True)
    try:
        w4 = env_b4.weekly(week="2026-W47")
        legacy_ok, w4msg = w4["result"] == "existing", w4["result"]
    except Exception as exc:                       # noqa: BLE001
        legacy_ok, w4msg = False, f"{type(exc).__name__}: {exc}"[:80]
    record("B4 老周点（旧清单无恢复集合字段）同内容仍可复核，不误报冲突",
           legacy_ok, f"result={w4msg}")


# ---------------------------------------------------------------------------
# C 真实领取状态不触发传输
# ---------------------------------------------------------------------------
def case_leased() -> None:
    env = Env(WORK / "c")
    build_source(env.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    # 合成库补齐现役状态机真正写到的列，才能重放"领取→制作→完成"的真实迁移
    edit(env.source / "app.db", "ALTER TABLE motion_attempts ADD COLUMN package_sha256 TEXT")
    edit(env.source / "app.db", "ALTER TABLE motion_attempts ADD COLUMN upload_key TEXT")
    ex0, _ = env.refresh()
    cid0 = ex0["contentId"]
    env.sync()

    steps = []

    def step(name, sql, params=()):
        edit(env.source / "app.db", sql, params)
        ex, tr = env.refresh()
        steps.append({"step": name, "bytes": tr["bytesRead"],
                      "dbCopied": tr["dbCopied"], "contentChanged": ex["contentId"] != cid0,
                      "result": tr["result"]})
        return ex, tr

    # C1 新建 queued
    ex1, tr1 = step(
        "queued",
        "INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,input_sha256,"
        "lease_id,lease_expires_at,available_at,agent_id,attempt,updated_at,created_at) "
        "VALUES('t-claim',100,'queued','manual','{}','i',NULL,NULL,1800.0,NULL,0,1800.0,1800.0)")
    # C2 真实领取：queued → leased（claim 写 lease_id/attempt/lease_expires_at + 尝试行）
    ex2, tr2 = step(
        "leased",
        "UPDATE motion_tasks SET status='leased', agent_id='agent-a', attempt=1, "
        "lease_id='L1', lease_expires_at=1920.0, updated_at=1900.0 WHERE id='t-claim'")
    edit(env.source / "app.db",
         "INSERT INTO motion_attempts(id,task_id,status,package_sha256,upload_key) "
         "VALUES('att-1','t-claim','leased',NULL,NULL)")
    # C3 续租（心跳只动租约与 updated_at）
    ex3, tr3 = step(
        "renew", "UPDATE motion_tasks SET lease_expires_at=1980.0, updated_at=1960.0 "
                 "WHERE id='t-claim'")
    # C4 开始制作
    ex4, tr4 = step("producing",
                    "UPDATE motion_tasks SET status='producing', lease_expires_at=2040.0, "
                    "updated_at=2020.0 WHERE id='t-claim'")
    # C5 包已完成但未 integrate（站点还不展示）
    ex5, tr5 = step("produced",
                    "UPDATE motion_tasks SET status='produced', updated_at=2080.0 "
                    "WHERE id='t-claim'")
    edit(env.source / "app.db",
         "UPDATE motion_attempts SET status='produced', package_sha256=?, upload_key='up-1' "
         "WHERE id='att-1'", ("a" * 64,))

    record("C1 queued→leased→续租→producing→produced 全程 0 业务字节、contentId 稳定",
           all(s["bytes"] == 0 and s["dbCopied"] == [] and not s["contentChanged"]
               and s["result"] == "nochange" for s in steps[:4])
           and ex5["contentId"] == cid0,
           " / ".join(f"{s['step']}:{s['bytes']}B" for s in steps)
           + f"；produced 后 contentId 稳定={ex5['contentId'] == cid0}")

    # C6 进入终态并落成品 → 必须同步（在途排除没有吞掉完成内容）
    ex6, tr6 = step("integrated",
                    "UPDATE motion_tasks SET status='integrated', updated_at=2200.0 "
                    "WHERE id='t-claim'")
    edit(env.source / "app.db",
         "INSERT INTO motion_artifacts(id,task_id,status,storage_key,title,manifest_json,"
         "binding_json,created_at) VALUES('a-claim','t-claim','integrated','sk-claim',"
         "'领取后完成','{\"files\":[]}','{}',2200.0)")
    ex6b, tr6b = env.refresh()
    r6 = env.sync()
    record("C6 领取后的任务进入终态并落成品 → 正常同步（双库全传、镜像换代）",
           tr6["dbCopied"] == ["app.db", "llm_calls.db"] and tr6["bytesRead"] > 0
           and ex6b["contentId"] != cid0 and r6["result"] == "changed",
           f"dbCopied={tr6['dbCopied']} bytes={tr6['bytesRead']} mirror={r6['result']}")

    # C7 等待重试 / 执行结果待定 也不触发传输
    edit(env.source / "app.db",
         "INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,input_sha256,"
         "available_at,created_at) VALUES('t-retry',100,'retry_wait','manual','{}','i',"
         "2400.0,2400.0)")
    exr, trr = env.refresh()
    cid_r = exr["contentId"]
    edit(env.source / "app.db",
         "UPDATE motion_tasks SET status='execution_unknown' WHERE id='t-retry'")
    exu, tru = env.refresh()
    record("C7 retry_wait → execution_unknown 仍不计入内容水位（0 业务字节）",
           trr["bytesRead"] == 0 and tru["bytesRead"] == 0 and tru["dbCopied"] == []
           and exu["contentId"] == cid_r,
           f"retry={trr['bytesRead']}B unknown={tru['bytesRead']}B "
           f"contentId 稳定={exu['contentId'] == cid_r}")


# ---------------------------------------------------------------------------
# D 互斥边界
# ---------------------------------------------------------------------------
def _slow_export(base: Path, delay: float, *, marker: Path | None = None) -> Path:
    """把导出拖慢，并在"同时有两个导出在跑"时留下证据。

    只包一层，导出本身仍是真实脚本；marker 存在说明上一个导出还没结束，
    于是把这次计为并发（这正是入口锁要排除的情形）。
    """
    p = base / "slow_export.py"
    marker = marker or (base / "export-running.flag")
    overlap = base / "export-overlap.log"
    p.write_text(
        "import os, subprocess, sys, time\n"
        f"marker, overlap = {str(marker)!r}, {str(overlap)!r}\n"
        "if os.path.exists(marker):\n"
        "    open(overlap, 'a').write('overlap\\n')\n"
        "open(marker, 'w').close()\n"
        f"time.sleep({delay})\n"
        "try:\n"
        f"    rc = subprocess.call([sys.executable, {str(EXPORT_SCRIPT)!r}] + sys.argv[1:])\n"
        "finally:\n"
        "    try: os.remove(marker)\n"
        "    except OSError: pass\n"
        "sys.exit(rc)\n",
        encoding="utf-8")
    return p


def case_locks() -> None:
    base = WORK / "d1"
    src = base / "remote-data"
    rbase = base / "remote-batches"
    build_source(src, motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                               "files": {"index.html": b"<h1>v1</h1>"}}])
    remote = LocalRemote(src, rbase, export_script=_slow_export(base, 0.8))
    env = remote.env()
    env["BILI_SYNC_LOCK_WAIT"] = "60"
    overlap_log = base / "export-overlap.log"

    def call(*args) -> dict:
        t0 = time.time()
        res = subprocess.run(["sh", str(ENTRY), *args], env=env,
                             capture_output=True, text=True)
        receipt = {}
        for line in reversed((res.stdout or "").strip().splitlines()):
            if line.startswith("{"):
                receipt = json.loads(line)
                break
        return {"start": t0, "end": time.time(), "rc": res.returncode,
                "receipt": receipt, "err": (res.stderr or "").strip()[:160]}

    # D1 两个同周调用并发：导出不得同时跑，且只产出一份合格周点
    box = {}

    def run_a():
        box["a"] = call("weekly", "2026-W52")

    t = threading.Thread(target=run_a)
    t.start()
    time.sleep(0.05)
    b = call("weekly", "2026-W52")
    t.join()
    a = box["a"]
    overlapped = overlap_log.is_file()
    weeks = [p.name for p in rbase.iterdir() if p.name.startswith("w-")]
    point = rbase / "w-2026-W52"
    bundle = json.loads((point / "bundle.json").read_text(encoding="utf-8")) \
        if (point / "bundle.json").is_file() else {}
    record("D1 两个并发同周调用被同一把远端锁串行化，只产出一份完整周点",
           a["rc"] == 0 and b["rc"] == 0 and not overlapped
           and weeks == ["w-2026-W52"]
           and (point / ".complete").is_file() and bundle.get("complete") is True
           and a["receipt"].get("contentId") == b["receipt"].get("contentId"),
           f"并发导出={overlapped} 周点={weeks} 完整={bundle.get('complete')} "
           f"回执一致={a['receipt'].get('contentId') == b['receipt'].get('contentId')}")

    # D2 已有旧周点时，创建新周点期间 prune-weekly 不得动手
    #     （无锁时 prune 会把"还没有 .complete 的新点"当半成品删掉 → 本次导出直接失败）
    old = call("weekly", "2026-W53")           # 先造一个旧点，作为 keep=1 的淘汰对象
    if old["rc"] != 0:
        record("D2 周点创建期间 prune-weekly 必须等待（不会删掉正在建的周点）",
               False, f"准备旧周点失败: {old['err']}")
    else:
        box2 = {}

        def run_w():
            box2["w"] = call("weekly", "2027-W01")

        t2 = threading.Thread(target=run_w)
        t2.start()
        time.sleep(0.05)
        p = call("prune-weekly", "1")
        t2.join()
        w = box2["w"]
        new_point = rbase / "w-2027-W01"
        still = (new_point / ".complete").is_file() \
            and (new_point / "bundle.json").is_file()
        kept = sorted(x.name for x in rbase.iterdir() if x.name.startswith("w-"))
        record("D2 周点创建期间 prune-weekly 必须等待（不会删掉正在建的周点）",
               w["rc"] == 0 and p["rc"] == 0 and still and p["end"] >= w["end"] - 0.05
               and kept == ["w-2027-W01"],
               f"新周点完整={still} 清理开始≥创建结束={p['end'] >= w['end'] - 0.05} "
               f"留存={kept}")

    # D3 同一 cache 的传输互斥：外部持锁时明确报错，缓存不动
    env2 = _ready_env(WORK / "d3")
    before = cache_state(env2.cache)
    export_bundle.build(env2.source, env2.export, allow_partial_schema=True)
    lock_path = env2.cache.parent / f".lock-transfer-{env2.cache.name}"
    fh = open(lock_path, "a+")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        transfer.run(env2.export, env2.cache)
        busy_rejected, bmsg = False, "未抛错"
    except RuntimeError as exc:
        busy_rejected, bmsg = "任务在运行" in str(exc), str(exc)[:100]
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()
    record("D3 同一 cache 的传输由 cache 级锁互斥（不是只看上层 root 锁）",
           busy_rejected and cache_state(env2.cache) == before,
           f"{bmsg}；缓存未动={cache_state(env2.cache) == before}")

    # D4 两个 root 误配同一份 cache → 配置层直接拒绝
    root_a = WORK / "d4" / "root-a"
    root_b = WORK / "d4" / "root-b"
    root_a.mkdir(parents=True, exist_ok=True)
    root_b.mkdir(parents=True, exist_ok=True)
    env3 = Env(WORK / "d4", create=False)
    build_source(env3.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    export_bundle.build(env3.source, env3.export, allow_partial_schema=True)
    transfer.run(env3.export, env3.cache, root=root_a)
    try:
        transfer.run(env3.export, env3.cache, root=root_b)
        shared_rejected, smsg = False, "未抛错（两个 root 共用了同一份 cache）"
    except RuntimeError as exc:
        shared_rejected, smsg = "已绑定到另一个同步根" in str(exc), str(exc)[:110]
    record("D4 两个 root 误配同一份 cache → 配置层拒绝共享（不靠锁去兜底语义）",
           shared_rejected, smsg[:90])


# ---------------------------------------------------------------------------
# E 状态集合与现役状态机一致
# ---------------------------------------------------------------------------
def statuses_in_source(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    found = set(re.findall(r"status\s*=\s*'([a-z_]+)'", text))
    for grp in re.findall(r"status\s+IN\s*\(([^)]*)\)", text):
        found |= set(re.findall(r"'([a-z_]+)'", grp))
    # heartbeat 的 state= 三元式、ACTIVE 常量等以字面量出现的地方
    found |= {m for m in re.findall(r"'([a-z_]+)'", text)
              if m in ("leased", "producing", "produced", "uploaded", "validating",
                       "execution_unknown", "retry_wait", "queued")}
    return found


def case_status_set() -> None:
    src = BASELINE_ROOT / "server/app/services/motion_tasks.py"
    found = statuses_in_source(src)
    known = set(datalib.MOTION_TASK_STATUSES) | set(datalib.MOTION_ARTIFACT_STATUSES)
    inflight = set(datalib.MOTION_INFLIGHT_STATUSES)
    unknown = sorted(found - known)
    record("E1 现役状态机里出现的状态都在任务状态合同内，且领取/重试/待定都在在途集合",
           datalib.motion_status_selfcheck() == [] and not unknown
           and {"leased", "retry_wait", "execution_unknown"} <= inflight
           and {"integrated", "failed", "superseded", "cancelled"} <= set(
               datalib.MOTION_TERMINAL_STATUSES),
           f"源码状态={sorted(found)} 未登记={unknown} "
           f"自检={datalib.motion_status_selfcheck()}")


# ---------------------------------------------------------------------------
def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    t0 = time.time()
    mount = mount_point_of(WORK)
    print(f"执行现场: {WORK}；基线={BASELINE_ROOT}；"
          f"规则指纹={get_baseline().fingerprint[:16]}；挂载={mount}")
    try:
        case_bad_manifest()
        case_weekly_identity()
        case_leased()
        case_locks()
        case_status_set()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["pass"])
    out = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "baseline": {"commit": datalib.BASELINE_COMMIT,
                        "release": datalib.BASELINE_RELEASE,
                        "ruleFingerprint": get_baseline().fingerprint,
                        "sourceHashes": get_baseline().sourceHashes},
           "environment": {"networkBoundary": "ssh/rsync 替身；执行器与 remote_entry.sh 真实；"
                                              "并发用例真起进程",
                           "mountPoint": mount},
           "passed": passed, "total": len(RESULTS),
           "failed": [r["case"] for r in RESULTS if not r["pass"]],
           "seconds": round(time.time() - t0, 1), "results": RESULTS}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "fixture-results-round7.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} 通过；证据: "
          f"{OUT_DIR / 'fixture-results-round7.json'}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
