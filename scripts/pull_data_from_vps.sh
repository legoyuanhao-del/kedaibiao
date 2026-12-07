#!/usr/bin/env bash
# 从 VPS 拉取数据（app.db + library/）到本地，供本地开发/调试使用。
# 与 backup_from_vps.sh 不同：这个是直接覆盖本地 data/，方便本地服务立即可用。
# 会先在 VPS 上做 SQLite 一致快照，避免拉到半截的 db。
#
# ⚠️ 方向锁死：本脚本永远只做 线上 → 本地。绝不上传/覆盖线上数据。
#    （对照：scripts/sync_vps.sh --with-data 是危险的反方向，会用本地覆盖线上，别混用。）
#
# 12B 修复（2026-08-14）：launchd 每天 05:00 跑本脚本，第三步拉 app.db 一直
# 退出码 255（Operation timed out / Broken pipe），导致本地库停在旧版、
# 开发方在过期数据上量指标（11A 报了一整套 v6 置信度/v1 节点名的错误数字）。
# 修复要点：
#   1) ssh 加 keepalive，及时发现/保持链路（ServerAliveInterval/TCPKeepAlive）；
#   2) app.db 传输带 --partial --append --timeout，断了自动重试续传（最多 4 次）；
#   3) 先拉到临时文件，integrity_check 通过才覆盖本地 app.db——
#      传输失败绝不会留下半个库（旧库原样保留）；
#   4) 覆盖前把本地旧库滚动备份到 SSD2（保留最近 3 份）；
#   5) 收尾对比本地与生产的 taxonomy 版本 / 判定策略版本，不一致直接报错。
set -euo pipefail

VPS_HOST="${BILI_VPS_HOST:?请设置目标主机 BILI_VPS_HOST}"
VPS_USER="${BILI_VPS_USER:-ubuntu}"
VPS_DIR="${BILI_VPS_DIR:-/home/ubuntu/bili-learning-hub}"
SSH_KEY="${BILI_VPS_SSH_KEY:-$HOME/.ssh/bili_vps_backup_ed25519}"
# 12B：keepalive 防 NAT/防火墙静默断链；BatchMode 保证 launchd 下不卡在交互
# IdentitiesOnly 禁止 ssh-agent 把无关身份带进连接。默认仅使用 Biliup 专用
# 只读备份身份；BILI_VPS_SSH_KEY 仍可在一次性的人工恢复操作中显式覆盖。
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=8 -o TCPKeepAlive=yes"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL_DATA="$ROOT_DIR/data"
LOCAL_DATA="${BILI_LOCAL_DATA:-$LOCAL_DATA}"
SSD2_MOUNT="${BILI_SSD2_MOUNT:?请设置备份盘挂载点}"
SSD2_ROOT="${BILI_SSD2_BACKUP_ROOT:-$SSD2_MOUNT/AI-Data/biliup}"
# 这是本地运行库被新快照替换前的“立刻回滚”副本；它也是正式备份，不能留在内置盘。
PULL_BACKUP_ROOT="${BILI_PULL_BACKUP_ROOT:-$SSD2_ROOT/local-pull-rollbacks}"
REMOTE_SNAP="/tmp/app.db.pull"
# 旧的固定名临时库是上次中断的可恢复证据，必须等本次拉取、完整性与
# 版本指纹都成功后才能删除。每次本次传输使用独立文件，避免跨运行 append 混库。
STALE_LOCAL_TMP="$LOCAL_DATA/.app.db.pull-inprogress"
LOCAL_TMP="$LOCAL_DATA/.app.db.pull-inprogress.$$.new"
MAX_ATTEMPTS=4
PULL_BACKUP_KEEP=3

SSH="ssh -i $SSH_KEY $SSH_OPTS $VPS_USER@$VPS_HOST"
RSYNC_RSH="ssh -i $SSH_KEY $SSH_OPTS"

echo "📦 从 VPS 拉取数据到本地: $LOCAL_DATA"

ssd2_mount_is_ready() {
  local df_line
  [[ -d "$SSD2_MOUNT" ]] || return 1
  df_line="$(df -P "$SSD2_MOUNT" 2>/dev/null | awk 'NR > 1 {print; exit}')"
  [[ "$df_line" == *" $SSD2_MOUNT" ]]
}

# 先核实声明路径、已有的每一级物理路径和最终物理路径都在 SSD2 内。不能因为
# 指定挂载点 暂时只是内置盘目录，或中间有软链接，就把回退库悄悄写回内置盘。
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

