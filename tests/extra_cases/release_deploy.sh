#!/usr/bin/env bash
# EA-19 隔离演练：不连 VPS，不碰项目 data，也不调用真实 systemctl/curl/npm。
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$BILIUP_TEST_REPORT_DIR"
TMP="$(mktemp -d "$BILIUP_TEST_REPORT_DIR/release.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
# 原编排用例只测发布闸门；真实默认代码归档另有端到端集成用例。
export BILI_RELEASE_CODE_ARCHIVE_COMMAND=true
printf "isolated-test-password\n" >"${TMP:-$T}/restic-password"
chmod 600 "${TMP:-$T}/restic-password"
export RESTIC_PASSWORD_FILE="${TMP:-$T}/restic-password" BILI_RESTIC_REPOSITORY="${TMP:-$T}/restic-repository"
"${BILI_RESTIC_BIN:-restic}" -r "$BILI_RESTIC_REPOSITORY" init >/dev/null

RELROOT="$TMP/releases-root"
BIN="$TMP/bin"; mkdir -p "$RELROOT/releases/old" "$RELROOT/releases/good" "$RELROOT/releases/bad" "$BIN"
RELROOT="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$RELROOT")"
mkdir -p "$RELROOT/shared/data" "$RELROOT/shared/config" "$RELROOT/shared/.venv/bin" "$RELROOT/releases/good/scripts"
mkdir -p "$RELROOT/shared/data/backups"
ln -s "$(command -v python3)" "$RELROOT/shared/.venv/bin/python"
python3 - "$RELROOT/shared/data" <<'PY'
import sqlite3, sys
from pathlib import Path
data = Path(sys.argv[1])
for name in ('app.db', 'llm_calls.db'):
    conn = sqlite3.connect(data / name)
    conn.execute('CREATE TABLE acceptance_probe (id INTEGER PRIMARY KEY, value TEXT)')
    conn.execute("INSERT INTO acceptance_probe(value) VALUES ('persistent')")
    conn.commit(); conn.close()
PY
cp "$ROOT_DIR/scripts/backup_db.sh" "$ROOT_DIR/scripts/verify_backup_restore.sh" "$ROOT_DIR/scripts/restic_backup.py" "$RELROOT/releases/good/scripts/"
chmod +x "$RELROOT/releases/good/scripts/backup_db.sh" "$RELROOT/releases/good/scripts/verify_backup_restore.sh"
printf 'old\n' >"$RELROOT/releases/old/version"
printf 'good\n' >"$RELROOT/releases/good/version"
printf 'bad\n' >"$RELROOT/releases/bad/version"
ln -s "$RELROOT/releases/old" "$RELROOT/current"
printf 'false\n' >"$TMP/gate"
printf '#!/usr/bin/env bash\nset -e\nif [[ "$1" == "show" ]]; then printf "%%s\\n" "${BILI_TEST_WORKING_DIR:-}"; exit 0; fi\nprintf "%%s\\n" "$*" >>"${BILI_TEST_SYSTEMCTL_LOG:?}"\n[[ "$1" != "is-active" ]] || exit 0\n' >"$BIN/systemctl"
chmod +x "$BIN/systemctl"

common_env=(env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_BACKUP_ROOT="$RELROOT/shared/data/backups" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true BILI_RELEASE_BACKUP_COMMAND="echo backup >> '$TMP/order.log'")
run_remote() { "${common_env[@]}" bash "$ROOT_DIR/scripts/release_remote.sh" "$@"; }
expect() { local message="$1"; shift; if "$@"; then echo "✅ ${message}"; else echo "❌ ${message}（命令：$*）" >&2; exit 1; fi; }

echo '[1/4] 成功发布：独立构建后原子切 current，并关闭维护闸门'
run_remote activate --release-dir "$RELROOT/releases/good"
expect 'current 指向新 release' test "$(readlink "$RELROOT/current")" = "$RELROOT/releases/good"
expect '发布结束后维护闸门关闭' grep -qx false "$TMP/gate"
expect 'web 与 worker 都重启' grep -q 'restart bili-learning-hub.service bili-worker.service' "$TMP/systemctl.log"
expect '切换前已创建恢复集' grep -qx backup "$TMP/order.log"

