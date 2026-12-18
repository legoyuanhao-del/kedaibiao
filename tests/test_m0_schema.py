"""M0 初始化兼容性回归。冷归档对照需要显式指定只读快照。"""

from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import sqlite3

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASELINE = "8cc602c4"
CATALOGUE_TABLES = {"library_index", "library_index_changes", "library_static_state", "library_transcript_search"}
PHONE_AUTH_TABLE = "phone_auth_attempts"
CATALOGUE_OBJECTS = CATALOGUE_TABLES | {
    "library_current", "library_track_videos_metadata",
    "idx_library_bvid", "idx_library_creator", "idx_library_motion", "idx_library_node",
    "idx_library_public_published", "idx_library_public_saved", "idx_library_transcript_search_video",
    "idx_library_type",
} | {
    f"library_track_{table}_{event}"
    for table in (
        "videos", "bv_merge_state", "video_part_dispositions", "creators", "creator_blocks",
        "creator_type_preferences", "transcripts", "summaries", "analyses", "video_classifications",
        "motion_tasks", "motion_artifacts",
    )
    for event in ("insert", "update", "delete")
}


@pytest.fixture
def database(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "server"))
    monkeypatch.setenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "false")
    monkeypatch.delenv("ADMIN_PHONE", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    from app.core import database

    return database


def initialize(database, path, monkeypatch):
    monkeypatch.setattr(database, "DATA_DIR", path.parent)
    monkeypatch.setattr(database, "DB_PATH", path)
    database.init_db()


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def read_database(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def catalog(conn):
    ddl = dict(conn.execute("SELECT name, sql FROM sqlite_schema ORDER BY name"))
    tables = {}
    for schema, table, kind, _, _, _ in conn.execute("PRAGMA table_list"):
        if schema != "main" or table == "sqlite_schema":
            continue
        columns = conn.execute(f"PRAGMA table_xinfo({identifier(table)})").fetchall()
        foreign_keys = conn.execute(f"PRAGMA foreign_key_list({identifier(table)})").fetchall()
        indexes = {
            index[1]: (index[2:], conn.execute(f"PRAGMA index_xinfo({identifier(index[1])})").fetchall())
            for index in conn.execute(f"PRAGMA index_list({identifier(table)})")
        }
        tables[table] = (kind, columns, foreign_keys, indexes)
    return ddl, tables


def row_digests(conn, tables):
    results = {}
    for table in tables:
        rows = conn.execute(f"SELECT * FROM {identifier(table)}")
        # 无主键、含二进制字段和重复行的表也能逐行比较，不输出任何业务字段。
        hashes = sorted(sha256(repr(row).encode("utf-8")).digest() for row in rows)
        results[table] = (len(hashes), sha256(b"".join(hashes)).hexdigest())
    return results


def assert_integrity(conn):
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_m0_fresh_schema_and_repeated_start(database, tmp_path, monkeypatch):
    path = tmp_path / "fresh.db"
    initialize(database, path, monkeypatch)
    with closing(read_database(path)) as conn:
        ddl, tables = catalog(conn)
        assert sum(kind == "table" and not name.startswith("sqlite_")
                   for name, (kind, *_) in tables.items()) == 86 + 1
        assert CATALOGUE_OBJECTS <= ddl.keys()
        assert "idx_extension_authorizations_user" in ddl
        assert "ux_users_username" in ddl
        assert PHONE_AUTH_TABLE in tables
        assert "ux_users_phone_identity" in ddl
        assert "CHECK(amount > 0)" in ddl["ledger_holds"]
        assert_integrity(conn)
    initialize(database, path, monkeypatch)
    with closing(read_database(path)) as conn:
        assert catalog(conn) == (ddl, tables)
        assert_integrity(conn)


def test_m0_business_write_rejects_incomplete_library_schema(database, tmp_path, monkeypatch):
    path = tmp_path / "damaged.db"
    initialize(database, path, monkeypatch)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE library_index_changes")
    with pytest.raises(sqlite3.OperationalError, match="library_index_changes"):
        with database.get_db() as conn:
            conn.execute("INSERT INTO user_feedback(created_at,message,source,client_ip_hash) VALUES(1,'反馈','web','test')")
    with closing(read_database(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_feedback").fetchone() == (0,)


def seed_legacy_user(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT UNIQUE, password_hash TEXT,
                credits INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL DEFAULT 'user',
                nickname TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO users(id, phone, credits, nickname, created_at)
            VALUES (19, 'legacy-test', 123, '旧用户', '2026-01-01 00:00:00');
        """)


def test_m0_older_user_table_and_dormant_rows(database, tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    seed_legacy_user(path)
    initialize(database, path, monkeypatch)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("INSERT INTO concepts (id, name) VALUES (21, '测试概念')")
        conn.execute("INSERT INTO comparisons (id, type, source_point_ids, user_id) VALUES (22, 'pk', '[]', 19)")
        conn.execute("INSERT INTO user_skeletons (id, user_id, name, mindset) VALUES (23, 19, '私有', '旧内容')")
        dormant = row_digests(conn, ("concepts", "comparisons", "user_skeletons"))
    initialize(database, path, monkeypatch)
    with closing(read_database(path)) as conn:
        assert conn.execute("""
            SELECT phone, credits, nickname, email, auth_user_id, email_verified, banned
            FROM users WHERE id = 19
        """).fetchone() == ("legacy-test", 123, "旧用户", None, None, 0, 0)
        assert row_digests(conn, dormant) == dormant
        assert_integrity(conn)


def snapshot_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def compare_migrations(database, baseline, paths, monkeypatch, expected_fk_issues=()):
    old_path, new_path = paths
    baseline.update(DATA_DIR=old_path.parent, DB_PATH=old_path)
    baseline["init_db"]()
    # 只承认已授权的可空增量。对基线应用固定 DDL，随后仍逐表比较 SQL、
    # 列/索引/外键和所有历史数据。遗漏、类型更改、额外列或改写旧行都会失败。
    with closing(sqlite3.connect(old_path)) as conn, conn:
        for table, column, datatype in (
            ("transcripts", "content_hash", "TEXT"),
            ("bv_merge_state", "declared_page_count", "INTEGER"),
            ("users", "phone_identity_hash", "TEXT"),
            ("users", "phone_masked", "TEXT"),
        ):
            if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {datatype}")
    # 增量来信、短信配额和手机号唯一映射按固定 DDL 登记，旧对象逐件比较。
    with closing(sqlite3.connect(old_path)) as conn, conn:
        conn.executescript("""
CREATE TABLE IF NOT EXISTS user_feedback (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          created_at INTEGER NOT NULL,
          message TEXT NOT NULL CHECK(length(message) BETWEEN 1 AND 500),
          contact TEXT NOT NULL DEFAULT '' CHECK(length(contact)<=100),
          video_key TEXT,
          source TEXT NOT NULL CHECK(source IN ('extension','web')),
          client_ip_hash TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','read'))
        );
        CREATE INDEX IF NOT EXISTS user_feedback_rate ON user_feedback(client_ip_hash,created_at);
        CREATE TABLE IF NOT EXISTS phone_auth_attempts (
  action TEXT NOT NULL CHECK(action IN ('send','verify')),
  phone_key TEXT NOT NULL,
  source_key TEXT NOT NULL,
  tried_at INTEGER NOT NULL
);
        CREATE INDEX IF NOT EXISTS idx_phone_attempt_time ON phone_auth_attempts(tried_at);
        CREATE INDEX IF NOT EXISTS idx_phone_attempt_number ON phone_auth_attempts(action,phone_key,tried_at);
        CREATE INDEX IF NOT EXISTS idx_phone_attempt_source ON phone_auth_attempts(action,source_key,tried_at);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_users_phone_identity ON users(phone_identity_hash) WHERE phone_identity_hash IS NOT NULL;
        """)
    # Phase-four adds only these eight separately tested tables. Compare every pre-existing
    # object/row below after adding the exact independent schema to the reference fixture.
    from app.core.stage4_schema import SCHEMA as stage4_schema
    with closing(sqlite3.connect(old_path)) as conn, conn:
        conn.executescript(stage4_schema)
        # 视频库筛选只增加这些普通索引，原表、旧索引、数据和完整性仍逐项核对。
        conn.executescript("""
        CREATE INDEX idx_transcripts_video ON transcripts(video_id);
        CREATE INDEX idx_videos_creator ON videos(creator_id);
        CREATE INDEX idx_library_current_analysis ON analyses(video_id,prompt_template_id) WHERE is_official=1 AND version_status='current' AND publication_status='published';
        CREATE INDEX idx_library_video_parent ON videos (parent_bvid);
        CREATE INDEX idx_library_motion_task_video ON motion_tasks (video_id);
        CREATE INDEX idx_library_motion_artifact_task ON motion_artifacts (task_id);
        """)
    initialize(database, new_path, monkeypatch)
    with closing(read_database(old_path)) as old, closing(read_database(new_path)) as new:
        old_ddl, old_tables = catalog(old)
        new_ddl, new_tables = catalog(new)
        new_rows = row_digests(new, new_tables)
        assert set(new_ddl) - set(old_ddl) == CATALOGUE_OBJECTS
        catalogue_relations = CATALOGUE_TABLES | {"library_current"}
        for label, expected, actual in (
            ("SQL 定义", old_ddl, {name: val for name, val in new_ddl.items() if name not in CATALOGUE_OBJECTS}),
            ("列和索引约束", old_tables, {name: val for name, val in new_tables.items() if name not in catalogue_relations}),
            ("数据摘要", row_digests(old, old_tables), {name: val for name, val in new_rows.items() if name not in catalogue_relations}),
        ):
            changed = sorted(name for name in expected.keys() | actual.keys()
                             if expected.get(name) != actual.get(name))
            if changed:
                pytest.fail(f"{old_path.stem} 的{label}与基线有差异：{', '.join(changed)}", pytrace=False)
        for name, conn in (("基线", old), ("本版", new)):
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                pytest.fail(f"{old_path.stem} 的{name}完整性检查失败", pytrace=False)
            issues = tuple(sorted(conn.execute("PRAGMA foreign_key_check").fetchall()))
            if issues != expected_fk_issues:
                pytest.fail(f"{old_path.stem} 的{name}外键问题与迁移前不一致", pytrace=False)
        return {
            "business_tables": sum(kind == "table" and not name.startswith("sqlite_")
                                   for name, (kind, *_) in new_tables.items()),
            "sqlite_tables": len(new_tables),
            "columns": sum(len(cols) for _, cols, _, _ in new_tables.values()),
            "indexes": sum(len(indexes) for _, _, _, indexes in new_tables.values()),
            "foreign_keys": sum(len(keys) for _, _, keys, _ in new_tables.values()),
            "schema_objects": len(new_ddl),
            "business_rows": sum(new_rows[name][0] for name, (kind, *_) in new_tables.items()
                                 if kind == "table" and not name.startswith("sqlite_")),
            "rows_including_sqlite_internal": sum(count for count, _ in new_rows.values()),
            "integrity_check": "ok",
            "foreign_key_violations": len(expected_fk_issues),
        }


def test_m0_compare_schema_with_baseline(database, tmp_path, monkeypatch):
    old_code = (ROOT / "tests/fixtures/historical/database_8cc602c4.py").read_bytes()
    baseline = {"__name__": "baseline_database"}
    exec(compile(old_code, f"{BASELINE}/database.py", "exec"), baseline)
    comparison = {"baseline": BASELINE}
    for sample in ("fresh", "legacy"):
        paths = (tmp_path / f"{sample}-before.db", tmp_path / f"{sample}-after.db")
        if sample == "legacy":
            for path in paths:
                seed_legacy_user(path)
        comparison[sample] = compare_migrations(database, baseline, paths, monkeypatch)

    archive = os.environ.get("BILIUP_M0_SCHEMA_ARCHIVE")
    if archive:
        try:
            source = Path(archive).resolve(strict=True)
            wal = source.with_name(source.name + "-wal")
            if wal.exists() and wal.stat().st_size:
                pytest.fail("归档快照带未落盘 WAL，请提供完整冷快照", pytrace=False)
            source_hash = snapshot_hash(source)
            paths = (tmp_path / "archive-before.db", tmp_path / "archive-after.db")
            # immutable 防止在原件旁创建 WAL/SHM。实际升级只发生在临时副本。
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as original:
                expected_fk_issues = tuple(sorted(original.execute("PRAGMA foreign_key_check").fetchall()))
                for path in paths:
                    with closing(sqlite3.connect(path)) as copy:
                        original.backup(copy)
            comparison["archive"] = compare_migrations(database, baseline, paths, monkeypatch, expected_fk_issues)
            if snapshot_hash(source) != source_hash:
                pytest.fail("冷快照原件的指纹已变化", pytrace=False)
            comparison["archive_hash_unchanged"] = source_hash
        except sqlite3.Error as exc:
            pytest.fail(f"冷快照 SQLite 检查失败（{getattr(exc, 'sqlite_errorname', type(exc).__name__)}）",
                        pytrace=False)
        except OSError:
            pytest.fail("无法读取冷快照或建立隔离副本", pytrace=False)
    print(json.dumps(comparison, indent=2))
