#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每小时单向镜像同步 v4（消费 source-view 缓存，不直连生产库）。

链路位置：export_bundle(源) → transfer(只传变化) → **mirror_sync**(本脚本) → read_service(本地读)。

判据来源全部来自 datalib 数据合同与源端导出批次：
- 字幕表、梳理表、分析正文、动画、知识点、账户账本都进水位；
- 权威 selected 清单必须与本地库同批（snapshotId + bindingByArtifact 逐个核）；
- 就绪动画包逐资源核声明，缺件不发布，保留上一版可用成品；
- 发布前核冻结源清单与源快照指纹，源变化拒绝；读服务在用代次不删。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import datalib
import mirrorlib as ml
from statelib import record_check

RESERVE_BYTES = 2 * 1024 ** 3


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode()


def run(source: Path, root: Path, *, allowed_roots=None, allowed_mounts=None,
        allow_unverified_mount: bool = False, repo_root=None, baseline=None,
        reserve_bytes: int = RESERVE_BYTES, readers_ttl: int = 900,
        bundle_path: Path | None = None,
        authority_path: Path | None = None) -> dict:
    if not allowed_roots:
        raise RuntimeError("必须显式登记写入根 --allowed-root，拒绝任意路径写入")
    source, root = Path(source).resolve(), Path(root).resolve()
    mirror = root / "mirror"
    weekly = root / "weekly"
    stage = mirror / ".stage-sync"
    # 源/镜像/周备/暂存不得互相包含；源恰为暂存目录会先删输入（旧版缺陷）
    ml.assert_disjoint(source=source, mirror=mirror, weekly=weekly)
    for p in (mirror, weekly):
        if source in (p / ".stage-sync").parents or (p / ".stage-sync") in source.parents:
            raise RuntimeError(f"暂存目录与源重叠，拒绝: {source}")
    baseline = baseline or ml.load_baseline(repo_root)
    mount_info = ml.require_mount(root, allowed_roots, allowed_mounts=allowed_mounts,
                                  allow_unverified=allow_unverified_mount)

    bundle_path = Path(bundle_path) if bundle_path else source / "bundle.json"
    authority_path = Path(authority_path) if authority_path else source / "authority.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    authority = ml.load_authority(authority_path)

    with ml.exclusive_lock(root, "mirror"):
        return _run_locked(source, root, mirror, stage, bundle, authority,
                           baseline, reserve_bytes, mount_info, readers_ttl)


