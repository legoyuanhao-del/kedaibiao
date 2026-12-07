#!/usr/bin/env bash
# 代码/依赖独立归档，复用业务仓库的密钥位置和仓库锁，但独立pinned标签。
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${BILI_BACKUP_ENV_FILE:-/etc/bili-learning-hub/backup.env}"
if [[ -e "$ENV_FILE" ]]; then
 mode="$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")"
 [[ -f "$ENV_FILE" && ! -L "$ENV_FILE" && "$mode" == 600 ]] || { echo '备份环境配置必须是0600普通文件' >&2;exit 1; }
 set -a; . "$ENV_FILE"; set +a
fi
exec "${BILI_BACKUP_PYTHON:-python3}" "$ROOT_DIR/scripts/release_assets.py" "$@"
