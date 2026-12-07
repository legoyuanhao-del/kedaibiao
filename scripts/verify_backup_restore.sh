#!/usr/bin/env bash
# 校验一个 EA-20 恢复集，并在需要时把它恢复到隔离目录。绝不覆盖运行中的 data/。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR=""; RESTORE_DIR=""; WRITE_MARKER=0; DRY_RUN=0
usage() {
  cat <<'EOF'
用法：scripts/verify_backup_restore.sh --backup-dir PATH [选项]

校验 manifest 的文件哈希，复制两个 SQLite 快照到隔离恢复目录并执行
PRAGMA integrity_check。默认临时目录会在完成后删除；不会写运行中的 data/。

选项：
  --backup-dir PATH  要验证的恢复集（必填）
  --restore-dir PATH 保留隔离恢复结果到此目录（目标必须不存在）
  --write-marker     验证成功后在恢复集写 .complete.json（仅备份流程使用）
  --dry-run          仅显示动作，不读写恢复文件
  -h, --help         显示本说明
EOF
}
die() { echo "错误：$*" >&2; exit 1; }
say() { echo "[EA-20 restore-check] $*"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --backup-dir) BACKUP_DIR="${2:-}"; shift 2 ;;
    --restore-dir) RESTORE_DIR="${2:-}"; shift 2 ;;
    --write-marker) WRITE_MARKER=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知选项：$1（使用 --help 查看用法）" ;;
  esac
done
[[ -n "$BACKUP_DIR" && -d "$BACKUP_DIR" ]] || die "--backup-dir 必须是存在的目录"
# 新格式只在目录保存引用；还原内容由 restic 校验后提供。
if [[ -f "$BACKUP_DIR/snapshot.json" ]]; then
  ENV_FILE="${BILI_BACKUP_ENV_FILE:-/etc/bili-learning-hub/backup.env}"
  if [[ -e "$ENV_FILE" ]]; then
    mode="$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")"
    [[ -f "$ENV_FILE" && ! -L "$ENV_FILE" && "$mode" == 600 ]] || die '备份环境文件必须是 0600 普通文件'
    set -a; . "$ENV_FILE"; set +a
  fi
  PYTHON_BIN="${BILI_BACKUP_PYTHON:-$ROOT_DIR/.venv/bin/python}"
  [[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="${PYTHON_BIN_FALLBACK:-python3}"
  args=(restore --backup-dir "$BACKUP_DIR")
  [[ -z "$RESTORE_DIR" ]] || args+=(--restore-dir "$RESTORE_DIR")
  (( DRY_RUN == 0 )) || args+=(--dry-run)
  (( WRITE_MARKER == 0 )) || die '增量引用标记由备份引擎生成，不能手动补标记'
  exec "$PYTHON_BIN" "$ROOT_DIR/scripts/restic_backup.py" "${args[@]}"
fi
[[ -f "$BACKUP_DIR/manifest.json" ]] || die "缺少 manifest.json：$BACKUP_DIR"
[[ -f "$BACKUP_DIR/databases/app.db" ]] || die "缺少 app.db 快照"
[[ -f "$BACKUP_DIR/databases/llm_calls.db" ]] || die "缺少 llm_calls.db 快照"
if (( DRY_RUN )); then
  say "dry-run：将校验 $BACKUP_DIR/manifest.json，隔离恢复两个 SQLite 并执行 integrity_check"
  (( WRITE_MARKER )) && say "dry-run：验证成功后将写 .complete.json"
  exit 0
fi
PYTHON_BIN="${BILI_BACKUP_PYTHON:-$ROOT_DIR/.venv/bin/python}"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="${PYTHON_BIN_FALLBACK:-python3}"
created_temp=0
if [[ -z "$RESTORE_DIR" ]]; then
  mkdir -p "$BACKUP_DIR/.restore-work"
  RESTORE_DIR="$(mktemp -d "$BACKUP_DIR/.restore-work/check.XXXXXX")"; created_temp=1
else
  [[ ! -e "$RESTORE_DIR" ]] || die "--restore-dir 必须不存在，避免覆盖：$RESTORE_DIR"
  mkdir -p "$RESTORE_DIR"
fi
cleanup() { local status=$?; if (( created_temp )); then rm -rf -- "$RESTORE_DIR"; fi; exit "$status"; }
trap cleanup EXIT

"$PYTHON_BIN" - "$BACKUP_DIR" "$RESTORE_DIR" <<'PY'
import hashlib, json, shutil, sqlite3, sys
from pathlib import Path
backup, restore = map(Path, sys.argv[1:3])
manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
if manifest.get('format') != 'biliup-recovery-set-v1': raise SystemExit('不支持的恢复集格式')
expected = manifest.get('files')
if not isinstance(expected, list): raise SystemExit('manifest files 字段不合法')
for entry in expected:
    rel = entry.get('path') if isinstance(entry, dict) else None
    if not isinstance(rel, str) or not rel or rel.startswith('/') or '..' in Path(rel).parts:
        raise SystemExit(f'manifest 含非法路径：{rel!r}')
    path = backup / rel
    if not path.is_file(): raise SystemExit(f'恢复集文件缺失：{rel}')
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry.get('sha256') or path.stat().st_size != entry.get('bytes'):
        raise SystemExit(f'恢复集文件校验失败：{rel}')
for path in (backup / 'config').rglob('*') if (backup / 'config').exists() else []:
    lower = path.name.lower()
    if path.is_file() and (lower == 'llm.json' or lower.startswith('.env') or 'secret' in lower or 'apikey' in lower):
        raise SystemExit(f'恢复集包含禁止的密钥配置：{path.relative_to(backup)}')
for name in ('app.db', 'llm_calls.db'):
    target = restore / 'data' / name; target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup / 'databases' / name, target)
    conn = sqlite3.connect(target)
    try: result = conn.execute('PRAGMA integrity_check').fetchone()[0]
    finally: conn.close()
    if result.lower() != 'ok': raise SystemExit(f'{name} integrity_check 失败：{result}')
for name in ('artifacts', 'config'):
    source = backup / name
    if source.exists(): shutil.copytree(source, restore / name, dirs_exist_ok=True)
PY
if (( WRITE_MARKER )); then
  "$PYTHON_BIN" - "$BACKUP_DIR" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path
root = Path(sys.argv[1])
(root / '.complete.json').write_text(json.dumps({
  'format': 'biliup-recovery-set-v1', 'status': 'complete',
  'verified_at': datetime.now(timezone.utc).isoformat(),
  'verification': 'isolated restore + SHA-256 manifest + SQLite PRAGMA integrity_check',
}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
PY
fi
say "验证通过：$BACKUP_DIR"
if (( ! created_temp )); then say "隔离恢复目录：$RESTORE_DIR"; fi
