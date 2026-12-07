#!/usr/bin/env bash
# C1 备份治理隔离夹具：所有假 VPS、假 HOME、假 SSD2 和本地 data 都在仓库临时目录。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PULL_SCRIPT="$ROOT_DIR/scripts/pull_data_from_vps.sh"
BACKUP_SCRIPT="$ROOT_DIR/scripts/backup_from_vps.sh"
TEST_ROOT="$(mktemp -d "$BILIUP_TEST_REPORT_DIR/governance.XXXXXX")"
pass=0

cleanup() { command rm -rf "$TEST_ROOT"; }
trap cleanup EXIT

ok() { pass=$((pass + 1)); echo "ok - $*"; }
fail() { echo "not ok - $*" >&2; exit 1; }
assert_eq() { [[ "$1" == "$2" ]] || fail "$3（实际=$1，预期=$2）"; ok "$3"; }
assert_file() { [[ -f "$1" ]] || fail "$2（缺少 $1）"; ok "$2"; }
count_pull_backups() { find "$1" -type f -name 'app.db.local-before-pull-*' | wc -l | tr -d ' '; }
count_hourly_backups() { find "$1" -maxdepth 1 -type d -name '20*' | wc -l | tr -d ' '; }

# 假 ssh/rsync 不会访问真实钥匙或 VPS。这里故意把连接参数写进隔离日志，
# 既验证 BILI_VPS_SSH_KEY 覆盖生效，也验证 ssh-agent 不能混入其他身份。
record_connection() {
  local kind="$1" rendered
  shift
  [[ " $* " == *" -o IdentitiesOnly=yes "* ]] || {
    echo "缺少 IdentitiesOnly=yes：$kind $*" >&2
    return 91
  }
  [[ " $* " == *" -i $FAKE_EXPECT_SSH_KEY "* ]] || {
    echo "没有使用 BILI_VPS_SSH_KEY 覆盖值：$kind $*" >&2
    return 92
  }
  rendered="$*"
  # 远端 Python 命令可含换行；日志必须一条连接一行，否则 grep 会把命令正文误当新连接。
  rendered="${rendered//$'\n'/\\n}"
  printf '%s\t%s\n' "$kind" "$rendered" >> "$FAKE_CONNECTION_LOG"
}

assert_identity_transport() {
  local log="$1" label="$2"
  assert_file "$log" "$label 留下连接参数验收记录"
  grep -Fq -- $'ssh\t' "$log" || fail "$label 没有 ssh 连接记录"
  ok "$label 的 ssh 显式使用专用身份"
  grep -Fq -- $'rsync\t' "$log" || fail "$label 没有 rsync 连接记录"
  ok "$label 的 rsync 显式使用专用身份"
  if grep -Fv -- '-o IdentitiesOnly=yes' "$log" >/dev/null; then
    fail "$label 存在未带 IdentitiesOnly=yes 的连接"
  fi
  ok "$label 所有 ssh/rsync 连接都带 IdentitiesOnly=yes"
}

make_db() {
  local path="$1" marker="$2"
  python3 - "$path" "$marker" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.executescript("""
CREATE TABLE taxonomy_versions (id INTEGER PRIMARY KEY, version TEXT, status TEXT);
CREATE TABLE taxonomy_nodes (id INTEGER PRIMARY KEY);
CREATE TABLE classifier_policies (id INTEGER PRIMARY KEY, version INTEGER, status TEXT);
CREATE TABLE marker (value TEXT);
INSERT INTO taxonomy_versions VALUES (1, 'v-test', 'published');
INSERT INTO taxonomy_nodes VALUES (1);
INSERT INTO classifier_policies VALUES (1, 7, 'published');
""")
db.execute("INSERT INTO marker VALUES (?)", (sys.argv[2],))
db.commit()
db.close()
PY
}

