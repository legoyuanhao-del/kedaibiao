"""Exercise archive lifecycle and the read-only transport with local subprocesses."""

from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import stat

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/identity_backup/backup.py"
spec = importlib.util.spec_from_file_location("identity_backup", SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)

FAKE_TOOL = r'''
import os, sys
from pathlib import Path

args = sys.argv[1:]
for tool in ("psql", "pg_dump", "pg_restore"):
    if tool in args or Path(sys.argv[0]).name == tool:
        break
else:
    raise SystemExit(99)
with open(os.environ["CALLS"], "a") as history:
    history.write(tool + "\n")
failure = os.getenv("PG_FIXTURE_FAILURE")
if tool == "psql":
    print(1024)
elif tool == "pg_dump":
    sys.stdout.buffer.write(b"PGDMP synthetic identity data")
    if failure == tool:
        raise SystemExit(5)
    if failure == "overrun":
        sys.stdout.buffer.write(b"x" * (9 * 1024 * 1024))
else:
    assert sys.stdin.buffer.read().startswith(b"PGDMP")
    if failure == tool:
        raise SystemExit(6)
    print("1; 0 160 TABLE DATA public users role")
    print("2; 0 160 TABLE ATTACH public partition role")
    for i in range(55 if failure == "short_catalog" else 56):
        print(f"{i+3}; 1259 {i} TABLE public tab_{i} role")
'''

FAKE_SSH = r'''
import os, subprocess, sys

command = sys.argv[-1]
with open(os.environ["CALLS"], "a") as history:
    history.write(command.split()[0] + "\n")
if command.startswith("archive ") and os.getenv("BAD_TRANSFER"):
    sys.stdout.buffer.write(b"PGDMP synthetic identity DATA")
else:
    p = subprocess.run([sys.executable, "-B", os.environ["BACKUP_SCRIPT"], "export",
                        "--config", os.environ["SERVER_CONFIG"]], input=(command + "\n").encode())
    raise SystemExit(p.returncode)
'''


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    mask = os.umask(0o077)
    try:
        root = tmp_path / "remote"
        root.mkdir()
        (root / "initial-empty-auth.pgcustom").write_bytes(b"historical baseline")
        calls = tmp_path / "commands.log"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name, body in (("engine", FAKE_TOOL), ("pg_restore", FAKE_TOOL), ("ssh", FAKE_SSH)):
            command = bin_dir / name
            command.write_text("#!/usr/bin/env python3\n" + body)
            command.chmod(0o700)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
        monkeypatch.setenv("CALLS", str(calls))
        monkeypatch.setenv("BACKUP_SCRIPT", str(SCRIPT))
        server_config = tmp_path / "server.json"
        monkeypatch.setenv("SERVER_CONFIG", str(server_config))
        config = {
            "backup_dir": str(root), "container_engine": str(bin_dir / "engine"), "container": "test-pg",
            "container_user": "postgres", "database_user": "identity", "database": "identity",
            "min_free_bytes": 0, "timezone": "UTC",
        }
        server_config.write_text(json.dumps(config))
        yield root, config, calls
    finally:
        os.umask(mask)


def choose_day(monkeypatch, offset=0):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2030, 1, 1, 12, tzinfo=timezone.utc).astimezone(tz) + timedelta(days=offset)

    monkeypatch.setattr(backup, "datetime", Clock)
    return Clock.now(timezone.utc).date().isoformat()


def client_config(tmp_path, monkeypatch, simulate_mount=True):
    mount = tmp_path / "mock-volume"
    mount.mkdir()
    parent = mount / "allowed"
    parent.mkdir()
    root = parent / "daily"
    config = {
        "mount": str(mount), "allowed_root": str(parent), "backup_dir": str(root),
        "ssh_config": str(tmp_path / "ssh-config"), "ssh_host": "fixture-read", "min_free_bytes": 0,
    }
    if simulate_mount:
        monkeypatch.setattr(backup, "mounted_volume", lambda p, *_: p.stat().st_dev)
    return root, config


def assert_no_temporary(root):
    assert sorted(p.name for p in root.iterdir() if p.name.startswith(".")) == [".lock"]


