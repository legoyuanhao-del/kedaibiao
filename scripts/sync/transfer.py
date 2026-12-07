#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""传输客户端：把源端导出目录落到本地缓存，只搬变化文件，按字节计量。

规则（PRD"无变化不传"在传输层的落实）：
- 资源只在**导出目录内部**取（`files/<rel>`），不再按源机器绝对路径去读；
  导出目录自成一个可搬运批次，换机器后仍然成立。
- 先读 bundle.json（很小）比较 contentId；相同且本地缓存库指纹一致 → 0 业务字节。
- 文件按 sha256 比对复用；只复制缺失/变化的那几件，复制字节数如实计数。
- 每件落盘后立刻核 bytes+sha；与 bundle 不符 → 源在导出后发生变化，拒绝。
- 本地缓存先写同级的 `.transfer-stage-<本cache标识>-*`，全部校验通过后才整目录换入，
  失败时缓存保持上一批可用状态（不会留下半新半旧的缓存）。
- 内容没变时不搬业务数据，但**仍换掉源端刷新过的小清单**（见 `_refresh_manifests`），
  否则长期无变化会因旧清单过期而整链报错。清单的替换同样是"整组校验后整目录换入"：
  先在实际复用的库上核规则/作品绑定，不合格一个字都不写，失败保旧组。
- 同一份 cache 的清理与切换由**cache 级互斥**保护（不是上层 root 锁）：两个 root
  误配同一个 cache 时，各自的 root 锁保护不了对方的活跃暂存，这里从 cache 本身加锁。

计量口径：`bytesRead` = 本次实际复制的业务字节（库文件 + 资源文件）。
网络协议开销不计入；远端只拉清单时记 `probeBytes`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import datalib
import mirrorlib as ml

META = ".bundle-meta.json"
STAGE_PREFIX = ".transfer-stage-"
CACHE_MANIFESTS = ("bundle.json", "authority.json")
REQUIRED_AUTH_FIELDS = ("snapshotId", "selected", "bindingByArtifact", "ruleFingerprint")


def _cache_key(cache: Path) -> str:
    """本 cache 的稳定标识（暂存前缀与 owner 记录共用同一份算法）。"""
    return hashlib.sha256(str(Path(cache).resolve()).encode()).hexdigest()[:12]


def _stage_prefix(cache: Path) -> str:
    """暂存前缀带上本 cache 的标识。

    只按 `.transfer-stage-*` 清场会把**别的 cache/别的任务**正在写的暂存一起删掉，
    而不同 root 的锁保护不了对方现场。归属写进名字，清理只认自己的。
    """
    return f"{STAGE_PREFIX}{_cache_key(cache)}-"


def _safe_rel(rel: str) -> None:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel:
        raise ValueError(f"非法导出路径: {rel!r}")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _logical_digest(db: Path, name: str) -> str | None:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return (datalib.content_fingerprint(con) if name == "app.db"
                    else datalib.simple_db_digest(con))
        finally:
            con.close()
    except Exception:
        return None


def _copy_counted(src: Path, dst: Path) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".asset-", dir=dst.parent)
    # Restricted transfer group needs read access; parent roots stay private.
    os.fchmod(fd, 0o640)
    tmp = Path(name)
    n = 0
    try:
        with os.fdopen(fd, "wb") as fo, open(src, "rb") as fi:
            for chunk in iter(lambda: fi.read(1 << 20), b""):
                fo.write(chunk); n += len(chunk)
        os.replace(tmp, dst)
        return n
    finally:
        tmp.unlink(missing_ok=True)


def load_bundle(bundle_dir: Path) -> dict:
    p = Path(bundle_dir) / "bundle.json"
    if not p.is_file():
        raise FileNotFoundError(f"导出未完成（缺 bundle.json）: {p}")
    bundle = json.loads(p.read_text(encoding="utf-8"))
    if not bundle.get("assetRoot"):
        raise RuntimeError("导出清单缺 assetRoot：该批次未把资源放进导出目录，"
                          "换机器后无法取附件/动画（旧版导出，请重新导出）")
    return bundle


def asset_path(bundle_dir: Path, bundle: dict, rel: str) -> Path:
    """资源一律从导出目录取，sourceRoot 只作审计记录。"""
    _safe_rel(rel)
    return Path(bundle_dir) / bundle["assetRoot"] / rel


