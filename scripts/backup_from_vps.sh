#!/usr/bin/env bash
# 从腾讯 VPS 拉取完整数据快照到 SSD2（服务器→本地，单向、只读服务器）。
#
# 正式快照只允许落在 SSD2：外接盘没挂载或目标路径不在挂载点内时，在
# 建立远端快照和传输前直接失败。不能把 指定挂载点 当成普通目录写回内置盘。
# 每次先写 SSD2 内的 staging，数据库校验成功后再原子改名为正式快照；最多保留 5 套。
set -euo pipefail

VPS_HOST="${BILI_VPS_HOST:?请设置目标主机 BILI_VPS_HOST}"
VPS_USER="${BILI_VPS_USER:-ubuntu}"
VPS_DIR="${BILI_VPS_DIR:-/home/ubuntu/bili-learning-hub}"
SSH_KEY="${BILI_VPS_SSH_KEY:-$HOME/.ssh/bili_vps_backup_ed25519}"
SSD2_MOUNT="${BILI_SSD2_MOUNT:?请设置备份盘挂载点}"
SSD2_ROOT="${BILI_SSD2_BACKUP_ROOT:-$SSD2_MOUNT/AI-Data/biliup}"
SNAPSHOT_ROOT="${BILI_VPS_SNAPSHOT_ROOT:-$SSD2_ROOT/vps-rolling-snapshots}"
KEEP="${BILI_VPS_SNAPSHOT_KEEP:-5}"
# 无人值守安全选项：不弹交互、连不上就超时退出；专用身份不混用 ssh-agent 的其它钥匙。
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes"

# 历史迁移库属于单独归档，不应重新塞进每小时完整恢复集。
LEGACY_EXCLUDES=(
  --exclude='backups/'
  --exclude='app.db.bak-*'
  --exclude='app.db.m29bak-*'
)

ssd2_mount_is_ready() {
  local df_line
  [[ -d "$SSD2_MOUNT" ]] || return 1
  # 挂载路径可含空格，不能用 awk 的 $NF 截最后一个“词”。
  df_line="$(df -P "$SSD2_MOUNT" 2>/dev/null | awk 'NR > 1 {print; exit}')"
  [[ "$df_line" == *" $SSD2_MOUNT" ]]
}

