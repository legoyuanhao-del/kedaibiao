#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周完整备份 + 五周轮换 v5。

恢复点 = 同一批的双库快照 + 数据库引用到的全部文件（含全部动画包与附件）。
完整性判据不是"目录扫到了什么"，而是：
  1) 导出批次声明（bundle.files，required）必须齐全；
  2) 落盘后逐件核 bytes+sha；
  3) 用恢复点自己的 app.db 重算"应有引用"反查，清单漏收/盘上缺失都算失败；
  4) 同周复核以恢复点自己 manifest 的库+文件冻结指纹为基准，
     能打开的另一份 SQLite、事后被删的副库都会被判失败；
  5) 同周"同编号 = 同一份恢复集合"用**完整恢复集合摘要**判定（双库完整指纹 +
     文件集合 + 快照批次 + 规则绑定），不用只忽略执行态的 contentId ——
     只加一行 motion_attempts 的两份库 contentId 相同，但恢复点不是同一个。
     清单里的导出时间戳（createdAt/producedAt/expiresAt）不进摘要：它们允许刷新。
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
from statelib import (iso_week_key, week_index, compute_gaps, now_iso, record_check)

KEEP_WEEKS = 5


class WeekConflict(RuntimeError):
    """同一周编号出现两份不同内容：周恢复点不可变，拒绝静默覆盖。"""


def recovery_set(*, snapshot_id: str | None, db_fingerprints: dict,
                 file_manifest: dict, rule_fingerprint: str | None) -> dict:
    """一个恢复点的"完整恢复集合"摘要。

    进摘要的：双库完整 sha256+bytes、全部资源文件的 sha256、批次快照指纹、
    基线规则指纹。**不进摘要的**：createdAt/producedAt/expiresAt/generatedAt
    这些每次导出都会刷新的时间戳（否则同一份恢复集合永远对不上）。

    与 contentId 的分工：contentId 故意忽略租约/心跳/尝试流水，用来判"要不要小时
    传输"；恢复点判的是"这周冻结的到底是哪一份可恢复数据"，所以执行态也必须在内。
    """
    dbs = {n: {"sha256": (v or {}).get("sha256"), "bytes": (v or {}).get("bytes")}
           for n, v in sorted((db_fingerprints or {}).items())}
    files = {rel: (v or {}).get("sha256") for rel, v in sorted((file_manifest or {}).items())}
    payload = json.dumps({"snapshotId": snapshot_id, "dbs": dbs, "files": files,
                          "ruleFingerprint": rule_fingerprint},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"digest": hashlib.sha256(payload.encode()).hexdigest(),
            "snapshotId": snapshot_id, "dbs": dbs, "files": files,
            "fileCount": len(files), "ruleFingerprint": rule_fingerprint}


def _digest_without_rule(side: dict) -> str:
    """同一个恢复集合在"不比较规则指纹"下的摘要（给升级前的老周点用）。"""
    return recovery_set(snapshot_id=side.get("snapshotId"),
                        db_fingerprints=side.get("dbs") or {},
                        file_manifest={k: {"sha256": v}
                                       for k, v in (side.get("files") or {}).items()},
                        rule_fingerprint=None)["digest"]


def incoming_recovery_set(bundle: dict) -> dict | None:
    """源端本批次声明的恢复集合；不完整批次不构成"可恢复集合"，返回 None。"""
    if not bundle.get("complete", False):
        return None
    rule = (bundle.get("baseline") or {}).get("ruleFingerprint") or bundle.get("ruleFingerprint")
    return recovery_set(snapshot_id=bundle.get("snapshotId"),
                        db_fingerprints=bundle.get("dbFingerprints") or {},
                        file_manifest=bundle.get("files") or {},
                        rule_fingerprint=rule)


