#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""源端导出：产出同一批的数据库快照 + **资源本体** + 清单 + 权威作品清单。

这一层是"受限导出"的项目侧实现，跑在数据所在机器（生产上即 VPS）。
输出目录内容（供传输客户端消费，**不依赖源机器绝对路径**）：
    db/app.db, db/llm_calls.db     一致快照（sqlite online backup）
    files/<相对路径>               附件与动画包资源本体（按清单逐件复制并核哈希）
    bundle.json                    批次指纹、库指纹、文件清单、引用缺口、合同审计
    authority.json                 权威作品清单（selected + bindingByArtifact + snapshotId）
    bundle.json 最后写：导入方以它存在为完成标志。

权威清单的选中规则不是本项目重写的 SQL，而是直接加载**已发布基线**：
    `server/app/services/motion_tasks.py::visible_motions()` →
    `freeze()` 取当前公开官方来源绑定 → 只留 task.binding_json 等于该绑定、
    task/artifact 均 integrated、mode=manual 的作品 → 同组按 (created_at,id) 取最新一件。
详见 `baseline.py`（含基线源码指纹，两端不一致就拒绝）。

安全顺序（第四轮复核 P1）：
    任何 mkdir/删除/复制之前，先校验源/输出/暂存互不包含、挂载点、剩余空间；
    实体写入只发生在本批暂存目录，校验通过后才切换为正式导出目录，
    失败保留上一份合格导出，不会被"先删后写"毁掉。
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from pathlib import Path

import baseline as baseline_mod
import datalib
import mirrorlib
from mirrorlib import consistent_snapshot, sha256_file

