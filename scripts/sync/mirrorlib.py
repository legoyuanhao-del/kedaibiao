#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单向同步/五周备份内核 v4。

对应管理复核 01a375b9 的接续要求，与 v3 的差别是**判据来源**而不是补字段：
- 数据水位来自 datalib 的真实表合同（字幕表、梳理表、账户账本都在内），
  不是"analyses 三个字段"；库里出现未分类表直接拒绝（合同漂移）。
- 恢复应有清单来自数据库引用（artifacts.path 经 /data/ 锚点归一）
  与动画包 manifest.files 声明，再核文件存在；不扫目录当完整集合。
- 权威清单绑定同一批数据库：authority.snapshotId = 内容批次指纹，
  客户端在本地库上重算必须相等，且逐个核 bindingByArtifact。
- 恢复复核以恢复点自己的 manifest（全库+全文件指纹）为基准，
  "SQLite 能打开"不等于"是当时那份数据"；并重算 DB 引用反查漏收文件。
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

import datalib

MANIFEST = "manifest.json"
STATUS = "status.json"
GAPS = "gaps.json"
READERS = "readers.json"
GENERATION_PREFIX = "gen-"
CURRENT_LINK = "current"
ARTIFACT_REL = "motion/artifacts"
DB_NAMES = datalib.DATA_DBS
REQUIRED_DBS = datalib.REQUIRED_RESTORE_DBS
SCHEMA_VERSION = 5
# 现役 server/app/services/version_chain.py:23 的真实官方线前缀（仅作展示/兜底；
# 权威规则一律通过 baseline.Baseline 从基线源码取，不再在此手写 SQL）
OFFICIAL_LINE_PREFIXES = ("typed-writing:", "official-subcategory:", "official-auto:")


# ---------------------------------------------------------------------------
# 路径安全 / 挂载身份 / 互斥 / 锁
# ---------------------------------------------------------------------------
def safe_subpath(base: Path, name: str) -> Path:
    base = base.resolve()
    cur = base
    for part in Path(name).parts:
        if part in ("", ".", "..") or "\x00" in part or os.path.isabs(part):
            raise ValueError(f"非法路径段: {part!r}")
        cur = cur / part
        if cur.exists() or cur.is_symlink():
            real = cur.resolve()
            if real != base and base not in real.parents:
                raise ValueError(f"路径逃逸出根目录: {cur}")
    return base / name


def ensure_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mount_identity(path: Path) -> dict:
    """真实挂载身份：逐级上溯到 st_dev 变化的那个目录，即挂载点。"""
    real = path.resolve()
    st = os.stat(real)
    dev = st.st_dev
    cur = real
    while True:
        parent = cur.parent
        if parent == cur:
            break
        try:
            if os.stat(parent).st_dev != dev:
                break
        except OSError:
            break
        cur = parent
    return {"root": str(real), "mountPoint": str(cur), "device": dev,
            "isMount": bool(os.path.ismount(cur))}


def require_mount(root: Path, allowed_roots, *, allowed_mounts=None,
                  allow_unverified: bool = False) -> dict:
    """校验写入根：必须显式登记、真实存在；生产还须挂载点白名单且确为挂载。

    allow_unverified 只给隔离测试用，结果会写进清单（mountVerified=false），
    不允许用"同名普通目录"冒充 SSD 在线。
    """
    if not allowed_roots:
        raise RuntimeError("未登记允许的写入根；拒绝写入任意路径")
    real = Path(root).resolve()
    if not any(real == Path(a).resolve() or Path(a).resolve() in real.parents
               for a in allowed_roots):
        raise RuntimeError(f"写入根 {real} 不在已登记根内: "
                           + ", ".join(str(x) for x in allowed_roots))
    if not real.is_dir():
        raise RuntimeError(f"写入根不是已存在目录: {real}")
    info = mount_identity(real)
    if allowed_mounts:
        ok = info["mountPoint"] in [str(Path(m).resolve()) for m in allowed_mounts]
        if not ok:
            raise RuntimeError(
                f"写入根不在已登记挂载点: {info['mountPoint']} 不在 {list(allowed_mounts)}"
                "（外置盘未挂载或换成普通目录）")
        if not info["isMount"]:
            raise RuntimeError(f"登记挂载点并非真实挂载: {info['mountPoint']}")
        info["verified"] = True
    elif allow_unverified:
        info["verified"] = False
        info["unverifiedReason"] = "测试模式：未提供 --allowed-mount"
    else:
        raise RuntimeError("生产写入必须提供 --allowed-mount（真实挂载点）；"
                           "测试请显式加 --allow-unverified-mount")
    return info


