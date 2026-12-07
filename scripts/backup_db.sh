#!/usr/bin/env bash
# 每日与发布前备份共用 restic 块去重仓库；成功标记只在隔离恢复校验后生成。
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# 密码内容绝不放进脚本、命令参数或日志。运维配置文件只能由当前用户读。
ENV_FILE="${BILI_BACKUP_ENV_FILE:-/etc/bili-learning-hub/backup.env}"
if [[ -e "$ENV_FILE" ]]; then
  mode="$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")"
  [[ -f "$ENV_FILE" && ! -L "$ENV_FILE" && "$mode" == 600 ]] || { echo '备份环境文件必须是 0600 普通文件。' >&2; exit 1; }
  set -a; . "$ENV_FILE"; set +a
fi
PYTHON_BIN="${BILI_BACKUP_PYTHON:-$ROOT_DIR/.venv/bin/python}"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="${PYTHON_BIN_FALLBACK:-python3}"
exec "$PYTHON_BIN" "$ROOT_DIR/scripts/restic_backup.py" backup "$@"
