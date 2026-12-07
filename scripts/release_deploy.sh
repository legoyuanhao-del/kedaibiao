#!/usr/bin/env bash
# EA-19：唯一允许的显式发布入口。仅 A 在完成只读 VPS 探测后执行。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VPS_HOST="${BILI_VPS_HOST:?请设置目标主机 BILI_VPS_HOST}"
VPS_USER="${BILI_VPS_USER:-ubuntu}"
SSH_KEY="${BILI_VPS_SSH_KEY:-}"
RELEASE_ROOT="${BILI_RELEASE_ROOT:-/home/ubuntu/bili-learning-hub-releases}"
DRY_RUN=0; ROLLBACK=""; RELEASE_ID="release-$(date -u +%Y%m%dT%H%M%SZ)-$(git -C "$ROOT_DIR" rev-parse --short HEAD)"

usage() { cat <<'EOF'
用法：scripts/release_deploy.sh [--release-id ID] [--rollback ID] [--dry-run]

这不是 post-commit 工具。只允许 A 在维护窗口明确发起；不支持 --force。
它把代码同步到独立 releases/ID，远端构建/校验通过才原子切换 current，并在失败时回滚。
先做 VPS 只读探测：readlink -f <release-root>/current；systemctl status web/worker；维护 API GET。
EOF
}
while [[ $# -gt 0 ]]; do case "$1" in
  --release-id) RELEASE_ID="${2:-}"; shift 2;; --rollback) ROLLBACK="${2:-}"; shift 2;;
  --dry-run) DRY_RUN=1; shift;; -h|--help) usage; exit 0;; *) echo "未知参数：$1" >&2; exit 2;; esac; done
[[ "$RELEASE_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo 'release ID 仅允许字母、数字、点、下划线和横线' >&2; exit 2; }
if (( ! DRY_RUN )) && [[ -z "$SSH_KEY" || ! -f "$SSH_KEY" ]]; then
  echo '必须显式设置已授权发布身份 BILI_VPS_SSH_KEY；不会回落基础设施SSH密钥。' >&2; exit 2
fi
SSH_KEY="${SSH_KEY:-<必须显式设置BILI_VPS_SSH_KEY>}"
ssh_cmd=(ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 "$VPS_USER@$VPS_HOST")
remote() { if (( DRY_RUN )); then printf '[dry-run remote] %q ' "$@"; printf '\n'; else "${ssh_cmd[@]}" "$@"; fi; }

if [[ -n "$ROLLBACK" ]]; then
  [[ "$ROLLBACK" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo '非法 rollback ID' >&2; exit 2; }
  # 由当前正在运行、已经过验收的 release 编排回滚；目标旧版本只是一份代码目标，
  # 不能依赖它恰好也携带最新 release_remote.sh。
  remote "bash '$RELEASE_ROOT/current/scripts/release_remote.sh' rollback --release-dir '$RELEASE_ROOT/releases/$ROLLBACK'"
  exit 0
fi

TARGET="$RELEASE_ROOT/releases/$RELEASE_ID"
# 原子占有全新版本目录：已有current/rollback/失败残留或同ID并发都在传输前拒绝。
# 不自动删除失败目录；只能由A核验后受控退役，重试用新的release ID。
remote "mkdir '$TARGET'"
# / 前缀仅匹配这次 rsync 传输根：data/config 是持久运行时，不能带进 release。
# node_modules/dist 是可重建产物，保留全局排除（包括 web/ 内）；源码 web/src/config 必须上传。
EXCLUDES=(--exclude=/.git --exclude=/.git/ --exclude=/.claude/ --exclude=/.venv/ --exclude=node_modules/ --exclude=dist/ --exclude=/data/ --exclude=/config/ --exclude=/tools/ --exclude=/graft/ --exclude=/参考工具/ --exclude=__pycache__/ --exclude=/.npm/ --exclude=/worktrees/ --exclude=/.workbuddy/ --exclude=/web/public/component-motion/articles/ --exclude=/web/public/component-motion/presentations/ --exclude=/web/public/component-motion/standard-258/ --exclude=/web/public/component-motion/pilot/ --exclude=/web/public/component-motion/bindings.json --exclude=/web/public/component-motion/manifest.json --exclude=/web/public/component-motion/manifest-j28.json)
if (( DRY_RUN )); then
  echo "[dry-run] rsync 将同步到 $VPS_USER@$VPS_HOST:$TARGET/（不含 data/、密钥和虚拟环境）"
else
  printf -v ssh_transport '%q ' ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15
  rsync -az --delete "${EXCLUDES[@]}" -e "$ssh_transport" "$ROOT_DIR/" "$VPS_USER@$VPS_HOST:$TARGET/"
fi
remote "bash '$TARGET/scripts/release_remote.sh' activate --release-dir '$TARGET'"
