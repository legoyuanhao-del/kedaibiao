#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第六轮定点验收：只验本轮复核点名的三组问题 + 两项待补覆盖。

对应《返修bad6复核与联调前收口》：
  A 远端执行器/解释器/双身份（标准轴 P1-1）
  B 周恢复点身份与留存（规格轴 P1）
  C 无变化时清单过期不刷新（标准轴 P1-2）
  D 暂存跨 cache 清理（P2）+ 在途任务计入内容水位（规格轴待补）

原则：只替换网络传输（ssh/rsync），执行器 `sync_once._run` 与入口
`remote_entry.sh` 都是真实的；周点错误用真实入口在本机复现。
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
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
import sync_once                   # noqa: E402
import transfer                    # noqa: E402
import weekly_backup               # noqa: E402
from fixture_remote import ENTRY, LocalRemote, mount_point_of, ssh_kwargs  # noqa: E402
from fixture_base import Env, build_source, get_baseline  # noqa: E402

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


def q(db: Path, sql: str, params=()):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def manifests(cache: Path) -> dict:
    out = {}
    for name in ("bundle.json", "authority.json", ".bundle-meta.json"):
        p = Path(cache) / name
        out[name] = sha(p) if p.is_file() else None
    return out


def gens(root: Path) -> list[str]:
    m = Path(root) / "mirror"
    if not m.is_dir():
        return []
    return sorted(p.name for p in m.iterdir()
                  if p.is_dir() and p.name.startswith("gen-"))


def weekly_point(root: Path, week: str) -> Path:
    return Path(root) / "weekly" / week


def points(root: Path) -> list[str]:
    w = Path(root) / "weekly"
    if not w.is_dir():
        return []
    return sorted(p.name for p in w.iterdir()
                  if p.is_dir() and not p.name.startswith("."))