def require_mount_for_target(path: Path, allowed_roots, *, allowed_mounts=None,
                             allow_unverified: bool = False) -> dict:
    """校验**将要创建**的写入根：按最近已存在祖先核挂载，判定完全在写之前完成。

    与 `require_mount` 的差别只在于目标目录可能尚未存在（SSD 已挂载但子目录还没建）。
    仍拒绝"外置盘没挂上时在系统盘同名路径上新建"的情况：祖先必须是登记挂载点。
    """
    if not allowed_roots:
        raise RuntimeError("未登记允许的写入根；拒绝写入任意路径")
    target = Path(path).absolute()
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    real_probe = probe.resolve()
    real_target = real_probe / target.relative_to(probe) if target != probe else real_probe
    if not any(real_target == Path(a).resolve() or Path(a).resolve() in real_target.parents
               for a in allowed_roots):
        raise RuntimeError(f"写入根 {real_target} 不在已登记根内: "
                           + ", ".join(str(x) for x in allowed_roots))
    # 目标本身已确认落在登记根内；挂载身份按最近已存在祖先核，不能拿祖先去比目标根
    info = require_mount(real_probe, [str(real_probe)],
                         allowed_mounts=allowed_mounts, allow_unverified=allow_unverified)
    info["target"] = str(real_target)
    info["targetExists"] = target.exists()
    return info


def create_target(path: Path, info: dict) -> Path:
    """校验通过后才建目录，并复核挂载身份没有在检测后变化。"""
    target = Path(info["target"])
    ensure_dir(target)
    now = mount_identity(target)
    if info.get("verified") and now["mountPoint"] != info["mountPoint"]:
        raise RuntimeError(f"建目录后挂载身份变化: {now['mountPoint']} ≠ {info['mountPoint']}")
    return target



def free_space_ok(root: Path, need_bytes: int, reserve_bytes: int) -> tuple[bool, int]:
    """落盘前余量检查：按本次实际要写的字节数，而不是源根第一层文件。"""
    avail = shutil.disk_usage(root).free
    return (avail - need_bytes) >= reserve_bytes, avail


def assert_disjoint(**paths: Path) -> None:
    """源/镜像/周备/编辑/暂存不得相同或互相包含（源恰为 stage 会先删输入）。"""
    items = [(k, Path(v).resolve()) for k, v in paths.items() if v is not None]
    for i, (n1, p1) in enumerate(items):
        for n2, p2 in items[i + 1:]:
            if p1 == p2:
                raise RuntimeError(f"{n1} 与 {n2} 是同一路径: {p1}")
            if p1 in p2.parents:
                raise RuntimeError(f"{n1} 包含 {n2}: {p1} ⊃ {p2}")
            if p2 in p1.parents:
                raise RuntimeError(f"{n2} 包含 {n1}: {p2} ⊃ {p1}")


