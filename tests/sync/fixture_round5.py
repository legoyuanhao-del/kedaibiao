#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第五轮定点验收：只验复核点名的五个 P1，不重跑第四轮 45 项。

对应《返修5a06复核与定点接续要求》：
  R1 正常 hourly/weekly 入口可运行；非法结构在写入前拒绝（含 CLI 实测）
  R2 SSH 请求远端**生成新批次**，同一 rid 探测+拉取；远端失败/批次漂移即失败
  R3 传输失败/中断后，旧缓存的库+文件+清单保持一致（整批暂存后切换）
  R4 坏 contentForm 声明/坏文字/冻结输入不匹配 → 不可播（与消费端同一判据）
  R5 只有未完成任务续租 → 0 业务传输；完成内容变化仍同步；快照仍完整

测试入口指定隔离目录，模拟 SSH 传输。
"""
from __future__ import annotations

import hashlib
import json
import os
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
sys.path.insert(0, str(ROOT / "scripts"))
OUT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])
WORK = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "work"
BASELINE_ROOT = Path(os.environ.get("BILIUP_REPO") or ROOT).resolve()

import baseline            # noqa: E402
import datalib             # noqa: E402
import export_bundle       # noqa: E402
import mirrorlib as ml     # noqa: E402
import sync_once           # noqa: E402
import transfer            # noqa: E402
import weekly_backup       # noqa: E402
from fixture_base import (Env, build_source, get_baseline,  # noqa: E402
                          record as _unused)  # noqa: F401

RESULTS = []


def record(case: str, ok: bool, detail: str) -> None:
    RESULTS.append({"case": case, "pass": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {case} — {detail}")


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def cache_state(cache: Path) -> dict:
    """缓存"库 + 文件 + 清单"三件套的指纹，用于判断失败后是否被动过。"""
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


def bundle_content_id(path: Path) -> str | None:
    p = Path(path) / "bundle.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("contentId")
    except ValueError:
        return None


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


# ---------------------------------------------------------------------------
# R1 入口
# ---------------------------------------------------------------------------
def case_entry() -> None:
    base = WORK / "r1"
    env = Env(base)
    build_source(env.source,
                 artifacts=[("video_note", "md", "笔记.md", b"NOTE", 100)],
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    common = dict(root=env.root, cache=env.cache, export_dir=env.export,
                  allowed_roots=[str(base)], allowed_mounts=[mount_point_of(WORK)],
                  data=env.source, allow_partial=True, repo_root=str(BASELINE_ROOT))
    try:
        out = sync_once.hourly(mode="file", **common)
        ok = (out["mirror"]["result"] == "changed"
              and out["mirror"]["selected"] == ["art-1"]
              and (env.root / "mirror").is_dir())
        record("R1a 实际 hourly 入口（root 与其 mirror/weekly 子目录）可运行", ok,
               f"mirror={out['mirror']['result']} selected={out['mirror']['selected']} "
               f"挂载已核={out['mirror'].get('status', {}).get('ok')}")
    except Exception as exc:
        record("R1a 实际 hourly 入口（root 与其 mirror/weekly 子目录）可运行", False,
               f"{type(exc).__name__}: {exc}")

    try:
        wout = sync_once.weekly(mode="file", week="2026-W47", **common)
        record("R1b 实际 weekly 入口可运行并生成恢复点",
               wout["weekly"]["result"] == "created"
               and (env.root / "weekly" / "2026-W47" / "meta.json").is_file(),
               f"weekly={wout['weekly']['result']} files={wout['weekly'].get('fileCount')}")
    except Exception as exc:
        record("R1b 实际 weekly 入口可运行并生成恢复点", False,
               f"{type(exc).__name__}: {exc}")

    # ---- CLI 实测（真实命令入口，不是内部子函数）----
    cli_env = dict(os.environ, BILIUP_REPO=str(BASELINE_ROOT))
    script = str(SYNC / "sync_once.py")

    def run_cli(*args: str):
        return subprocess.run([sys.executable, script, *args], capture_output=True,
                              text=True, cwd=str(HERE), env=cli_env)

    cli_root = WORK / "r1cli" / "root"
    (WORK / "r1cli").mkdir(parents=True, exist_ok=True)
    r = run_cli("hourly", "--mode", "file", "--root", str(cli_root),
                "--data", str(env.source), "--repo", str(BASELINE_ROOT),
                "--allowed-mount", mount_point_of(WORK), "--allow-partial-schema")
    cli_ok = r.returncode == 0 and (cli_root / "mirror" / "current").is_symlink()
    record("R1c CLI hourly 成功（默认 cache/export 为同级目录）", cli_ok,
           f"exit={r.returncode} root/mirror/current={'有' if cli_ok else '无'} "
           f"{(r.stdout or r.stderr).strip()[-120:]}")

    r = run_cli("weekly", "--mode", "file", "--root", str(cli_root), "--week", "2026-W48",
                "--data", str(env.source), "--repo", str(BASELINE_ROOT),
                "--allowed-mount", mount_point_of(WORK), "--allow-partial-schema")
    record("R1d CLI weekly 成功", r.returncode == 0
           and (cli_root / "weekly" / "2026-W48" / "meta.json").is_file(),
           f"exit={r.returncode} {(r.stdout or r.stderr).strip()[-120:]}")

    # 没登记挂载 → 参数错误退出，且不创建目标
    bad_root = WORK / "r1bad" / "root"
    r = run_cli("hourly", "--mode", "file", "--root", str(bad_root),
                "--data", str(env.source), "--repo", str(BASELINE_ROOT))
    record("R1e 未给 --allowed-mount 时不再静默降级（直接拒绝）",
           r.returncode != 0 and not bad_root.exists(),
           f"exit={r.returncode} 目标存在={bad_root.exists()} "
           f"{(r.stderr or '').strip().splitlines()[-1][:90] if r.stderr else ''}")

    # 导出目录落在 root 内 → 写入前拒绝
    bad2 = WORK / "r1bad2" / "root"
    r = run_cli("hourly", "--mode", "file", "--root", str(bad2),
                "--export-dir", str(bad2 / "export"), "--data", str(env.source),
                "--repo", str(BASELINE_ROOT), "--allowed-mount", mount_point_of(WORK),
                "--allow-partial-schema")
    record("R1f 导出目录被 root 包含时先拒绝且不建目录",
           r.returncode != 0 and "包含" in (r.stderr or "") and not bad2.exists(),
           f"exit={r.returncode} 目标存在={bad2.exists()}")

    # 登记的挂载点不存在 → 拒绝
    bad3 = WORK / "r1bad3"
    r = run_cli("hourly", "--mode", "file", "--root", str(bad3 / "root"),
                "--data", str(env.source), "--repo", str(BASELINE_ROOT),
                "--allowed-mount", "/Volumes/definitely-not-mounted",
                "--allow-partial-schema")
    record("R1g 挂载点未登记/SSD 离线时先拒绝",
           r.returncode != 0 and not bad3.exists(),
           f"exit={r.returncode} {(r.stderr or '').strip().splitlines()[-1][:100] if r.stderr else ''}")

    # 显式测试降级（有 --allowed-root + --allow-unverified-mount）→ 允许，但清单记 verified=false
    tv = WORK / "r1testmode"
    r = run_cli("hourly", "--mode", "file", "--root", str(tv / "root"),
                "--cache", str(tv / "cache"), "--export-dir", str(tv / "export"),
                "--data", str(env.source), "--repo", str(BASELINE_ROOT),
                "--allowed-root", str(tv), "--allow-unverified-mount",
                "--allow-partial-schema")
    mani = None
    try:
        mani = json.loads((tv / "root" / "mirror" / "current" / "manifest.json")
                          .resolve().read_text(encoding="utf-8"))
    except OSError:
        pass
    record("R1h 显式测试降级可用且清单记录 mountVerified=false",
           r.returncode == 0 and mani is not None
           and mani["mount"].get("verified") is False,
           f"exit={r.returncode} verified="
           f"{None if mani is None else mani['mount'].get('verified')}")


# ---------------------------------------------------------------------------
# R2 SSH：远端生成本次批次
# ---------------------------------------------------------------------------
from fixture_remote import LocalRemote, mount_point_of, ssh_kwargs  # noqa: E402


def case_ssh() -> None:
    base = WORK / "r2"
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
        out1 = sync_once.hourly(**ssh_kwargs(env, remote))
        acts = remote.actions()
        rid1 = out1["export"]["requestId"]
        batch1 = out1["export"]["remoteBatch"]
        record("R2a SSH 先请求远端导出新批次，再按同一 rid 拉取",
               acts[:1] == ["export"] and acts[1:] == ["rsync", "rsync", "rsync", "prune"]
               and (remote_base / batch1 / "bundle.json").is_file()
               and bundle_content_id(env.export) == bundle_content_id(remote_base / batch1),
               f"命令序列={acts} rid={rid1} 批次={batch1}（入口为真实 remote_entry.sh）")

        # 远端源内容变化 → 必须进入新批次（旧实现会一直读到旧导出）
        edit(remote_src / "app.db",
             "UPDATE transcripts SET content_text='remote-source-newer' WHERE video_id=100")
        out2 = sync_once.hourly(**ssh_kwargs(env, remote))
        rid2 = out2["export"]["requestId"]
        got = q(env.cache / "app.db",
                "SELECT content_text FROM transcripts WHERE video_id=100")[0][0]
        record("R2b 源库变化进入新批次（不再复用旧导出）",
               rid2 != rid1 and out2["export"]["contentId"] != out1["export"]["contentId"]
               and got == "remote-source-newer" and out2["transfer"]["bytesRead"] > 0,
               f"rid {rid1}→{rid2} 收到字幕={got} bytesRead={out2['transfer']['bytesRead']}")

        # 远端导出失败 → 整体失败，本地导出/缓存保持上一批
        before_exp = bundle_content_id(env.export)
        before_cache = cache_state(env.cache)
        bad = LocalRemote(remote_src, remote_base, broken_data=base / "no-such-data")
        sync_once._run = bad
        try:
            sync_once.hourly(**ssh_kwargs(env, bad))
            failed = False
        except RuntimeError:
            failed = True
        record("R2c 远端导出失败不报成功，本地批次与缓存不变",
               failed and bundle_content_id(env.export) == before_exp
               and cache_state(env.cache) == before_cache,
               f"失败={failed} 本地导出仍为={str(before_exp)[:12]}")

        # 探测批次 ≠ 拉取批次（批次在拉取期间被换）→ 拒绝混批
        before_exp = bundle_content_id(env.export)
        drift = LocalRemote(remote_src, remote_base, drift=True)
        sync_once._run = drift
        try:
            sync_once.hourly(**ssh_kwargs(env, drift))
            drift_rejected = False
            msg = "未抛错"
        except RuntimeError as exc:
            drift_rejected = "混批" in str(exc) or "发生变化" in str(exc)
            msg = str(exc)[:70]
        record("R2d 清单探测与资源拉取不是同一批时拒绝",
               drift_rejected and bundle_content_id(env.export) == before_exp, msg)
    finally:
        sync_once._run = orig_run


# ---------------------------------------------------------------------------
# R3 传输失败保全
# ---------------------------------------------------------------------------
def case_transfer() -> None:
    base = WORK / "r3"
    env = Env(base)
    build_source(env.source,
                 artifacts=[("video_note", "md", "附件.md", b"GOOD-ATTACH", 100)],
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    env.refresh()
    good = cache_state(env.cache)

    edit(env.source / "app.db",
         "UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
    (env.source / "library/测试UP/附件.md").write_bytes(b"GOOD-ATTACH-V2")
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    (env.export / "files/library/测试UP/附件.md").write_bytes(b"corrupt!")

    try:
        transfer.run(env.export, env.cache)
        raised = False
        msg = "未抛错"
    except RuntimeError as exc:
        raised = True
        msg = str(exc)[:80]
    after = cache_state(env.cache)
    same = (after["db"] == good["db"] and after["files"] == good["files"]
            and after["bundle"] == good["bundle"] and after["authority"] == good["authority"]
            and after["meta"] == good["meta"])
    attach = (env.cache / "library/测试UP/附件.md")
    record("R3a 坏资源：报错且旧缓存的库/文件/清单完全不变",
           raised and same and attach.read_bytes() == b"GOOD-ATTACH",
           f"{msg}；缓存三件套一致={same}；缓存附件={attach.read_bytes()!r}")

    # 中断在第二个文件：暂存丢弃，不产生混批
    good2 = cache_state(env.cache)
    orig = transfer._copy_counted
    calls = {"n": 0}

    def boom(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt("模拟中断")
        return orig(src, dst)

    transfer._copy_counted = boom
    try:
        transfer.run(env.export, env.cache)
        interrupted = False
    except KeyboardInterrupt:
        interrupted = True
    finally:
        transfer._copy_counted = orig
    leftovers = [p.name for p in env.cache.parent.glob(transfer.STAGE_PREFIX + "*")]
    record("R3b 传输中断：缓存不变且不留下暂存目录",
           interrupted and cache_state(env.cache) == good2 and not leftovers,
           f"中断={interrupted} 残留暂存={leftovers}")

    # 坏库：整批拒绝
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    (env.export / "db" / "app.db").write_bytes(b"not-a-database")
    try:
        transfer.run(env.export, env.cache)
        bad_db_rejected = False
        msg = "未抛错"
    except RuntimeError as exc:
        bad_db_rejected = True
        msg = str(exc)[:70]
    record("R3c 坏库：报错且缓存库不变",
           bad_db_rejected and cache_state(env.cache)["db"] == good2["db"],
           msg)


# ---------------------------------------------------------------------------
# R4 可播校验（contentForm）
# ---------------------------------------------------------------------------
def framework_src() -> Path:
    """Assemble the pinned content-form framework around a synthetic scene."""
    from motion_content_form import blank, compile_input, save

    fixture = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "content-form-fixture"
    assembled = fixture / "assembled"
    if assembled.is_dir():
        return assembled
    source = fixture / "source.json"
    scene = fixture / "maker" / "scene.js"
    form = fixture / "form.json"
    save(source, {"video": VIDEO_OBJ, "binding": {
        "analysisId": 1, "articleSha256": "a" * 64,
        "components": [{"componentId": "sample", "sha256": "b" * 64}],
    }})
    scene.parent.mkdir()
    scene.write_text(
        "export default {prepareFrame(){},resize(){},rotate(){},zoom(){},reset(){}};\n",
        encoding="utf-8",
    )
    content = blank(source)
    content["theme"] = "测试动画"
    content["steps"][0].update(
        name="第一步", summary="正文一", start=0, boundaryEnd=5, motionEnd=4,
        timeSource="authored", fieldPaths=["analyses[0].content_markdown"],
    )
    save(form, content)
    compile_input(source, form, scene, fixture / "compiled", assembled)
    return assembled


VIDEO_OBJ = {"id": 100, "bvid": "BV1aaaaaaaaa", "title": "样本视频",
             "page_number": 1, "creator_name": "测试UP", "published_at": "2026-11-01"}


def build_package(pkg_root: Path, key: str, binding: dict, fw: Path, *,
                  bad_declaration: bool = False, bad_text: bool = False) -> dict:
    """按基线合同拼一个**真实可播**的动画包；可选注入两类坏数据。"""
    bl = get_baseline()
    form, pres = bl._content_form, bl._presentation
    contract = json.loads((BASELINE_ROOT / baseline.CONTENT_FORM_CONTRACT).read_text())
    title = "测试动画"
    step = {"id": "s1", "title": "第一步", "text": "正文一", "sourceQuote": "",
            "fieldPaths": ["analyses[0].content_markdown"],
            "start": 0, "boundaryEnd": 5, "motionEnd": 4, "timeSource": "authored"}
    pres_obj = {"schema": "motion-presentation/v1", "binding": binding, "title": title,
                "steps": [step],
                "capabilities": {"inspect": False, "theme": False, "accent": False}}
    pres_norm = pres.validate(pres_obj, binding)
    slots = {"schema": "motion-content-slots/v1", "binding": binding, "theme": title,
             "video": VIDEO_OBJ,
             "steps": [{"name": step["title"], "summary": step["text"], "explanation": "",
                        "quote": "", "speaker": "", "note": "",
                        "start": 0, "boundaryEnd": 5, "motionEnd": 4,
                        "timeSource": "authored", "fieldPaths": step["fieldPaths"]}]}
    if bad_text:
        slots["steps"][0]["summary"] = "被改过的文字"
    root = pkg_root / "motion" / "artifacts" / key
    for name in contract["files"]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fw / name, root / name)
    slots_raw = form.encoded(slots)
    (root / "assets").mkdir(parents=True, exist_ok=True)
    (root / "assets/content-slots.json").write_bytes(slots_raw)
    (root / "assets/content-slots.js").write_bytes(
        b"export default " + slots_raw + b";\n")
    decl = form.declaration(slots_raw, form.LEGACY_FRAMEWORK)
    (root / "assets/form-declaration.json").write_bytes(form.encoded(decl))
    cfg = {"adapter": "j28-standard-v1",
           "steps": [{k: s[k] for k in ("start", "boundaryEnd", "motionEnd", "timeSource")}
                     for s in pres_norm["steps"]],
           "capabilities": pres_norm["capabilities"]}
    (root / "runtime-config.js").write_bytes(
        (contract["configPrefix"] + form.encoded(cfg).decode()
         + contract["configSuffix"]).encode())
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            files.append({"path": str(p.relative_to(root)), "bytes": p.stat().st_size,
                          "sha256": sha(p)})
    manifest = {"files": files, "binding": binding, "title": title,
                "presentation": pres_obj, "contentForm": decl}
    if bad_declaration:
        manifest["contentForm"] = {"schemaVersion": "invalid"}
    return manifest


def add_motion(base: Path, artifact_id: str, key: str, video_id: int,
               binding: dict, manifest: dict, created_at: float = 2000.0) -> None:
    con = sqlite3.connect(base / "app.db")
    body = json.dumps(binding, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    input_json = json.dumps({"video": VIDEO_OBJ,
                             "analysis": {"content_markdown": "分析第一版"}},
                            ensure_ascii=False)
    with con:
        con.execute("INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,"
                    "input_sha256,input_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (artifact_id, video_id, "integrated", "manual", body,
                     "input-" + artifact_id, input_json, created_at))
        con.execute("INSERT INTO motion_artifacts(id,task_id,status,storage_key,title,"
                    "manifest_json,binding_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (artifact_id, artifact_id, "integrated", key, "测试动画",
                     json.dumps(manifest, ensure_ascii=False), body, created_at))
    con.close()


def _sync_env(base: Path):
    env = Env(base)
    build_source(env.source)
    con = sqlite3.connect(env.source / "app.db")
    binding = get_baseline().freeze_binding(con, 100)
    con.close()
    return env, binding


def case_content_form(fw: Path) -> None:

    # R4a 旧包无声明 → 正常选中
    env, binding = _sync_env(WORK / "r4a")
    root = env.source
    (root / "motion/artifacts/sk-old").mkdir(parents=True, exist_ok=True)
    (root / "motion/artifacts/sk-old/index.html").write_bytes(b"<h1>old</h1>")
    old_file = root / "motion/artifacts/sk-old/index.html"
    manifest_old = {"files": [{"path": "index.html", "bytes": old_file.stat().st_size,
                               "sha256": sha(old_file)}],
                    "binding": binding, "title": "旧包"}
    add_motion(env.source, "m-old", "sk-old", 100, binding, manifest_old)
    env.refresh()
    ro = env.sync()
    record("R4a 无 contentForm 的旧包仍可播", ro["selected"] == ["m-old"],
           f"selected={ro['selected']}")

    # R4b 坏声明 → 不可播，且与消费端同一错误码
    env, binding = _sync_env(WORK / "r4b")
    mani = build_package(env.source, "sk-bad", binding, fw, bad_declaration=True)
    add_motion(env.source, "m-bad", "sk-bad", 100, binding, mani)
    env.refresh()
    rb = env.sync()
    auth = json.loads((env.cache / "authority.json").read_text(encoding="utf-8"))
    code = None
    try:
        get_baseline()._content_form.validate(
            mani["contentForm"],
            get_baseline()._presentation.validate(mani["presentation"], binding),
            baseline.package_reader(env.source, "sk-bad"), {"video": VIDEO_OBJ})
    except ValueError as exc:
        code = str(exc)
    record("R4b 坏 contentForm 声明不选中，且与消费端返回同一错误",
           rb["selected"] == [] and any("DECLARATION_CHANGED" in x["reason"]
                                        for x in auth["sourceNotReady"])
           and code == "CONTENT_FORM_DECLARATION_CHANGED",
           f"selected={rb['selected']} 同步侧={[x['reason'] for x in auth['sourceNotReady']]} "
           f"消费端={code}")

    # R4c 合法声明 → 选中（阳性对照）
    env, binding = _sync_env(WORK / "r4c")
    mani = build_package(env.source, "sk-ok", binding, fw)
    add_motion(env.source, "m-ok", "sk-ok", 100, binding, mani)
    env.refresh()
    rc = env.sync()
    ok_valid = False
    try:
        get_baseline()._content_form.validate(
            mani["contentForm"],
            get_baseline()._presentation.validate(mani["presentation"], binding),
            baseline.package_reader(env.source, "sk-ok"), {"video": VIDEO_OBJ})
        ok_valid = True
    except ValueError:
        ok_valid = False
    record("R4c 合法 contentForm 声明被选中（与消费端一致）",
           rc["selected"] == ["m-ok"] and ok_valid,
           f"selected={rc['selected']} 消费端可播={ok_valid}")

    # R4d 坏文字：声明自洽但文字与 presentation 不一致
    env, binding = _sync_env(WORK / "r4d")
    mani = build_package(env.source, "sk-txt", binding, fw, bad_text=True)
    add_motion(env.source, "m-txt", "sk-txt", 100, binding, mani)
    env.refresh()
    rd = env.sync()
    auth = json.loads((env.cache / "authority.json").read_text(encoding="utf-8"))
    code = None
    try:
        get_baseline()._content_form.validate(
            mani["contentForm"],
            get_baseline()._presentation.validate(mani["presentation"], binding),
            baseline.package_reader(env.source, "sk-txt"), {"video": VIDEO_OBJ})
    except ValueError as exc:
        code = str(exc)
    record("R4d 声明自洽但文字被改 → 不可播（两端同码）",
           rd["selected"] == [] and code is not None
           and any(code in x["reason"] for x in auth["sourceNotReady"]),
           f"selected={rd['selected']} 消费端={code} "
           f"同步侧={[x['reason'] for x in auth['sourceNotReady']]}")

    # R4e 冻结输入不匹配（视频身份被换）
    env, binding = _sync_env(WORK / "r4e")
    mani = build_package(env.source, "sk-in", binding, fw)
    add_motion(env.source, "m-in", "sk-in", 100, binding, mani)
    edit(env.source / "app.db",
         "UPDATE motion_tasks SET input_json=? WHERE id='m-in'",
         (json.dumps({"video": {**VIDEO_OBJ, "bvid": "BV1bbbbbbbbb"},
                      "analysis": {"content_markdown": "分析第一版"}}, ensure_ascii=False),))
    env.refresh()
    re_ = env.sync()
    auth = json.loads((env.cache / "authority.json").read_text(encoding="utf-8"))
    record("R4e 冻结输入不匹配 → 不可播",
           re_["selected"] == [] and any("VIDEO" in x["reason"]
                                         for x in auth["sourceNotReady"]),
           f"selected={re_['selected']} 原因={[x['reason'] for x in auth['sourceNotReady']]}")

    # R4f 坏新件不静默用老件掩盖：先有好件，再发坏件
    env, binding = _sync_env(WORK / "r4f")
    mani = build_package(env.source, "sk-good", binding, fw)
    add_motion(env.source, "m-good", "sk-good", 100, binding, mani, created_at=1000.0)
    env.refresh()
    rf1 = env.sync()
    bad = build_package(env.source, "sk-late", binding, fw, bad_declaration=True)
    add_motion(env.source, "m-late", "sk-late", 100, binding, bad, created_at=2000.0)
    env.refresh()
    rf2 = env.sync()
    mani2 = ml.current_manifest(env.root / "mirror")
    record("R4f 坏新件不让老件顶替（网站 409 时本地也不播）",
           rf1["selected"] == ["m-good"] and rf2["selected"] == []
           and mani2["projection"]["motionArtifacts"] == [],
           f"先前={rf1['selected']} 之后={rf2['selected']} "
           f"当前代次作品={[m['id'] for m in mani2['projection']['motionArtifacts']]}")


# ---------------------------------------------------------------------------
# R5 纯续租 0 传输
# ---------------------------------------------------------------------------
def case_lease() -> None:
    base = WORK / "r5"
    env = Env(base)
    build_source(env.source,
                 videos=[{"id": 100, "bvid": "BV1aaaaaaaaa", "title": "视频甲",
                          "analyses": [{"id": 1, "video_id": "100", "markdown": "甲正文",
                                        "template": "typed-writing:v1", "is_official": 1,
                                        "version_status": "current",
                                        "publication_status": "published",
                                        "content_json": '{"structure":{"status":"completed",'
                                                        '"source_analysis_id":1,'
                                                        '"components":[{"component_id":"c1",'
                                                        '"kind":"logic","title":"要点"}]}}'}],
                          "transcript": "甲字幕"},
                          {"id": 101, "bvid": "BV1ccccccccc", "title": "视频乙",
                           "analyses": [{"id": 2, "video_id": "101", "markdown": "乙正文",
                                         "template": "typed-writing:v1", "is_official": 1,
                                         "version_status": "current",
                                         "publication_status": "published",
                                         "content_json": '{"structure":{"status":"completed",'
                                                         '"source_analysis_id":2,'
                                                         '"components":[{"component_id":"c1",'
                                                         '"kind":"logic","title":"要点"}]}}'}]}],
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>"}}])
    # 未完成任务：只有租约/心跳会动
    con = sqlite3.connect(env.source / "app.db")
    binding = get_baseline().freeze_binding(con, 100)
    con.close()
    con = sqlite3.connect(env.source / "app.db")
    with con:
        con.execute("INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,"
                    "input_sha256,lease_id,lease_expires_at,available_at,agent_id,attempt,"
                    "updated_at,created_at) VALUES('t-lease',100,'producing','manual',?,"
                    "'i','lease-1',1000.0,0.0,'agent-a',1,1000.0,1000.0)",
                    (json.dumps(binding, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")),))
    con.commit(); con.close()

    ex1, tr1 = env.refresh()
    r1 = env.sync()
    cid1 = ex1["contentId"]

    edit(env.source / "app.db",
         "UPDATE motion_tasks SET lease_id='lease-2', lease_expires_at=1120.0, "
         "updated_at=1120.0, attempt=2 WHERE id='t-lease'")
    ex2, tr2 = env.refresh()
    r2 = env.sync()
    con = sqlite3.connect(f"file:{env.export / 'db' / 'app.db'}?mode=ro", uri=True)
    lease = con.execute("SELECT lease_expires_at FROM motion_tasks WHERE id='t-lease'"
                        ).fetchone()[0]
    n_task = con.execute("SELECT COUNT(*) FROM motion_tasks").fetchone()[0]
    con.close()
    record("R5a 仅未完成任务续租 → 0 业务传输、不换代次",
           ex2["contentId"] == cid1 and tr2["bytesRead"] == 0
           and tr2["dbCopied"] == [] and r2["result"] == "nochange",
           f"contentId 变={ex2['contentId'] != cid1} bytesRead={tr2['bytesRead']} "
           f"dbCopied={tr2['dbCopied']} mirror={r2['result']}")
    record("R5b 完整快照仍含执行态（没有删行凑 0 字节）",
           lease == 1120.0 and n_task >= 2,
           f"导出快照 lease_expires_at={lease} motion_tasks 行数={n_task}")

    edit(env.source / "app.db",
         "UPDATE analyses SET content_markdown='乙正文第三版' WHERE id=2")
    ex3, tr3 = env.refresh()
    r3 = env.sync()
    record("R5c 另一视频完成内容变化仍会同步（双库全传）",
           ex3["contentId"] != cid1 and tr3["dbCopied"] == ["app.db", "llm_calls.db"]
           and tr3["bytesRead"] > 0 and r3["result"] == "changed",
           f"contentId 变={ex3['contentId'] != cid1} dbCopied={tr3['dbCopied']} "
           f"bytesRead={tr3['bytesRead']} mirror={r3['result']}")

    w = env.weekly(week="2026-W47")
    con = sqlite3.connect(f"file:{env.root / 'weekly' / '2026-W47' / 'app.db'}?mode=ro",
                          uri=True)
    wlease = con.execute("SELECT lease_expires_at FROM motion_tasks WHERE id='t-lease'"
                         ).fetchone()[0]
    con.close()
    record("R5d 周备仍完整捕获执行态行", w["result"] == "created" and wlease == 1120.0,
           f"weekly={w['result']} 恢复点 lease={wlease}")


# ---------------------------------------------------------------------------
def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    t0 = time.time()
    print(f"执行现场: {WORK}；基线={BASELINE_ROOT}；规则指纹="
          f"{get_baseline().fingerprint[:16]}")
    try:
        case_entry()
        case_ssh()
        case_transfer()
        fw = framework_src()
        print(f"可播校验素材: {fw}")
        case_content_form(fw)
        case_lease()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["pass"])
    out = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "baseline": {"commit": datalib.BASELINE_COMMIT,
                        "release": datalib.BASELINE_RELEASE,
                        "ruleFingerprint": get_baseline().fingerprint,
                        "sourceHashes": get_baseline().sourceHashes},
           "passed": passed, "total": len(RESULTS),
           "failed": [r["case"] for r in RESULTS if not r["pass"]],
           "seconds": round(time.time() - t0, 1), "results": RESULTS}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "fixture-results-round5.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} 通过；证据: "
          f"{OUT_DIR / 'fixture-results-round5.json'}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