def plan(bundle: dict, cache: Path, *, force_db: bool = False) -> dict:
    """算出本批需要搬运的条目（远端只拉这些，本地也按此复用）。"""
    need_db = force_db or not _meta_content_id(cache) == bundle["contentId"]
    db_need, db_reuse = [], []
    for name in bundle.get("requiredDbs", []):
        dst = cache / name
        logical = (bundle.get("dbLogical") or {}).get(name)
        if not need_db and dst.is_file() and logical and _logical_digest(dst, name) == logical:
            db_reuse.append(name)
        else:
            db_need.append(name)
    files_need, files_reuse = {}, 0
    for rel, spec in (bundle.get("files") or {}).items():
        _safe_rel(rel)
        dst = cache / rel
        if dst.is_file() and dst.stat().st_size == spec["bytes"] and _sha256(dst) == spec["sha256"]:
            files_reuse += 1
            continue
        files_need[rel] = spec
    return {"dbNeed": db_need, "dbReuse": db_reuse,
            "filesNeed": files_need, "filesReuse": files_reuse,
            "needDb": need_db}


def _meta_content_id(cache: Path) -> str | None:
    p = Path(cache) / META
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("contentId")
    except (ValueError, OSError):
        return None


def _clean_stale_stages(parent: Path, cache: Path) -> list[str]:
    """清掉**本 cache**上次中断留下的暂存目录（前缀含归属，不碰别的任务）。"""
    removed = []
    for p in sorted(parent.glob(_stage_prefix(cache) + "*")):
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(p.name)
    return removed


def _authority_problems(auth: dict, *, expect_snapshot: str | None) -> list[str]:
    """新清单能不能用作本批次的权威依据（与 mirrorlib.load_authority 同口径）。"""
    problems = []
    if not isinstance(auth, dict):
        return ["权威清单不是 JSON 对象"]
    missing = [f for f in REQUIRED_AUTH_FIELDS if f not in auth]
    if missing:
        problems.append("缺字段: " + ", ".join(missing))
    if not isinstance(auth.get("selected"), list):
        problems.append("selected 不是数组")
    if not isinstance(auth.get("bindingByArtifact"), dict):
        problems.append("bindingByArtifact 不是对象")
    if expect_snapshot and auth.get("snapshotId") != expect_snapshot:
        problems.append("snapshotId 与本批内容不一致")
    exp = auth.get("expiresAt")
    if exp:
        try:
            from datetime import datetime
            if datetime.fromisoformat(str(exp).replace("Z", "+00:00")) < datetime.now().astimezone():
                problems.append(f"已过期 expiresAt={exp}")
        except ValueError:
            problems.append(f"expiresAt 不可解析: {exp}")
    return problems


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return obj if isinstance(obj, dict) else None


def load_authority_strict(bundle_dir: Path) -> dict:
    """权威清单在这一版合同里是**必需**的：缺文件/坏 JSON/不是对象都直接拒绝。

    第八轮复核 P1：旧实现用 `_read_json`（缺失/坏 JSON/数组都返回 None）当"没有清单"，
    于是更新路径先换缓存、镜像才报"清单不存在/不可解析"。这里把三种形态分开报错，
    换库路径与纯清单刷新路径共用同一入口，绝不静默降级为无清单模式。
    """
    p = Path(bundle_dir) / "authority.json"
    if not p.is_file():
        raise RuntimeError(f"导出批次缺权威清单 authority.json，拒绝提交（不降级为无清单）: {p}")
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"权威清单不可读，拒绝提交: {p}: {exc}") from None
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"权威清单不可解析（坏 JSON），拒绝提交: {p}: {exc}") from None
    if not isinstance(obj, dict):
        raise RuntimeError(f"权威清单必须是 JSON 对象，实际是 {type(obj).__name__}，拒绝提交: {p}")
    return obj


_RULE_CACHE: dict[str, str] = {}


def _local_rule(repo_root=None) -> str:
    """本端当前基线的规则指纹（决定"能不能选中/能不能播"的那组源码）。

    清单里的 ruleFingerprint 必须等于它；两端基线不同时不接受新清单，
    否则会用一个"按别的规则选出来的作品集合"覆盖缓存。
    """
    key = str(Path(repo_root).resolve()) if repo_root else ""
    if key not in _RULE_CACHE:
        import baseline as _baseline
        _RULE_CACHE[key] = _baseline.Baseline(repo_root).fingerprint
    return _RULE_CACHE[key]