echo '[2/4] 构建失败：旧 release 保持可用、维护闸门关闭'
set +e
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=false BILI_RELEASE_VALIDATE_COMMAND=true bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/bad"
rc=$?
set -e
expect '构建失败返回非零' test "$rc" -ne 0
expect '构建失败仍指向上一 release' test "$(readlink "$RELROOT/current")" = "$RELROOT/releases/good"
expect '构建失败后维护闸门关闭' grep -qx false "$TMP/gate"

echo '[3/4] 显式回滚：current 回到指定旧 release，web/worker 同步重启'
run_remote rollback --release-dir "$RELROOT/releases/old"
expect '回滚后的 current 正确' test "$(readlink "$RELROOT/current")" = "$RELROOT/releases/old"
expect '回滚结束后维护闸门关闭' grep -qx false "$TMP/gate"

echo '[3b] 生产式回滚：只从 0600 秘密文件读取 token（无预先 export）'
printf 'BILI_MAINTENANCE_TOKEN=only-in-file\n' >"$TMP/release.env"; chmod 600 "$TMP/release.env"
printf '#!/usr/bin/env bash\n[[ "${1:-}" == -n ]] && shift\nexec "$@"\n' >"$BIN/sudo"; chmod +x "$BIN/sudo"
printf 'false\n' >"$TMP/curl-gate"
printf '#!/usr/bin/env bash\nstate="${BILI_TEST_CURL_STATE:?}"; attempts="${state}.attempts"\nif [[ "$*" == *"-X POST"* ]]; then case "$*" in *"\\\"enabled\\\":true"*) echo true >"$state";; *"\\\"enabled\\\":false"*) n=$(( $(cat "$attempts" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$attempts"; if (( n <= ${BILI_TEST_CLOSE_FAILS:-0} )); then exit 7; fi; echo false >"$state";; esac; exit 0; fi\nenabled="$(cat "$state")"; printf "{\\"enabled\\":%%s,\\"active_write_jobs\\":0}\\n" "$enabled"\n' >"$BIN/curl"; chmod +x "$BIN/curl"
env -u BILI_MAINTENANCE_TOKEN PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_ENV_FILE="$TMP/release.env" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_BACKUP_COMMAND=true BILI_TEST_CURL_STATE="$TMP/curl-gate" BILI_TEST_CLOSE_FAILS=2 BILI_RELEASE_READY_WAIT_SECONDS=6 BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" bash "$ROOT_DIR/scripts/release_remote.sh" rollback --release-dir "$RELROOT/releases/old"
expect '回滚仅靠秘密文件仍完成' test "$(readlink "$RELROOT/current")" = "$RELROOT/releases/old"
expect '关闭闸门前两次失败、第三次成功' test "$(cat "$TMP/curl-gate.attempts")" = 3
echo '[3c] 永久关闭失败：发布必须非零，不得假报成功'
printf 'false\n' >"$TMP/curl-gate"; rm -f "$TMP/curl-gate.attempts"
set +e
env -u BILI_MAINTENANCE_TOKEN PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_ENV_FILE="$TMP/release.env" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_BACKUP_COMMAND=true BILI_TEST_CURL_STATE="$TMP/curl-gate" BILI_TEST_CLOSE_FAILS=999 BILI_RELEASE_READY_WAIT_SECONDS=0 BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" bash "$ROOT_DIR/scripts/release_remote.sh" rollback --release-dir "$RELROOT/releases/old"
rc=$?
set -e
expect '关闭闸门永久失败返回非零' test "$rc" -ne 0

echo '[4/4] dry-run 不调用 SSH（release_deploy）且不改变本地状态'
before="$(readlink "$RELROOT/current")"
env BILI_VPS_HOST=invalid.example BILI_RELEASE_ROOT="$RELROOT" bash "$ROOT_DIR/scripts/release_deploy.sh" --dry-run --release-id dryrun-test >"$TMP/dryrun.out"
expect 'dry-run 不改变 current' test "$(readlink "$RELROOT/current")" = "$before"
rm -f "$RELROOT/releases/old/scripts/release_remote.sh" 2>/dev/null || true
env BILI_VPS_HOST=invalid.example BILI_RELEASE_ROOT="$RELROOT" bash "$ROOT_DIR/scripts/release_deploy.sh" --dry-run --rollback old >"$TMP/rollback-dryrun.out"
expect '目标旧 release 缺脚本仍由 current 编排回滚' grep -q "current/scripts/release_remote.sh.*releases/old" "$TMP/rollback-dryrun.out"