# 以下假命令仅会被导出给子 bash；它们不读取 SSH key、不访问 VPS、HOME、SSD2 或真实 data。
ssh() {
  record_connection ssh "$@"
  case "$*" in
    *"stat -c%s"*) wc -c < "$FAKE_REMOTE_DB" | tr -d ' ' ;;
    *"taxonomy_versions"*)
      # 模拟本次拉取的主库已经 mv 成正式 app.db 后，传输程序才刷出的
      # .new-wal/.new-shm。它们的 PID 正是正在执行本脚本的 PID，不能被
      # kill -0 的“仍在运行”保护误留下。
      if [[ "${FAKE_CREATE_CURRENT_STAGING_SIDECARS:-0}" == 1 ]]; then
        : > "${FAKE_CURRENT_PULL_TMP}-wal"
        : > "${FAKE_CURRENT_PULL_TMP}-shm"
      fi
      if [[ -n "${FAKE_REMOTE_FINGERPRINT:-}" ]]; then
        printf '%s' "$FAKE_REMOTE_FINGERPRINT"
      else
        printf 'taxonomy_published v-test\ntaxonomy_nodes 1\nclassifier_policy_published 7\n'
      fi
      ;;
    *) printf 'snapshot ok\n' ;;
  esac
}

rsync() {
  local args=("$@") source dest remote_path
  record_connection rsync "$@"
  local last=$(( ${#args[@]} - 1 ))
  source="${args[$((last - 1))]}"
  dest="${args[$last]}"
  remote_path="${source#*:}"
  if [[ "$dest" == "${FAKE_ARCHIVE_ROOT:-__no_archive_root__}/"* && "${FAKE_RSYNC_FAIL_ARCHIVE:-0}" == 1 ]]; then
    return 23
  elif [[ "$remote_path" == */data/library/ ]]; then
    mkdir -p "$dest"
    cp -R "$FAKE_REMOTE_DATA/library/." "$dest"
  elif [[ "$remote_path" == /tmp/app.db.* ]]; then
    cp "$FAKE_REMOTE_DB" "$dest"
    export FAKE_CURRENT_PULL_TMP="$dest"
  elif [[ "$remote_path" == */data/ ]]; then
    mkdir -p "$dest"
    cp -R "$FAKE_REMOTE_DATA/." "$dest"
  else
    echo "未预期的假 rsync：$source → $dest" >&2
    return 99
  fi
}

df() {
  if [[ "${1:-}" == -P ]]; then
    if [[ "${FAKE_SSD2_MOUNTED:-0}" == 1 && "${2:-}" == "$FAKE_ARCHIVE_MOUNT" ]]; then
      printf 'Filesystem 512-blocks Used Available Capacity Mounted on\n/dev/fake 1 1 0 100%% %s\n' "$FAKE_ARCHIVE_MOUNT"
    else
      printf 'Filesystem 512-blocks Used Available Capacity Mounted on\n/dev/root 1 1 0 100%% /\n'
    fi
  else
    command df "$@"
  fi
}

date() {
  case "${1:-}" in
    +%Y%m%d-%H%M%S) printf '%s\n' "$FAKE_TS" ;;
    +%Y%m%d) printf '%s\n' "${FAKE_TS%%-*}" ;;
    *) command date "$@" ;;
  esac
}

rm() {
  local arg last=""
  for arg in "$@"; do last="$arg"; done
  if [[ -n "${FAKE_RM_FAIL_PATH:-}" && "$last" == "$FAKE_RM_FAIL_PATH" ]]; then
    return 13
  fi
  command rm "$@"
}