def frozen_recovery_set(point: Path) -> dict | None:
    """已冻结周点的恢复集合：以它自己的 manifest 为准（不信任后来传入的东西）。"""
    mani_path = Path(point) / ml.MANIFEST
    if not mani_path.is_file():
        return None
    try:
        mani = json.loads(mani_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return recovery_set(snapshot_id=mani.get("snapshotId"),
                        db_fingerprints=mani.get("dbFingerprints") or {},
                        file_manifest=mani.get("fileManifest") or {},
                        rule_fingerprint=mani.get("ruleFingerprint"))


def _recovery_diff(frozen: dict, incoming: dict) -> str:
    """说清差在哪一片，而不是只回一句"不同"。"""
    parts = []
    if (frozen.get("snapshotId") or "") != (incoming.get("snapshotId") or ""):
        parts.append(f"快照批次 {str(frozen.get('snapshotId'))[:12]}≠"
                     f"{str(incoming.get('snapshotId'))[:12]}")
    fd, ind = frozen.get("dbs") or {}, incoming.get("dbs") or {}
    changed = sorted(n for n in set(fd) | set(ind) if fd.get(n) != ind.get(n))
    if changed:
        parts.append("库指纹不同: " + ", ".join(changed))
    if (frozen.get("ruleFingerprint") or "") != (incoming.get("ruleFingerprint") or ""):
        parts.append("基线规则指纹不同")
    if frozen.get("fileCount") != incoming.get("fileCount"):
        parts.append(f"文件数 {frozen.get('fileCount')}≠{incoming.get('fileCount')}")
    return "; ".join(parts) or "恢复集合摘要不同"


def run(source: Path, root: Path, week: str | None = None,
        keep: int = KEEP_WEEKS, *, allowed_roots=None, allowed_mounts=None,
        allow_unverified_mount: bool = False, repo_root=None, baseline=None,
        bundle_path: Path | None = None,
        authority_path: Path | None = None) -> dict:
    if not allowed_roots:
        raise RuntimeError("必须显式登记写入根 --allowed-root")
    source, root = Path(source).resolve(), Path(root).resolve()
    ml.require_mount(root, allowed_roots, allowed_mounts=allowed_mounts,
                     allow_unverified=allow_unverified_mount)
    ml.assert_disjoint(source=source, mirror=root / "mirror", weekly=root / "weekly")
    baseline = baseline or ml.load_baseline(repo_root)
    bundle_path = Path(bundle_path) if bundle_path else source / "bundle.json"
    authority_path = Path(authority_path) if authority_path else source / "authority.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    # 周恢复点是冻结证据，不是发布动作：`expiresAt`（导出 + 7 天）不该让一个
    # 五周窗口内的周点失效 —— 内容是否同一批由 snapshotId/文件指纹判定。
    authority = ml.load_authority(authority_path, allow_expired=True)
    with ml.exclusive_lock(root, "weekly"):
        return _run_locked(source, root, week, keep, bundle, authority, baseline)


def _run_locked(source, root, week, keep, bundle, authority, baseline):
    weekly = ml.ensure_dir(root / "weekly")
    week = week or iso_week_key()
    dest = ml.safe_subpath(weekly, week)
    meta_path = dest / "meta.json"

    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("status") == "complete":
            # 同编号只能是同一份内容：本地点已冻结，源端若拿来不同内容 → 冲突而非覆盖
            frozen_id = meta.get("contentId") or meta.get("contentFingerprint")
            incoming_id = bundle.get("contentId") or bundle.get("contentFingerprint")
            if frozen_id and incoming_id and frozen_id != incoming_id:
                msg = (f"{week} 已有合格恢复点（{str(frozen_id)[:16]}），"
                       f"本次源端批次是 {str(incoming_id)[:16]}：同一周编号不得有两种内容，"
                       "保留原点，拒绝覆盖")
                record_check(root, scope="weekly", ok=False, watermark=meta.get("dataWatermark"),
                             content_changed=False, kind="weekly-conflict", week=week, error=msg)
                raise WeekConflict(msg)
            # 同编号还必须对应**同一份完整恢复集合**：只比 contentId 不够 ——
            # 只加一行 motion_attempts 的两份库 contentId 相同，但库指纹/恢复点不同。
            frozen_set = frozen_recovery_set(dest)
            incoming = incoming_recovery_set(bundle)
            if incoming is None:
                msg = (f"{week} 已冻结恢复点（{str(frozen_id)[:16]}），本次源端恢复集合不完整"
                       f"（缺口 {len(bundle.get('refGaps') or [])} 项）：无法证明是同一份可恢复数据，"
                       "保留原点，拒绝覆盖")
                record_check(root, scope="weekly", ok=False, watermark=meta.get("dataWatermark"),
                             content_changed=False, kind="weekly-conflict", week=week, error=msg)
                raise WeekConflict(msg)
            if frozen_set and frozen_set["digest"] != incoming["digest"]:
                same = (frozen_set.get("ruleFingerprint") is None
                        and _digest_without_rule(frozen_set) == _digest_without_rule(incoming))
                if not same:
                    msg = (f"{week} 已有冻结恢复点，本次源端是**另一份恢复集合**"
                           f"（{_recovery_diff(frozen_set, incoming)}）：同一周编号不得有两种恢复点，"
                           "保留原点，拒绝覆盖")
                    record_check(root, scope="weekly", ok=False,
                                 watermark=meta.get("dataWatermark"),
                                 content_changed=False, kind="weekly-conflict",
                                 week=week, error=msg)
                    raise WeekConflict(msg)
            if not meta.get("contentId"):
                meta["contentId"] = frozen_id     # 旧点补记，便于下次对账
                meta["recoverySet"] = (frozen_set or {}).get("digest")
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
            rv = ml.restore_verify(dest)  # 以恢复点自身冻结清单为基准
            if rv["ok"]:
                record_check(root, scope="weekly", ok=True,
                             watermark=meta.get("dataWatermark"),
                             content_changed=False, kind="weekly-existing", week=week)
                return {"result": "existing", "week": week, "reverified": True,
                        "contentId": frozen_id,
                        "recoverySet": (frozen_set or {}).get("digest"),
                        "gaps": compute_gaps(weekly, iso_week_key(), keep),
                        "checkedAgainst": rv["checkedAgainst"]}
            # 已有点被改/被删 → 记录后按源重建，不沿用旧 meta
            record_check(root, scope="weekly", ok=False, watermark=None,
                         content_changed=False, kind="weekly-existing", week=week,
                         error="已有恢复点复核失败: " + "; ".join(rv["problems"][:5]))

    if not bundle.get("complete", False):
        gaps = bundle.get("refGaps") or []
        msg = "源端恢复集合不完整，拒绝生成新的完整恢复点: " + "; ".join(gaps[:10])
        record_check(root, scope="weekly", ok=False, watermark=None,
                     content_changed=False, kind="weekly", error=msg, week=week)
        raise RuntimeError(msg)

    stage = weekly / f".stage-{week}"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    ml.ensure_dir(stage)
    need = sum(v["bytes"] for v in (bundle.get("files") or {}).values()) + sum(
        (source / n).stat().st_size for n in bundle.get("requiredDbs", [])
        if (source / n).is_file())
    ok_space, avail = ml.free_space_ok(weekly, need, 2 * 1024 ** 3)
    if not ok_space:
        raise RuntimeError(f"周备余量不足: 需要 {need}B，可用 {avail}B")
    try:
        app_db = source / "app.db"
        con = sqlite3.connect(f"file:{app_db}?mode=ro", uri=True)
        try:
            con.execute("BEGIN")
            datalib.assert_contract_covered(
                con, allow_partial=bool((bundle.get("contractAudit") or {}).get("partialSchema")))
            fp = datalib.fingerprints(con)
            candidates = ml.projection_from_con(con, baseline, data_root=source)
        finally:
            con.rollback(); con.close()
        if fp["contentFingerprint"] != bundle["contentFingerprint"]:
            raise RuntimeError("缓存库与导出批次不符，拒绝生成恢复点")
        bound = ml.bind_authority(authority, app_db, candidates)
        proj = ml.apply_authority(candidates, bound)

        files = bundle.get("files") or {}
        # 缓存必须与导出逐件一致（含全部动画包，不只选中）
        problems = []
        for rel, spec in files.items():
            p = source / rel
            if not p.is_file():
                problems.append(f"缓存缺文件: {rel}"); continue
            data = p.read_bytes()
            if len(data) != spec["bytes"] or hashlib.sha256(data).hexdigest() != spec["sha256"]:
                problems.append(f"缓存文件与导出不符: {rel}")
        if problems:
            raise RuntimeError("缓存与导出清单不符: " + "; ".join(problems[:10]))

        db_actual = {}
        for name in bundle.get("requiredDbs", []):
            src = source / name
            if not src.is_file():
                raise RuntimeError(f"缓存缺必需库: {name}")
            exp = bundle["dbFingerprints"].get(name)
            got = ml.sha256_file(src)
            if not exp or got != exp["sha256"] or src.stat().st_size != exp["bytes"]:
                raise RuntimeError(f"{name} 与导出批次指纹不符（不是同一份数据）")
            dst = stage / name
            shutil.copy2(src, dst)
            db_actual[name] = {"sha256": ml.sha256_file(dst), "bytes": dst.stat().st_size}

        for rel, spec in files.items():
            dst = ml.safe_subpath(stage, rel)
            ml.ensure_dir(dst.parent)
            shutil.copy2(source / rel, dst)
        verify_spec = {k: {"bytes": v["bytes"], "sha256": v["sha256"]}
                       for k, v in files.items()}
        problems = ml.verify_frozen_files(stage, verify_spec)
        if problems:
            raise RuntimeError("落盘与导出清单不符: " + "; ".join(problems[:10]))

        dwm = hashlib.sha256(json.dumps(
            {"content": fp["content"], "operational": fp["operational"],
             "visible": ml.visible_watermark(proj),
             "files": {k: v["sha256"] for k, v in sorted(files.items())}},
            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        rule = (bundle.get("baseline") or {}).get("ruleFingerprint") or bundle.get("ruleFingerprint")
        rset = recovery_set(snapshot_id=fp["contentFingerprint"], db_fingerprints=db_actual,
                            file_manifest=files, rule_fingerprint=rule)

        manifest = {
            "schemaVersion": ml.SCHEMA_VERSION,
            "generatedAt": now_iso(),
            "week": week,
            "dataWatermark": dwm,
            "contentWatermark": {"digest": fp["content"], "categories": fp["publicCategories"]},
            "operationalWatermark": {"digest": fp["operational"],
                                     "categories": fp["operationalCategories"]},
            "visibleWatermark": ml.visible_watermark(proj),
            "snapshotId": fp["contentFingerprint"],
            "ruleFingerprint": rule,
            "recoverySet": {"digest": rset["digest"], "snapshotId": rset["snapshotId"],
                            "fileCount": rset["fileCount"],
                            "ruleFingerprint": rset["ruleFingerprint"]},
            "dbFingerprints": db_actual,
            "requiredDbs": bundle.get("requiredDbs", list(ml.REQUIRED_DBS)),
            "projection": proj,
            "fileManifest": files,
            "refGaps": [],
            "contractAudit": bundle.get("contractAudit", {}),
        }
        (stage / ml.MANIFEST).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        rv = ml.restore_verify(stage, source_expect={"dbFingerprints": db_actual})
        if not rv["ok"]:
            raise RuntimeError("恢复点完整性验证未通过: " + "; ".join(rv["problems"][:10]))

        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)
        meta = {
            "week": week, "status": "complete", "capturedAt": now_iso(),
            "dataWatermark": dwm, "fileCount": len(files),
            "contentId": bundle.get("contentId"),
            "recoverySet": rset["digest"], "snapshotId": fp["contentFingerprint"],
            "ruleFingerprint": rule,
            "restoreVerified": True, "resourceCount": len(rv["files"]),
            "dbs": sorted(db_actual), "contentFingerprint": fp["contentFingerprint"],
            "inflightAudit": proj["inflightAudit"],
        }
        (dest / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        record_check(root, scope="weekly", ok=True, watermark=dwm,
                     content_changed=False, kind="weekly-new", week=week)
        retired = prune_weeks(weekly, keep)
        return {"result": "created", "week": week, "retired": retired,
                "contentId": bundle.get("contentId"),
                "recoverySet": rset["digest"],
                "fileCount": len(files), "restore": True,
                "resourceCount": len(rv["files"]), "dbs": sorted(db_actual),
                "gaps": compute_gaps(weekly, week, keep)}
    except Exception as exc:
        shutil.rmtree(stage, ignore_errors=True)
        record_check(root, scope="weekly", ok=False, watermark=None,
                     content_changed=False, kind="weekly", week=week,
                     error=f"{type(exc).__name__}: {exc}")
        raise


def prune_weeks(weekly: Path, keep: int) -> list:
    points = []
    for p in weekly.iterdir():
        meta = p / "meta.json"
        if p.is_dir() and not p.name.startswith(".") and meta.is_file():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                points.append((week_index(m["week"]), p, m["week"]))
            except (ValueError, KeyError, OSError):
                pass
    points.sort(key=lambda x: x[0], reverse=True)
    anchor = points[0][0] if points else None
    cutoff = anchor - 7 * (keep - 1) if anchor is not None else None
    retired = []
    for idx, p, wk in points:
        if cutoff is not None and idx < cutoff:
            shutil.rmtree(p); retired.append(p.name)
    return retired


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--root", required=True)
    ap.add_argument("--week", default=None)
    ap.add_argument("--keep", type=int, default=KEEP_WEEKS)
    ap.add_argument("--allowed-root", action="append", default=[])
    ap.add_argument("--allowed-mount", action="append", default=[])
    ap.add_argument("--allow-unverified-mount", action="store_true")
    ap.add_argument("--repo", default=None, help="业务基线仓库根")
    ap.add_argument("--bundle", default=None)
    ap.add_argument("--authority", default=None)
    args = ap.parse_args()
    out = run(Path(args.source), Path(args.root), args.week, args.keep,
              allowed_roots=args.allowed_root, allowed_mounts=args.allowed_mount,
              allow_unverified_mount=args.allow_unverified_mount,
              repo_root=args.repo,
              bundle_path=Path(args.bundle) if args.bundle else None,
              authority_path=Path(args.authority) if args.authority else None)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