BUNDLE_SCHEMA = 3
AUTHORITY_SCHEMA = 2
ASSET_DIR = "files"
HOURLY_BATCH = re.compile(r"h-[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
WEEKLY_BATCH = re.compile(r"w-[0-9]{4}-W[0-9]{2}")


def _atomic_write(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def preflight(data_root: Path, out_dir: Path, *, allowed_roots=None,
              allowed_mounts=None, allow_unverified_mount: bool = False,
              need_bytes: int = 0, reserve_bytes: int = 2 * 1024 ** 3) -> dict:
    """写之前把该拒的都拒掉：源缺库、输出与源重叠、挂载不对、空间不够。"""
    data_root = Path(data_root).resolve()
    out_dir = Path(out_dir).absolute()
    if not (data_root / "app.db").is_file():
        raise FileNotFoundError(f"数据根缺 app.db: {data_root}")
    # out_dir 可能还不存在：先按最近的已存在祖先解析真实路径，避免软链逃逸
    probe = out_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    resolved_out = probe.resolve() / out_dir.relative_to(probe)
    if resolved_out == data_root or resolved_out in data_root.parents:
        raise RuntimeError(f"导出目录会覆盖/包含源数据根，拒绝: {resolved_out} ⊇ {data_root}")
    if data_root in resolved_out.parents:
        raise RuntimeError(f"导出目录位于源数据根内部，拒绝（复制期会读到自己的产物）: {resolved_out}")
    mount_info = {}
    if allowed_mounts:
        mount_info = mirrorlib.require_mount(
            probe, [str(probe)], allowed_mounts=allowed_mounts,
            allow_unverified=allow_unverified_mount)
    elif allowed_roots:
        # 只登记根、未登记挂载点：必须显式声明是测试降级，否则拒绝
        mount_info = mirrorlib.require_mount(
            probe, allowed_roots, allow_unverified=allow_unverified_mount)
    if need_bytes:
        ok, avail = mirrorlib.free_space_ok(probe, need_bytes, reserve_bytes)
        if not ok:
            raise RuntimeError(f"导出盘余量不足: 需要 {need_bytes}B，可用 {avail}B，"
                               f"保留 {reserve_bytes}B")
    return {"sourceRoot": str(data_root), "outDir": str(resolved_out),
            "mount": mount_info, "nearestExisting": str(probe)}


def _copy_asset(src: Path, dst: Path, expect: dict) -> int:
    """逐件复制并核 bytes+sha；不符视为源在导出后变化，直接失败。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Business filenames can already occupy NAME_MAX bytes. Keep the temporary
    # basename independent of the final name, in the same filesystem for replace.
    fd, name = tempfile.mkstemp(prefix=".asset-", dir=dst.parent)
    # Restricted transfer group needs read access; parent roots stay private.
    os.fchmod(fd, 0o640)
    tmp = Path(name)
    n = 0
    h = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as fo, open(src, "rb") as fi:
            for chunk in iter(lambda: fi.read(1 << 20), b""):
                fo.write(chunk); h.update(chunk); n += len(chunk)
        if n != expect["bytes"] or h.hexdigest() != expect["sha256"]:
            raise RuntimeError(f"资源在导出过程中变化，拒绝: {src}（冻结 {expect['sha256'][:12]}"
                               f"≠实际 {h.hexdigest()[:12]}）")
        os.replace(tmp, dst)
        return n
    finally:
        tmp.unlink(missing_ok=True)


class FrozenBatchFiles:
    """Reuse validated regular files only inside the locked M5 batch root."""

    def __init__(self, target: Path):
        self.paths = {}
        if target.parent != target.parent.resolve():
            raise ValueError("M5 批次根不能通过软链访问")
        if not (HOURLY_BATCH.fullmatch(target.name) or WEEKLY_BATCH.fullmatch(target.name)):
            raise ValueError("去重只能用于固定的 M5 小时批次或周批次")
        hourly, weekly = [], []
        for path in target.parent.iterdir():
            if path == target or path.is_symlink() or not path.is_dir():
                continue
            if HOURLY_BATCH.fullmatch(path.name):
                hourly.append(path)
            elif WEEKLY_BATCH.fullmatch(path.name):
                marker = path / ".complete"
                if marker.is_file() and not marker.is_symlink():
                    weekly.append(path)
        prior = sorted(weekly, reverse=True)[:1]
        prior += sorted(hourly, key=lambda p: p.stat().st_mtime_ns, reverse=True)[:2]
        for batch in prior:
            self._index_batch(batch)

    def _index_batch(self, batch: Path):
        manifest = batch / "bundle.json"
        if manifest.is_symlink() or not manifest.is_file():
            return
        try:
            bundle = json.loads(manifest.read_bytes())
            if bundle.get("schemaVersion") != BUNDLE_SCHEMA or bundle.get("assetRoot") != ASSET_DIR:
                return
            for name, spec in (bundle.get("files") or {}).items():
                path = mirrorlib.safe_subpath(batch, f"{ASSET_DIR}/{name}")
                self.remember(path, spec)
            for name, spec in (bundle.get("dbFingerprints") or {}).items():
                if name in mirrorlib.DB_NAMES:
                    path = mirrorlib.safe_subpath(batch, f"db/{name}")
                    self.remember(path, spec, database=True)
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
            # A stale or malformed prior view cannot prevent fresh export.
            return

    def remember(self, path: Path, spec: dict, *, database: bool = False):
        key = (path.name if database else None, spec["sha256"], spec["bytes"])
        self.paths.setdefault(key, path)

    def link(self, destination: Path, spec: dict, *, database: bool = False) -> bool:
        key = (destination.name if database else None, spec["sha256"], spec["bytes"])
        source = self.paths.get(key)
        if source is None or source == destination:
            return False
        try:
            before = source.lstat()
            if not (
                stat.S_ISREG(before.st_mode)
                and source.parent.resolve() == source.parent
                and stat.S_IMODE(before.st_mode) == 0o640
                and before.st_uid == os.geteuid()
                and before.st_gid == os.getegid()
                and before.st_size == spec["bytes"]
                and sha256_file(source) == spec["sha256"]
            ):
                self.paths.pop(key, None)
                return False
            if database and any(
                (side := source.with_name(source.name + suffix)).exists() and side.stat().st_size
                for suffix in ("-wal", "-journal")
            ):
                return False
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".reuse-", dir=destination.parent) as temp:
                linked = Path(temp) / "file"
                os.link(source, linked, follow_symlinks=False)
                after = linked.lstat()
                if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                    before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
                ):
                    self.paths.pop(key, None)
                    return False
                os.replace(linked, destination)
            return True
        except OSError as exc:
            if exc.errno not in {errno.ENOENT, errno.EXDEV, errno.EMLINK, errno.ENOTSUP}:
                raise
            self.paths.pop(key, None)
            return False


def build(data_root: Path, out_dir: Path, *,
          repo_root: str | Path | None = None,
          allow_partial_schema: bool = False,
          producer: str = "export_bundle.py",
          allowed_roots=None, allowed_mounts=None,
          allow_unverified_mount: bool = False,
          reserve_bytes: int = 2 * 1024 ** 3,
          reuse_frozen_batches: bool = False) -> dict:
    data_root = Path(data_root).resolve()
    out_dir = Path(out_dir).absolute()
    pre = preflight(data_root, out_dir, allowed_roots=allowed_roots,
                    allowed_mounts=allowed_mounts,
                    allow_unverified_mount=allow_unverified_mount)
    bl = baseline_mod.Baseline(repo_root)
    # 暂存目录必须落在导出目录**之外**的已存在祖先上：否则切换时会把暂存一起挪走
    parent = out_dir.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if parent == out_dir or out_dir in parent.parents:
        parent = parent.parent
    if not parent.is_dir():
        raise RuntimeError(f"导出目录的上级不存在: {parent}")

    reuse = FrozenBatchFiles(out_dir) if reuse_frozen_batches else None
    reused_asset_bytes = reused_db_bytes = 0
    staging = Path(tempfile.mkdtemp(prefix=".export-stage-", dir=str(parent)))
    try:
        # 1) 双库一致快照
        snaps = consistent_snapshot(data_root, staging / "db")
        snap_app = Path(snaps["app.db"]["db"])

        # 2) 同一只读事务内：合同审计 + 指纹 + 应有文件清单 + 权威选中
        con = sqlite3.connect(f"file:{snap_app}?mode=ro", uri=True)
        try:
            con.execute("BEGIN")
            audit = datalib.assert_contract_covered(con, allow_partial=allow_partial_schema)
            fp = datalib.fingerprints(con)
            refs = datalib.expected_restore_refs(con, data_root)
            proj = baseline_mod.projection_from_con(con, bl, data_root=data_root)
        finally:
            con.rollback(); con.close()

        # 3) 资源不完整的作品不列入权威可用：宁可明确排除并记录
        selected, bindings, excluded = [], {}, []
        for m in proj["motionArtifacts"]:
            missing = [f for f in (m.get("manifestFiles") or [])
                       if f"motion/artifacts/{m['storageKey']}/{f['path']}"
                       not in refs["required"]]
            if missing:
                excluded.append({"id": m["id"], "storageKey": m["storageKey"],
                                 "missingResources": len(missing)})
                continue
            selected.append(m["id"]); bindings[m["id"]] = m["binding"]

        files = {}
        for rel, spec in refs["required"].items():
            files[rel] = {**spec, "required": True}
        for rel, spec in refs["optional"].items():
            files[rel] = {**spec, "required": False}
        file_watermark = _sha_bytes(json.dumps(
            {k: v["sha256"] for k, v in sorted(files.items())},
            separators=(",", ":")).encode())

        # 4) 余量 + 复制资源本体（不写源目录一步）
        need = sum(v["bytes"] for v in files.values()) + sum(
            Path(i["db"]).stat().st_size for i in snaps.values() if i.get("present"))
        ok, avail = mirrorlib.free_space_ok(parent, need, reserve_bytes)
        if not ok:
            raise RuntimeError(f"导出余量不足: 需要 {need}B，可用 {avail}B，保留 {reserve_bytes}B")
        asset_bytes = 0
        for rel, spec in files.items():
            source = mirrorlib.safe_subpath(data_root, rel)
            destination = staging / ASSET_DIR / rel
            if reuse and reuse.link(destination, spec):
                if source.stat().st_size != spec["bytes"] or sha256_file(source) != spec["sha256"]:
                    raise RuntimeError(f"资源在导出过程中变化，拒绝: {source}")
                reused_asset_bytes += spec["bytes"]
            else:
                _copy_asset(source, destination, spec)
                if reuse:
                    reuse.remember(destination, spec)
            asset_bytes += spec["bytes"]

        db_logical = {}
        for name, info in snaps.items():
            if not info.get("present"):
                continue
            c = sqlite3.connect(f"file:{info['db']}?mode=ro", uri=True)
            try:
                db_logical[name] = (fp["contentFingerprint"] if name == "app.db"
                                    else datalib.simple_db_digest(c))
            finally:
                c.close()
            if reuse and reuse.link(Path(info["db"]), info, database=True):
                reused_db_bytes += info["bytes"]

        bundle = {
            "schemaVersion": BUNDLE_SCHEMA,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "producer": producer,
            "sourceRoot": str(data_root),          # 仅记录来源，消费端不得据此取文件
            "assetRoot": ASSET_DIR,                # 资源一律相对导出目录取
            "snapshotId": fp["contentFingerprint"],
            "batchSnapshotId": fp["snapshotId"],
            "contentWatermark": {"digest": fp["content"],
                                 "categories": fp["publicCategories"]},
            "operationalWatermark": {"digest": fp["operational"],
                                     "categories": fp["operationalCategories"]},
            "contentFingerprint": fp["contentFingerprint"],
            "fileWatermark": file_watermark,
            "assetBytes": asset_bytes,
            "contentId": _sha_bytes(json.dumps(
                {"content": fp["content"], "operational": fp["operational"],
                 "files": file_watermark}, separators=(",", ":")).encode()),
            "dbFingerprints": mirrorlib.db_fingerprints(snaps),
            "dbLogical": db_logical,
            "requiredDbs": list(mirrorlib.REQUIRED_DBS),
            "files": files,
            "refGaps": refs["gaps"],
            "complete": not refs["gaps"],
            "baseline": {
                "commit": datalib.BASELINE_COMMIT,
                "release": datalib.BASELINE_RELEASE,
                "ruleFingerprint": bl.fingerprint,
                "sourceHashes": bl.sourceHashes,
                "registryHash": bl.registryHash,
                "officialPrefixes": list(bl.officialPrefixes),
            },
            "contractAudit": {
                "present": len(audit["present"]),
                "unknown": audit["unknown"],
                "absent": audit["absent"],
                "baselineTableCount": datalib.BASELINE_TABLE_COUNT,
                "partialSchema": bool(allow_partial_schema and audit["absent"]),
                "sensitiveTables": sorted(datalib.SENSITIVE_TABLES),
            },
        }
        if reuse:
            bundle["diskReuse"] = {"assetBytes": reused_asset_bytes, "databaseBytes": reused_db_bytes}
        authority = {
            "schemaVersion": AUTHORITY_SCHEMA,
            "producedAt": bundle["createdAt"],
            "producer": producer,
            "snapshotId": fp["contentFingerprint"],
            "ruleFingerprint": bl.fingerprint,
            "selectionRule": ("baseline visible_motions(): freeze() current public official "
                              "binding; task/artifact integrated; mode=manual; "
                              "task.binding_json==binding; latest by (created_at,id) per video"),
            "officialPrefixes": list(bl.officialPrefixes),
            "selected": selected,
            "bindingByArtifact": bindings,
            "excludedMissingResources": excluded,
            "sourceNotReady": proj["sourceNotReady"],
            "excludedByRule": proj["excludedByRule"],
            "sourceDb": {"sha256": snaps["app.db"]["sha256"],
                         "bytes": snaps["app.db"]["bytes"]},
            "expiresAt": time.strftime(
                "%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() + 7 * 86400)),
        }

        _atomic_write(staging / "authority.json", authority)
        _atomic_write(staging / "bundle.json", bundle)   # 完成标志，最后写
        swap_into_place(staging, out_dir)
        return {"bundle": str(out_dir / "bundle.json"),
                "authority": str(out_dir / "authority.json"),
                "contentId": bundle["contentId"],
                "files": len(files), "assetBytes": asset_bytes,
                "refGaps": len(refs["gaps"]),
                "gapSamples": refs["gaps"][:10],
                "complete": bundle["complete"],
                "selected": selected,
                "sourceNotReady": len(proj["sourceNotReady"]),
                "ruleFingerprint": bl.fingerprint,
                "excludedMissingResources": len(excluded)}
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def swap_into_place(staging: Path, out_dir: Path) -> None:
    """验完再切换：旧目录先挪走，新目录就位后再删旧；失手可回滚。"""
    out_dir = Path(out_dir)
    if not out_dir.exists() and not out_dir.is_symlink():
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, out_dir)
        return
    backup = out_dir.with_name(f".{out_dir.name}.previous-{int(time.time())}")
    os.replace(out_dir, backup)
    try:
        os.replace(staging, out_dir)
    except Exception:
        os.replace(backup, out_dir)     # 新目录没就位，恢复上一份合格导出
        raise
    shutil.rmtree(backup, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="数据根（含 app.db/library/motion）")
    ap.add_argument("--out", required=True, help="导出目录")
    ap.add_argument("--repo", default=None, help="业务基线仓库根（默认取 BILIUP_REPO/脚本上层）")
    ap.add_argument("--allow-partial-schema", action="store_true",
                    help="仅隔离小样本用；生产全量库不得使用")
    ap.add_argument("--allowed-mount", action="append", default=[],
                    help="生产必填：真实挂载点（如 /mnt/backup）")
    ap.add_argument("--allow-unverified-mount", action="store_true",
                    help="仅隔离测试：显式跳过挂载校验（清单会记 verified=false）")
    ap.add_argument("--reuse-frozen-batches", action="store_true",
                    help="由持有批次根锁的 M5 远端入口复用已核内容")
    args = ap.parse_args()
    if not args.allowed_mount and not args.allow_unverified_mount:
        ap.error("生产必须提供 --allowed-mount（真实挂载点）；"
                 "隔离测试请显式加 --allow-unverified-mount")
    out = build(Path(args.data), Path(args.out), repo_root=args.repo,
                allow_partial_schema=args.allow_partial_schema,
                allowed_mounts=args.allowed_mount or None,
                allow_unverified_mount=args.allow_unverified_mount,
                reuse_frozen_batches=args.reuse_frozen_batches)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["complete"] else 3


if __name__ == "__main__":
    sys.exit(main())
