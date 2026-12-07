#!/usr/bin/env bash
# 已停用：提交不能触发任何 VPS 部署。
#
# EA-19 起，发布必须由 A 明确执行 scripts/release_deploy.sh，经过维护闸门、
# 等待活跃写任务自然结束、独立 release 构建/校验和可回滚切换后才会发生。
# 这个文件仍保留，是为了让已安装的旧 post-commit hook 安全退出，而不是让旧钩子
# 静默失效后又在将来被误恢复。
set -uo pipefail

echo "biliup：post-commit 自动部署已永久禁用；需要发布请由 A 显式执行 scripts/release_deploy.sh。" >&2
exit 0