@contextlib.contextmanager
def exclusive_lock(root: Path, name: str):
    ensure_dir(root)
    with open(root / f".lock-{name}", "a+") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(f"已有 {name} 任务在运行（锁 {root / ('.lock-' + name)} 被占用），"
                              "本次不并发执行，保留上一份合格结果") from None
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# 一致性双库快照
# ---------------------------------------------------------------------------
def _idle_database_identity(src: Path) -> tuple[int, ...] | None:
    if any(os.path.lexists(str(src) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        return None
    info = src.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _backup_database(src: Path, dst: Path) -> None:
    uri = src.absolute().as_uri() + "?mode=ro"
    with contextlib.ExitStack() as stack:
        try:
            source = stack.enter_context(contextlib.closing(sqlite3.connect(uri, uri=True)))
            # 在目标打开前验证源可读，避免把目标故障误认成空闲 WAL。
            source.execute("PRAGMA schema_version").fetchone()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_CANTOPEN:
                raise
            # 只读挂载不能为已收起 WAL 的空闲库重建侧文件。只复制空闲主库，
            # 并以文件身份和侧文件的前后状态拒绝与写入或检查点重叠的副本。
            identity = _idle_database_identity(src)
            if identity is None:
                raise
            shutil.copyfile(src, dst)
            if _idle_database_identity(src) != identity:
                dst.unlink()
                raise RuntimeError(f"{src.name} 快照期间源库发生变化，丢弃副本") from exc
            with contextlib.closing(sqlite3.connect(dst)) as snapshot:
                if snapshot.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise RuntimeError(f"{src.name} 隔离快照无法完成日志模式转换")
        else:
            with contextlib.closing(sqlite3.connect(dst)) as snapshot:
                source.backup(snapshot)


def consistent_snapshot(src_data: Path, dst_dir: Path,
                        required=REQUIRED_DBS) -> dict:
    ensure_dir(dst_dir)
    out = {}
    for name in DB_NAMES:
        src = src_data / name
        if not src.is_file():
            out[name] = {"db": None, "sha256": None, "bytes": 0, "present": False}
            continue
        dst = dst_dir / name
        _backup_database(src, dst)
        c = sqlite3.connect(dst.absolute().as_uri() + "?mode=ro", uri=True)
        try:
            integ = c.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            c.close()
        if integ != "ok":
            raise RuntimeError(f"{name} integrity_check 失败: {integ}")
        out[name] = {"db": str(dst), "sha256": sha256_file(dst),
                     "bytes": dst.stat().st_size, "present": True}
    for name in required:
        if not out[name]["present"]:
            raise FileNotFoundError(f"必需库缺失: {src_data / name}")
    return out


def db_fingerprints(snaps: dict) -> dict:
    return {n: {"sha256": v["sha256"], "bytes": v["bytes"]}
            for n, v in snaps.items() if v.get("present")}


# ---------------------------------------------------------------------------
# 权威 selected 清单：必须与数据库同批
# ---------------------------------------------------------------------------
class AuthorityError(RuntimeError):
    """权威清单缺失/过期/批次不符/结构不符 → 拒绝，不宽松默认。"""


REQUIRED_AUTH_FIELDS = ("schemaVersion", "snapshotId", "selected",
                        "bindingByArtifact", "producedAt")


def load_authority(path: Path | None, *, allow_expired: bool = False) -> dict:
    if path is None:
        raise AuthorityError("缺少权威 selected 清单 --authority，拒绝宽松默认同步")
    p = Path(path)
    if not p.is_file():
        raise AuthorityError(f"权威 selected 清单不存在: {p}")
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise AuthorityError(f"权威清单不可解析: {p}: {exc}") from None
    if not isinstance(obj, dict):
        raise AuthorityError("权威清单必须是 JSON 对象")
    missing = [f for f in REQUIRED_AUTH_FIELDS if f not in obj]
    if missing:
        raise AuthorityError(f"权威清单缺字段: {', '.join(missing)}")
    if not isinstance(obj["selected"], list) or not all(isinstance(x, str) for x in obj["selected"]):
        raise AuthorityError("权威清单 selected 必须是字符串数组（artifact id）")
    if not isinstance(obj["bindingByArtifact"], dict):
        raise AuthorityError("权威清单 bindingByArtifact 必须是对象")
    exp = obj.get("expiresAt")
    if exp and not allow_expired:
        try:
            from datetime import datetime
            if datetime.fromisoformat(exp.replace("Z", "+00:00")) < datetime.now().astimezone():
                raise AuthorityError(f"权威清单已过期: expiresAt={exp}")
        except ValueError:
            raise AuthorityError(f"权威清单 expiresAt 不可解析: {exp}") from None
    return obj


def bind_authority(auth: dict, snapshot_db: Path,
                   candidates: list[dict] | dict) -> dict:
    """校验权威清单属于该数据库批次，并逐个核对作品来源绑定。

    - snapshotId 必须等于本地库重算的内容批次指纹（不是只看字段存在）；
    - selected 里的 id 必须在候选集中，且 binding_json 与库内一致；
    - 候选集中未列入 selected 的，视为权威显式排除（合并阶段不得复活）。
    """
    con = sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)
    try:
        fp = datalib.content_fingerprint(con)
    finally:
        con.close()
    if auth["snapshotId"] != fp:
        raise AuthorityError(
            "权威清单不属于该数据库批次: 清单 snapshotId="
            f"{str(auth['snapshotId'])[:16]}… 本地库={fp[:16]}…"
            "（旧清单配新库或跨批拼接都会被拒）")
    by_id = {m["id"]: m for m in (
        candidates.get("motionArtifacts", []) if isinstance(candidates, dict) else candidates)}
    for aid in auth["selected"]:
        m = by_id.get(aid)
        if m is None:
            raise AuthorityError(f"权威清单含库内不可用作品: {aid}（与选中规则不一致）")
        declared = auth["bindingByArtifact"].get(aid)
        if declared is None:
            raise AuthorityError(f"权威清单缺作品来源绑定: {aid}")
        if str(declared) != str(m.get("binding")):
            raise AuthorityError(f"作品 {aid} 来源绑定与库内不一致: "
                                 f"清单={str(declared)[:40]} 库内={str(m.get('binding'))[:40]}")
    # 客户端也要独立判定"每个视频最多一件"：权威清单不能把一个视频的多件都列为选中
    per_video = {}
    for aid in auth["selected"]:
        vid = by_id[aid].get("videoId")
        if vid in per_video:
            raise AuthorityError(
                f"权威清单对同一视频选了多件: video {vid} → {per_video[vid]} 与 {aid}")
        per_video[vid] = aid
    rule = auth.get("ruleFingerprint")
    local_rule = (candidates.get("ruleFingerprint") if isinstance(candidates, dict) else None)
    if rule and local_rule and rule != local_rule:
        raise AuthorityError(
            "权威清单的基线规则指纹与本地不一致（两端基线源码不同）: "
            f"清单={str(rule)[:16]} 本地={str(local_rule)[:16]}")
    return {"selected": list(auth["selected"]),
            "snapshotId": auth["snapshotId"],
            "excluded": sorted(set(by_id) - set(auth["selected"])),
            "ruleFingerprint": rule,
            "producedAt": auth.get("producedAt")}


def authority_binding_problems(auth: dict, db_path: Path,
                               *, local_rule: str | None = None) -> list[str]:
    """清单的**库内事实**部分：规则版本、选中行的状态/模式/来源绑定、一视频一件。

    这只是提交前判据的一半，**不等价于** `bind_authority`：它不判"是不是当前那一件可播作品"
    （同视频新旧两件都 integrated、绑定相同时，旧件在这里也能过）。完整判据见
    `authority_projection_problems`，它在本函数之上再套当前可播候选投影。
    只读少量行、不算全库指纹、不起 node，适合每个小时的快路径先做一遍粗筛。

    核到的东西（缺一个都算不合格）：
      - 规则绑定：清单 ruleFingerprint 必须等于**本地当前基线**的规则指纹；
      - 作品集合：selected 里的 id 必须在库里、任务与成品都 integrated、mode=manual；
      - 来源绑定：清单 bindingByArtifact 必须等于库内该作品的 task.binding_json；
      - 一视频一件：同一 video_id 不得被选两件。
    """
    problems: list[str] = []
    rule = auth.get("ruleFingerprint")
    if local_rule is not None:
        if not rule:
            problems.append("缺 ruleFingerprint（无法证明选中规则与本端一致）")
        elif str(rule) != str(local_rule):
            problems.append("ruleFingerprint 与本地基线不一致"
                            f"（清单={str(rule)[:16]} 本地={str(local_rule)[:16]}）")
    selected = auth.get("selected") or []
    bindings = auth.get("bindingByArtifact") or {}
    db_path = Path(db_path)
    if not db_path.is_file():
        return problems + [f"待核对库不存在: {db_path}"]
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT a.id, a.status, t.status, t.mode, t.video_id, t.binding_json "
                "FROM motion_artifacts a JOIN motion_tasks t ON t.id = a.task_id").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return problems + [f"库结构无法核对作品绑定: {type(exc).__name__}: {exc}"]
    by_id = {r[0]: {"artifactStatus": r[1], "taskStatus": r[2], "mode": r[3],
                    "videoId": r[4], "binding": r[5]} for r in rows}
    per_video: dict = {}
    for aid in selected:
        row = by_id.get(aid)
        if row is None:
            problems.append(f"权威清单含库内不存在的作品: {aid}")
            continue
        if row["artifactStatus"] != "integrated" or row["taskStatus"] != "integrated" \
                or row["mode"] != "manual":
            problems.append(f"作品 {aid} 在库内并非可发布状态"
                            f"（artifact={row['artifactStatus']} task={row['taskStatus']}"
                            f" mode={row['mode']}）")
        declared = bindings.get(aid)
        if declared is None:
            problems.append(f"权威清单缺作品来源绑定: {aid}")
        elif str(declared) != str(row["binding"]):
            problems.append(f"作品 {aid} 来源绑定与库内不一致")
        if row["videoId"] in per_video:
            problems.append(f"权威清单对同一视频选了多件: video {row['videoId']} → "
                            f"{per_video[row['videoId']]} 与 {aid}")
        else:
            per_video[row["videoId"]] = aid
    return problems