def _link_tree(src: Path, dst: Path, skip_root: set[str]) -> None:
    """把缓存里的现存条目硬链接进暂存（同盘 O(1)，不产生业务字节）。

    只读复用：链接后两边是同一 inode，内容不会被"复制"成第二份。
    跨盘/不支持硬链接时退回复制（此时仍然不改变业务语义，只是慢）。
    """
    for root, _dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            if rel == Path(".") and name in skip_root:
                continue
            s, d = Path(root) / name, target_dir / name
            if s.is_symlink() or not s.is_file():
                continue
            try:
                os.link(s, d)
            except OSError:
                shutil.copy2(s, d)


def _refresh_manifests(bundle_dir: Path, cache: Path, bundle: dict, *,
                       allow_expired: bool = False,
                       repo_root=None) -> dict:
    """内容没变也要换掉过期的小清单 —— 但**不产生任何业务字节**。

    PRD 要求"无变化 0 传输"；清单不是业务数据，却也**不能一直沿用旧的**：
    源端每次导出都会刷新 producedAt/expiresAt，本地若照抄旧值，跨过七天后
    读服务/镜像会以"清单已过期"整链失败，而实际上内容一个字节都没变。

    提交顺序（第七轮复核 P1：原来先替换后校验，坏清单会覆盖掉合格的那份）：
      1) 先在**实际要复用的那份库**上核：规则指纹、作品集合与来源绑定，再套**当前可播候选投影**
         （与发布同一条基线规则；同视频旧件被选、来源过期/隐藏、坏声明都过不了），
         任一不合格 → 直接抛错，缓存一个字节都不动；
      2) 通过后，把现存条目硬链接进暂存目录，清单与 meta 作为**一组**写进同一暂存；
      3) 整目录切换（复用 `_commit_stage`）：切不过去就恢复上一批，绝不留
         "新 bundle + 旧 authority" 的混组。

    权威清单在这里是**必需**的：`load_authority_strict` 对缺失/坏 JSON/非对象直接报错，
    不再当成"本批没有清单"跳过（第八轮复核 P1 的第二个漏口）。

    allow_expired=True 只给**周恢复点**用：周点冻结后要留五周，而 `expiresAt` 是
    "导出 + 7 天"——按设计必然过期。此时若本地已有可用清单就保留本地那份、
    不拿过期清单覆盖（`manifestSkipped`），否则写入（它是唯一一份）。
    """
    meta_path = Path(cache) / META
    meta = _read_json(meta_path) or {}
    if meta.get("snapshotId") != bundle["contentFingerprint"]:
        raise RuntimeError("新清单与本批内容指纹不一致，拒绝只换清单")
    if meta.get("contentId") != bundle.get("contentId"):
        raise RuntimeError("新清单与缓存批次 contentId 不一致，拒绝只换清单")

    new_auth = load_authority_strict(bundle_dir)      # 缺失/坏 JSON/非对象 → 这里就抛
    problems = _authority_problems(new_auth, expect_snapshot=meta.get("snapshotId"))
    skipped = None
    if problems and allow_expired and all("已过期" in p for p in problems) \
            and (Path(cache) / "authority.json").is_file():
        skipped = "incoming-expired-kept-local"
        new_auth = None
    elif problems:
        raise RuntimeError("新权威清单不可用，保留原批次: " + "; ".join(problems))

    guard = {}
    if new_auth is not None:
        try:
            local_rule = _local_rule(repo_root)
        except Exception as exc:                      # noqa: BLE001
            raise RuntimeError(
                "无法核算本地基线规则指纹，拒绝替换清单（保留原批次）: "
                f"{type(exc).__name__}: {exc}") from None
        bound_problems = ml.authority_projection_problems(
            new_auth, Path(cache) / "app.db", data_root=Path(cache),
            receipt_path=ml.projection_receipt_path(cache), local_rule=local_rule,
            repo_root=repo_root, trace=guard)
        if bound_problems:
            raise RuntimeError("新权威清单与复用库/当前规则/当前可播候选不符，保留原批次: "
                               + "; ".join(bound_problems[:10]))

    stage = Path(tempfile.mkdtemp(prefix=f"{_stage_prefix(cache)}manifest-",
                                  dir=str(Path(cache).parent)))
    written, nbytes = [], 0
    try:
        _link_tree(Path(cache), stage, set(CACHE_MANIFESTS) | {META})
        for name, obj in (("bundle.json", bundle), ("authority.json", new_auth)):
            dst = stage / name
            if obj is None:
                old = Path(cache) / name
                if old.is_file():
                    os.link(old, dst)
                continue
            dst.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
            nbytes += dst.stat().st_size
            if _read_json(Path(cache) / name) != obj:
                written.append(name)
        meta.update({"contentId": bundle["contentId"],
                     "snapshotId": bundle["contentFingerprint"],
                     "cachedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                     "manifestRefreshedAt": bundle.get("createdAt"),
                     "authorityProducedAt": (new_auth or {}).get("producedAt"),
                     "authorityExpiresAt": (new_auth or {}).get("expiresAt")})
        (stage / META).write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        _commit_stage(stage, Path(cache))
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return {"refreshed": written, "bytes": nbytes, "skipped": skipped,
            "authorityExpiresAt": (new_auth or {}).get("expiresAt"),
            "projectionReused": guard.get("projectionReused"),
            "projectionCacheReason": guard.get("projectionCacheReason")}


