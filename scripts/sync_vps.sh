#!/usr/bin/env bash
# 已停用：旧 rsync 覆盖式发布无法保证独立构建、原子切换及安全回滚。
# 只保留这个兼容入口，避免旧文档或 shell history 静默触发部署。
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'EOF'
sync_vps.sh 已停用：覆盖式 rsync 发布不具备独立构建、原子切换与安全回滚能力。
请由 A 明确执行 scripts/release_deploy.sh；先 --dry-run，再按维护窗口发布。
普通 Git commit 不会自动部署，且不支持 --force。
EOF
  exit 0
fi

echo "sync_vps.sh 已停用：禁止覆盖式发布。请由 A 使用 scripts/release_deploy.sh（支持 --dry-run/--rollback）。" >&2
exit 2