# ---------------------------------------------------------------------------
# 当前可播候选投影 + 回执（提交前判据必须与发布同一条投影，且无变化时不重跑）
# ---------------------------------------------------------------------------
RECEIPT_SCHEMA = 1
RECEIPT_PREFIX = ".projection-"
_ABSENT = object()


def projection_receipt_path(cache: Path) -> Path:
    """投影回执落点：在 cache **同级**，不随缓存整目录替换而丢；按 cache 身份区分。"""
    key = hashlib.sha256(str(Path(cache).resolve()).encode()).hexdigest()[:12]
    return Path(cache).parent / f"{RECEIPT_PREFIX}{key}.json"


def _json_or_absent(path: Path | None):
    if not path:
        return _ABSENT
    p = Path(path)
    if not p.is_file():
        return _ABSENT
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return _ABSENT
    return obj if isinstance(obj, dict) else _ABSENT


def _receipt_files_ok(data_root: Path, files: dict) -> tuple[bool, str]:
    """回执里记的包内文件是否还是那些字节（缺件/被换/摘要不符都算不成立）。"""
    for rel, digest in sorted(files.items()):
        try:
            p = safe_subpath(data_root, rel)
        except ValueError:
            return False, f"回执路径非法: {rel}"
        if not p.is_file() or p.is_symlink():
            return False, f"包内文件缺失: {rel}"
        if sha256_file(p) != digest:
            return False, f"包内文件已变: {rel}"
    return True, ""