echo '[5/5] 生产模式缺维护令牌：不切换 current'
set +e
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/good"
rc=$?
set -e
expect '缺少令牌返回非零' test "$rc" -ne 0
expect '缺少令牌不切换 current' test "$(readlink "$RELROOT/current")" = "$before"

echo '[6/6] 活跃任务超时：不强杀、不切换、自动关闭维护闸门'
printf '1\n' >"$TMP/active"
set +e
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_LOCAL_ACTIVE_FILE="$TMP/active" BILI_RELEASE_WAIT_SECONDS=0 BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/good"
rc=$?
set -e
expect '活跃任务超时返回非零' test "$rc" -ne 0
expect '活跃任务超时不切换 current' test "$(readlink "$RELROOT/current")" = "$before"
expect '活跃任务超时关闭维护闸门' grep -qx false "$TMP/gate"

echo '[7/7] 恢复集失败：不切换、关闭维护闸门'
set +e
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true BILI_RELEASE_BACKUP_COMMAND=false bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/good"
rc=$?
set -e
expect '恢复集失败返回非零' test "$rc" -ne 0
expect '恢复集失败不切换 current' test "$(readlink "$RELROOT/current")" = "$before"
expect '恢复集失败关闭维护闸门' grep -qx false "$TMP/gate"

echo '[8/8] 默认持久运行时：release 软链 + 实际 backup_db CLI 恢复集'
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_BACKUP_ROOT="$RELROOT/shared/data/backups" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_PYTHON="$RELROOT/shared/.venv/bin/python" BILI_TEST_WORKING_DIR="$RELROOT/current/server" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/good"
expect 'release data 是持久目录软链' test "$(readlink "$RELROOT/releases/good/data")" = "$RELROOT/shared/data"
expect 'release config 是持久目录软链' test "$(readlink "$RELROOT/releases/good/config")" = "$RELROOT/shared/config"
expect '默认恢复集有完整标记' find "$RELROOT/shared/data/backups" -name .complete.json -type f -print -quit
expect '默认恢复集不改变持久数据' test "$(python3 - "$RELROOT/shared/data/app.db" <<'PY'
import sqlite3,sys
print(sqlite3.connect(sys.argv[1]).execute('SELECT value FROM acceptance_probe').fetchone()[0])
PY
)" = persistent
expect 'dry-run 输出明确步骤' grep -q '\[dry-run\]' "$TMP/dryrun.out"

echo '[9/9] 代码归档失败：闸门前取消发布，不切换或重启'
before_archive="$(readlink "$RELROOT/current")"
restart_before="$(wc -l <"$TMP/systemctl.log")"
set +e
env PATH="$BIN:$PATH" BILI_RELEASE_ROOT="$RELROOT" BILI_RELEASE_LOCAL_GATE_FILE="$TMP/gate" BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK=1 BILI_RELEASE_PYTHON="$(command -v python3)" BILI_TEST_SYSTEMCTL_LOG="$TMP/systemctl.log" BILI_RELEASE_BUILD_COMMAND=true BILI_RELEASE_VALIDATE_COMMAND=true BILI_RELEASE_CODE_ARCHIVE_COMMAND=false bash "$ROOT_DIR/scripts/release_remote.sh" activate --release-dir "$RELROOT/releases/good"
rc=$?
set -e
expect '代码档案失败返回非零' test "$rc" -ne 0
expect '代码档案失败保持current' test "$(readlink "$RELROOT/current")" = "$before_archive"
expect '代码档案失败没有重启' test "$(wc -l <"$TMP/systemctl.log")" = "$restart_before"
expect '代码档案失败保持闸门关闭' grep -qx false "$TMP/gate"
echo 'EA-19 release isolation acceptance PASS'