prepare_pull_backup_root() {
  local root_real mount_real
  if ! ssd2_path_is_safe "$PULL_BACKUP_ROOT"; then
    echo "❌ SSD2 未真实挂载，或本地回退库目录不在挂载点内：$PULL_BACKUP_ROOT。本地 app.db 未被改动。" >&2
    return 1
  fi
  mkdir -p "$PULL_BACKUP_ROOT" || return 1
  root_real="$(cd "$PULL_BACKUP_ROOT" && pwd -P)" || return 1
  mount_real="$(cd "$SSD2_MOUNT" && pwd -P)" || return 1
  if [[ "$root_real" != "$mount_real"/* ]]; then
    echo "❌ 本地回退库目录解析后不在 SSD2 挂载点内：$root_real。本地 app.db 未被改动。" >&2
    return 1
  fi
}

# 必须在生成远端快照和拉文件前通过。这样 SSD2 脱落时，既不覆盖正式 app.db，
# 也不会做一半传输后才发现没有安全的旧库落点。
prepare_pull_backup_root

# 回退库的名字由本脚本生成（含固定格式时间戳），因此按名字倒序即从新到旧。
# 不使用 `ls | xargs rm`：项目绝对路径可能含空格，xargs 会把一条完整路径拆开，
# 造成清理失败并被 set -e/pipefail 提前中断。
prune_pull_backups_to() {
  local keep="$1"
  local backup_dir="$PULL_BACKUP_ROOT"
  local candidate count=0
  local files=()

  for candidate in "$backup_dir"/app.db.local-before-pull-*; do
    [[ -f "$candidate" ]] && files+=("$candidate")
  done
  (( ${#files[@]} <= keep )) && return 0

  while IFS= read -r candidate; do
    count=$((count + 1))
    (( count <= keep )) && continue
    if ! rm -f -- "$candidate"; then
      echo "⚠️ 无法清理旧的拉取回退库：${candidate}；本次不会新增回退副本，但会继续替换已验证的新库。" >&2
      return 1
    fi
  done < <(printf '%s\n' "${files[@]}" | LC_ALL=C sort -r)
}

# 被 launchd/人工操作中断的旧运行会留下带 PID 的 .new 临时库。它们在本次
# 完整性、替换与版本指纹全部通过前都是恢复证据，绝不能提前动；本次确认成功后，
# 本次 PID 的 .new 已经 mv 为正式库，遗留的 .new-wal/.new-shm 必须直接清掉。
# 其他旧 PID 才按是否仍在运行来判断：运行中的 PID（或 PID 恰好复用）宁可留下，
# 也不能误删另一次拉取正在写入的临时库。
cleanup_verified_interrupted_staging() {
  local candidate base run_pid
  for candidate in "$LOCAL_DATA"/.app.db.pull-inprogress.*.new \
                   "$LOCAL_DATA"/.app.db.pull-inprogress.*.new-wal \
                   "$LOCAL_DATA"/.app.db.pull-inprogress.*.new-shm; do
    [[ -f "$candidate" ]] || continue
    base="${candidate##*/}"
    case "$base" in
      *.new-wal) run_pid="${base%.new-wal}" ;;
      *.new-shm) run_pid="${base%.new-shm}" ;;
      *.new) run_pid="${base%.new}" ;;
      *) continue ;;
    esac
    run_pid="${run_pid##*.pull-inprogress.}"
    # 当前脚本在成功路径仍然活着；若继续用 kill -0 判断，就会把本次已完成
    # 替换后残留的 WAL/SHM 错当作并发任务证据而永久留下。
    if [[ "$run_pid" == "$$" ]]; then
      rm -f -- "$candidate"
      continue
    fi
    if [[ "$run_pid" =~ ^[0-9]+$ ]] && kill -0 "$run_pid" 2>/dev/null; then
      echo "    ⚠️ 跳过仍在运行的拉取临时文件：$base" >&2
      continue
    fi
    rm -f -- "$candidate"
  done
}

# 1) VPS 上生成一致的 app.db 快照（sqlite 在线 backup），并对快照做完整性自检
echo "  1/5 生成 VPS 数据库快照…"
$SSH "cd '$VPS_DIR' && .venv/bin/python -c \"
import sqlite3
s = sqlite3.connect('data/app.db')
d = sqlite3.connect('$REMOTE_SNAP')
s.backup(d)
bad = d.execute('PRAGMA integrity_check').fetchone()[0]
d.close(); s.close()
assert bad == 'ok', f'快照 integrity_check 失败: {bad}'
import os; print('snapshot ok,', os.path.getsize('$REMOTE_SNAP'), 'bytes')\""

# 2) 拉 library/（视频文件、分析产物等）
echo "  2/5 拉取 library/…"
mkdir -p "$LOCAL_DATA/library"
rsync -az --timeout=120 --contimeout=20 \
  -e "$RSYNC_RSH" \
  "$VPS_USER@$VPS_HOST:$VPS_DIR/data/library/" "$LOCAL_DATA/library/"