# ---------------------------------------------------------------------------
# A 执行器 / 解释器 / 双身份
# ---------------------------------------------------------------------------
def case_executor() -> None:
    bin_dir = WORK / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text(
        "#!/bin/sh\n"
        'printf \'{"status":"ok","batch":"h-x","contentId":"%s","snapshotId":"%s"}\\n\''
        ' "$FAKE_CID" "$FAKE_SID"\n', encoding="utf-8")
    fake_ssh.chmod(0o755)

    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old_path}"
    os.environ["FAKE_CID"] = "c" * 64
    os.environ["FAKE_SID"] = "d" * 64
    try:
        # A1 真实 _run 与调用方的 check=False 不再冲突
        res = sync_once._remote_json_call("vps-fake", [], "export abc",
                                          runner=sync_once._run)
        ok = res.get("contentId") == "c" * 64
        record("A1 真实 _run 接受 check=False 并取回远端回执（不再 keyword 冲突）",
               ok, f"回执 contentId={str(res.get('contentId'))[:8]} "
                   f"batch={res.get('batch')}")
    except Exception as exc:
        record("A1 真实 _run 接受 check=False 并取回远端回执（不再 keyword 冲突）",
               False, f"{type(exc).__name__}: {exc}")
    finally:
        os.environ["PATH"] = old_path
        os.environ.pop("FAKE_CID", None)
        os.environ.pop("FAKE_SID", None)

    # A2 脚本模式：解释器必须是 sh，用 python3 起这个 .sh 会失败
    src = WORK / "a2" / "src"
    base = WORK / "a2" / "batches"
    build_source(src, motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                               "files": {"index.html": b"<h1>v1</h1>"}}])
    remote = LocalRemote(src, base)
    cmd = sync_once._remote_command(str(ENTRY), "sh", False, "export", "rid-a2")
    res = subprocess.run(shlex.split(cmd), env=remote.env(), capture_output=True, text=True)
    receipt = {}
    for line in reversed((res.stdout or "").strip().splitlines()):
        if line.startswith("{"):
            receipt = json.loads(line)
            break
    py = subprocess.run(["python3", str(ENTRY), "export", "rid-a2b"],
                        env=remote.env(), capture_output=True, text=True)
    record("A2 脚本模式用 sh 执行 .sh 入口（python3 起同一文件确实失败）",
           res.returncode == 0 and receipt.get("batch") == "h-rid-a2"
           and (base / "h-rid-a2" / "bundle.json").is_file()
           and py.returncode != 0 and "SyntaxError" in (py.stderr or ""),
           f"命令={cmd.split()[0]}… sh exit={res.returncode} batch={receipt.get('batch')} "
           f"python3 exit={py.returncode}")

    # A3 导出强制入口不接受 rsync 的 --server 命令
    env = remote.env()
    env["SSH_ORIGINAL_COMMAND"] = "rsync --server --sender -logDtpre.iLsfxCIvu . w-2026-W48/"
    bad = subprocess.run(["sh", str(ENTRY)], env=env, capture_output=True, text=True)
    record("A3 强制导出入口拒绝 rsync --server（两套身份不能共用一条 key）",
           bad.returncode == 64 and "denied" in (bad.stderr or ""),
           f"exit={bad.returncode} stderr={(bad.stderr or '').strip()[:40]}")

    # A4 客户端在启动 ssh 之前就拒绝"同身份"配置
    calls = []

    def spy(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    try:
        sync_once.export_ssh("vps", "/base", WORK / "a4" / "export",
                             cache=WORK / "a4" / "cache", force_db=False,
                             ssh_opts=[], rsync_host="vps", rsync_ssh_opts=[],
                             runner=spy)
        rejected, msg = False, "未抛错"
    except RuntimeError as exc:
        rejected, msg = True, str(exc)[:70]
    record("A4 导出与 rsync 用同一身份时启动前拒绝（不发任何命令）",
           rejected and not calls, f"{msg} 已发命令={len(calls)}")


# ---------------------------------------------------------------------------
# B 周恢复点：同编号不可重写 + 清理不删周点
# ---------------------------------------------------------------------------
def case_weekly_identity() -> None:
    base = WORK / "b"
    remote_src = base / "remote-data"
    remote_base = base / "remote-batches"
    remote_base.mkdir(parents=True, exist_ok=True)
    build_source(remote_src,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    env = Env(base)
    remote = LocalRemote(remote_src, remote_base)
    orig_run = sync_once._run
    sync_once._run = remote
    try:
        w1 = sync_once.weekly(week="2026-W48", **ssh_kwargs(env, remote))
        point48 = remote_base / "w-2026-W48"
        body48 = q(weekly_point(env.root, "2026-W48") / "app.db",
                   "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
        sha48 = sha(point48 / "bundle.json")
        record("B1 周备在远端生成 w-<周> 冻结点，本地成点",
               w1["weekly"]["result"] == "created"
               and (point48 / ".complete").is_file()
               and body48 == "字幕第一版",
               f"weekly={w1['weekly']['result']} 批次={w1['export']['remoteBatch']} "
               f"正文={body48}")

        # 同周重跑：源内容已变，但周点已冻结 → 远端不重写，本地沿用原点
        edit(remote_src / "app.db",
             "UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
        w2 = sync_once.weekly(week="2026-W48", **ssh_kwargs(env, remote))
        body48b = q(weekly_point(env.root, "2026-W48") / "app.db",
                    "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
        record("B2 同周重跑不重写远端周点，本地仍是冻结内容（同编号同内容）",
               w2["export"]["frozen"] is True and w2["weekly"]["result"] == "existing"
               and w2["export"]["contentId"] == w1["export"]["contentId"]
               and sha(point48 / "bundle.json") == sha48
               and body48b == "字幕第一版",
               f"frozen={w2['export']['frozen']} weekly={w2['weekly']['result']} "
               f"远端 contentId 未变={w2['export']['contentId'] == w1['export']['contentId']} "
               f"本地正文={body48b}")

        # F1 冻结点清单按设计会在 7 天后过期，但周点要留五周：过期不该让复核失败
        for target in (point48 / "authority.json", env.cache / "authority.json"):
            obj = json.loads(target.read_text(encoding="utf-8"))
            obj["expiresAt"] = "2020-01-01T00:00:00+0800"
            target.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        expired_rejected = False
        try:
            ml.load_authority(env.cache / "authority.json")
        except ml.AuthorityError:
            expired_rejected = True
        wF = sync_once.weekly(week="2026-W48", **ssh_kwargs(env, remote))
        record("F1 冻结周点清单跨过有效期后同周再跑仍可复核（周点不是发布动作）",
               # 周备按设计 force_db=True 必搬双库，这里只要求"不因过期报错且原点仍可复核"
               expired_rejected and wF["weekly"]["result"] == "existing"
               and wF["weekly"].get("reverified") is True,
               f"本地清单过期={expired_rejected} weekly={wF['weekly']['result']} "
               f"复核={wF['weekly'].get('reverified')} "
               f"contentId 未变={wF['weekly'].get('contentId') == w1['export']['contentId']}")

        # 两个小时批次之后，小时清理不得动周点
        h1 = sync_once.hourly(**ssh_kwargs(env, remote))
        edit(remote_src / "app.db",
             "UPDATE transcripts SET content_text='字幕第三版' WHERE video_id=100")
        h2 = sync_once.hourly(**ssh_kwargs(env, remote))
        h_batches = sorted(p.name for p in remote_base.iterdir()
                           if p.is_dir() and p.name.startswith("h-"))
        pruned = sync_once.remote_prune("vps-export", ssh_opts=[], entry=str(ENTRY),
                                        scope="hourly", keep=1, runner=remote)
        h_after = sorted(p.name for p in remote_base.iterdir()
                         if p.is_dir() and p.name.startswith("h-"))
        record("B3 两次小时同步 + 小时清理后周点仍在（h-* 与 w-* 分开留存）",
               h1["transfer"]["contentId"] != h2["transfer"]["contentId"]
               and len(h_batches) >= 2 and len(h_after) == 1
               and (point48 / ".complete").is_file()
               and pruned.get("scope") == "hourly",
               f"小时批次 {len(h_batches)}→{len(h_after)}，w-2026-W48 仍在="
               f"{(point48 / '.complete').is_file()}")

        # 新周点 → 周清理只保留最新完整点
        w3 = sync_once.weekly(week="2026-W49", **ssh_kwargs(env, remote), remote_keep=1)
        body49 = q(weekly_point(env.root, "2026-W49") / "app.db",
                   "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
        wk = sorted(p.name for p in remote_base.iterdir()
                    if p.name.startswith("w-"))
        record("B4 新周点本地验收通过后才清理远端旧周点，最新一份永不删",
               w3["weekly"]["result"] == "created" and body49 == "字幕第三版"
               and wk == ["w-2026-W49"],
               f"weekly={w3['weekly']['result']} 远端周点={wk} 正文={body49}")

        # 缺资源源：周备必须失败，且不留下"看起来像周点"的半成品
        missing = remote_src / "library/测试UP/笔记.md"
        build_source(remote_src,
                     artifacts=[("video_note", "md", "笔记.md", b"NOTE", 100)],
                     motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                               "files": {"index.html": b"<h1>v1</h1>"}}])
        sync_once.hourly(**ssh_kwargs(env, remote))     # 让缓存拿到带引用的新批次
        missing.unlink()                                # 引用缺口
        before_points = sorted(p.name for p in remote_base.iterdir()
                               if p.name.startswith("w-"))
        before_local = sha(weekly_point(env.root, "2026-W49") / "meta.json")
        mark = len(remote.calls)
        mark = len(remote.calls)
        try:
            sync_once.weekly(week="2026-W50", **ssh_kwargs(env, remote))
            w5_failed, w5_msg = False, "未抛错"
        except RuntimeError as exc:
            w5_failed, w5_msg = True, str(exc)[:80]
        after_points = sorted(p.name for p in remote_base.iterdir()
                              if p.name.startswith("w-"))
        record("B5 缺资源的周备失败、不留半成品周点，旧周点保持可恢复",
               w5_failed and after_points == before_points
               and "w-2026-W50" not in after_points
               and sha(weekly_point(env.root, "2026-W49") / "meta.json") == before_local,
               f"{w5_msg} 远端周点 {before_points}→{after_points}")
        failed_actions = []
        for c in remote.calls[mark:]:
            failed_actions.append("ssh" if c[0] == "ssh" else c[0])
            if c[0] == "ssh":
                failed_actions[-1] = "ssh:" + c[-1].split()[0]
        record("B7 周备失败时完全不发清理命令（远端上一份必须还在）",
               not any("prune" in a for a in failed_actions),
               f"失败这一轮的命令={failed_actions}")
    finally:
        sync_once._run = orig_run

    # B6 本地同周冲突：本地已是内容 A，又来一份内容 B 的同周批次 → 拒绝覆盖
    env2 = Env(WORK / "b6")
    build_source(env2.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    env2.refresh()
    env2.sync()
    env2.weekly(week="2026-W51")
    body_a = q(weekly_point(env2.root, "2026-W51") / "app.db",
               "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
    sha_meta = sha(weekly_point(env2.root, "2026-W51") / "meta.json")
    edit(env2.source / "app.db",
         "UPDATE transcripts SET content_text='冲突内容' WHERE video_id=100")
    env2.refresh()
    try:
        env2.weekly(week="2026-W51")
        conflict, cmsg = False, "未抛错"
    except weekly_backup.WeekConflict as exc:
        conflict, cmsg = True, str(exc)[:60]
    except Exception as exc:                      # noqa: BLE001
        conflict, cmsg = False, f"{type(exc).__name__}: {exc}"[:60]
    body_after = q(weekly_point(env2.root, "2026-W51") / "app.db",
                   "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
    record("B6 同周不同内容 → 报冲突且不改写本地已冻结周点",
           conflict and body_after == body_a
           and sha(weekly_point(env2.root, "2026-W51") / "meta.json") == sha_meta,
           f"{cmsg} 正文={body_after}")


# ---------------------------------------------------------------------------
# C 无变化时清单过期不刷新
# ---------------------------------------------------------------------------
def case_stale_manifest() -> None:
    base = WORK / "c"
    env = Env(base)
    build_source(env.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    ex1, tr1 = env.refresh()
    env.sync()
    gens_before = gens(env.root)

    # 把缓存清单做成"已过期"（等效于长期无变化、跨过了旧清单有效期）
    auth = json.loads((env.cache / "authority.json").read_text(encoding="utf-8"))
    old_exp = "2020-01-01T00:00:00+0800"
    auth["expiresAt"] = old_exp
    (env.cache / "authority.json").write_text(json.dumps(auth, ensure_ascii=False),
                                              encoding="utf-8")
    stale_rejected = False
    try:
        ml.load_authority(env.cache / "authority.json")
    except ml.AuthorityError:
        stale_rejected = True

    # 源端照常刷新清单（内容一个字没变）
    ex2 = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    tr2 = transfer.run(env.export, env.cache)
    new_auth = json.loads((env.cache / "authority.json").read_text(encoding="utf-8"))
    r2 = env.sync()
    record("C1 无变化时也换掉过期小清单：0 业务字节、不新生镜像、不再报过期",
           ex2["contentId"] == ex1["contentId"] and stale_rejected
           and tr2["result"] == "nochange" and tr2["bytesRead"] == 0
           and "authority.json" in (tr2.get("manifestsRefreshed") or [])
           and new_auth.get("expiresAt") != old_exp
           and ml.load_authority(env.cache / "authority.json")["expiresAt"] != old_exp
           and r2["result"] == "nochange" and gens(env.root) == gens_before,
           f"contentId 未变={ex2['contentId'] == ex1['contentId']} "
           f"bytesRead={tr2['bytesRead']} 刷新={tr2.get('manifestsRefreshed')} "
           f"expiresAt={new_auth.get('expiresAt')} 代次数={len(gens(env.root))}")

    # 新清单本身无效（批次不符）→ 保原批次并报错
    before = manifests(env.cache)
    ex3 = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    bad = json.loads((env.export / "authority.json").read_text(encoding="utf-8"))
    bad["snapshotId"] = "f" * 64
    (env.export / "authority.json").write_text(json.dumps(bad, ensure_ascii=False),
                                               encoding="utf-8")
    try:
        transfer.run(env.export, env.cache)
        bad_rejected, bad_msg = False, "未抛错"
    except RuntimeError as exc:
        bad_rejected, bad_msg = True, str(exc)[:70]
    record("C2 新清单无效时保留原批次并准确报错（不静默沿用旧清单）",
           bad_rejected and manifests(env.cache) == before
           and ex3["contentId"] == ex1["contentId"],
           f"{bad_msg} 缓存清单未动={manifests(env.cache) == before}")


# ---------------------------------------------------------------------------
# D 暂存归属 + 在途任务水位
# ---------------------------------------------------------------------------
def case_stage_and_inflight() -> None:
    base = WORK / "d"
    env = Env(base)
    build_source(env.source,
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    env.refresh()

    other_cache = base / "cache-other"
    other_cache.mkdir(parents=True, exist_ok=True)
    other_stage = other_cache.parent / f"{transfer._stage_prefix(other_cache)}leftover"
    own_stage = env.cache.parent / f"{transfer._stage_prefix(env.cache)}leftover"
    for p in (other_stage, own_stage):
        p.mkdir(parents=True, exist_ok=True)
        (p / "x").write_text("x", encoding="utf-8")

    edit(env.source / "app.db",
         "UPDATE transcripts SET content_text='附件变化' WHERE video_id=100")
    env.refresh()
    record("D1 清理只认本 cache 的暂存，不猜删别的任务现场",
           other_stage.is_dir() and not own_stage.exists(),
           f"别的 cache 暂存仍在={other_stage.is_dir()} 本 cache 残留已清={not own_stage.exists()}")

    # 在途任务：新增 queued 行、再迁移到 producing、反复续租 → 都不该触发传输
    edit(env.source / "app.db",
         "INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,input_sha256,"
         "lease_id,lease_expires_at,created_at) "
         "VALUES('t-inflight',100,'queued','manual','{}','i', 'L1', 1000.0, 2000.0)")
    ex_a, tr_a = env.refresh()
    cid_a = ex_a["contentId"]
    edit(env.source / "app.db",
         "UPDATE motion_tasks SET status='producing', lease_expires_at=1060 WHERE id='t-inflight'")
    ex_b, tr_b = env.refresh()
    edit(env.source / "app.db",
         "UPDATE motion_tasks SET status='producing', lease_expires_at=1120 WHERE id='t-inflight'")
    ex_c, tr_c = env.refresh()
    record("D2 在途任务新建/状态迁移/续租均不计入内容水位（0 业务传输）",
           cid_a == ex_b["contentId"] == ex_c["contentId"]
           and tr_b["bytesRead"] == 0 and tr_c["bytesRead"] == 0
           and tr_b["dbCopied"] == [] and tr_c["dbCopied"] == [],
           f"contentId 稳定={cid_a == ex_c['contentId']} "
           f"bytesRead={tr_b['bytesRead']}/{tr_c['bytesRead']}")

    # 任务完成（integrated + 成品行）→ 必须同步
    edit(env.source / "app.db",
         "UPDATE motion_tasks SET status='integrated', binding_json='{}' WHERE id='t-inflight'")
    edit(env.source / "app.db",
         "INSERT INTO motion_artifacts(id,task_id,status,storage_key,title,manifest_json,"
         "binding_json,created_at) VALUES('a-inflight','t-inflight','integrated','sk-inflight',"
         "'在途完成','{\"files\":[]}','{}',3000.0)")
    ex_d, tr_d = env.refresh()
    r_d = env.sync()
    record("D3 任务完成后仍会同步（在途排除没有吞掉完成内容）",
           ex_d["contentId"] != cid_a and tr_d["dbCopied"] == ["app.db", "llm_calls.db"]
           and tr_d["bytesRead"] > 0 and r_d["result"] == "changed",
           f"contentId 变={ex_d['contentId'] != cid_a} dbCopied={tr_d['dbCopied']} "
           f"mirror={r_d['result']}")


# ---------------------------------------------------------------------------
# E CLI：缺只读身份时写入前拒绝
# ---------------------------------------------------------------------------
def case_cli() -> None:
    base = WORK / "e"
    base.mkdir(parents=True, exist_ok=True)
    root = base / "root"
    cmd = [sys.executable, str(SYNC / "sync_once.py"), "hourly", "--mode", "ssh",
           "--root", str(root), "--allowed-root", str(base),
           "--allow-unverified-mount", "--host", "vps-export",
           "--remote-export", str(base / "batches"),
           "--remote-entry", str(ENTRY),
           "--data", str(base / "none")]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False,
                         env={**os.environ, "BILIUP_REPO": str(BASELINE_ROOT)})
    record("E1 CLI 缺 --rsync-host 时写入前拒绝（不创建任何目录）",
           res.returncode != 0 and "rsync-host" in (res.stderr or "")
           and not root.exists() and not (base / "root-cache").exists(),
           f"exit={res.returncode} 提示={(res.stderr or '').strip().splitlines()[-1][:60]} "
           f"root 已建={root.exists()}")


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
        case_executor()
        case_weekly_identity()
        case_stale_manifest()
        case_stage_and_inflight()
        case_cli()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["pass"])
    out = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "baseline": {"commit": datalib.BASELINE_COMMIT,
                        "release": datalib.BASELINE_RELEASE,
                        "ruleFingerprint": get_baseline().fingerprint,
                        "sourceHashes": get_baseline().sourceHashes},
           "environment": {"networkBoundary": "ssh/rsync 替身，执行器与 remote_entry.sh 真实",
                           "mountPoint": mount},
           "passed": passed, "total": len(RESULTS),
           "failed": [r["case"] for r in RESULTS if not r["pass"]],
           "seconds": round(time.time() - t0, 1), "results": RESULTS}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "fixture-results-round6.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} 通过；证据: "
          f"{OUT_DIR / 'fixture-results-round6.json'}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
