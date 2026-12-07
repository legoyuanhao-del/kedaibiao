#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第八轮定点收口验收：只验《返修8aa3复核与受控联调条件》点名的两个漏口。

  A 提交前判据必须用**当前可播**（与发布同一条基线投影），不能只看"已入库/绑定一致"
    A1 快路径：同视频新旧两件都在库内，清单把 selected 改成旧件 → 拒，缓存一字不动
    A2 更新路径：同一反例，源端内容变了一代 → 仍然拒，缓存一字不动
    A3 来源过期/隐藏：视频不再有当前公开来源 → 旧清单复述它 → 拒
    A4 坏声明：contentForm 申明坏掉的那件即使"已入库、绑定一致"也不得顶替可播件
  B 清单缺失 / 坏 JSON / 数组：换库与纯清单刷新共用同一份严格检查
    B1–B3 更新路径（源端内容变了，会换缓存的那条）三种形态都要在**换入前**拒
    B4–B6 纯清单刷新（无变化）三种形态同样拒
  C 回执：无变化不重跑昂贵投影，但资源一变就失效
    C1 新批次后第一次重算、之后无变化复用回执且 0 业务字节
    C2 包内文件被换（字节变）→ 回执失效 → 该件掉出候选（不是靠 mtime 猜）

原则：不重跑已通过的整轮；只跑这两处的定点反例。判据一律走真实代码路径
（export_bundle / transfer / mirror_sync / 基线 freeze+可播校验），不另写近似规则。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parents[1]
SYNC = ROOT / "scripts" / "sync"
sys.path.insert(0, str(SYNC))
OUT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])
WORK = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "work"
BASELINE_ROOT = Path(os.environ.get("BILIUP_REPO") or ROOT).resolve()

import baseline                     # noqa: E402
import export_bundle                # noqa: E402
import mirrorlib as ml              # noqa: E402
import transfer                     # noqa: E402
from fixture_base import Env, _analysis, build_source, get_baseline  # noqa: E402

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
    """缓存"库 + 文件 + 清单 + meta"指纹：失败后必须一字未动。"""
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


MOTIONS_TWO = [{"id": "art-old", "key": "sk-old", "created_at": 1000.0,
                "files": {"index.html": b"<h1>old</h1>"}},
               {"id": "art-new", "key": "sk-new", "created_at": 2000.0,
                "files": {"index.html": b"<h1>new</h1>"}}]


def two_artifact_env(base: Path) -> Env:
    """同一视频两件：old(1000)/new(2000)，都是 integrated+manual+当前绑定。"""
    env = Env(base)
    build_source(env.source, motions=MOTIONS_TWO)
    env.refresh()
    env.sync()
    return env


def point_at_old(env: Env) -> dict:
    """把源端清单的 selected 改成旧件，并给它库内正确的来源绑定。

    完全复刻复核实证：规则指纹、库、资源都不动，只把"选哪一件"换成旧件。
    """
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    p = env.export / "authority.json"
    auth = json.loads(p.read_text(encoding="utf-8"))
    auth["selected"] = ["art-old"]
    auth["bindingByArtifact"] = {"art-old": auth["bindingByArtifact"]["art-new"]}
    p.write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    return auth


def try_transfer(env: Env, **kw) -> tuple[bool, str, dict]:
    try:
        env_kw = dict(kw)
        transfer.run(env.export, env.cache, **env_kw)
        return False, "未抛错（本应拒绝）", {}
    except RuntimeError as exc:
        return True, str(exc), {}


