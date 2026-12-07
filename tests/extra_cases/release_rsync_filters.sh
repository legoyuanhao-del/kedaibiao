#!/usr/bin/env bash
# 防回归：根 config/data 可排除，前端同名源码目录绝不能被 rsync 规则误伤。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/src/config" "$T/src/data" "$T/src/web/src/config" "$T/dst"
printf gitdir >"$T/src/.git"
printf root >"$T/src/config/private.json"; printf data >"$T/src/data/app.db"; printf source >"$T/src/web/src/config/library.js"
rsync -a --dry-run --out-format='%n' --exclude=/.git --exclude=/.git/ --exclude=/.claude/ --exclude=/.venv/ --exclude=node_modules/ --exclude=dist/ --exclude=/data/ --exclude=/config/ "$T/src/" "$T/dst/" >"$T/list"
grep -qx 'web/src/config/library.js' "$T/list"
! grep -qx '.git' "$T/list"
! grep -q '^config/' "$T/list"; ! grep -q '^data/' "$T/list"
grep -q -- '--exclude=/config/' "$ROOT/scripts/release_deploy.sh"
! grep -q -- '--exclude=config/' "$ROOT/scripts/release_deploy.sh"
echo 'EA-19 rsync root filter PASS'