run_pull() {
  local local_data="$1" remote_data="$2" remote_db="$3" ts="$4" fail_path="${5:-}" remote_fingerprint="${6:-}" mounted="${7:-1}" create_current_staging_sidecars="${8:-0}"
  local ssd2_mount="$local_data/ssd2 mount"
  local pull_backup_root="$ssd2_mount/AI-Data/biliup/local-pull-rollbacks"
  (
    mkdir -p "$ssd2_mount"
    export HOME="$local_data/fake-home" BILI_LOCAL_DATA="$local_data" BILI_VPS_HOST='fake-vps'
    export BILI_VPS_SSH_KEY="$local_data/fixture-only-backup-key"
    export FAKE_EXPECT_SSH_KEY="$BILI_VPS_SSH_KEY"
    export FAKE_CONNECTION_LOG="$local_data/pull-connections.log"
    export FAKE_REMOTE_DATA="$remote_data" FAKE_REMOTE_DB="$remote_db" FAKE_TS="$ts" FAKE_RM_FAIL_PATH="$fail_path"
    export FAKE_REMOTE_FINGERPRINT="$remote_fingerprint"
    export BILI_SSD2_MOUNT="$ssd2_mount" BILI_PULL_BACKUP_ROOT="$pull_backup_root"
    export FAKE_ARCHIVE_MOUNT="$ssd2_mount" FAKE_SSD2_MOUNTED="$mounted"
    export FAKE_CREATE_CURRENT_STAGING_SIDECARS="$create_current_staging_sidecars"
    export -f record_connection ssh rsync df date rm
    bash "$PULL_SCRIPT"
  )
}

run_pull_case() {
  local existing="$1"
  local case_dir="$TEST_ROOT/pull path with spaces/$existing copies"
  local local_data="$case_dir/local data"
  local remote_data="$case_dir/remote data"
  local remote_db="$remote_data/app.db"
  local i backup_dir="$local_data/ssd2 mount/AI-Data/biliup/local-pull-rollbacks"
  mkdir -p "$backup_dir" "$remote_data/library"
  printf 'library fixture\n' > "$remote_data/library/item.txt"
  make_db "$remote_db" new
  make_db "$local_data/app.db" old
  make_db "$local_data/.app.db.pull-inprogress" interrupted
  : > "$local_data/.app.db.pull-inprogress-wal"
  printf 'stale shm fixture\n' > "$local_data/.app.db.pull-inprogress-shm"
  for ((i = 1; i <= existing; i++)); do
    cp "$local_data/app.db" "$backup_dir/app.db.local-before-pull-2024010${i}-000000"
  done
  run_pull "$local_data" "$remote_data" "$remote_db" "20260911-1200${existing}"
  assert_file "$local_data/app.db" "拉取 $existing 份回退库后仍有正式本地库"
  cmp -s "$local_data/app.db" "$remote_db" || fail "拉取 $existing 份回退库后没有替换为已验证的新库"
  ok "拉取 $existing 份回退库后正式库来自假 VPS 快照"
  [[ ! -e "$local_data/.app.db.pull-inprogress" ]] || fail "拉取 $existing 份回退库后没有在成功核验后删除失效临时库"
  ok "拉取 $existing 份回退库后仅在成功核验后清理失效临时库"
  [[ ! -e "$local_data/.app.db.pull-inprogress-wal" && ! -e "$local_data/.app.db.pull-inprogress-shm" ]] || fail "拉取 $existing 份回退库后没有清理失效临时库旁文件"
  ok "拉取 $existing 份回退库后同时清理失效临时库的 WAL 与 SHM"
  assert_identity_transport "$local_data/pull-connections.log" "拉取 $existing 份回退库"
  assert_eq "$(count_pull_backups "$backup_dir")" "$(( existing < 3 ? existing + 1 : 3 ))" "路径含空格时 $existing 份回退库收敛到正确数量"
  [[ ! -e "$local_data/backups" ]] || fail "拉取 $existing 份回退库后仍错误写入内置 data/backups"
  ok "拉取 $existing 份回退库不写入内置 data/backups"
}

run_pull_case 0
run_pull_case 1
run_pull_case 3
run_pull_case 5