# 3) 拉 app.db 快照到本地临时文件（断了重试续传；同名远端快照、同一次运行内 --append 安全）
echo "  3/5 拉取 app.db 快照（带断点续传 + 重试）…"
rm -f "$LOCAL_TMP"  # 只清理本次专属文件；不能提前删除上次的固定名残留。
attempt=1
while true; do
  if rsync -az --partial --append --timeout=120 --contimeout=20 \
      -e "$RSYNC_RSH" \
      "$VPS_USER@$VPS_HOST:$REMOTE_SNAP" "$LOCAL_TMP"; then
    break
  fi
  if [ "$attempt" -ge "$MAX_ATTEMPTS" ]; then
    echo "❌ app.db 拉取连续 $MAX_ATTEMPTS 次失败，本地库未被改动（旧库仍在）。" >&2
    exit 1
  fi
  backoff=$((attempt * 20))
  echo "  ⚠️ 第 $attempt 次传输中断，${backoff}s 后续传重试…" >&2
  sleep "$backoff"
  attempt=$((attempt + 1))
done

# 大小核对（远快于 checksum，能抓住绝大多数截断）
remote_size="$($SSH "stat -c%s '$REMOTE_SNAP'")"
local_size="$(stat -f%z "$LOCAL_TMP")"
if [ "$remote_size" != "$local_size" ]; then
  echo "❌ 大小不一致：远端 ${remote_size} ≠ 本地 ${local_size}，本地库未被改动。" >&2
  exit 1
fi

# 4) 本地完整性自检通过后才覆盖
echo "  4/5 本地完整性自检…"
python3 -c "
import sqlite3, sys
c = sqlite3.connect('$LOCAL_TMP')
r = c.execute('PRAGMA integrity_check').fetchone()[0]
c.close()
if r != 'ok':
    print('❌ integrity_check:', r); sys.exit(1)
print('    integrity_check ok')"

TS="$(date +%Y%m%d-%H%M%S)"
if [ -f "$LOCAL_DATA/app.db" ]; then
  # 先腾出一个回退槽位。若清理受权限等原因阻止，不能再复制一份使备份失控；
  # 已完成完整性校验的新库仍可安全替换，已有回退副本保持不变。
  if prune_pull_backups_to "$((PULL_BACKUP_KEEP - 1))"; then
    cp "$LOCAL_DATA/app.db" "$PULL_BACKUP_ROOT/app.db.local-before-pull-$TS"
    echo "    本地旧库已备份到 SSD2: $PULL_BACKUP_ROOT/app.db.local-before-pull-$TS"
  else
    echo "    ⚠️ 本次跳过新增旧库回退副本；请修复 SSD2 回退库目录的删除权限后再运行。" >&2
  fi
fi
mv "$LOCAL_TMP" "$LOCAL_DATA/app.db"
# 清掉本地残留 WAL/SHM，避免和拉下来的完整库不一致
rm -f "$LOCAL_DATA/app.db-wal" "$LOCAL_DATA/app.db-shm" 2>/dev/null || true

# 5) 版本指纹对比：本地库与生产的 taxonomy 版本 / 判定策略版本必须一致
echo "  5/5 对比本地与生产的版本指纹…"
FINGERPRINT_SQL="
SELECT 'taxonomy_published', COALESCE((SELECT version FROM taxonomy_versions WHERE status='published' ORDER BY id DESC LIMIT 1), 'NONE')
UNION ALL SELECT 'taxonomy_nodes', (SELECT COUNT(*) FROM taxonomy_nodes)
UNION ALL SELECT 'classifier_policy_published', COALESCE((SELECT CAST(version AS TEXT) FROM classifier_policies WHERE status='published' ORDER BY id DESC LIMIT 1), 'NONE')
"
remote_fp="$($SSH "cd '$VPS_DIR' && .venv/bin/python -c \"
import sqlite3
db = sqlite3.connect('data/app.db')
for row in db.execute('''$FINGERPRINT_SQL'''):
    print(row[0], row[1])
\"")"
local_fp="$(python3 -c "
import sqlite3
db = sqlite3.connect('$LOCAL_DATA/app.db')
for row in db.execute('''$FINGERPRINT_SQL'''):
    print(row[0], row[1])
")"
echo "    生产: $(echo "$remote_fp" | tr '\n' ' ')"
echo "    本地: $(echo "$local_fp" | tr '\n' ' ')"
if [ "$remote_fp" != "$local_fp" ]; then
  echo "❌ 版本指纹不一致：本地库与生产不同步，别拿它量指标！" >&2
  exit 1
fi

# 到这里才证明本次正式库完整且与生产版本指纹一致；此前遗留的固定名临时库
# 与已中断运行留下的 PID 临时库才可判为失效，安全删除。无论它们是否存在
# 都不影响本次成功。
rm -f "$STALE_LOCAL_TMP" "$STALE_LOCAL_TMP-wal" "$STALE_LOCAL_TMP-shm"
cleanup_verified_interrupted_staging

db_size="$(du -h "$LOCAL_DATA/app.db" 2>/dev/null | cut -f1)"
lib_size="$(du -sh "$LOCAL_DATA/library/" 2>/dev/null | cut -f1)"
echo "✅ 拉取完成：app.db ${db_size:-?}，library/ ${lib_size:-?}，版本指纹一致。本脚本只拉不推。"