def candidate_projection(db_path: Path, data_root: Path, *, baseline=None,
                         repo_root=None, receipt_path: Path | None = None,
                         content_fingerprint: str | None = None) -> dict:
    """当前"可用且可播"的候选集合 —— 与发布用的是**同一条**基线投影。

    为什么需要它：只核"库内 integrated/manual/绑定一致"不足以说明该作品**现在**可播，
    同视频新旧两件都在库内、绑定也相同，旧件照样能过那套简化检查（第八轮复核 P1）。
    这里复用 `baseline.projection_from_con`：来源冻结、公开可见、最新件、可播校验全在。

    复用条件（缺一不可，任何一条不成立就重算）：
      - 规则版本：`ruleFingerprint` 等于本地当前基线指纹；
      - 库内容：`contentFingerprint` 等于本次实际库的内容批次指纹；
      - 包内文件：回执记下的每个文件（可播校验真正读过的那些）字节未变。
      - 完整依赖：没有来源未就绪或不可播结果；失败读取未被 hook 记录，
        不能用“成功读过的文件未变”证明失败原因仍成立，必须重新投影。
    回执按"库内容 + 资源 + 规则"绑定，因此无变化的小时不会重跑 freeze()/node。
    schema1 保持兼容：50da 已有失败回执也走完整依赖检查，成功回执正常复用。

    返回：candidateIds / notReady / excluded / playableFiles / reused / computedAt。
    """
    db_path, data_root = Path(db_path), Path(data_root)
    baseline = baseline or load_baseline(repo_root)
    if content_fingerprint is None:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            content_fingerprint = datalib.content_fingerprint(con)
        finally:
            con.close()

    why = "no-receipt"
    rec = _json_or_absent(receipt_path)
    if rec is not _ABSENT:
        if rec.get("schemaVersion") != RECEIPT_SCHEMA:
            why = "receipt-schema"
        elif rec.get("ruleFingerprint") != baseline.fingerprint:
            why = "rule-changed"
        elif rec.get("contentFingerprint") != content_fingerprint:
            why = "db-changed"
        elif rec.get("notReady") or any(
                r.get("reason") == "not-playable" for r in rec.get("excluded") or []):
            # package_reader 只 hook 成功读取。缺件/暂时不可读后补回时，库、规则、
            # 其它已读字节均可不变；旧负结果必须重算，而不是永久信任该回执。
            # 不只标记新回执：50da 原 schema1 失败回执同样在这里失效。
            why = "incomplete-read-dependencies"
        else:
            ok, why = _receipt_files_ok(data_root, rec.get("playableFiles") or {})
            if ok:
                return {"candidateIds": list(rec.get("candidateIds") or []),
                        "notReady": list(rec.get("notReady") or []),
                        "excluded": list(rec.get("excluded") or []),
                        "playableFiles": dict(rec.get("playableFiles") or {}),
                        "reused": True, "reason": "", "computedAt": rec.get("computedAt")}

    reads: dict[str, str] = {}

    def hook(storage_key, rel, data):
        reads[f"{ARTIFACT_REL}/{storage_key}/{rel}"] = hashlib.sha256(data).hexdigest()

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        proj = projection_from_con(con, baseline, data_root=data_root, read_hook=hook)
    finally:
        con.close()
    out = {"candidateIds": sorted(m["id"] for m in proj["motionArtifacts"]),
           "notReady": [{"videoId": r.get("videoId"), "reason": str(r.get("reason"))[:160],
                         "candidateArtifacts": list(r.get("candidateArtifacts") or [])}
                        for r in proj.get("sourceNotReady") or []],
           "excluded": [{"id": r.get("id"), "videoId": r.get("videoId"),
                         "reason": r.get("reason")} for r in proj.get("excludedByRule") or []],
           "playableFiles": reads, "reused": False, "reason": why,
           "computedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if receipt_path:
        rec_out = dict(out, schemaVersion=RECEIPT_SCHEMA,
                       ruleFingerprint=baseline.fingerprint,
                       contentFingerprint=content_fingerprint)
        rec_out.pop("reused", None); rec_out.pop("reason", None)
        tmp = Path(str(receipt_path) + ".tmp")
        tmp.write_text(json.dumps(rec_out, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, Path(receipt_path))
    return out


def authority_projection_problems(auth: dict, db_path: Path, *, data_root: Path,
                                  receipt_path: Path | None = None, repo_root=None,
                                  baseline=None, local_rule: str | None = None,
                                  trace: dict | None = None) -> list[str]:
    """提交前的权威清单判据：**库内可用** + **属于当前可播候选**（与发布同一条投影）。

    保留权威排除语义：只要求 selected ⊆ 当前候选，不要求所有候选都被选中。
    选中件不在候选里，说明它已不是"当前来源最新且可播"的那一件（旧件被选、
    来源已过期/隐藏、声明坏了、包内文件缺失），这类清单不得替换本地合格清单。
    """
    if local_rule is None:
        local_rule = (baseline or load_baseline(repo_root)).fingerprint
    problems = authority_binding_problems(auth, db_path, local_rule=local_rule)
    if problems:
        return problems
    try:
        proj = candidate_projection(db_path, data_root, baseline=baseline,
                                    repo_root=repo_root, receipt_path=receipt_path)
    except Exception as exc:                          # noqa: BLE001
        return [f"无法核算当前可播投影，拒绝替换清单: {type(exc).__name__}: {exc}"]
    if trace is not None:
        trace["projectionReused"] = bool(proj["reused"])
        trace["projectionCacheReason"] = proj["reason"]
        trace["candidateCount"] = len(proj["candidateIds"])
    avail = set(proj["candidateIds"])
    bad = [a for a in (auth.get("selected") or []) if a not in avail]
    if bad:
        hint = {}
        for r in proj["excluded"]:
            hint.setdefault(r.get("id"), r.get("reason"))
        for r in proj["notReady"]:
            for cid in (r.get("candidateArtifacts") or []):
                hint.setdefault(cid, f"video {r.get('videoId')} 当前来源不可用")
        detail = "; ".join(f"{a}({hint.get(a) or '非当前可播候选'})" for a in bad[:5])
        problems.append("权威清单选中的作品不属于当前可播候选（旧件被选/来源过期或隐藏/"
                        "坏声明/包内文件不可播）: " + detail)
    return problems


# ---------------------------------------------------------------------------
# 就绪投影：规则来自已发布基线（baseline.Baseline），不在这里重写 SQL
# ---------------------------------------------------------------------------
def load_baseline(repo_root=None):
    import baseline as _baseline
    return _baseline.Baseline(repo_root)


def projection_from_con(con: sqlite3.Connection, baseline, data_root=None,
                        read_hook=None) -> dict:
    """候选可见集合：逐视频只留当前来源的一件动画（等于基线 visible_motions）。"""
    import baseline as _baseline
    return _baseline.projection_from_con(con, baseline, data_root=data_root,
                                         read_hook=read_hook)


def ready_projection(snapshot_db: Path, *, baseline=None, repo_root=None,
                     data_root=None) -> dict:
    """从快照库算候选可用集合（尚未套权威清单）。"""
    baseline = baseline or load_baseline(repo_root)
    con = sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)
    try:
        return projection_from_con(con, baseline,
                                   data_root=data_root or Path(snapshot_db).parent)
    finally:
        con.close()


def apply_authority(proj: dict, bound: dict) -> dict:
    """可用集合严格等于权威 selected；不复活被排除项。"""
    sel = set(bound["selected"])
    motion = [m for m in proj["motionArtifacts"] if m["id"] in sel]
    out = dict(proj); out["motionArtifacts"] = motion
    return out


def visible_watermark(proj: dict) -> str:
    payload = {
        "motion": [f'{m["id"]}|{m["storageKey"]}|{m["createdAt"]}|{m["binding"]}'
                   for m in proj["motionArtifacts"]],
        "analysis": [f'{a["id"]}|{a["videoId"]}' for a in proj["analyses"]],
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def stable_merge(new_proj: dict, prev_proj: dict | None,
                 valid_ids: set[str], authoritative: set[str] | None) -> dict:
    """返工期保留上一版中仍有效、且未被权威排除的成品。"""
    if not prev_proj:
        return new_proj
    motion = [dict(m) for m in new_proj["motionArtifacts"]]
    seen = {m["id"] for m in motion}
    for m in prev_proj.get("motionArtifacts", []):
        if m["id"] in seen or m["id"] not in valid_ids:
            continue
        if authoritative is not None and m["id"] not in authoritative:
            continue
        item = dict(m); item["retainedFromPrevious"] = True
        motion.append(item)
    motion.sort(key=lambda m: m["id"])
    out = dict(new_proj); out["motionArtifacts"] = motion
    return out


def still_valid_ids(snapshot_db: Path, prev_proj: dict, *, baseline=None,
                    repo_root=None, data_root=None) -> set[str]:
    """上一版里仍然有效的作品 id。

    判据不是"这一行还在库里、任务还是 integrated"——那样会把已被新来源取代、
    或被更新一次发布顶掉的旧动画继续展示。基线 `visible_motions` 对每个视频
    只返回当前来源绑定的最新一件，且对成品做可播校验（contentForm 坏 → 409，
    什么都不播）。所以这里同样以"当前选中集合"为准：只有现在仍会被基线选中
    的 id 才能作为返工期保留项；坏声明的作品不会被老件掩盖。
    """
    baseline = baseline or load_baseline(repo_root)
    data_root = data_root or Path(snapshot_db).parent
    con = sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)
    try:
        current = {str(m["id"]) for m in
                   projection_from_con(con, baseline, data_root=data_root)["motionArtifacts"]}
    finally:
        con.close()
    return {str(m["id"]) for m in prev_proj.get("motionArtifacts", [])} & current


def retain_paths_for(items: list[dict]) -> dict:
    out = {}
    for m in items:
        for f in (m.get("manifestFiles") or []):
            out[f"{ARTIFACT_REL}/{m['storageKey']}/{f['path']}"] = f.get("sha256", "")
    return out


# ---------------------------------------------------------------------------
# 冻结清单
# ---------------------------------------------------------------------------
def collect_projection_files(source_data: Path, proj: dict) -> dict:
    """选中作品包逐资源冻结（声明 → 实际 bytes/sha 核对）；缺件记 __MISSING__。"""
    files = {}
    for m in proj["motionArtifacts"]:
        key = m["storageKey"]
        declared = m.get("manifestFiles") or []
        if not declared:
            files[f"__MISSING__:{key}:<manifest-empty>"] = {"bytes": 0, "sha256": ""}
            continue
        for f in declared:
            rel = f"{ARTIFACT_REL}/{key}/{f['path']}"
            safe_subpath(source_data, rel)
            p = source_data / rel
            if not p.is_file() or p.is_symlink():
                files[f"__MISSING__:{key}:{f['path']}"] = {"bytes": 0, "sha256": ""}
                continue
            data = p.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if (f.get("sha256") and digest != f["sha256"]) or \
                    (f.get("bytes") is not None and len(data) != f["bytes"]):
                files[f"__MISSING__:{key}:{f['path']}"] = {"bytes": len(data), "sha256": digest}
                continue
            files[rel] = {"bytes": len(data), "sha256": digest}
    return files


def verify_frozen_files(root: Path, frozen: dict) -> list:
    problems = []
    for rel, spec in frozen.items():
        if rel.startswith("__MISSING__:"):
            problems.append(f"引用缺失: {rel[len('__MISSING__:'):]}"); continue
        p = safe_subpath(root, rel)
        if not p.is_file():
            problems.append(f"文件缺失: {rel}"); continue
        data = p.read_bytes()
        if len(data) != spec["bytes"]:
            problems.append(f"字节数不符: {rel} ({len(data)}!={spec['bytes']})")
        if hashlib.sha256(data).hexdigest() != spec["sha256"]:
            problems.append(f"摘要不符: {rel}")
    return problems


# ---------------------------------------------------------------------------
# 代次构建 / 发布 / 清理 / 读服务握手
# ---------------------------------------------------------------------------
def build_generation(root: Path, snapshot_dir: Path, projection: dict,
                     frozen: dict, source_data: Path, watermarks: dict,
                     *, retain_from: Path | None = None,
                     retain_files: dict | None = None,
                     mount_info: dict | None = None,
                     contract_audit: dict | None = None,
                     ref_gaps: list | None = None,
                     authority_excluded: list | None = None) -> Path:
    gen = Path(tempfile.mkdtemp(prefix=GENERATION_PREFIX, dir=str(ensure_dir(root))))
    try:
        for name in DB_NAMES:
            s = snapshot_dir / name
            if s.is_file():
                shutil.copy2(s, gen / name)
        if retain_from is not None and retain_files:
            for rel in retain_files:
                if rel.startswith("__MISSING__:"):
                    continue
                src = retain_from / rel
                if src.is_file():
                    dst = safe_subpath(gen, rel); ensure_dir(dst.parent)
                    shutil.copy2(src, dst)
        for rel in frozen:
            if rel.startswith("__MISSING__:"):
                continue
            src = source_data / rel
            dst = safe_subpath(gen, rel); ensure_dir(dst.parent)
            shutil.copy2(src, dst)
        manifest = {
            "schemaVersion": SCHEMA_VERSION,
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "generatedGen": gen.name,
            "dataWatermark": watermarks["data"],
            "contentWatermark": watermarks["content"],
            "operationalWatermark": watermarks["operational"],
            "visibleWatermark": watermarks["visible"],
            "snapshotId": watermarks["snapshotId"],
            "dbFingerprints": watermarks["dbFingerprints"],
            "requiredDbs": list(REQUIRED_DBS),
            "projection": projection,
            "fileManifest": frozen,
            "refGaps": ref_gaps or [],
            "authorityExcluded": authority_excluded or [],
            "contractAudit": contract_audit or {},
            "mount": mount_info or {},
        }
        (gen / MANIFEST).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return gen
    except Exception:
        shutil.rmtree(gen, ignore_errors=True)
        raise


def publish_generation(root: Path, gen: Path, frozen: dict,
                       snapshot_fingerprints: dict) -> None:
    """发布前核：冻结文件 bytes+sha；库指纹对**源快照**（不是代次自证）。"""
    if any(k.startswith("__MISSING__:") for k in frozen):
        raise RuntimeError("就绪作品资源不完整，拒绝发布: "
                           + "; ".join(k for k in frozen if k.startswith("__MISSING__:"))[:500])
    problems = verify_frozen_files(gen, frozen)
    if problems:
        raise RuntimeError("落盘与冻结源清单不符（源可能变化）: " + "; ".join(problems[:10]))
    for name, fp in snapshot_fingerprints.items():
        f = gen / name
        if not f.is_file():
            if name in REQUIRED_DBS:
                raise RuntimeError(f"代次缺必需库: {name}")
            continue
        if sha256_file(f) != fp["sha256"] or f.stat().st_size != fp["bytes"]:
            raise RuntimeError(f"{name} 与源快照指纹不符（不是同一份数据）")
    link = root / CURRENT_LINK
    tmp = root / (CURRENT_LINK + ".new")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(gen.name)
    os.replace(tmp, link)


def current_manifest(root: Path) -> dict | None:
    link = root / CURRENT_LINK
    if not link.is_symlink():
        return None
    m = link.resolve() / MANIFEST
    return json.loads(m.read_text(encoding="utf-8")) if m.is_file() else None


def current_generation(root: Path) -> Path | None:
    link = root / CURRENT_LINK
    return link.resolve() if link.is_symlink() else None


def live_readers(root: Path, ttl_seconds: int = 900) -> set[str]:
    """读服务握手：心跳仍新鲜的代次不得删除（旧连接还在用它）。"""
    p = root / READERS
    if not p.is_file():
        return set()
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return set()
    now = time.time()
    out = set()
    for r in obj.get("readers", []):
        try:
            if now - float(r.get("heartbeatAt", 0)) <= ttl_seconds:
                out.add(str(r.get("generation")))
        except (TypeError, ValueError):
            continue
    return out


def prune_generations(root: Path, keep: int = 0, protected: set[str] | None = None) -> list:
    link = root / CURRENT_LINK
    current = link.resolve().name if link.is_symlink() else ""
    protected = protected or set()
    gens = sorted([p for p in root.iterdir()
                   if p.is_dir() and p.name.startswith(GENERATION_PREFIX)],
                  key=lambda p: p.name, reverse=True)
    removed, kept = [], 0
    for g in gens:
        if g.name == current or g.name in protected:
            continue
        if kept < keep:
            kept += 1; continue
        shutil.rmtree(g, ignore_errors=True); removed.append(g.name)
    return removed


# ---------------------------------------------------------------------------
# 恢复验证：以恢复点冻结清单为基准，并反查 DB 引用
# ---------------------------------------------------------------------------
def restore_verify(point: Path, source_expect: dict | None = None) -> dict:
    """校验恢复点完整性。

    source_expect（仅新建时传）：{"dbFingerprints": {name:{sha256,bytes}}}，用于确认
    恢复点就是刚取的那批源快照。
    不给 source_expect（同周复核）时，基准仍是恢复点自己的 manifest：
    - 清单里每个库必须存在、integrity ok、sha 等于清单冻结值；
    - 清单里每个文件必须 bytes+sha 相符；
    - 再从恢复点自己的 app.db 重算"应有引用"，清单未收/盘上缺失都算问题。
    这样"能打开的另一份 SQLite"和"事后被删的副库"都会被抓住。
    """
    out = {"db": {}, "files": {}, "problems": [], "checkedAgainst": "manifest"}
    mp = point / MANIFEST
    if not mp.is_file():
        out["problems"].append("manifest 缺失"); out["ok"] = False; return out
    try:
        mani = json.loads(mp.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        out["problems"].append("manifest 不可解析"); out["ok"] = False; return out

    db_fp = mani.get("dbFingerprints") or {}
    required = mani.get("requiredDbs") or list(REQUIRED_DBS)
    for name in sorted(set(db_fp) | set(required)):
        db = point / name
        if not db.is_file():
            out["problems"].append(f"必需库缺失: {name}" if name in required
                                   else f"清单登记库缺失: {name}")
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                integ = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error as exc:
            integ = f"error:{type(exc).__name__}: {exc}"
        info = {"integrity": integ, "sha256": sha256_file(db), "bytes": db.stat().st_size}
        out["db"][name] = info
        if integ != "ok":
            out["problems"].append(f"{name} integrity={integ}")
        exp = db_fp.get(name)
        if exp is None:
            if name in required:
                out["problems"].append(f"{name} 未在冻结清单中登记指纹")
        elif info["sha256"] != exp.get("sha256") or info["bytes"] != exp.get("bytes"):
            out["problems"].append(
                f"{name} 不是当时冻结的那份数据（sha/bytes 与清单不符）")

    frozen = mani.get("fileManifest") or {}
    for rel, spec in frozen.items():
        if rel.startswith("__MISSING__:"):
            out["problems"].append(f"清单登记缺口: {rel[len('__MISSING__:'):]}"); continue
        p = safe_subpath(point, rel) if not Path(rel).is_absolute() else point / rel
        if not p.is_file():
            out["problems"].append(f"资源缺失: {rel}"); continue
        data = p.read_bytes()
        if len(data) != spec.get("bytes") or hashlib.sha256(data).hexdigest() != spec.get("sha256"):
            out["problems"].append(f"资源摘要/字节不符: {rel}")
        out["files"][rel] = len(data)
        if p.suffix.lower() == ".json" and len(data) < (8 << 20):
            try:
                json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                out["problems"].append(f"JSON 不可解析: {rel}")

    # 从恢复点自己的主库重算应有引用：清单漏收、盘上缺失都能发现
    app_db = point / "app.db"
    if app_db.is_file():
        try:
            con = sqlite3.connect(f"file:{app_db}?mode=ro", uri=True)
            try:
                refs = datalib.expected_restore_refs(con, point)
            finally:
                con.close()
            for rel, spec in refs["required"].items():
                if rel not in frozen:
                    out["problems"].append(f"DB 引用文件未收入恢复点: {rel}（{spec.get('ref')}）")
                elif rel not in out["files"]:
                    out["problems"].append(f"DB 引用文件在盘上不可读: {rel}")
            for g in refs["gaps"][:10]:
                out["problems"].append(f"恢复点内部引用缺口: {g}")
        except (sqlite3.Error, datalib.ContractDrift) as exc:
            out["problems"].append(f"恢复点引用复核失败: {type(exc).__name__}: {exc}")

    if source_expect:
        out["checkedAgainst"] = "source+manifest"
        for name, fp in (source_expect.get("dbFingerprints") or {}).items():
            got = db_fp.get(name)
            if not got or got.get("sha256") != fp.get("sha256"):
                out["problems"].append(f"{name} 与本次源快照指纹不符")

    out["ok"] = not out["problems"]
    return out