# SSD2 未挂载时必须在任何远端快照/传输和正式库替换前失败，旧库保持逐字节不变。
pull_unmounted_case="$TEST_ROOT/pull SSD2 unmounted"
local_data="$pull_unmounted_case/local data"
remote_data="$pull_unmounted_case/remote data"
remote_db="$remote_data/app.db"
mkdir -p "$local_data" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
cp "$local_data/app.db" "$pull_unmounted_case/before.db"
set +e
pull_unmounted_output="$(run_pull "$local_data" "$remote_data" "$remote_db" '20260921-150000' '' '' 0 2>&1)"
pull_unmounted_rc=$?
set -e
[[ "$pull_unmounted_rc" -ne 0 ]] || fail 'SSD2 未挂载时拉取不应报告成功'
ok 'SSD2 未挂载时拉取明确失败'
cmp -s "$local_data/app.db" "$pull_unmounted_case/before.db" || fail 'SSD2 未挂载时错误覆盖正式 app.db'
ok 'SSD2 未挂载时正式 app.db 保持不变'
[[ ! -e "$local_data/pull-connections.log" ]] || fail 'SSD2 未挂载时不应开始远端传输'
ok 'SSD2 未挂载时在远端传输前失败'
[[ "$pull_unmounted_output" == *'SSD2'* ]] || fail "SSD2 未挂载时没有明确错误：$pull_unmounted_output"
ok 'SSD2 未挂载时有明确错误'

make_interrupted_staging() {
  local local_data="$1" source_db="$2" run_pid="$3"
  cp "$source_db" "$local_data/.app.db.pull-inprogress.$run_pid.new"
  : > "$local_data/.app.db.pull-inprogress.$run_pid.new-wal"
  printf 'interrupted shm fixture\n' > "$local_data/.app.db.pull-inprogress.$run_pid.new-shm"
}

count_interrupted_staging() {
  find "$1" -maxdepth 1 -type f -name '.app.db.pull-inprogress.*.new*' | wc -l | tr -d ' '
}

# 只有本次库完成替换且版本指纹一致，才清理此前被中断运行遗留的 PID 临时库及旁文件。
staging_success_case="$TEST_ROOT/interrupted staging success"
local_data="$staging_success_case/local data"
remote_data="$staging_success_case/remote data"
remote_db="$remote_data/app.db"
mkdir -p "$local_data" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
make_interrupted_staging "$local_data" "$local_data/app.db" 99999999
run_pull "$local_data" "$remote_data" "$remote_db" '20260921-140000'
assert_eq "$(count_interrupted_staging "$local_data")" 0 '成功核验后清理已中断 PID 临时库及 WAL/SHM'

# 本次 PID 在成功路径中仍然存活，但它的 .new 已被 mv 为正式库；其残留的
# WAL/SHM 不是并发任务，必须和已中断 PID 的 staging 一起清掉。
current_staging_case="$TEST_ROOT/current staging sidecars success"
local_data="$current_staging_case/local data"
remote_data="$current_staging_case/remote data"
remote_db="$remote_data/app.db"
mkdir -p "$local_data" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
run_pull "$local_data" "$remote_data" "$remote_db" '20260921-140500' '' '' 1 1
assert_eq "$(count_interrupted_staging "$local_data")" 0 '成功核验后清理本次 PID 遗留的 WAL/SHM'

# 另一条仍存活的 PID 代表并行拉取。即使本次成功，也只能清掉自己的 staging，
# 不能碰这三份仍在写入的恢复证据。
live_staging_case="$TEST_ROOT/live foreign staging success"
local_data="$live_staging_case/local data"
remote_data="$live_staging_case/remote data"
remote_db="$remote_data/app.db"
mkdir -p "$local_data" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
make_interrupted_staging "$local_data" "$local_data/app.db" "$$"
run_pull "$local_data" "$remote_data" "$remote_db" '20260921-140600'
assert_eq "$(count_interrupted_staging "$local_data")" 3 '成功核验后保留仍在运行的其他 PID 临时库及 WAL/SHM'

