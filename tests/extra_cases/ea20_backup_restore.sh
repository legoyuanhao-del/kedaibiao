#!/usr/bin/env bash
# EA-20 本地隔离演练：不读真实 data/，不连 VPS。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${BILI_BACKUP_PYTHON:-$ROOT_DIR/.venv/bin/python}"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN=python3
mkdir -p "$BILIUP_TEST_REPORT_DIR"
FIXTURE_ROOT="$(mktemp -d "$BILIUP_TEST_REPORT_DIR/compat.XXXXXX")"
cleanup() { rm -rf -- "$FIXTURE_ROOT"; }
trap cleanup EXIT
DATA="$FIXTURE_ROOT/data"; CONFIG="$FIXTURE_ROOT/config"; BACKUPS="$FIXTURE_ROOT/backups"
printf "isolated-test-password\n" >"$FIXTURE_ROOT/password"
chmod 600 "$FIXTURE_ROOT/password"
export RESTIC_PASSWORD_FILE="$FIXTURE_ROOT/password" BILI_RESTIC_REPOSITORY="$FIXTURE_ROOT/repository"
"${BILI_RESTIC_BIN:-restic}" -r "$BILI_RESTIC_REPOSITORY" init >/dev/null
mkdir -p "$DATA/analyses" "$DATA/exports" "$DATA/library/summary_images" "$CONFIG"

"$PYTHON_BIN" - "$DATA" <<'PY'
import sqlite3, sys
from pathlib import Path
data = Path(sys.argv[1])
for name, table in [('app.db', 'videos'), ('llm_calls.db', 'llm_calls')]:
    conn = sqlite3.connect(data / name)
    conn.execute(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY, value TEXT)')
    conn.execute(f"INSERT INTO {table} (value) VALUES ('fixture-{name}')")
    conn.commit(); conn.close()
PY
printf '分析产物\n' > "$DATA/analyses/article.md"
printf '{"export":true}\n' > "$DATA/exports/article.json"
printf 'image artifact\n' > "$DATA/library/summary_images/card.txt"
printf '{"max_batch_size":3}\n' > "$CONFIG/batch.json"
printf '{"api_key":"绝不能进入恢复集"}\n' > "$CONFIG/llm.json"

# 完整备份 -> marker -> 显式隔离恢复。
"$ROOT_DIR/scripts/backup_db.sh" --source-dir "$DATA" --config-dir "$CONFIG" --backup-root "$BACKUPS" --name complete-set
SET="$BACKUPS/complete-set"
[[ -f "$SET/.complete.json" && -f "$SET/snapshot.json" ]]
[[ ! -e "$SET/databases" ]] # 长期备份只留引用，大文件在块去重仓库。
RESTORED="$FIXTURE_ROOT/restored"
"$ROOT_DIR/scripts/verify_backup_restore.sh" --backup-dir "$SET" --restore-dir "$RESTORED"
[[ -f "$RESTORED/artifacts/analyses/article.md" && -f "$RESTORED/artifacts/exports/article.json" ]]
[[ -f "$RESTORED/artifacts/library/summary_images/card.txt" ]]
[[ -f "$RESTORED/config/batch.json" && ! -e "$RESTORED/config/llm.json" ]]
"$PYTHON_BIN" - "$RESTORED/data" <<'PY'
import sqlite3, sys
from pathlib import Path
data = Path(sys.argv[1])
for name, table in [('app.db', 'videos'), ('llm_calls.db', 'llm_calls')]:
    conn = sqlite3.connect(data / name)
    assert conn.execute(f'SELECT value FROM {table}').fetchone()[0] == f'fixture-{name}'
    assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    conn.close()
PY

# 不盲删已存在的未知残缺目录；真正中断时的.staging可由同名重试重建。
mkdir -p "$BACKUPS/retry-set"
printf 'partial' > "$BACKUPS/retry-set/leftover"
if "$ROOT_DIR/scripts/backup_db.sh" --source-dir "$DATA" --config-dir "$CONFIG" --backup-root "$BACKUPS" --name retry-set >/dev/null 2>&1; then
  echo '已有未知残缺目录被覆盖' >&2; exit 1
fi
[[ -f "$BACKUPS/retry-set/leftover" ]]
"$ROOT_DIR/scripts/backup_db.sh" --source-dir "$DATA" --config-dir "$CONFIG" --backup-root "$BACKUPS" --name retry-new
[[ -f "$BACKUPS/retry-new/.complete.json" ]]

# 破损引用必须失败；旧marker不能跳过内容哈希校验。
"$PYTHON_BIN" - "$SET/snapshot.json" <<'PYREF'
from pathlib import Path
import json,sys
path=Path(sys.argv[1]);ref=json.loads(path.read_text());ref['manifest_sha256']='0'*64;path.write_text(json.dumps(ref))
PYREF
if "$ROOT_DIR/scripts/verify_backup_restore.sh" --backup-dir "$SET" >/dev/null 2>&1; then
  echo '破损引用被错误接受' >&2; exit 1
fi

# dry-run 不创建目录；help 可供无人值守任务发现。
"$ROOT_DIR/scripts/backup_db.sh" --source-dir "$DATA" --config-dir "$CONFIG" --backup-root "$BACKUPS" --name dry-run-set --dry-run >/dev/null
[[ ! -e "$BACKUPS/dry-run-set" ]]
"$ROOT_DIR/scripts/backup_db.sh" --help | grep -q -- '--dry-run'
"$ROOT_DIR/scripts/verify_backup_restore.sh" --help | grep -q -- '--restore-dir'

# 缺少 LLM 计量库时不能产出“成功”恢复集。
rm "$DATA/llm_calls.db"
if "$ROOT_DIR/scripts/backup_db.sh" --source-dir "$DATA" --config-dir "$CONFIG" --backup-root "$BACKUPS" --name missing-llm >/dev/null 2>&1; then
  echo '缺 llm_calls.db 的恢复集被错误接受' >&2; exit 1
fi
[[ ! -e "$BACKUPS/missing-llm/.complete.json" ]]
echo 'EA-20 backup/restore isolation PASS'
