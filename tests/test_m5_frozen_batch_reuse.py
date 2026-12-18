"""The real M5 entry retains ordinary read paths when backup files share an inode."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_m5_frozen_batch_reuse(tmp_path):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp_path),
           "BILIUP_TEST_REPORT_DIR": str(tmp_path)}
    result = subprocess.run([sys.executable, "-B", __file__, str(tmp_path)],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def exercise(root):
    import hashlib
    import json
    import sqlite3
    from contextlib import closing
    from unittest.mock import patch

    sys.path[:0] = [str(ROOT / "scripts/sync"), str(ROOT / "tests/sync")]
    from fixture_base import Env, build_source
    from fixture_remote import LocalRemote, ssh_kwargs, mount_point_of
    import export_bundle
    import restore_point
    import sync_once

    env = Env(root / "flow")
    motions = [{"id": "artifact-one", "key": "fixture", "files": {
        "index.html": b"<html>test</html>", "asset-1.js": b"let a=1;",
        "asset-2.js": b"let a=1;"}}]
    build_source(env.source, motions=motions)
    remote = LocalRemote(env.source, root / "remote")
    args = ssh_kwargs(env, remote)
    read_bundle = lambda path: json.loads((path / "bundle.json").read_bytes())
    oid = lambda path: (path.stat().st_dev, path.stat().st_ino)
    body = Path("files/motion/artifacts/fixture/asset-1.js")
    alias = body.with_name("asset-2.js")
    source_asset = env.source / body.relative_to("files")

    with patch.object(sync_once, "_run", remote):
        first_run = sync_once.hourly(**args)
        first = remote.base / first_run["export"]["remoteBatch"]
        assert first_run["transfer"]["result"] == "updated"
        assert oid(first / body) == oid(first / alias)
        assert oid(first / body) != oid(source_asset)
        assert oid(first / "db/app.db") != oid(env.source / "app.db")

        second_run = sync_once.hourly(**args)
        second = remote.base / second_run["export"]["remoteBatch"]
        assert second_run["transfer"]["result"] == "nochange"
        assert oid(second / body) == oid(first / body)
        assert read_bundle(second)["diskReuse"]["assetBytes"] > 0
        assert oid(second / "db/app.db") == oid(first / "db/app.db")

        weekly = sync_once.weekly(**args, week="2026-W49")
        assert weekly["weekly"]["result"] == "created"
        point = remote.base / "w-2026-W49"
        old_week_bundle = (point / "bundle.json").read_bytes()
        assert oid(point / body) == oid(first / body)
        local_point = env.root / "weekly/2026-W49"
        assert oid(local_point / body.relative_to("files")) != oid(point / body)

        with closing(sqlite3.connect(env.source / "app.db")) as db, db:
            db.execute("UPDATE videos SET title='updated' WHERE id=100")
        third_run = sync_once.hourly(**args)
        third = remote.base / third_run["export"]["remoteBatch"]
        assert third_run["transfer"]["result"] == "updated"
        assert oid(third / "db/app.db") != oid(second / "db/app.db")
        assert oid(third / body) == oid(point / body)
        assert not first.exists()
        assert (point / body).read_bytes() == b"let a=1;"
        same_week = sync_once.weekly(**args, week="2026-W49")
        assert same_week["weekly"]["result"] == "existing"
        assert (point / "bundle.json").read_bytes() == old_week_bundle

    restored = restore_point.restore(
        local_point, root / "restored", allowed_roots=[root],
        allowed_mounts=[mount_point_of(root)],
    )
    assert restored["verification"]["ok"]
    assert (root / "restored" / body.relative_to("files")).read_bytes() == b"let a=1;"

    bad_root = root / "bad"
    bad_batch = bad_root / "h-before"
    candidate = bad_batch / "files/a.js"
    candidate.parent.mkdir(parents=True)
    original = b"expect"
    claimed = {"sha256": hashlib.sha256(original).hexdigest(), "bytes": len(original)}
    registry = {"schemaVersion": 3, "assetRoot": "files", "files": {"a.js": claimed}}
    (bad_batch / "bundle.json").write_text(json.dumps(registry))
    target = bad_root / "h-after"
    candidate.write_bytes(b"unsafe")
    assert not export_bundle.FrozenBatchFiles(target).link(target / "a.js", claimed)
    assert not target.exists()
    candidate.unlink()
    outside = root / "looks-valid.js"
    outside.write_bytes(original)
    candidate.symlink_to(outside)
    assert not export_bundle.FrozenBatchFiles(target).link(target / "a.js", claimed)
    assert not target.exists()


if __name__ == "__main__":
    os.umask(0o027)  # actual fixed export identity's sandbox umask
    exercise(Path(sys.argv[1]))