def test_daily_rotation_keeps_seven_and_preserves_baseline(sandbox, monkeypatch):
    root, config, calls = sandbox
    initial = root / "initial-empty-auth.pgcustom"
    before = initial.stat()
    for i in range(9):
        day = choose_day(monkeypatch, i)
        result = backup.dump(config)
        assert result["status"] == "created" and result["table_count"] == 56
        assert result["kept"] == min(i+1, 7)
        for member in (root/day).iterdir():
            assert stat.S_IMODE(member.stat().st_mode) == 0o600
    assert [p.name for p in backup.get_days(root)] == [f"2030-01-0{n}" for n in range(9, 2, -1)]
    assert initial.read_bytes() == b"historical baseline"
    assert (initial.stat().st_ino, initial.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert calls.read_text().splitlines().count("pg_dump") == 9
    assert_no_temporary(root)


@pytest.mark.parametrize("failure", ["pg_dump", "pg_restore", "short_catalog", "overrun"])
def test_failure_preserves_verified_point_and_cleans_stage(sandbox, monkeypatch, failure):
    root, config, _ = sandbox
    first = choose_day(monkeypatch)
    valid = backup.dump(config)
    second = choose_day(monkeypatch, 1)
    monkeypatch.setenv("PG_FIXTURE_FAILURE", failure)
    with pytest.raises(backup.BackupError):
        backup.dump(config)
    assert not (root/second).exists()
    assert backup.validate_files(root/first, 56, first)[0]["sha256"] == valid["sha256"]
    assert_no_temporary(root)


def test_admission_rejects_old_new_peak_before_dump(sandbox, monkeypatch):
    root, config, calls = sandbox
    choose_day(monkeypatch)
    backup.dump(config)
    choose_day(monkeypatch, 1)
    with pytest.raises(backup.BackupError, match="backup cap"):
        backup.dump({**config, "max_bytes": backup.store_size(root) + backup.MIB})
    assert calls.read_text().splitlines().count("pg_dump") == 1
    assert len(backup.get_days(root)) == 1
    assert_no_temporary(root)


def test_real_unmounted_and_outside_paths_fail_without_mkdir(tmp_path, monkeypatch):
    root, config = client_config(tmp_path, monkeypatch, simulate_mount=False)
    with pytest.raises(backup.BackupError, match="not mounted"):
        backup.pull(config)
    assert not root.exists()
    absent = tmp_path / "absent"
    with pytest.raises(backup.BackupError, match="outside"):
        backup.pull({**config, "backup_dir": str(absent)})
    assert not absent.exists()


def test_encrypted_mount_must_match_the_exact_backing_image(tmp_path, monkeypatch):
    parent = tmp_path / "protected"
    parent.mkdir(mode=0o700)
    image = parent / "identity.sparsebundle"
    image.mkdir(mode=0o700)
    volume = tmp_path / "mounted"
    volume.mkdir()
    monkeypatch.setattr(Path, "is_mount", lambda self: self == volume)
    monkeypatch.setattr(backup, "mounted_volume", lambda path, *_: path.stat().st_dev)
    attachment = {"image-path": str(image), "image-encrypted": True,
                  "system-entities": [{"mount-point": str(volume)}]}
    ownership = {"GlobalPermissionsEnabled": True}

    def capture(args, *_):
        return plistlib.dumps(ownership if args[0].endswith("diskutil") else {"images": [attachment]})

    monkeypatch.setattr(backup, "capture", capture)
    config = {"image": str(image), "mount": str(volume), "volume_uuid": "fixture-uuid"}
    assert backup.encrypted_volume(tmp_path, config, 5)[0] == volume
    attachment["image-path"] = str(parent / "different-image")
    with pytest.raises(backup.BackupError, match="designated disk image"):
        backup.encrypted_volume(tmp_path, config, 5)
    ownership["GlobalPermissionsEnabled"] = False
    with pytest.raises(backup.BackupError, match="enforce ownership"):
        backup.encrypted_volume(tmp_path, config, 5)


def test_pull_catalog_checksum_permissions_and_repeat_no_write(sandbox, tmp_path, monkeypatch):
    remote, server_config, calls = sandbox
    day = choose_day(monkeypatch)
    source = backup.dump(server_config)
    root, config = client_config(tmp_path, monkeypatch)
    pulled = backup.pull(config)
    assert pulled["status"] == "pulled" and pulled["validation"] == "local-pg_restore-list-and-sha256"
    assert pulled["sha256"] == source["sha256"]
    for name in backup.MEMBERS:
        assert (root/day/name).read_bytes() == (remote/day/name).read_bytes()
        assert stat.S_IMODE((root/day/name).stat().st_mode) == 0o600

    def state():
        return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_size) for p in (root/day).iterdir()}

    previous = state()
    again = backup.pull(config)
    assert again["status"] == "unchanged" and again["store_delta_bytes"] == 0
    assert state() == previous
    assert calls.read_text().splitlines().count("archive") == 1
    assert_no_temporary(root)


def test_pull_corruption_or_cap_cannot_replace_local_point(sandbox, tmp_path, monkeypatch):
    _, server_config, calls = sandbox
    first = choose_day(monkeypatch)
    original = backup.dump(server_config)
    root, config = client_config(tmp_path, monkeypatch)
    backup.pull(config)
    second = choose_day(monkeypatch, 1)
    backup.dump(server_config)
    with pytest.raises(backup.BackupError, match="backup cap"):
        backup.pull({**config, "max_bytes": backup.store_size(root) + 1})
    assert calls.read_text().splitlines().count("archive") == 1
    monkeypatch.setenv("BAD_TRANSFER", "1")
    with pytest.raises(backup.BackupError, match="SHA-256"):
        backup.pull(config)
    assert not (root/second).exists()
    assert backup.validate_files(root/first, 56, first)[0]["sha256"] == original["sha256"]
    assert_no_temporary(root)


def test_local_retention_defaults_to_thirty(sandbox, tmp_path, monkeypatch):
    _, server_config, _ = sandbox
    today = choose_day(monkeypatch)
    root, config = client_config(tmp_path, monkeypatch)
    root.mkdir()
    for offset in range(1, 32):
        day = (datetime.fromisoformat(today).date() - timedelta(days=offset)).isoformat()
        with backup.stage(root) as folder:
            archive = folder / backup.ARCHIVE
            archive.write_bytes(b"PGDMP local synthetic")
            record = backup.metadata(day, archive.stat().st_size, backup.checksum(archive), 56, b"synthetic listing")
            backup.publish(root, folder, record, backup.checksum_line(record["sha256"]), [], 32, 10 * backup.MIB, 56)
    backup.dump(server_config)
    result = backup.pull(config)
    assert result["kept"] == 30 and result["max_bytes"] == 2 * 1024 * backup.MIB
    assert len(backup.get_days(root)) == 30 and backup.get_days(root)[0].name == today
    assert_no_temporary(root)


@pytest.mark.parametrize("command", ["", "latest extra", "../daily", "archive 2030-01-01 ../private"])
def test_export_refuses_non_protocol_commands(sandbox, command):
    _, server_config, _ = sandbox
    out = io.BytesIO()
    with pytest.raises(backup.BackupError, match="unsupported"):
        backup.export(server_config, command, out)
    assert out.getvalue() == b""