# ---------------------------------------------------------------------------
# A 已入库 ≠ 当前可播
# ---------------------------------------------------------------------------
def case_old_artifact() -> None:
    # A1 快路径（无变化刷新）：旧件被选必须拒，且缓存三件+库+文件一字不动
    env = two_artifact_env(WORK / "a1")
    before = cache_state(env.cache)
    auth = point_at_old(env)
    # 先证"只看库内事实"确实放行 —— 这正是复核说的判据不完整
    weak = ml.authority_binding_problems(
        auth, env.cache / "app.db", local_rule=get_baseline().fingerprint)
    rejected, msg, _ = try_transfer(env)
    after = cache_state(env.cache)
    record("A1 快路径：selected 改成旧件（同视频两件都在库内）→ 提交前拒绝，缓存一字未动",
           rejected and after == before and not weak
           and ("可播候选" in msg) and "art-old" in msg,
           f"简化校验放行={not weak} 拒绝={rejected} 缓存未动={after == before} "
           f"理由={msg[:70]}")

    # A1b 同一份缓存在拒绝后仍是可用的：镜像照旧 nochange，读服务内容不变
    r = env.sync()
    record("A1b 拒绝之后本地仍用原合格清单（镜像 nochange，未被坏清单带坏）",
           r["result"] == "nochange",
           f"mirror={r['result']}")

    # A2 更新路径：源端内容真的变了一代（字幕改了），清单仍指旧件 → 同样拒绝
    env = two_artifact_env(WORK / "a2")
    edit(env.source / "app.db",
         "UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
    before = cache_state(env.cache)
    point_at_old(env)
    rejected, msg, _ = try_transfer(env)
    after = cache_state(env.cache)
    record("A2 更新路径：换了新库但清单选旧件 → 换入缓存之前拒绝，缓存一字未动",
           rejected and after == before and "可播候选" in msg,
           f"拒绝={rejected} 缓存未动={after == before} 理由={msg[:70]}")

    # A3 来源过期/隐藏：视频不再有当前公开来源，旧清单复述它必须被拒
    env = two_artifact_env(WORK / "a3")
    edit(env.source / "app.db",
         "UPDATE videos SET sub_category='非知识类', sub_category_status='not_recommended' "
         "WHERE id=100")
    before = cache_state(env.cache)
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    p = env.export / "authority.json"
    auth = json.loads(p.read_text(encoding="utf-8"))
    kept_binding = None
    con = sqlite3.connect(f"file:{env.export / 'db/app.db'}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT binding_json FROM motion_tasks WHERE id='art-new'").fetchone()
        kept_binding = row[0] if row else None
    finally:
        con.close()
    auth["selected"] = ["art-new"]
    auth["bindingByArtifact"] = {"art-new": kept_binding}
    p.write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    rejected, msg, _ = try_transfer(env)
    after = cache_state(env.cache)
    record("A3 来源过期/隐藏：作品仍在库内且绑定一致，但不在当前可播候选 → 拒绝",
           rejected and after == before,
           f"拒绝={rejected} 缓存未动={after == before} 理由={msg[:80]}")


def case_bad_declaration() -> None:
    """A4 坏 contentForm 声明：已入库、绑定一致也不算"当前可播"。"""
    from fixture_round5 import add_motion, build_package, framework_src
    fw = framework_src()
    env = Env(WORK / "a4")
    build_source(env.source, videos=[
        {"id": 100, "bvid": "BV1aaaaaaaaa", "title": "样本视频",
         "analyses": [_analysis(1, 100, "分析第一版")]},
        {"id": 101, "bvid": "BV1bbbbbbbbb", "title": "坏声明视频",
         "analyses": [_analysis(2, 101, "分析第一版")]}])
    con = sqlite3.connect(env.source / "app.db")
    b100 = get_baseline().freeze_binding(con, 100)
    b101 = get_baseline().freeze_binding(con, 101)
    con.close()

    good = build_package(env.source, "sk-good", b100, fw)
    add_motion(env.source, "m-good", "sk-good", 100, b100, good, created_at=2000.0)
    bad = build_package(env.source, "sk-bad", b101, fw, bad_declaration=True)
    add_motion(env.source, "m-bad", "sk-bad", 101, b101, bad, created_at=2000.0)

    ex = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    transfer.run(env.export, env.cache)
    env.sync()
    before = cache_state(env.cache)
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    p = env.export / "authority.json"
    auth = json.loads(p.read_text(encoding="utf-8"))
    auth["selected"] = ["m-good", "m-bad"]
    auth["bindingByArtifact"] = {
        "m-good": auth["bindingByArtifact"].get("m-good"),
        "m-bad": json.dumps(b101, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"))}
    p.write_text(json.dumps(auth, ensure_ascii=False), encoding="utf-8")
    rejected, msg, _ = try_transfer(env)
    after = cache_state(env.cache)
    record("A4 坏 contentForm 声明件（已入库、绑定一致）不得进权威清单 → 拒绝，缓存未动",
           ex["selected"] == ["m-good"] and rejected and after == before and "m-bad" in msg,
           f"导出只选了可播件={ex['selected']} 拒绝={rejected} 缓存未动={after == before} "
           f"理由={msg[:80]}")


# ---------------------------------------------------------------------------
# B 清单缺失 / 坏 JSON / 数组 —— 两条路径同一份严格检查
# ---------------------------------------------------------------------------
def _break_authority(env: Env, how: str) -> None:
    p = env.export / "authority.json"
    if how == "missing":
        p.unlink()
    elif how == "badjson":
        p.write_text("{", encoding="utf-8")
    elif how == "array":
        p.write_text("[]", encoding="utf-8")


EXPECT = {"missing": "缺权威清单", "badjson": "不可解析", "array": "必须是 JSON 对象"}


def case_manifest_forms() -> None:
    for i, how in enumerate(("missing", "badjson", "array"), start=1):
        # 更新路径：源端内容变了一代（本来会换缓存）
        env = two_artifact_env(WORK / f"b{i}")
        edit(env.source / "app.db",
             "UPDATE transcripts SET content_text=? WHERE video_id=100", (f"字幕第{2 + i}版",))
        before = cache_state(env.cache)
        export_bundle.build(env.source, env.export, allow_partial_schema=True)
        _break_authority(env, how)
        rejected, msg, _ = try_transfer(env)
        after = cache_state(env.cache)
        record(f"B{i} 更新路径 authority {how} → 换入缓存前拒绝，缓存（库/文件/清单）一字未动",
               rejected and after == before and EXPECT[how] in msg,
               f"拒绝={rejected} 缓存未动={after == before} 理由={msg[:70]}")

        # 纯清单刷新（无变化）：同一份缓存，源端只刷新清单
        env2 = two_artifact_env(WORK / f"b{i}f")
        before2 = cache_state(env2.cache)
        export_bundle.build(env2.source, env2.export, allow_partial_schema=True)
        _break_authority(env2, how)
        rejected2, msg2, _ = try_transfer(env2)
        after2 = cache_state(env2.cache)
        record(f"B{i}f 无变化刷新 authority {how} → 同样拒绝，旧清单保持可用",
               rejected2 and after2 == before2 and EXPECT[how] in msg2,
               f"拒绝={rejected2} 缓存未动={after2 == before2} 理由={msg2[:70]}")


# ---------------------------------------------------------------------------
# C 投影回执：无变化不重跑，资源一变即失效
# ---------------------------------------------------------------------------
def case_receipt() -> None:
    env = two_artifact_env(WORK / "c1")
    # 内容变一代：这一轮必须重算（库内容变了）
    edit(env.source / "app.db",
         "UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    tr1 = transfer.run(env.export, env.cache, root=env.root)
    rp = ml.projection_receipt_path(env.cache)
    # 再跑一次（内容一个字没变，只是清单时间戳刷新）：复用回执，0 业务字节
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    tr2 = transfer.run(env.export, env.cache, root=env.root)
    record("C1 新批次重算投影；之后无变化复用回执（0 业务字节、不重跑 freeze/node）",
           tr1["result"] == "updated" and tr1.get("projectionReused") is False
           and tr2["result"] == "nochange" and tr2["bytesRead"] == 0
           and tr2.get("projectionReused") is True and rp.is_file(),
           f"首轮 updated/重算={tr1['result']}/{tr1.get('projectionReused')} "
           f"次轮 nochange/复用={tr2['result']}/{tr2.get('projectionReused')} "
           f"bytesRead={tr2['bytesRead']} 回执={rp.name}")

    # 另一个方向：把库换掉（旧件撤回）后回执必须失效，不能拿旧候选放行
    edit(env.source / "app.db",
         "UPDATE motion_artifacts SET status='withdrawn' WHERE id='art-old'")
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    tr3 = transfer.run(env.export, env.cache, root=env.root)
    record("C2 库内容一变（旧件撤回）→ 回执失效重算，不复用上一批候选",
           tr3.get("projectionReused") is False,
           f"复用={tr3.get('projectionReused')} 原因={tr3.get('projectionCacheReason')}")


def case_receipt_files() -> None:
    """C3 contentForm 件的包内文件被换 → 回执按字节失效（不是按 mtime 猜）。"""
    from fixture_round5 import add_motion, build_package, framework_src
    fw = framework_src()
    env = Env(WORK / "c3")
    build_source(env.source)
    con = sqlite3.connect(env.source / "app.db")
    binding = get_baseline().freeze_binding(con, 100)
    con.close()
    add_motion(env.source, "m-play", "sk-play", 100, binding,
               build_package(env.source, "sk-play", binding, fw), created_at=2000.0)
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    transfer.run(env.export, env.cache, root=env.root)
    env.sync()

    rp = ml.projection_receipt_path(env.cache)
    p1 = ml.candidate_projection(env.cache / "app.db", env.cache, receipt_path=rp)
    p2 = ml.candidate_projection(env.cache / "app.db", env.cache, receipt_path=rp)
    # 换掉包内一个"可播校验读过"的文件：只改字节，保持长度与 mtime 也变不了判断依据
    victim = env.cache / "motion/artifacts/sk-play/index.html"
    st = victim.stat()
    victim.write_bytes(b"<html>tampered</html>".ljust(st.st_size, b" "))
    os.utime(victim, ns=(st.st_atime_ns, st.st_mtime_ns))   # 连 mtime 都不动
    p3 = ml.candidate_projection(env.cache / "app.db", env.cache, receipt_path=rp)
    record("C3 包内文件字节被换（mtime 保持）→ 回执失效重算，该件掉出可播候选",
           # transfer 的提交前校验已经写过回执，所以这两次都应当复用（这正是省掉 node 的地方）；
           # 只有包内文件真的变了才必须重算，并让该件掉出候选。
           p1["reused"] is True and p2["reused"] is True
           and p1["candidateIds"] == ["m-play"]
           and p3["reused"] is False and p3["candidateIds"] == []
           and "已变" in (p3.get("reason") or ""),
           f"首算复用={p1['reused']} 再算复用={p2['reused']} "
           f"改文件后复用={p3['reused']} 候选={p3['candidateIds']} 原因={p3.get('reason')}")


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    print(f"执行现场: {WORK}；基线规则指纹={get_baseline().fingerprint[:16]}")

    case_old_artifact()
    case_bad_declaration()
    case_manifest_forms()
    case_receipt()
    case_receipt_files()

    passed = sum(1 for r in RESULTS if r["pass"])
    total = len(RESULTS)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "fixture-results-round8.json").write_text(json.dumps(
        {"passed": passed, "total": total, "failed": [r for r in RESULTS if not r["pass"]],
         "baseline": {"root": str(BASELINE_ROOT),
                      "ruleFingerprint": get_baseline().fingerprint},
         "cases": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{total} 通过")
    shutil.rmtree(WORK, ignore_errors=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
