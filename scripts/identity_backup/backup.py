#!/usr/bin/env python3
"""Bounded daily PostgreSQL archives and a read-only, one-way replica."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


MIB = 1024 * 1024
ARCHIVE = "identity.pgcustom"
CHECKSUM = ARCHIVE + ".sha256"
MANIFEST = "manifest.json"
MEMBERS = {ARCHIVE, CHECKSUM, MANIFEST}
STAGE = re.compile(r"\.incoming-[a-z0-9_]{8}")
RETIRED = re.compile(r"\.retired-\d{4}-\d{2}-\d{2}")
TOKENS = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
HEX = re.compile(r"[0-9a-f]{64}")
TABLE = re.compile(rb"^\d+;\s+\d+\s+\d+\s+TABLE\s+(?!(?:DATA|ATTACH)\s)\S+\s+\S+\s+\S+", re.M)


class BackupError(Exception):
    """An operator-actionable failure, without credentials or data values."""


def require(condition, message):
    if not condition:
        raise BackupError(message)


def path_setting(config, key):
    path = Path(config[key])
    require(path.is_absolute() and ".." not in path.parts, f"{key}: expected an absolute path")
    return path


def token_setting(config, key):
    value = config[key]
    require(TOKENS.fullmatch(value), f"{key}: invalid identifier")
    return value


def private_dir(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
            "expected a real, owner-only backup directory")
    return info


def private_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600, "expected an owner-only regular file")
    return info


def read_small(path, limit):
    require(private_file(path).st_size <= limit, "backup sidecar too large")
    return path.read_bytes()


def load_config(path):
    return json.loads(read_small(path, 8192))


def calendar_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def get_days(root):
    return sorted((p for p in root.iterdir() if calendar_day(p.name)), reverse=True)


def store_size(root):
    """Charge allocated or logical bytes, whichever is larger, including hidden staging."""
    seen = set()
    total = 0
    device = root.stat().st_dev
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        inode = (info.st_dev, info.st_ino)
        if inode in seen:
            continue
        seen.add(inode)
        require(info.st_dev == device, "mounted child inside backup directory")
        total += max(info.st_size, info.st_blocks * 512)
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
    return total


def settings(config, server):
    days = int(config.get("keep_days", 7 if server else 30))
    cap = int(config.get("max_bytes", (512 if server else 2048) * MIB))
    free = int(config.get("min_free_bytes", 1024 * MIB))
    timeout = int(config.get("timeout_seconds", 600))
    require(days >= 1 and cap > 0 and free >= 0 and 1 <= timeout <= 7200, "invalid backup settings")
    return days, cap, free, timeout


def admit(root, planned, cap, min_free):
    disk = os.statvfs(root)
    headroom = 16 * max(4096, disk.f_frsize)
    current = store_size(root)
    require(current + planned + headroom <= cap, "backup cap would be exceeded at the old/new peak")
    require(disk.f_bavail * disk.f_frsize >= planned + headroom + min_free,
            "disk free reserve would be breached at the old/new peak")
    return current


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def lock(root, shared=False):
    private_dir(root)
    flags = os.O_RDONLY if shared else os.O_RDWR | os.O_CREAT
    fd = os.open(root / ".lock", flags | os.O_NOFOLLOW, 0o600)
    try:
        info = private_file(root / ".lock")
        require(os.fstat(fd).st_ino == info.st_ino, "backup lock path changed")
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def clean_temporary(root, minimum):
    newest = None
    for path in root.iterdir():
        retired = RETIRED.fullmatch(path.name)
        if retired or STAGE.fullmatch(path.name):
            private_dir(path)
            if retired:
                if newest is None:
                    days = get_days(root)
                    require(days, "cannot remove a retired backup without a newer recovery point")
                    newest = days[0]
                    validate_files(newest, minimum, newest.name)
                require(newest.name > path.name.removeprefix(".retired-"),
                        "cannot remove a retired backup newer than the current recovery point")
            members = list(path.iterdir())
            require(all(item.name in MEMBERS for item in members), "unexpected file in temporary backup directory")
            for item in members:
                private_file(item)
            shutil.rmtree(path)


def copies(root, proposed):
    """Only recognize complete owned layouts for automatic rotation."""
    days = get_days(root)
    for day in days:
        private_dir(day)
        require({item.name for item in day.iterdir()} == MEMBERS, "unexpected files in a daily backup")
        for member in MEMBERS:
            private_file(day / member)
    require(not days or proposed >= days[0].name, "backup source day is older than the newest retained day")
    return days


def copy_command(args, sink, limit, timeout, operation, source=None):
    """Bound each byte before writing it and give every subprocess a deadline."""
    written = 0
    deadline = time.monotonic() + timeout
    with subprocess.Popen(args, stdin=source if source is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                remaining = deadline - time.monotonic()
                require(remaining > 0 and select.select([proc.stdout], [], [], remaining)[0], f"{operation}: timed out")
                chunk = os.read(proc.stdout.fileno(), min(MIB, limit - written + 1))
                if not chunk:
                    break
                written += len(chunk)
                require(written <= limit, f"{operation}: exceeds its reserved byte limit")
                sink.write(chunk)
            code = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            require(code == 0, f"{operation}: exit {code}")
        finally:
            if proc.poll() is None:
                proc.kill()
    return written


def capture(args, limit, timeout, operation, source=None):
    sink = io.BytesIO()
    copy_command(args, sink, limit, timeout, operation, source)
    return sink.getvalue()


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def checksum_line(digest):
    return f"{digest}  {ARCHIVE}\n".encode("ascii")


def metadata(day, size, digest, table_count, listing):
    return {
        "format": "identity-pgcustom-v1", "day": day, "bytes": size, "sha256": digest,
        "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "table_count": table_count, "list_sha256": hashlib.sha256(listing).hexdigest(),
    }


def validate_manifest(manifest, line, minimum, day=None):
    require(isinstance(manifest, dict) and manifest.keys() == {
        "format", "day", "bytes", "sha256", "verified_at", "table_count", "list_sha256"
    }, "invalid backup manifest fields")
    require(manifest["format"] == "identity-pgcustom-v1" and calendar_day(manifest["day"])
            and (day is None or day == manifest["day"])
            and type(manifest["bytes"]) is int and manifest["bytes"] > 0
            and type(manifest["table_count"]) is int and manifest["table_count"] >= minimum
            and all(isinstance(manifest[key], str) and HEX.fullmatch(manifest[key]) for key in ("sha256", "list_sha256"))
            and line == checksum_line(manifest["sha256"]), "invalid backup manifest or checksum sidecar")
    timestamp = datetime.fromisoformat(manifest["verified_at"])
    require(timestamp.utcoffset() == timezone.utc.utcoffset(timestamp), "invalid catalog verification timestamp")


def validate_files(folder, minimum, day):
    private_dir(folder)
    require({item.name for item in folder.iterdir()} == MEMBERS, "incomplete daily archive")
    manifest = json.loads(read_small(folder / MANIFEST, 2048))
    line = read_small(folder / CHECKSUM, 256)
    validate_manifest(manifest, line, minimum, day)
    archive = folder / ARCHIVE
    require(private_file(archive).st_size == manifest["bytes"] and checksum(archive) == manifest["sha256"],
            "archive size or SHA-256 mismatch")
    return manifest, line


def archive_file(path, args, bound, timeout, operation):
    with path.open("xb") as output:
        written = copy_command(args, output, bound, timeout, operation)
        output.flush()
        os.fsync(output.fileno())
    require(written > 0, f"{operation}: archive was empty")
    return written


def write_sidecar(path, content):
    with path.open("xb") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())


def catalog(args, archive, minimum, timeout):
    with archive.open("rb") as source:
        listing = capture(args, MIB, timeout, "pg_restore --list", source)
    count = len(TABLE.findall(listing))
    require(count >= minimum, "pg_restore --list: fewer tables than required")
    return count, listing


@contextmanager
def stage(root):
    with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as name:
        yield Path(name)


def rotate(root, older, keep):
    for old in older[keep - 1:]:
        retired = root / f".retired-{old.name}"
        os.rename(old, retired)
        sync_dir(root)
        shutil.rmtree(retired)
    sync_dir(root)


def publish(root, stage_dir, record, line, older, keep, cap, minimum):
    write_sidecar(stage_dir / CHECKSUM, line)
    write_sidecar(stage_dir / MANIFEST, json.dumps(record, sort_keys=True).encode() + b"\n")
    validate_files(stage_dir, minimum, record["day"])
    require(store_size(root) <= cap, "staged backup exceeds the directory cap")
    sync_dir(stage_dir)
    os.rename(stage_dir, root / record["day"])
    sync_dir(root)
    # The oldest copies become removable only while a new verified directory is durable.
    rotate(root, older, keep)


def result(status, record, root, cap, before, validation):
    total = store_size(root)
    return {**record, "status": status, "kept": len(get_days(root)), "store_bytes": total,
            "store_delta_bytes": total - before, "max_bytes": cap, "validation": validation}


def dump(config):
    root = path_setting(config, "backup_dir")
    keep, cap, minimum_free, timeout = settings(config, True)
    minimum = max(56, int(config.get("min_tables", 56)))
    engine = str(path_setting(config, "container_engine"))
    container = token_setting(config, "container")
    base = [engine, "exec", "--user", token_setting(config, "container_user")]
    db = ["--no-password", "--username", token_setting(config, "database_user"),
          "--dbname", token_setting(config, "database")]
    day = datetime.now(ZoneInfo(config.get("timezone", "UTC"))).date().isoformat()
    with lock(root):
        clean_temporary(root, minimum)
        older = copies(root, day)
        before = store_size(root)
        if older and older[0].name == day:
            record, _ = validate_files(older[0], minimum, day)
            if len(older) > keep:
                rotate(root, older[1:], keep)
            return result("unchanged", record, root, cap, before, "previous-catalog-and-sha256")
        raw = capture([*base, container, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", *db,
                       "-c", "SELECT pg_database_size(current_database())"],
                      256, timeout, "database size")
        db_bytes = int(raw.strip())
        require(db_bytes > 0, "database size must be positive")
        # Size can grow during a dump. Reserve extra space and cap the writer to that reservation.
        planned = db_bytes * 2 + 8 * MIB
        admit(root, planned, cap, minimum_free)
        with stage(root) as temporary:
            archive = temporary / ARCHIVE
            size = archive_file(archive, [*base, container, "pg_dump", "-Fc", *db], planned, timeout, "pg_dump")
            count, listing = catalog([*base, "-i", container, "pg_restore", "--list"], archive, minimum, timeout)
            record = metadata(day, size, checksum(archive), count, listing)
            publish(root, temporary, record, checksum_line(record["sha256"]), older, keep, cap, minimum)
        return result("created", record, root, cap, before, "pg_restore-list-and-sha256")


def export(config, command, output):
    """Called only by the forced SSH entry; never accepts a path or shell syntax."""
    parts = command.split(" ")
    latest = parts == ["latest"]
    require(latest or (len(parts) == 3 and parts[0] == "archive"
                       and calendar_day(parts[1]) and HEX.fullmatch(parts[2])), "unsupported backup read request")
    root = path_setting(config, "backup_dir")
    minimum = max(56, int(config.get("min_tables", 56)))
    with lock(root, shared=True):
        if latest:
            days = get_days(root)
            require(days, "no regular daily backup is ready")
            day = days[0].name
        else:
            day = parts[1]
        folder = root / day
        record, line = validate_files(folder, minimum, day)
        if latest:
            output.write(json.dumps({"manifest": record, "sha256_file": line.decode("ascii")}).encode() + b"\n")
        else:
            require(record["sha256"] == parts[2], "requested archive identity changed")
            with (folder / ARCHIVE).open("rb") as source:
                shutil.copyfileobj(source, output, MIB)


def mounted_volume(mount, expected_uuid, timeout):
    require(mount != Path("/") and mount.is_mount() and mount.resolve(strict=True) == mount
            and mount.stat().st_dev != mount.parent.stat().st_dev, "required backup disk is not mounted")
    if expected_uuid:
        info = plistlib.loads(capture(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                                      64 * 1024, timeout, "backup disk identity"))
        require(info.get("VolumeUUID", "").upper() == expected_uuid.upper(), "unexpected backup disk UUID")
    return mount.stat().st_dev


def encrypted_volume(physical, config, timeout):
    image = path_setting(config, "image")
    volume = path_setting(config, "mount")
    require(image.parent.parent == physical and image.suffix == ".sparsebundle" and volume != physical,
            "encrypted image must be inside the designated physical disk")
    require(private_dir(image.parent).st_dev == physical.stat().st_dev
            and private_dir(image).st_dev == physical.stat().st_dev, "encrypted image is on the wrong device")
    if not volume.is_mount():
        key = read_small(path_setting(config, "key_file"), 256).strip()
        require(key and b"\0" not in key, "invalid disk image passphrase file")
        attach = subprocess.run(
            ["/usr/bin/hdiutil", "attach", str(image), "-stdinpass", "-nobrowse", "-owners", "on"],
            input=key + b"\0", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False,
        )
        require(attach.returncode == 0, "cannot mount the encrypted backup disk")
    dev = mounted_volume(volume, config["volume_uuid"], timeout)
    info = plistlib.loads(capture(["/usr/sbin/diskutil", "info", "-plist", str(volume)],
                                 64 * 1024, timeout, "encrypted mount ownership"))
    require(info.get("GlobalPermissionsEnabled") is True, "encrypted backup disk must enforce ownership")
    attachments = plistlib.loads(capture(["/usr/bin/hdiutil", "info", "-plist"], MIB, timeout, "disk image mount source"))
    require(any(
        entry.get("image-path") == str(image)
        and entry.get("image-encrypted") is True
        and any(entity.get("mount-point") == str(volume) for entity in entry.get("system-entities", ()))
        for entry in attachments.get("images", ())
    ), "encrypted mount is not backed by the designated disk image")
    return volume, dev


@contextmanager
def local_root(config, timeout):
    mount = path_setting(config, "mount")
    parent = path_setting(config, "allowed_root")
    root = path_setting(config, "backup_dir")
    encrypted = config.get("encrypted_storage")
    allowed_mount = path_setting(encrypted, "mount") if encrypted else mount
    require(parent != allowed_mount and parent.is_relative_to(allowed_mount) and root.parent == parent,
            "backup path is outside the allowed mounted root")
    mount_dev = mounted_volume(mount, config.get("volume_uuid"), timeout)
    mount_fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.fstat(mount_fd).st_dev == mount_dev, "backup disk device changed")
        _, dev = encrypted_volume(mount, encrypted, timeout) if encrypted else (mount, mount_dev)
        require(private_dir(parent).st_dev == dev, "allowed root is on a different device")
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            require(os.fstat(fd).st_dev == dev, "backup storage device changed")
            # Open relative to the verified device; never create a directory in an unmounted path.
            try:
                os.mkdir(root.name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            require(private_dir(root).st_dev == dev, "backup directory is on a different device")
            yield root
        finally:
            os.close(fd)
    finally:
        os.close(mount_fd)


def pull(config):
    keep, cap, minimum_free, timeout = settings(config, False)
    minimum = max(56, int(config.get("min_tables", 56)))
    with local_root(config, timeout) as root, lock(root):
        clean_temporary(root, minimum)
        ssh = ["ssh", "-T", "-F", str(path_setting(config, "ssh_config")),
               "-o", "BatchMode=yes", "-o", "ConnectTimeout=12", token_setting(config, "ssh_host")]
        summary = json.loads(capture([*ssh, "latest"], 4096, timeout, "backup manifest over SSH"))
        record = summary["manifest"]
        line = summary["sha256_file"].encode("ascii")
        validate_manifest(record, line, minimum)
        day = record["day"]
        older = copies(root, day)
        before = store_size(root)
        if older and older[0].name == day:
            stored_record, stored_line = validate_files(older[0], minimum, day)
            require(stored_record == record and stored_line == line, "same-day remote archive differs from the local copy")
            if len(older) > keep:
                rotate(root, older[1:], keep)
            return result("unchanged", record, root, cap, before, "local-and-remote-sha256")
        admit(root, record["bytes"], cap, minimum_free)
        if config.get("encrypted_storage"):
            physical = os.statvfs(path_setting(config, "mount"))
            backing_reserve = int(config.get("min_backing_free_bytes", 1024 * MIB))
            require(backing_reserve >= 0, "invalid physical backup disk reserve")
            require(physical.f_bavail * physical.f_frsize >= record["bytes"] + 16 * MIB
                    + backing_reserve,
                    "physical backup disk free reserve would be breached")
        pg_restore = config.get("pg_restore") or shutil.which("pg_restore")
        with stage(root) as temporary:
            archive = temporary / ARCHIVE
            command = f"archive {day} {record['sha256']}"
            size = archive_file(archive, [*ssh, command], record["bytes"], timeout, "backup archive over SSH")
            require(size == record["bytes"] and checksum(archive) == record["sha256"], "download SHA-256 or size mismatch")
            validation = "remote-catalog-and-local-sha256"
            if pg_restore:
                table_count, _ = catalog([pg_restore, "--list"], archive, minimum, timeout)
                require(table_count == record["table_count"], "local/remote catalog table counts differ")
                validation = "local-pg_restore-list-and-sha256"
            publish(root, temporary, record, line, older, keep, cap, minimum)
        return result("pulled", record, root, cap, before, validation)


def report(payload, failure=False):
    message = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    print(message, file=sys.stderr if failure else sys.stdout, flush=True)
    if os.environ.get("BILI_IDENTITY_BACKUP_SYSLOG") == "1":
        import syslog
        syslog.openlog("bili-identity-backup")
        syslog.syslog(syslog.LOG_ERR if failure else syslog.LOG_INFO, message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["dump", "pull", "export"])
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        config = load_config(args.config)
        if args.action == "export":
            raw = sys.stdin.buffer.read(160)
            require(len(raw) < 160, "backup read request too long")
            export(config, raw.decode("ascii").removesuffix("\n"), sys.stdout.buffer)
        else:
            report((dump if args.action == "dump" else pull)(config))
    except BackupError as error:
        report({"status": "failed", "reason": str(error)}, failure=True)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        report({"status": "failed", "reason": type(error).__name__}, failure=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
