#!/usr/bin/env python3
"""C接手回归：失败投影补件恢复、50da回执兼容及成功回执复用。

仅SSD2合成小库/包，复用既有框架；真实export→transfer，不联网。
旧回执由固定50da源码原函数生成，不删除回执作恢复手段。
"""
from __future__ import annotations

import json
import contextlib
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import types
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fixture_base import Env, build_source, get_baseline
from fixture_round5 import add_motion, build_package, framework_src
import export_bundle
import mirrorlib as ml
import transfer

ROOT = HERE.parents[1]
SYNC = ROOT / "scripts" / "sync"
sys.path.insert(0, str(SYNC))
WORK = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "work"
OUT = Path(os.environ["BILIUP_TEST_REPORT_DIR"])
OLD = "50da5dedca79e29621a29bf6c114e14ac1c9f325"
RESULTS = []
PEAK = 0


def record(case, ok, **detail):
    RESULTS.append(dict(case=case, passed=bool(ok), detail=detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {case}: {json.dumps(detail, ensure_ascii=False)}")


def footprint():
    global PEAK
    # 实体inode去重后的已分配字节；每个主要步骤采样，不冒精确瞬时峰值。
    seen = set()
    size = 0
    for p in [WORK, *WORK.rglob('*')]:
        st = p.lstat()
        key = (st.st_dev, st.st_ino)
        if key not in seen:
            seen.add(key)
            size += st.st_blocks * 512
    PEAK = max(PEAK, size)


def env_at(name):
    env = Env(WORK / name)
    build_source(env.source)
    con = sqlite3.connect(env.source / 'app.db')
    try:
        binding = get_baseline().freeze_binding(con, 100)
    finally:
        con.close()
    fw = framework_src()
    add_motion(env.source, 'm-play', 'sk-play', 100, binding,
               build_package(env.source, 'sk-play', binding, fw))
    return env


def direct_recovery():
    env = env_at('direct')
    rp = env.base / 'projection.json'
    victim = env.source / 'motion/artifacts/sk-play/index.html'
    raw = victim.read_bytes()
    victim.unlink()

    def project():
        return ml.candidate_projection(env.source / 'app.db', env.source,
                                       baseline=get_baseline(), receipt_path=rp)

    first = project()
    still_missing = project()
    record('仍缺件拒选且不复用不完整依赖', not first['candidateIds']
           and bool(first['notReady']) and not still_missing['candidateIds']
           and not still_missing['reused'], reused=still_missing['reused'])
    victim.write_bytes(raw)
    restored = project()
    record('补回原字节后正常重算恢复', restored['candidateIds'] == ['m-play']
           and not restored['reused'], candidateIds=restored['candidateIds'],
           reused=restored['reused'])
    with patch.object(ml, 'projection_from_con', side_effect=AssertionError('不应重算')):
        reused = project()
    record('成功无变化不重跑投影', reused['reused'] and reused['candidateIds'] == ['m-play'],
           reused=reused['reused'])
    st = victim.stat()
    victim.write_bytes(b'X' * len(raw))
    os.utime(victim, ns=(st.st_atime_ns, st.st_mtime_ns))
    changed = project()
    record('同长度同mtime坏字节仍拒选', not changed['reused'] and not changed['candidateIds'],
           reason=changed['reason'])
    victim.write_bytes(raw)
    repaired = project()
    record('坏字节修复后自动恢复', repaired['candidateIds'] == ['m-play']
           and not repaired['reused'], candidateIds=repaired['candidateIds'])
    footprint()


def read_error_recovery():
    env = env_at('read-error')
    rp = env.base / 'projection.json'
    victim = env.source / 'motion/artifacts/sk-play/index.html'
    original = Path.read_bytes

    def fail_read(path):
        if path == victim:
            raise PermissionError('合成暂时读取失败；不改实际文件权限')
        return original(path)

    with patch.object(Path, 'read_bytes', fail_read):
        bad = ml.candidate_projection(env.source / 'app.db', env.source, receipt_path=rp)
    good = ml.candidate_projection(env.source / 'app.db', env.source, receipt_path=rp)
    record('文件一直存在但暂时读取失败后也可恢复', not bad['candidateIds']
           and bool(bad['notReady']) and good['candidateIds'] == ['m-play']
           and not good['reused'], before=bad['candidateIds'], after=good['candidateIds'])
    footprint()


def chain_recovery(*, legacy):
    label = '旧50da' if legacy else '新生成'
    env = env_at('legacy-chain' if legacy else 'new-chain')
    # 真正运行50da原函数，生成旧schema1失败回执。
    if legacy:
        source = (ROOT / "tests/fixtures/historical/mirrorlib_50da5ded.py").read_bytes()
        old = types.ModuleType('projection_50da')
        exec(compile(source, f'{OLD}:mirrorlib.py', 'exec'), old.__dict__)
    victim = env.source / 'motion/artifacts/sk-play/index.html'
    raw = victim.read_bytes()
    victim.unlink()
    missing = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    with (patch.object(ml, 'candidate_projection', old.candidate_projection)
          if legacy else contextlib.nullcontext()):
        transfer.run(env.export, env.cache, root=env.root)
    rp = ml.projection_receipt_path(env.cache)
    legacy_receipt = json.loads(rp.read_bytes())
    footprint()
    # 原50da回执仍在，先维持缺件正常重试，不能误选。
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    retry_missing = transfer.run(env.export, env.cache, root=env.root)
    record(f'{label}失败回执仍缺件不误选', legacy_receipt['schemaVersion'] == 1
           and missing['selected'] == [] and not missing['complete']
           and retry_missing['projectionReused'] is False,
           schema=legacy_receipt['schemaVersion'], retry=retry_missing)
    # 恢复原旧回执字节（不是删除它），覆盖“直接从50da升级后补件”路径。
    rp.write_text(json.dumps(legacy_receipt), encoding='utf-8')
    victim.write_bytes(raw)
    complete = export_bundle.build(env.source, env.export, allow_partial_schema=True)
    result = transfer.run(env.export, env.cache, root=env.root)
    mirror = env.sync()
    record(f'真实导出传输{label}回执补件恢复并可发布镜像', complete['selected'] == ['m-play']
           and complete['complete'] and result['result'] == 'updated'
           and result['projectionReused'] is False and mirror['result'] == 'changed'
           and mirror['selected'] == ['m-play'],
           selected=complete['selected'], transfer=result, mirror=mirror)
    footprint()
    # 正常成功schema1回执也保持兼容，不需要一刀切清缓存/换schema。
    if legacy:
        success_receipt = env.base / '50da-success.json'
        old.candidate_projection(env.cache / 'app.db', env.cache,
                                 receipt_path=success_receipt)
        rp.write_bytes(success_receipt.read_bytes())
    export_bundle.build(env.source, env.export, allow_partial_schema=True)
    with patch.object(ml, 'projection_from_con', side_effect=AssertionError('不应重算')):
        nochange = transfer.run(env.export, env.cache, root=env.root)
    record(f'{label}成功回执兼容且无变化零业务字节', nochange['result'] == 'nochange'
           and nochange['bytesRead'] == 0 and nochange['projectionReused'] is True,
           transfer=nochange)
    footprint()


def main():
    if WORK.exists():
        raise RuntimeError(f'不覆盖未知已有测试现场: {WORK}')
    WORK.mkdir()
    completed = False
    try:
        direct_recovery()
        read_error_recovery()
        chain_recovery(legacy=True)
        chain_recovery(legacy=False)
        completed = True
    finally:
        footprint()
        shutil.rmtree(WORK)
        OUT.mkdir(parents=True, exist_ok=True)
        passed = sum(r['passed'] for r in RESULTS)
        result = dict(passed=passed, total=len(RESULTS), completed=completed, cases=RESULTS,
                      sampledAllocatedBytes=PEAK, temporaryRemoved=not WORK.exists(),
                      ruleFingerprint=get_baseline().fingerprint,
                      legacyCommit=OLD, baselineRoot=str(get_baseline().repo_root)
                      if hasattr(get_baseline(), 'repo_root') else os.environ.get('BILIUP_REPO'),
                      scope='SSD2合成库/真实框架文件，未联网或生产联调')
        (OUT / 'c-projection-recovery.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'{passed}/{len(RESULTS)}通过')
    return 0 if passed == len(RESULTS) else 1


if __name__ == '__main__':
    sys.exit(main())