# 指纹不一致时，本次新库不能被视作同步完成；先前中断证据必须完整保留。
staging_failure_case="$TEST_ROOT/interrupted staging fingerprint failure"
local_data="$staging_failure_case/local data"
remote_data="$staging_failure_case/remote data"
remote_db="$remote_data/app.db"
mkdir -p "$local_data" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
make_interrupted_staging "$local_data" "$local_data/app.db" 99999998
set +e
staging_failure_output="$(run_pull "$local_data" "$remote_data" "$remote_db" '20260921-141000' '' $'taxonomy_published mismatch\ntaxonomy_nodes 1\nclassifier_policy_published 7\n' 2>&1)"
staging_failure_rc=$?
set -e
[[ "$staging_failure_rc" -ne 0 ]] || fail '版本指纹不一致时拉取不应报告成功'
ok '版本指纹不一致时拉取明确失败'
[[ "$staging_failure_output" == *'版本指纹不一致'* ]] || fail '版本指纹不一致时没有明确错误'
ok '版本指纹不一致有明确错误'
assert_eq "$(count_interrupted_staging "$local_data")" 3 '指纹不一致时保留已中断 PID 临时库及 WAL/SHM'

# 清理失败时：临时新库已下载并验证后仍替换正式库；不增加回退库数量。
cleanup_case="$TEST_ROOT/pull cleanup failure"
local_data="$cleanup_case/local data"
remote_data="$cleanup_case/remote data"
remote_db="$remote_data/app.db"
backup_dir="$local_data/ssd2 mount/AI-Data/biliup/local-pull-rollbacks"
mkdir -p "$backup_dir" "$remote_data/library"
printf 'library fixture\n' > "$remote_data/library/item.txt"
make_db "$remote_db" new
make_db "$local_data/app.db" old
for i in 1 2 3; do cp "$local_data/app.db" "$backup_dir/app.db.local-before-pull-2024020${i}-000000"; done
set +e
cleanup_output="$(run_pull "$local_data" "$remote_data" "$remote_db" '20260911-121000' "$backup_dir/app.db.local-before-pull-20240201-000000" 2>&1)"
cleanup_rc=$?
set -e
assert_eq "$cleanup_rc" 0 "回退清理失败不会中断已验证的新库替换"
cmp -s "$local_data/app.db" "$remote_db" || fail '回退清理失败后正式库没有替换'
ok '回退清理失败后已下载的临时库仍完成替换'
assert_eq "$(count_pull_backups "$backup_dir")" 3 '回退清理失败时不新增失控副本'
[[ "$cleanup_output" == *'跳过新增旧库回退副本'* ]] || fail '回退清理失败没有给出可观测告警'
ok '回退清理失败有明确告警'
assert_identity_transport "$local_data/pull-connections.log" '回退清理失败后的拉取'

