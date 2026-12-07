#!/usr/bin/env bash
# 运维入口统一加载受保护配置；参数详见restic_backup.py --help。
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${BILI_BACKUP_ENV_FILE:-/etc/bili-learning-hub/backup.env}"
if [[ -e "$ENV_FILE" ]]; then
  mode="$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")"
  [[ -f "$ENV_FILE" && ! -L "$ENV_FILE" && "$mode" == 600 ]] || { echo '备份环境文件必须0600普通文件。' >&2; exit 1; }
  set -a; . "$ENV_FILE"; set +a
fi
exec "${BILI_BACKUP_PYTHON:-python3}" "$ROOT_DIR/scripts/restic_backup.py" "$@"
