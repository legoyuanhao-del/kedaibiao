#!/usr/bin/env python3
"""经隔离恢复验证的 restic 增量恢复集。仅使用 Python 标准库。

仓库须事先显式 restic init；不自动 unlock/prune，也不删除导入的旧文件。
每日只保留同一根目录最近 5 个不同状态；迁移与发布快照永久固定。
大数据存在 restic 仓库；每个发布/每日恢复目录只有两个小型引用文件。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "biliup-recovery-set-v1"
REF_FORMAT = "biliup-restic-reference-v1"
ARTIFACTS = ("analyses", "analysis", "exports", "export", "analysis-artifacts", "library")
CONFIGS = ("batch.json", "features.json", "collision.json", "system_prompts.json",
           "prescreen.json", "no_expandable_samples.json", "term_synonyms.json", "llm_pricing.json")
ID_RE = re.compile(r"[0-9a-f]{64}\Z")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


class BackupError(Exception):
    pass


def fail(message):
    raise BackupError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def say(message):
    print(f"[restic backup] {message}", flush=True)


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def write_json(path, value):
    # 文件及目录 fsync 后才发布引用，掉电不会把未完成的引用当完成。
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def safe_relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        fail(f"manifest 含非法路径：{value!r}")
    rel = PurePosixPath(value)
    if rel.is_absolute() or any(p in ("", ".", "..") for p in value.split("/")):
        fail(f"manifest 含非法路径：{value!r}")
    return rel


def regular(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        fail(f"缺少文件：{path}")
    if not stat.S_ISREG(mode):
        fail(f"拒绝符号链接或特殊文件：{path}")


def tree_files(root):
    """遍历时检查目录本身，不能通过目录符号链接逃出白名单。"""
    if not stat.S_ISDIR(root.lstat().st_mode):
        fail(f"拒绝符号链接或非目录：{root}")
    result = []
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in dirs:
            path = Path(base) / name
            if not stat.S_ISDIR(path.lstat().st_mode):
                fail(f"拒绝符号链接或特殊目录：{path}")
        for name in files:
            path = Path(base) / name
            regular(path)
            result.append(path)
    return sorted(result)


def tree_directories(root):
    # 目录也是恢复内容：空目录新增/删除必须改变状态，不能只登记文件。
    tree_files(root)
    result = []
    for base, dirs, _ in os.walk(root, followlinks=False):
        for name in dirs:
            result.append((Path(base) / name).relative_to(root).as_posix())
    return sorted(result)


def is_within(path, parent):
    return path == parent or parent in path.parents


def assert_secret_policy(root):
    # 导入也不准把旧密钥偷偷送进新仓库；发现时停下，绝不静默丢文件。
    for path in tree_files(root):
        name = path.name.lower()
        if name == "llm.json" or name.startswith(".env") or "secret" in name or "apikey" in name:
            fail(f"发现禁止备份的密钥文件，停止而不丢弃：{path.relative_to(root)}")
        relative = path.relative_to(root)
        if "config" in relative.parts:
            offset = relative.parts.index("config")
            if len(relative.parts[offset + 1:]) != 1 or path.name not in CONFIGS:
                fail(f"配置文件不在非密钥白名单内，停止而不丢弃：{relative}")


def sqlite_check(path):
    regular(path)
    # 验证隔离的静态快照，避免打开时新增 WAL/SHM、污染文件清单。
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        result = [row[0] for row in connection.execute("PRAGMA integrity_check")]
    finally:
        connection.close()
    if result != ["ok"]:
        fail(f"SQLite 完整性检查失败：{path.name}：{result[:5]}")


def snapshot_db(source, target):
    regular(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    output = sqlite3.connect(target)
    start = time.monotonic()
    def progress(status, remaining, total):
        if time.monotonic() - start > 120:
            fail(f"SQLite 在线快照超时：{source.name}")
    try:
        connection.backup(output, pages=512, progress=progress)
    finally:
        output.close()
        connection.close()
    sqlite_check(target)


@contextmanager
def observed_databases(source):
    """持有两条只读观察连接；不用 immutable，不开启跨库事务或停业务。"""
    observations = {}
    try:
        for name in ("app.db", "llm_calls.db"):
            path = source / name
            regular(path)
            identity = (path.stat().st_dev, path.stat().st_ino)
            connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
            # 先登记连接，后续 PRAGMA 出错也会关闭它。
            observations[name] = (connection, None, identity)
            baseline = connection.execute("PRAGMA data_version").fetchone()[0]
            observations[name] = (connection, baseline, identity)
        yield observations
    finally:
        for connection, _, _ in observations.values():
            connection.close()


def stable_source_inventory(source, config):
    """仅资料与非密钥配置：源数据库不靠主文件 SHA 判断在线变化。"""
    for path in (source, config):
        if not stat.S_ISDIR(path.lstat().st_mode):
            fail(f"捕获期间来源目录消失、变成符号链接或特殊文件：{path}")
    files = {}
    directories = {"config"}
    for name in ARTIFACTS:
        path = source / name
        if not path.exists() and not path.is_symlink():
            continue
        paths = tree_files(path)
        prefix = "artifacts/" + name
        directories.update(("artifacts", prefix))
        directories.update(prefix + "/" + rel for rel in tree_directories(path))
        for item in paths:
            rel = prefix + "/" + item.relative_to(path).as_posix()
            files[rel] = {"path": rel, "bytes": item.stat().st_size, "sha256": digest(item)}
    for name in CONFIGS:
        path = config / name
        if path.exists() or path.is_symlink():
            regular(path)
            rel = "config/" + name
            files[rel] = {"path": rel, "bytes": path.stat().st_size, "sha256": digest(path)}
    return {"files": files, "directories": directories}


def verify_capture_window(source, config, before, observations, captured):
    after = stable_source_inventory(source, config)
    for name, (connection, baseline, identity) in observations.items():
        path = source / name
        regular(path)
        current_identity = (path.stat().st_dev, path.stat().st_ino)
        current_version = connection.execute("PRAGMA data_version").fetchone()[0]
        if current_identity != identity or current_version != baseline:
            fail(f"捕获期间 {name} 有提交或文件被替换，未发布完成引用，请稍后重试")
    if before != after:
        fail("捕获期间资料/配置的文件或目录发生变化，未发布完成引用，请稍后重试")
    db_paths = set(captured["database_paths"].values())
    captured_files = {entry["path"]: entry for entry in captured["files"] if entry["path"] not in db_paths}
    captured_dirs = set(captured["directories"]) - {"databases"}
    if captured_files != before["files"] or captured_dirs != before["directories"]:
        fail("捕获内容与稳定来源清单不一致，未发布完成引用，请稍后重试")


class Restic:
    def __init__(self):
        repository = os.environ.get("BILI_RESTIC_REPOSITORY", "")
        password = os.environ.get("RESTIC_PASSWORD_FILE", "")
        if not repository or not password:
            fail("必须配置 BILI_RESTIC_REPOSITORY 和 RESTIC_PASSWORD_FILE；仓库须先显式 init")
        password_path = Path(password)
        regular(password_path)
        if password_path.stat().st_mode & 0o077:
            fail("RESTIC_PASSWORD_FILE 不能允许组或其它用户访问，请设置 chmod 600")
        if not password_path.stat().st_size:
            fail("RESTIC_PASSWORD_FILE 不能为空")
        if ":" not in repository:
            repository = str(Path(repository).expanduser().resolve())
        self.binary = os.environ.get("BILI_RESTIC_BIN", "restic")
        self.environment = os.environ.copy()
        for key in ("RESTIC_PASSWORD", "RESTIC_PASSWORD_COMMAND", "RESTIC_REPOSITORY_FILE"):
            self.environment.pop(key, None)
        try:
            version = subprocess.run([self.binary, "version"], capture_output=True, text=True, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            fail(f"restic 不可执行：{exc}")
        match = re.search(r"restic (\d+)\.(\d+)\.(\d+)", version.stdout)
        if not match or tuple(map(int, match.groups())) < (0, 16, 0):
            fail("需要 restic >= 0.16.0")
        self.command = [self.binary, "--no-cache", "-r", repository,
                        "--password-file", str(password_path.resolve())]
        configured_lock = os.environ.get("BILI_BACKUP_LOCK_FILE")
        if configured_lock:
            self.lock_file = Path(configured_lock).expanduser().absolute()
        elif ":" not in repository:
            repository_path = Path(repository).expanduser().resolve()
            self.lock_file = repository_path.parent / ("." + repository_path.name + ".biliup.lock")
        else:
            fail("远程仓库必须显式配置本机 BILI_BACKUP_LOCK_FILE，与其它备份/副本操作共用")

    def run(self, arguments, cwd=None):
        result = subprocess.run(self.command + arguments, cwd=cwd, env=self.environment,
                                capture_output=True, text=True)
        if result.returncode:
            # 任一非零包括 restic 部分成功状态 3 都是失败。不会自动解仓库锁。
            fail(f"restic {arguments[0]} 失败（状态 {result.returncode}）；不自动 unlock：\n{result.stderr.strip()}")
        return result.stdout

    def full_id(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{8,64}", value):
            fail("restic backup 没有返回合法 snapshot_id")
        snapshots = json.loads(self.run(["snapshots", "--json", value]))
        if len(snapshots) != 1 or not ID_RE.fullmatch(snapshots[0].get("id", "")):
            fail("无法唯一确定 restic 完整快照 ID")
        return snapshots[0]["id"]

    def restore_payload(self, snapshot_id, target):
        if not ID_RE.fullmatch(snapshot_id):
            fail("引用必须使用完整的 64 位十六进制快照 ID")
        # 恢复前检查树，拒绝路径逃逸、软链接、设备文件等。
        nodes = self.run(["ls", "--json", snapshot_id])
        seen = set()
        for line in nodes.splitlines():
            node = json.loads(line)
            if node.get("struct_type") == "snapshot":
                continue
            value = node.get("path", "")
            if not value.startswith("/payload"):
                fail(f"快照含恢复范围外路径：{value!r}")
            rel = safe_relative(value[1:])
            if rel.parts[0] != "payload" or node.get("type") not in ("dir", "file"):
                fail(f"快照含非法节点：{value!r}")
            if value in seen:
                fail(f"快照含重复路径：{value!r}")
            seen.add(value)
        if "/payload/manifest.json" not in seen:
            fail("快照缺少 payload/manifest.json")
        self.run(["restore", snapshot_id, "--target", str(target)])
        return target / "payload"


@contextmanager
def repository_lock(restic):
    lock = restic.lock_file
    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.exists() or lock.is_symlink():
        regular(lock)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("另一个备份/恢复操作正在使用同一根目录，请稍后重试")
        yield


@contextmanager
def workspace(backup_root, restic):
    with repository_lock(restic):
        backup_root.mkdir(parents=True, exist_ok=True)
        stage = backup_root / ".staging"
        if stage.exists() or stage.is_symlink():
            if not stat.S_ISDIR(stage.lstat().st_mode):
                fail(".staging 不能是符号链接或特殊文件")
        else:
            stage.mkdir(mode=0o700)
        yield stage


def reset_dir(path):
    if path.exists() or path.is_symlink():
        if not stat.S_ISDIR(path.lstat().st_mode):
            fail(f"暂存路径不能是符号链接：{path}")
        shutil.rmtree(path)
    path.mkdir(mode=0o700)


def manifest_for(payload, database_paths, recovery_type, source=None, config=None):
    files = [{"path": p.relative_to(payload).as_posix(), "bytes": p.stat().st_size,
              "sha256": digest(p)} for p in tree_files(payload)]
    return {"format": FORMAT, "created_at": now(), "recovery_type": recovery_type,
            "database_paths": database_paths, "files": files,
            "directories": tree_directories(payload),
            "source_data_dir": str(source) if source else None,
            "source_config_dir": str(config) if config else None,
            "secret_policy": "explicit non-secret config allowlist; llm.json and .env excluded"}


def validate_manifest(root, manifest, exact=True):
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        fail("不支持的恢复集 manifest 格式")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        fail("manifest files 必须是非空文件清单")
    expected = set()
    for entry in entries:
        if not isinstance(entry, dict):
            fail("manifest 含非法文件条目")
        rel = safe_relative(entry.get("path"))
        if str(rel) in expected:
            fail(f"manifest 含重复路径：{rel}")
        expected.add(str(rel))
        path = root / str(rel)
        regular(path)
        size = entry.get("bytes")
        if type(size) is not int or size < 0 or not ID_RE.fullmatch(str(entry.get("sha256", ""))):
            fail(f"manifest 含非法哈希或大小：{rel}")
        if path.stat().st_size != size or digest(path) != entry["sha256"]:
            fail(f"文件 SHA-256/大小校验失败：{rel}")
    actual = {p.relative_to(root).as_posix() for p in tree_files(root)}
    if exact and actual != expected | {"manifest.json"}:
        fail(f"manifest 文件集合不一致：额外 {sorted(actual - expected - {'manifest.json'})}；缺少 {sorted(expected - actual)}")
    directories = manifest.get("directories")
    if exact or directories is not None:
        if not isinstance(directories, list):
            fail("manifest directories 必须登记完整目录结构，包括空目录")
        expected_directories = {str(safe_relative(value)) for value in directories}
        if len(expected_directories) != len(directories):
            fail("manifest directories 含重复目录")
        actual_directories = set(tree_directories(root))
        if exact and actual_directories != expected_directories:
            fail(f"manifest 目录集合不一致：额外 {sorted(actual_directories - expected_directories)}；缺少 {sorted(expected_directories - actual_directories)}")
        if not expected_directories <= actual_directories:
            fail("manifest 目录缺失")
    return expected


def validate_payload(payload, manifest_hash=None):
    regular(payload / "manifest.json")
    if manifest_hash and digest(payload / "manifest.json") != manifest_hash:
        fail("恢复出的 manifest 与引用哈希不符")
    manifest = json.loads((payload / "manifest.json").read_text(encoding="utf-8"))
    expected = validate_manifest(payload, manifest)
    assert_secret_policy(payload)
    databases = manifest.get("database_paths")
    category = manifest.get("recovery_type")
    needed = {"app.db"} if category == "legacy-daily-single-db" else {"app.db", "llm_calls.db"}
    if category not in ("full", "legacy-daily-single-db") or not isinstance(databases, dict) or set(databases) != needed:
        fail("恢复集数据库类型或双库范围不合法")
    for name, value in databases.items():
        rel = str(safe_relative(value))
        if rel not in expected:
            fail(f"数据库未被 manifest 覆盖：{name}")
        sqlite_check(payload / rel)
    return manifest


def state_digest(manifest):
    canonical = {"files": sorted(manifest["files"], key=lambda entry: entry["path"]),
                 "directories": sorted(manifest["directories"]),
                 "database_paths": manifest["database_paths"], "recovery_type": manifest["recovery_type"]}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()


def root_tag(root):
    return "refs-root:" + hashlib.sha256(str(root).encode()).hexdigest()


def expire_daily(restic, root):
    """仅治理本程序、当前根目录已登记的 daily 状态，不盲删仓库快照。"""
    snapshots = json.loads(restic.run(["snapshots", "--json"]))
    allowed = {}
    for snapshot in snapshots:
        tags = set(snapshot.get("tags", []))
        if {"biliup-managed", "daily", root_tag(root)} <= tags and "pinned" not in tags:
            allowed[snapshot["id"]] = snapshot
    groups = {}
    for path in root.iterdir():
        if path.name.startswith(".") or not path.is_dir() or path.is_symlink():
            continue
        if not (path / "snapshot.json").exists() or not (path / ".complete.json").exists():
            continue
        ref = load_reference(path)
        if ref.get("kind") != "daily" or ref["snapshot_id"] not in allowed:
            continue
        state = ref.get("state_digest")
        if not isinstance(state, str) or not ID_RE.fullmatch(state):
            continue  # 旧版本没有状态登记，保守留下。
        if "state:" + state not in allowed[ref["snapshot_id"]].get("tags", []):
            fail("daily 引用状态与仓库标签不一致，停止保留治理")
        groups.setdefault(state, []).append((path, ref))
    ordered = sorted(groups, key=lambda state: max(ref["created_at"] for _, ref in groups[state]), reverse=True)
    for state in ordered[5:]:
        references = groups[state]
        snapshot_ids = sorted({ref["snapshot_id"] for _, ref in references})
        # 先撤销成功标记，再忘记。掉电也不会留下指向已忘记快照的完成标记。
        for path, ref in references:
            expired = path / ".expired.json"
            if expired.exists():
                fail(f"已有过期标记待人工核验：{path}")
            (path / ".complete.json").rename(expired)
            sync_dir(path)
        try:
            restic.run(["forget"] + snapshot_ids)
        except BackupError:
            # 非零时不能确认远端是否已部分忘记，保持 expired，绝不伪造 complete。
            raise
        say(f"daily 保留治理：状态 {state[:12]} 的 {len(references)} 个引用已过期；内容块未 prune")


def publish(restic, stage, backup_root, name, kind, payload, migration=False):
    manifest = validate_payload(payload)
    state = state_digest(manifest)
    manifest_hash = digest(payload / "manifest.json")
    reuse = None
    if kind == "daily" and not migration:
        snapshots = json.loads(restic.run(["snapshots", "--json"]))
        wanted = {"biliup-managed", "daily", root_tag(backup_root), "state:" + state}
        candidates = [s for s in snapshots if wanted <= set(s.get("tags", [])) and "pinned" not in s.get("tags", [])]
        if candidates:
            reuse = max(candidates, key=lambda s: s["time"])
    if reuse:
        snapshot_id = reuse["id"]
        summary = {"message_type": "summary", "snapshot_id": snapshot_id,
                   "data_added": 0, "data_added_packed": 0, "reused": True}
        say("内容未变：复用已存在快照，不新增数据或快照")
    else:
        say("提交完整文件清单，仓库仅新增未存在的内容块")
        tags = ["biliup", "biliup-managed", root_tag(backup_root), "state:" + state, "name:" + name]
        tags += ["migration", "pinned"] if migration else [kind]
        if kind == "release":
            tags += ["release", "pinned"]
        command = ["backup", "--json", "--force"]
        for tag in sorted(set(tags)):
            command += ["--tag", tag]
        output = restic.run(command + ["payload"], cwd=stage)
        summaries = [json.loads(line) for line in output.splitlines() if line.strip()]
        summaries = [s for s in summaries if s.get("message_type") == "summary"]
        if len(summaries) != 1:
            fail("restic 没有返回唯一成功摘要")
        summary = summaries[0]
        snapshot_id = restic.full_id(summary.get("snapshot_id"))
    verify = stage / "verify"
    reset_dir(verify)
    say("隔离恢复并核验每个文件与 SQLite 完整性")
    restored = restic.restore_payload(snapshot_id, verify)
    restored_manifest = validate_payload(restored, None if reuse else manifest_hash)
    if state_digest(restored_manifest) != state:
        fail("隔离恢复状态与本次源文件状态不符")
    manifest_hash = digest(restored / "manifest.json")
    reference = {"format": REF_FORMAT, "snapshot_id": snapshot_id,
                 "manifest_sha256": manifest_hash, "kind": kind, "name": name,
                 "created_at": now(), "source_data_dir": manifest.get("source_data_dir"),
                 "recovery_type": manifest["recovery_type"], "state_digest": state,
                 "original_created_at": manifest.get("original_created_at"),
                 "pinned": migration or kind == "release", "summary": summary}
    new_ref = stage / "reference"
    reset_dir(new_ref)
    write_json(new_ref / "snapshot.json", reference)
    write_json(new_ref / ".complete.json", {"format": REF_FORMAT, "status": "complete",
               "snapshot_id": snapshot_id, "manifest_sha256": manifest_hash, "verified_at": now(),
               "verification": "restic isolated restore + exact SHA-256 manifest + SQLite integrity_check"})
    sync_dir(new_ref)
    destination = backup_root / name
    if destination.exists() or destination.is_symlink():
        fail(f"已有恢复引用/目录，不覆盖：{destination}")
    new_ref.rename(destination)
    sync_dir(backup_root)
    shutil.rmtree(verify)
    shutil.rmtree(payload)
    if kind == "daily" and not migration:
        # 最新快照已验证并发布。保留治理失败不把这份已完成产出谎报为备份失败。
        try:
            expire_daily(restic, backup_root)
        except (BackupError, OSError, ValueError) as exc:
            print(f"警告：新备份完成；daily 保留治理未完成：{exc}", file=sys.stderr)
    print(json.dumps({"status": "complete", "reference": str(destination),
                      "snapshot_id": snapshot_id, "data_added": summary.get("data_added"),
                      "data_added_packed": summary.get("data_added_packed")}, ensure_ascii=False))
    say(f"成功：{destination}")


def prepare_args(args):
    root = Path(args.backup_root).expanduser().resolve()
    name = args.name or f"{args.kind}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    if not NAME_RE.fullmatch(name) or name.startswith("."):
        fail("--name 只能以字母/数字开头，包含字母、数字、点、下划线、连字符")
    if (root / name).exists() or (root / name).is_symlink():
        fail(f"已有恢复引用/目录，不覆盖：{root / name}")
    return root, name


def backup(args):
    root, name = prepare_args(args)
    source = Path(args.source_dir).expanduser().resolve()
    config = Path(args.config_dir).expanduser().resolve()
    if not source.is_dir() or not config.is_dir():
        fail("数据目录及配置目录必须存在")
    for name_db in ("app.db", "llm_calls.db"):
        regular(source / name_db)
    for item in ARTIFACTS:
        path = source / item
        if path.exists() or path.is_symlink():
            tree_files(path)
            if is_within(root, path.resolve()) or is_within(path.resolve(), root):
                fail(f"备份根目录与产物目录重叠：{path}")
    if is_within(root, config) or is_within(source, root) or is_within(config, root):
        fail("备份根目录不能包含来源，也不能放在配置目录内")
    for item in CONFIGS:
        path = config / item
        if path.exists() or path.is_symlink():
            regular(path)
    if args.dry_run:
        say(f"dry-run：两个 SQLite 用在线 backup API；产物/配置只用白名单；完整恢复验证后发布 {root / name}；不写文件")
        return
    restic = Restic()
    with workspace(root, restic) as stage:
        payload = stage / "payload"
        reset_dir(payload)
        with observed_databases(source) as observations:
            before = stable_source_inventory(source, config)
            database_paths = {}
            for item in ("app.db", "llm_calls.db"):
                target = payload / "databases" / item
                snapshot_db(source / item, target)
                database_paths[item] = target.relative_to(payload).as_posix()
            for item in ARTIFACTS:
                if (source / item).exists():
                    shutil.copytree(source / item, payload / "artifacts" / item, symlinks=True)
            (payload / "config").mkdir()
            for item in CONFIGS:
                if (config / item).exists():
                    shutil.copy2(config / item, payload / "config" / item, follow_symlinks=False)
            captured = manifest_for(payload, database_paths, "full", source, config)
            verify_capture_window(source, config, before, observations, captured)
            # 这是稳定捕获窗口的验收，不伪称不同 SQLite/文件间有全局事务。
            captured["capture_consistency"] = "stable-window: two live SQLite data_version observers + exact before/after/captured artifact-config inventories"
            write_json(payload / "manifest.json", captured)
        publish(restic, stage, root, name, args.kind, payload)


def import_legacy(args):
    root, name = prepare_args(args)
    source = Path(args.legacy_dir or args.legacy_file).expanduser()
    # 不 resolve 单文件/目录后再判断，避免把符号链接伪装成普通文件。
    if args.legacy_file:
        regular(source)
        source = source.absolute()
        sqlite_check(source)
        original_files = [source]
    else:
        source = source.absolute()
        original_files = tree_files(source)
        original_directories = tree_directories(source)
        assert_secret_policy(source)
        if (source / "manifest.json").exists():
            old = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
            validate_manifest(source, old, exact=False)
    if is_within(root, source.resolve()) or is_within(source.resolve(), root):
        fail("导入来源不能与新备份根目录重叠")
    db_paths = {}
    if args.legacy_file:
        db_paths["app.db"] = "legacy/" + source.name
    else:
        for db in ("app.db", "llm_calls.db"):
            candidates = [p for p in (source / "databases" / db, source / db) if p.exists()]
            if len(candidates) != 1:
                if db == "llm_calls.db" and not candidates and args.kind == "daily":
                    continue
                fail(f"旧恢复集必须唯一包含 {db}")
            sqlite_check(candidates[0])
            db_paths[db] = "legacy/" + candidates[0].relative_to(source).as_posix()
    category = "full" if len(db_paths) == 2 else "legacy-daily-single-db"
    if args.legacy_file and args.kind != "daily":
        fail("单库历史文件只能标为 daily，不能用于发布恢复集")
    if args.dry_run:
        say(f"dry-run：将导入 {len(original_files)} 个原文件（含旧 manifest/marker/额外文件），类型 {category}，不删除旧集")
        return
    restic = Restic()
    with workspace(root, restic) as stage:
        payload = stage / "payload"
        reset_dir(payload)
        if args.legacy_file:
            (payload / "legacy").mkdir()
            shutil.copy2(source, payload / "legacy" / source.name, follow_symlinks=False)
        else:
            shutil.copytree(source, payload / "legacy", symlinks=True)
        # 拷贝后重新枚举并核对全部原文件，包括旧 manifest 没有列出的文件。
        copied = tree_files(payload / "legacy")
        originals = {p.name if args.legacy_file else p.relative_to(source).as_posix():
                     (p.stat().st_size, digest(p)) for p in original_files}
        copies = {p.relative_to(payload / "legacy").as_posix(): (p.stat().st_size, digest(p)) for p in copied}
        if originals != copies:
            fail("导入拷贝与原始全部文件集合/哈希不符")
        if args.legacy_dir and tree_directories(payload / "legacy") != original_directories:
            fail("导入拷贝与原始目录结构不符，包括空目录")
        imported_manifest = manifest_for(payload, db_paths, category, source)
        if args.legacy_dir and (source / "manifest.json").exists():
            imported_manifest["original_created_at"] = old.get("created_at")
        imported_manifest["original_source_name"] = source.name
        write_json(payload / "manifest.json", imported_manifest)
        publish(restic, stage, root, name, args.kind, payload, migration=True)


def load_reference(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        fail("备份引用目录不能是符号链接或特殊目录")
    regular(path / "snapshot.json")
    regular(path / ".complete.json")
    reference = json.loads((path / "snapshot.json").read_text(encoding="utf-8"))
    marker = json.loads((path / ".complete.json").read_text(encoding="utf-8"))
    if not isinstance(reference, dict) or not isinstance(marker, dict):
        fail("恢复引用与完成标记必须是 JSON 对象")
    if reference.get("format") != REF_FORMAT or marker.get("format") != REF_FORMAT or marker.get("status") != "complete":
        fail("恢复引用未校验完成或格式不合法")
    for key in ("snapshot_id", "manifest_sha256"):
        if not ID_RE.fullmatch(str(reference.get(key, ""))) or marker.get(key) != reference[key]:
            fail(f"恢复引用/完成标记的 {key} 不一致或不合法")
    return reference


def restore(args):
    reference_dir = Path(args.backup_dir).expanduser().absolute() if args.backup_dir else None
    if reference_dir:
        reference = load_reference(reference_dir)
    else:
        if not ID_RE.fullmatch(args.snapshot_id):
            fail("必须提供完整的 64 位十六进制快照 ID")
        reference = {"snapshot_id": args.snapshot_id, "manifest_sha256": None}
    target = Path(args.restore_dir).expanduser().absolute() if args.restore_dir else None
    if target:
        if target.exists() or target.is_symlink():
            fail("恢复目标必须不存在，绝不覆盖现有数据")
        resolved = target.resolve()
        sources = [Path(reference["source_data_dir"]).resolve()] if reference.get("source_data_dir") else []
        if any(is_within(resolved, p.resolve()) or is_within(p.resolve(), resolved) for p in sources):
            fail("恢复目标不得位于现役/原来源数据目录，也不得包含它")
        if reference_dir and (is_within(resolved, reference_dir.resolve()) or is_within(reference_dir.resolve(), resolved)):
            fail("恢复目标与引用目录不能重叠")
    if args.dry_run:
        say(f"dry-run：将隔离恢复 {reference['snapshot_id']}，检查每个文件及 SQLite；不写文件")
        return
    restic = Restic()
    work_root = reference_dir.parent if reference_dir else Path(args.backup_root).expanduser().resolve() if args.backup_root else restic.lock_file.parent
    if target and (is_within(target.resolve(), work_root / ".staging") or is_within(work_root / ".staging", target.resolve())):
        fail("恢复目标不能与恢复暂存目录重叠")
    with workspace(work_root, restic) as stage:
        work = stage / "restore"
        reset_dir(work)
        try:
            payload = restic.restore_payload(reference["snapshot_id"], work)
            manifest = validate_payload(payload, reference["manifest_sha256"])
            if target:
                source_data = Path(manifest["source_data_dir"]).resolve() if manifest.get("source_data_dir") else (ROOT / "data").resolve()
                if is_within(target.resolve(), source_data) or is_within(source_data, target.resolve()):
                    fail("恢复目标不得位于原来源数据目录，也不得包含它")
                output = work / "output"
                output.mkdir()
                payload.rename(output / "payload")
                payload = output / "payload"
                (output / "data").mkdir()
                for db, rel in manifest["database_paths"].items():
                    shutil.copy2(payload / rel, output / "data" / db)
                    sqlite_check(output / "data" / db)
                base = payload / "legacy" if (payload / "legacy").exists() else payload
                for item in ("artifacts", "config"):
                    if (base / item).exists():
                        shutil.copytree(base / item, output / item, symlinks=True)
                target.parent.mkdir(parents=True, exist_ok=True)
                # 同盘 rename 原子发布；跨盘 copytree 不适合保证完整结果，明确失败。
                if target.parent.stat().st_dev != output.stat().st_dev:
                    fail("恢复目标与引用暂存目录必须在同一文件系统，以保证原子发布")
                if target.exists() or target.is_symlink():
                    fail("恢复目标被其它进程创建，停止而不覆盖")
                output.rename(target)
                sync_dir(target.parent)
            say(f"验证通过：{reference_dir or reference['snapshot_id']}")
            if target:
                say(f"隔离恢复目录：{target}")
        finally:
            shutil.rmtree(work)


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="command", required=True)
    def common(command):
        command.add_argument("--backup-root", default=os.environ.get("BILI_BACKUP_ROOT", "/var/backups/bili-learning-hub"))
        command.add_argument("--name")
        command.add_argument("--kind", choices=("daily", "release"), default="daily")
        command.add_argument("--dry-run", action="store_true", help="仅检查来源并说明计划，不创建或修改文件")
    command = sub.add_parser("backup", help="创建双库完整清单、内容块增量快照并隔离恢复校验")
    common(command)
    command.add_argument("--source-dir", default=str(ROOT / "data"))
    command.add_argument("--config-dir", default=str(ROOT / "config"))
    command = sub.add_parser("import", help="逐文件保留并导入旧恢复集，绝不删除原件")
    common(command)
    group = command.add_mutually_exclusive_group(required=True)
    group.add_argument("--legacy-dir")
    group.add_argument("--legacy-file")
    command = sub.add_parser("restore", help="默认纯验证；提供目标时保留隔离恢复结果")
    group = command.add_mutually_exclusive_group(required=True)
    group.add_argument("--backup-dir")
    group.add_argument("--snapshot-id", help="无引用目录也能从离线仓库独立恢复；须完整 64 位 ID")
    command.add_argument("--backup-root", help="直接从快照恢复的暂存根目录，默认仓库锁父目录")
    command.add_argument("--restore-dir", "--target-dir", dest="restore_dir")
    command.add_argument("--dry-run", action="store_true", help="仅说明恢复计划，不写文件")
    sub.add_parser("check", help="restic check --read-data 读取验证仓库全部内容块")
    sub.add_parser("list", help="JSON 列出仓库全部快照")
    sub.add_parser("prune", help="仅人工调用：先全量 check/read-data，再回收已忘记的无引用内容块")
    return result


def main():
    args = parser().parse_args()
    try:
        if args.command == "backup":
            backup(args)
        elif args.command == "import":
            import_legacy(args)
        elif args.command == "restore":
            restore(args)
        elif args.command in ("check", "prune"):
            restic = Restic()
            with repository_lock(restic):
                print(restic.run(["check", "--read-data"]), end="")
                if args.command == "prune":
                    print(restic.run(["prune"]), end="")
                    print(restic.run(["check", "--read-data"]), end="")
        else:
            print(Restic().run(["snapshots", "--json"]), end="")
    except (BackupError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