run_backup_case() {
  local name="$1" mounted="$2" transfer_fail="$3" expect_rc="$4" target_kind="$5"
  local case_dir="$TEST_ROOT/backup $name"
  local mount="$case_dir/ssd2 mount"
  local snapshot_root="$mount/AI-Data/biliup/vps-rolling-snapshots"
  local internal_root="$case_dir/internal-vps-snapshots"
  local remote_data="$case_dir/remote data"
  local remote_db="$remote_data/app.db"
  local configured_root="$snapshot_root"
  mkdir -p "$mount" "$remote_data/library"
  printf 'remote library\n' > "$remote_data/library/item.txt"
  make_db "$remote_db" new
  if [[ "$target_kind" == internal ]]; then
    configured_root="$internal_root"
  fi
  if [[ "$name" == normal ]]; then
    # 先有 5 套 SSD2 正式快照，再成功生成一套，必须精确淘汰最旧的一套。
    for i in $(seq 1 5); do
      mkdir -p "$snapshot_root/2025010${i}-000000"
      make_db "$snapshot_root/2025010${i}-000000/app.db" "old-$i"
    done
  fi
  set +e
  backup_output="$(
    export HOME="$case_dir/fake-home" BILI_VPS_HOST='fake-vps'
    export BILI_VPS_SSH_KEY="$case_dir/fixture-only-backup-key"
    export FAKE_EXPECT_SSH_KEY="$BILI_VPS_SSH_KEY"
    export FAKE_CONNECTION_LOG="$case_dir/backup-connections.log"
    export BILI_SSD2_MOUNT="$mount" BILI_VPS_SNAPSHOT_ROOT="$configured_root" BILI_VPS_SNAPSHOT_KEEP=5
    export FAKE_REMOTE_DATA="$remote_data" FAKE_REMOTE_DB="$remote_db" FAKE_ARCHIVE_ROOT="$snapshot_root" FAKE_ARCHIVE_MOUNT="$mount"
    export FAKE_SSD2_MOUNTED="$mounted" FAKE_RSYNC_FAIL_ARCHIVE="$transfer_fail" FAKE_TS='20260911-130000'
    export -f record_connection ssh rsync df date rm
    bash "$BACKUP_SCRIPT" 2>&1
  )"
  backup_rc=$?
  set -e
  assert_eq "$backup_rc" "$expect_rc" "$name 场景的退出状态可观测"
  case "$name" in
    unmounted)
      [[ ! -e "$snapshot_root" ]] || fail 'SSD2 未挂载时错误创建了正式快照目录'
      ok 'SSD2 未挂载时不创建正式快照目录'
      [[ ! -e "$case_dir/backup-connections.log" ]] || fail 'SSD2 未挂载时不应开始任何远端传输'
      ok 'SSD2 未挂载时在传输前失败'
      [[ "$backup_output" == *'SSD2 未真实挂载'* ]] || fail 'SSD2 未挂载时没有明确错误'
      ok 'SSD2 未挂载有明确错误'
      ;;
    internal-path)
      [[ ! -e "$internal_root" ]] || fail '内置盘路径被错误当作正式快照根创建'
      ok '内置盘路径不能伪装成 SSD2 正式快照根'
      [[ ! -e "$case_dir/backup-connections.log" ]] || fail '内置盘路径被拒绝前不应传输'
      ok '内置盘路径在传输前被拒绝'
      ;;
    transfer-failure)
      [[ ! -d "$snapshot_root/20260911-130000" ]] || fail '传输失败后错误留下正式快照'
      ok '传输失败不会留下正式快照'
      [[ ! -d "$snapshot_root"/.staging-* ]] || fail '传输失败后没有清理 SSD2 staging'
      ok '传输失败清理 SSD2 staging'
      assert_identity_transport "$case_dir/backup-connections.log" '传输失败的 SSD2 备份'
      ;;
    normal)
      assert_file "$snapshot_root/20260911-130000/app.db" '成功场景在 SSD2 写入正式完整快照'
      assert_eq "$(count_hourly_backups "$snapshot_root")" 5 '成功场景的 SSD2 完整快照最多保留 5 套'
      [[ -L "$snapshot_root/latest" ]] || fail '成功场景没有在 SSD2 更新 latest 软链接'
      ok '成功场景在 SSD2 更新 latest 软链接'
      [[ ! -d "$snapshot_root/20250101-000000" ]] || fail '成功场景没有淘汰最旧正式快照'
      ok '成功场景精确淘汰最旧正式快照'
      [[ ! -d "$snapshot_root"/.staging-* ]] || fail '成功场景遗留 SSD2 staging'
      ok '成功场景不遗留 SSD2 staging'
      assert_identity_transport "$case_dir/backup-connections.log" '成功的 SSD2 备份'
      ;;
  esac
}

run_backup_case unmounted 0 0 1 ssd2
run_backup_case internal-path 1 0 1 internal
run_backup_case transfer-failure 1 1 23 ssd2
run_backup_case normal 1 0 0 ssd2

for script in "$PULL_SCRIPT" "$BACKUP_SCRIPT"; do
  grep -Fq 'SSH_KEY="${BILI_VPS_SSH_KEY:-$HOME/.ssh/bili_vps_backup_ed25519}"' "$script" \
    || fail "$(basename "$script") 未默认使用 Biliup 专用备份身份"
  ok "$(basename "$script") 默认使用 Biliup 专用备份身份且保留环境覆盖"
done

echo "1..$pass"
echo "C1 backup governance fixture passed: $pass assertions; all files were isolated under $TEST_ROOT and removed on exit."