def _run_locked(source, root, mirror, stage, bundle, authority,
                baseline, reserve_bytes, mount_info, readers_ttl):
    ml.ensure_dir(mirror)
    gen = None
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    try:
        # 1) 缓存里的库必须是导出那一批内容
        app_db = source / "app.db"
        if not app_db.is_file():
            raise FileNotFoundError(f"缓存缺 app.db: {app_db}")
        con = sqlite3.connect(f"file:{app_db}?mode=ro", uri=True)
        try:
            con.execute("BEGIN")
            audit = datalib.assert_contract_covered(
                con, allow_partial=bool((bundle.get("contractAudit") or {}).get("partialSchema")))
            fp = datalib.fingerprints(con)
            candidates = ml.projection_from_con(con, baseline, data_root=source)
        finally:
            con.rollback(); con.close()

        if fp["contentFingerprint"] != bundle["contentFingerprint"]:
            raise RuntimeError("本地缓存库与导出批次内容指纹不符（缓存过期/跨批）")
        if fp["content"] != (bundle.get("contentWatermark") or {}).get("digest"):
            raise RuntimeError("缓存库内容水位与导出声明不符（库/清单不同批）")
        if fp["operational"] != (bundle.get("operationalWatermark") or {}).get("digest"):
            raise RuntimeError("缓存库账户账本水位与导出声明不符")

        # 2) 权威清单必须同批，且逐个核来源绑定
        bound = ml.bind_authority(authority, app_db, candidates)
        proj = ml.apply_authority(candidates, bound)
        authoritative = set(bound["selected"])

        # 3) 源文件（缓存）必须与导出声明逐件一致：不信任传输层"说过没问题"
        bundle_files = bundle.get("files") or {}
        file_problems = []
        for rel, spec in bundle_files.items():
            p = source / rel
            if not p.is_file():
                file_problems.append(f"缓存缺文件: {rel}")
                continue
            data = p.read_bytes()
            if len(data) != spec["bytes"] or hashlib.sha256(data).hexdigest() != spec["sha256"]:
                file_problems.append(f"缓存文件与导出不符: {rel}")
        if file_problems:
            raise RuntimeError("缓存与导出清单不符: " + "; ".join(file_problems[:10]))

        # 4) 选中动画包逐资源冻结；缺件记 __MISSING__（不发布、保留上一版）
        frozen = ml.collect_projection_files(source, proj)
        for rel, spec in bundle_files.items():
            if rel.startswith("motion/artifacts/"):
                continue  # 非选中包的动画资源不进小时镜像（周备才全收）
            frozen.setdefault(rel, {"bytes": spec["bytes"], "sha256": spec["sha256"]})

        missing = [k for k in frozen if k.startswith("__MISSING__:")]
        lib_gaps = [g for g in (bundle.get("refGaps") or [])
                    if "引用文件缺失: library/" in g or "静态动画" in g]
        if lib_gaps:
            raise RuntimeError("源端附件引用缺失，保留上一版不发布: "
                               + "; ".join(g.split("（")[0] for g in lib_gaps[:10]))
        prev = ml.current_manifest(mirror)
        prev_proj = prev.get("projection") if prev else None
        prev_gen = ml.current_generation(mirror)
        valid_prev = ml.still_valid_ids(app_db, prev_proj, baseline=baseline,
                                        data_root=source) if prev_proj else set()
        merged = ml.stable_merge(proj, prev_proj, valid_prev, authoritative)

        # 保留上一版成品文件（返工期/撤回期仍可读）
        retain_files = {}
        if prev_gen is not None and valid_prev:
            retained = [m for m in merged["motionArtifacts"] if m.get("retainedFromPrevious")]
            retain_files = ml.retain_paths_for(retained)
            for rel, sha in retain_files.items():
                if rel not in frozen:
                    frozen[rel] = {"bytes": (prev_gen / rel).stat().st_size
                                   if (prev_gen / rel).is_file() else 0,
                                   "sha256": sha}

        vwm = ml.visible_watermark(merged)
        data_wm = hashlib.sha256(_canon({
            "content": fp["content"],
            "operational": fp["operational"],
            "visible": vwm,
            "files": {k: v["sha256"] for k, v in sorted(frozen.items())},
            "refGaps": bundle.get("refGaps", []),
        })).hexdigest()

        if prev and prev.get("dataWatermark") == data_wm and not missing:
            st = record_check(root, scope="hourly", ok=True, watermark=data_wm,
                              content_changed=False, kind="hourly-nochange")
            return {"result": "nochange", "dataWatermark": data_wm,
                    "visibleWatermark": vwm, "status": st, "bytesRead": 0}

        if missing:
            raise RuntimeError("选中动画包资源不完整，跳过发布（保留上一版）: "
                               + "; ".join(missing[:10]))

        # 5) 余量前检：按本次要落盘的 DB + 文件实际大小
        need = sum(v["bytes"] for v in frozen.values()) + sum(
            (source / n).stat().st_size for n in ml.DB_NAMES if (source / n).is_file())
        ok, avail = ml.free_space_ok(mirror, need, reserve_bytes)
        if not ok:
            raise RuntimeError(f"SSD 余量不足: 需要 {need}B，可用 {avail}B，"
                               f"保留 {reserve_bytes}B")

        gen = ml.build_generation(mirror, source, merged, frozen, source,
                                  {"data": data_wm,
                                   "content": {"digest": fp["content"],
                                               "categories": fp["publicCategories"]},
                                   "operational": {"digest": fp["operational"],
                                                   "categories": fp["operationalCategories"]},
                                   "visible": vwm,
                                   "snapshotId": fp["snapshotId"],
                                   "dbFingerprints": {
                                       n: {"sha256": ml.sha256_file(source / n),
                                           "bytes": (source / n).stat().st_size}
                                       for n in ml.DB_NAMES if (source / n).is_file()}},
                                  retain_from=prev_gen, retain_files=retain_files,
                                  mount_info=mount_info, contract_audit={
                                      "present": len(audit["present"]),
                                      "unknown": audit["unknown"],
                                      "absent": audit["absent"],
                                      "partialSchema": bool(
                                          (bundle.get("contractAudit") or {}).get("partialSchema")),
                                  }, ref_gaps=bundle.get("refGaps", []),
                                  authority_excluded=bound["excluded"])
        snap_fp = {n: {"sha256": ml.sha256_file(source / n),
                       "bytes": (source / n).stat().st_size}
                   for n in ml.DB_NAMES if (source / n).is_file()}
        ml.publish_generation(mirror, gen, frozen, snap_fp)
        protected = ml.live_readers(mirror, readers_ttl)
        pruned = ml.prune_generations(mirror, keep=0, protected=protected)
        st = record_check(root, scope="hourly", ok=True, watermark=data_wm,
                          content_changed=True, kind="hourly-changed")
        return {"result": "changed", "dataWatermark": data_wm, "visibleWatermark": vwm,
                "files": len(frozen), "pruned": pruned, "protected": sorted(protected),
                "selected": [m["id"] for m in merged["motionArtifacts"]],
                "refGaps": bundle.get("refGaps", []), "status": st}
    except Exception as exc:
        shutil.rmtree(stage, ignore_errors=True)
        if gen is not None and gen.exists() and \
                gen.name != (ml.current_generation(mirror).name if ml.current_generation(mirror) else ""):
            shutil.rmtree(gen, ignore_errors=True)  # 发布失败的代次不留在盘上
        try:
            record_check(root, scope="hourly", ok=False, watermark=None,
                         content_changed=False, kind="hourly",
                         error=f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
        raise


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="source-view 缓存目录（transfer 产出）")
    ap.add_argument("--root", required=True)
    ap.add_argument("--allowed-root", action="append", default=[])
    ap.add_argument("--allowed-mount", action="append", default=[],
                    help="生产必填：真实挂载点（如 /mnt/backup）")
    ap.add_argument("--allow-unverified-mount", action="store_true",
                    help="仅隔离测试；清单会记录 mountVerified=false")
    ap.add_argument("--repo", default=None, help="业务基线仓库根")
    ap.add_argument("--bundle", default=None)
    ap.add_argument("--authority", default=None)
    args = ap.parse_args()
    out = run(Path(args.source), Path(args.root), allowed_roots=args.allowed_root,
              allowed_mounts=args.allowed_mount,
              allow_unverified_mount=args.allow_unverified_mount,
              repo_root=args.repo,
              bundle_path=Path(args.bundle) if args.bundle else None,
              authority_path=Path(args.authority) if args.authority else None)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