def _link_or_copy(src: Path, dst: Path) -> None:
    """复用件优先硬链接（同盘 O(1)、不计量）；跨盘或不允许时退回复制。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _commit_stage(stage: Path, cache: Path) -> None:
    """整批就位：旧缓存先挪开，新批次换入；换入失败恢复旧缓存。

    任何失败都不会留下"新库 + 旧清单"的混批：暂存目录要么整批换入，要么丢弃。
    """
    if not cache.exists() and not cache.is_symlink():
        os.replace(stage, cache)
        return
    backup = cache.with_name(f".{cache.name}.previous-{int(time.time() * 1000)}")
    os.replace(cache, backup)
    try:
        os.replace(stage, cache)
    except BaseException:
        os.replace(backup, cache)      # 新批次没就位，恢复上一批可用缓存
        raise
    shutil.rmtree(backup, ignore_errors=True)


def _verify_stage(stage: Path, bundle: dict) -> None:
    """整批校验：清单声明的每件都必须在暂存里且 bytes+sha 相符，库仍是同一批。"""
    problems = []
    for rel, spec in (bundle.get("files") or {}).items():
        p = stage / rel
        if not p.is_file():
            problems.append(f"缺文件: {rel}"); continue
        if p.stat().st_size != spec["bytes"] or _sha256(p) != spec["sha256"]:
            problems.append(f"摘要不符: {rel}")
    for name in bundle.get("requiredDbs", []):
        p = stage / name
        if not p.is_file():
            problems.append(f"缺库: {name}"); continue
        logical = (bundle.get("dbLogical") or {}).get(name)
        if logical and _logical_digest(p, name) != logical:
            problems.append(f"库内容与导出批次不符: {name}")
        elif not logical:
            exp = (bundle.get("dbFingerprints") or {}).get(name) or {}
            if exp and (_sha256(p) != exp.get("sha256")
                        or p.stat().st_size != exp.get("bytes")):
                problems.append(f"库字节与导出批次不符: {name}")
    if problems:
        raise RuntimeError("批次校验未通过，不切换缓存: " + "; ".join(problems[:10]))
    app = stage / "app.db"
    if app.is_file() and _logical_digest(app, "app.db") != bundle["contentFingerprint"]:
        raise RuntimeError("暂存库与导出批次内容指纹不符（旧库/跨批拼接）")


def _assert_cache_owner(cache: Path, root: Path | None) -> None:
    """配置层硬约束：一份 cache 只能服务一个同步根。

    两个 root 误配同一个 cache 时，各自的 root 互斥锁保护不了对方的活跃暂存
    （第七轮复核 P2）。绑定写在 cache 同级（缓存目录本身会被整目录替换），
    第一次写入后即固化；发现不一致直接拒绝，而不是让两边轮流改同一份缓存。
    """
    if root is None:
        return
    marker = Path(cache).parent / f".cache-owner-{_cache_key(cache)}"
    owner = (_read_json(marker) or {}).get("root")
    me = str(Path(root).resolve())
    if owner and str(Path(owner).resolve()) != me:
        raise RuntimeError(
            f"缓存 {cache} 已绑定到另一个同步根 {owner}；同一份 cache 不得被两个 root 共用，"
            f"请为 {me} 配置独立 --cache（或清理 {marker} 后由单一 root 接管）")
    if not owner:
        marker.write_text(json.dumps({"root": me, "cache": str(Path(cache).resolve()),
                                      "boundAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
                                     ensure_ascii=False, indent=2), encoding="utf-8")


def run(bundle_dir: Path, cache: Path, *, force_db: bool = False,
        allow_expired_manifests: bool = False, root: Path | None = None,
        repo_root=None) -> dict:
    """把源端导出批次落到本地缓存。

    顺序（第五轮复核 P1）：先在 cache 同级的 `.stage-<contentId>-*` 里组装**整批**
    （复用件硬链接 + 变化件复制），逐件核 bytes+sha、核库的逻辑摘要，清单与 meta
    一起写好，最后整目录切换。任何一步失败或中断 → 暂存丢弃，缓存仍是上一批
    可用的"库 + 文件 + 清单"三件套，不会出现新库配旧清单。

    互斥（第七轮复核 P2）：清理暂存与整目录切换都在 **cache 级锁** 内，
    因此即使两个 root 指向同一个 cache，也不会互相删掉对方正在写的暂存；
    另有一份 root↔cache 绑定记录，误配直接报错。
    """
    bundle_dir = Path(bundle_dir)
    cache = Path(cache).resolve() if cache.is_symlink() else Path(cache)
    bundle = load_bundle(bundle_dir)
    cache.parent.mkdir(parents=True, exist_ok=True)
    with ml.exclusive_lock(cache.parent, f"transfer-{cache.name}"):
        _assert_cache_owner(cache, root)
        _clean_stale_stages(cache.parent, cache)
        return _run_locked(bundle_dir, cache, bundle, force_db=force_db,
                           allow_expired_manifests=allow_expired_manifests,
                           repo_root=repo_root)


def _run_locked(bundle_dir: Path, cache: Path, bundle: dict, *, force_db: bool,
                allow_expired_manifests: bool, repo_root=None) -> dict:
    p = plan(bundle, cache, force_db=force_db)

    stats = {"result": "nochange", "filesCopied": 0, "filesReused": p["filesReuse"],
             "bytesRead": 0, "dbCopied": [], "dbReused": p["dbReuse"],
             "contentId": bundle["contentId"]}

    # 快速路径：这一批已经在缓存里（无库变化、无文件变化、清单齐）→ 不重建目录，
    # 但仍然把源端刷新过的**小清单**换进来：否则跨过旧清单有效期后整链会报过期。
    if (not p["dbNeed"] and not p["filesNeed"]
            and _meta_content_id(cache) == bundle["contentId"]
            and (cache / "bundle.json").is_file()):
        ref = _refresh_manifests(bundle_dir, cache, bundle,
                                allow_expired=allow_expired_manifests,
                                repo_root=repo_root)
        stats["manifestsRefreshed"] = ref["refreshed"]
        stats["manifestSkipped"] = ref["skipped"]
        stats["manifestBytes"] = ref["bytes"]
        stats["authorityExpiresAt"] = ref["authorityExpiresAt"]
        stats["projectionReused"] = ref["projectionReused"]
        stats["projectionCacheReason"] = ref["projectionCacheReason"]
        return stats

    # 权威清单先按合同严格读一遍（缺文件/坏 JSON/非对象），再进暂存：
    # 这样"清单本身不合格"不会先把变化件复制到暂存才失败（第八轮复核 P1）。
    auth_obj = load_authority_strict(bundle_dir)
    auth_problems = _authority_problems(auth_obj,
                                        expect_snapshot=bundle["contentFingerprint"])
    if allow_expired_manifests:          # 周恢复点：过期只约束发布，不约束冻结
        auth_problems = [x for x in auth_problems if not x.startswith("已过期")]
    if auth_problems:
        raise RuntimeError("新批次权威清单不可用，不切换缓存: " + "; ".join(auth_problems[:10]))

    rid = str(bundle["contentId"])[:16]
    stage = Path(tempfile.mkdtemp(prefix=f"{_stage_prefix(cache)}{rid}-",
                                  dir=str(cache.parent)))
    try:
        # 1) 复用件：硬链接进暂存（plan 已逐件核过 bytes+sha）
        for name in p["dbReuse"]:
            _link_or_copy(cache / name, stage / name)
        for rel in (bundle.get("files") or {}):
            if rel in p["filesNeed"]:
                continue
            src = cache / rel
            if not src.is_file():
                raise FileNotFoundError(f"计划复用但缓存缺件: {rel}")
            _link_or_copy(src, stage / rel)

        # 2) 变化件：复制进暂存并逐件核（不碰缓存）
        for name in p["dbNeed"]:
            exp = (bundle["dbFingerprints"] or {}).get(name) or {}
            src = bundle_dir / "db" / name
            if not src.is_file():
                raise FileNotFoundError(f"导出缺库: {src}")
            n = _copy_counted(src, stage / name)
            got = _sha256(stage / name)
            if not exp or got != exp["sha256"] or (stage / name).stat().st_size != exp["bytes"]:
                raise RuntimeError(f"{name} 落盘与导出指纹不符（导出被改动/写入中断）")
            stats["bytesRead"] += n
            stats["dbCopied"].append(name)

        for rel, spec in p["filesNeed"].items():
            src = asset_path(bundle_dir, bundle, rel)
            if not src.is_file() or src.is_symlink():
                raise FileNotFoundError(f"导出声明存在但批次内缺资源: {rel}（导出目录不完整）")
            n = _copy_counted(src, stage / rel)
            stats["bytesRead"] += n
            got = _sha256(stage / rel)
            if got != spec["sha256"] or (stage / rel).stat().st_size != spec["bytes"]:
                raise RuntimeError(
                    f"资源与导出清单不符，拒绝: {rel}（清单 {spec['sha256'][:12]}≠实际 {got[:12]}）")
            stats["filesCopied"] += 1

        # 3) 清单与 meta 属于同一批，和库/文件一起进暂存。
        #    authority 写的是**已经过校验的那份对象**，不是再次从导出目录复制一份
        #    （否则校验与落盘之间被换掉的那份仍会进缓存）。
        shutil.copy2(bundle_dir / "bundle.json", stage / "bundle.json")
        (stage / "authority.json").write_text(
            json.dumps(auth_obj, ensure_ascii=False, indent=2), encoding="utf-8")

        # 4) 整批校验（库逻辑摘要 + 每件 bytes/sha）
        _verify_stage(stage, bundle)

        # 4b) 权威清单也要在切换之前核完：库内事实 + **当前可播候选投影**（与发布同一条
        #     基线规则）。否则缓存会先换成"新库 + 坏清单"，镜像随后才报错 ——
        #     那就是一次失败却动了缓存（第八轮复核 P1 的两个漏口都在这条路径上）。
        guard: dict = {}
        probs = ml.authority_projection_problems(
            auth_obj, stage / "app.db", data_root=stage,
            receipt_path=ml.projection_receipt_path(cache),
            local_rule=_local_rule(repo_root), repo_root=repo_root, trace=guard)
        if probs:
            raise RuntimeError("新批次权威清单不可用，不切换缓存: "
                               + "; ".join(probs[:10]))
        stats["projectionReused"] = guard.get("projectionReused")
        stats["projectionCacheReason"] = guard.get("projectionCacheReason")

        meta = {"contentId": bundle["contentId"],
                "snapshotId": bundle["contentFingerprint"],
                "cachedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "manifestRefreshedAt": bundle.get("createdAt"),
                "authorityProducedAt": (auth_obj or {}).get("producedAt"),
                "authorityExpiresAt": (auth_obj or {}).get("expiresAt"),
                "dbFingerprints": {n: {"sha256": _sha256(stage / n),
                                       "bytes": (stage / n).stat().st_size}
                                   for n in bundle.get("requiredDbs", [])
                                   if (stage / n).is_file()},
                "files": len(bundle.get("files") or {})}
        tmp = stage / (META + ".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, stage / META)

        # 5) 整批切换
        _commit_stage(stage, cache)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise

    if stats["filesCopied"] or stats["dbCopied"]:
        stats["result"] = "updated"
    return stats


def ssh_file_list(bundle: dict, p: dict) -> list[str]:
    """远端受限入口需要的文件清单（相对导出根），用于 rsync --files-from。"""
    out = ["bundle.json", "authority.json"]
    out += [f"db/{n}" for n in p["dbNeed"]]
    out += [f"{bundle['assetRoot']}/{rel}" for rel in p["filesNeed"]]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle-dir", required=True, help="export_bundle 输出目录")
    ap.add_argument("--cache", required=True, help="本地源视图缓存目录")
    ap.add_argument("--force-db", action="store_true", help="周备：拉全量库")
    ap.add_argument("--allow-expired-manifests", action="store_true",
                    help="周恢复点：允许沿用冻结点的旧清单（内容由指纹校验）")
    ap.add_argument("--root", default=None,
                    help="同步根（用于记录 root↔cache 绑定，防止两个 root 共用一份 cache）")
    ap.add_argument("--repo", default=None, help="业务基线仓库根（核规则指纹用）")
    args = ap.parse_args()
    out = run(Path(args.bundle_dir), Path(args.cache), force_db=args.force_db,
              allow_expired_manifests=args.allow_expired_manifests,
              root=Path(args.root) if args.root else None, repo_root=args.repo)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