# 在 mkdir 前逐段检查已存在路径。这样既拒绝 ../，也拒绝某个已存在目录其实是
# 指向内置盘的软链接；最终再检查物理路径，保证正式根目录确实在 SSD2 内。
ssd2_path_is_safe() {
  local target="$1" mount_real suffix current component current_real
  local IFS='/'
  local -a components
  ssd2_mount_is_ready || return 1
  [[ "$target" == "$SSD2_MOUNT"/* ]] || return 1
  suffix="${target#"$SSD2_MOUNT"/}"
  [[ -n "$suffix" && "$suffix" != *'/../'* && "$suffix" != '..' && "$suffix" != */.. ]] || return 1
  mount_real="$(cd "$SSD2_MOUNT" && pwd -P)" || return 1
  current="$SSD2_MOUNT"
  read -r -a components <<< "$suffix"
  for component in "${components[@]}"; do
    [[ -n "$component" && "$component" != '.' && "$component" != '..' ]] || return 1
    current="$current/$component"
    if [[ -e "$current" || -L "$current" ]]; then
      current_real="$(cd "$current" 2>/dev/null && pwd -P)" || return 1
      [[ "$current_real" == "$mount_real" || "$current_real" == "$mount_real"/* ]] || return 1
    fi
  done
}

prepare_snapshot_root() {
  local root_real mount_real
  if ! ssd2_path_is_safe "$SNAPSHOT_ROOT"; then
    echo "✗ SSD2 未真实挂载，或正式快照根不在挂载点内：$SNAPSHOT_ROOT" >&2
    return 1
  fi
  mkdir -p "$SNAPSHOT_ROOT" || return 1
  root_real="$(cd "$SNAPSHOT_ROOT" && pwd -P)" || return 1
  mount_real="$(cd "$SSD2_MOUNT" && pwd -P)" || return 1
  if [[ "$root_real" != "$mount_real"/* ]]; then
    echo "✗ 正式快照根解析后不在 SSD2 挂载点内：$root_real" >&2
    return 1
  fi
}

prune_snapshots_to() {
  local keep="$1" candidate count=0
  local snapshots=()
  for candidate in "$SNAPSHOT_ROOT"/20*; do
    [[ -d "$candidate" ]] && snapshots+=("$candidate")
  done
  (( ${#snapshots[@]} <= keep )) && return 0
  while IFS= read -r candidate; do
    count=$((count + 1))
    (( count <= keep )) && continue
    rm -rf -- "$candidate"
  done < <(printf '%s\n' "${snapshots[@]}" | LC_ALL=C sort -r)
}

ts="$(date +%Y%m%d-%H%M%S)"
stage="$SNAPSHOT_ROOT/.staging-$ts-$$"
dest="$SNAPSHOT_ROOT/$ts"

cleanup_stage() {
  if [[ -d "$stage" ]]; then
    rm -rf -- "$stage"
  fi
}
trap cleanup_stage EXIT

# 这一关必须在远端生成 /tmp 快照、任何 rsync 前通过，避免外置盘脱落时做无用传输。
prepare_snapshot_root
mkdir -p "$stage"

echo "[$(date '+%F %T')] 从 VPS 拉取完整恢复快照 → $dest"

# 1) 在 VPS 上生成一致的 app.db 快照。只认 snapshot ok，登录横幅不写入日志。
if ssh -q -i "$SSH_KEY" $SSH_OPTS "$VPS_USER@$VPS_HOST" \
     "cd '$VPS_DIR' && .venv/bin/python -c \"import sqlite3; s=sqlite3.connect('data/app.db'); d=sqlite3.connect('/tmp/app.db.snapshot'); s.backup(d); d.close(); s.close(); print('snapshot ok')\"" 2>&1 \
   | grep -q 'snapshot ok'; then
  echo "  VPS 一致性快照已生成"
else
  echo "✗ VPS 快照生成失败，本次备份中止" >&2
  exit 1
fi

# 2) 拉取 data/（排除实时 db；SSD2 内上一份快照做 link-dest 节省重复文件）。
rsync_opts=(-az)
if [[ -d "$SNAPSHOT_ROOT/latest" ]]; then
  prev="$(cd "$SNAPSHOT_ROOT/latest" && pwd -P)"
  rsync_opts+=(--link-dest="$prev")
fi
rsync "${rsync_opts[@]}" \
  --exclude='app.db' --exclude='app.db-wal' --exclude='app.db-shm' \
  "${LEGACY_EXCLUDES[@]}" \
  -e "ssh -q -i $SSH_KEY $SSH_OPTS" \
  "$VPS_USER@$VPS_HOST:$VPS_DIR/data/" "$stage/"

# 3) 放入一致的 app.db 快照并作本地完整性校验。失败只会留下可由 trap 清掉的 staging。
rsync -az -e "ssh -q -i $SSH_KEY $SSH_OPTS" \
  "$VPS_USER@$VPS_HOST:/tmp/app.db.snapshot" "$stage/app.db"
python3 - "$stage/app.db" <<'PY'
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
try:
    result = db.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    db.close()
if result != "ok":
    raise SystemExit(f"快照 integrity_check 失败: {result}")
PY

# 4) 同一 SSD2 文件系统内改名才是原子的；之后才允许更新 latest 和清理第 6 份以前的旧快照。
mv "$stage" "$dest"
# dest 已经是完整可恢复目录，才替换指针；先移除旧链接避免 macOS 的 mv 跟随目录链接。
rm -f -- "$SNAPSHOT_ROOT/latest"
ln -s "$dest" "$SNAPSHOT_ROOT/latest"
prune_snapshots_to "$KEEP"

db_size="$(du -h "$dest/app.db" 2>/dev/null | cut -f1)"
echo "✓ SSD2 备份完成：${dest}（app.db ${db_size:-?}）；保留 $(find "$SNAPSHOT_ROOT" -maxdepth 1 -type d -name '20*' | wc -l | tr -d ' ') 套完整恢复快照"
