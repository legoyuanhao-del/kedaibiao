#!/usr/bin/env bash
# EA-19 首发迁移：legacy 没有 maintenance API，最后阶段才短暂停机。
set -euo pipefail
usage(){ cat <<'EOF'
用法：bootstrap_release.sh --release-dir <绝对目录> [--dry-run]
首发专用；先在线构建，确认 jobs 清零后才停 web/worker。没有 --force。
须由 A 从 systemctl cat 的只读结果提供 BILI_BOOTSTRAP_WEB_EXECSTART。
EOF
}
DRY=0; NEW=""
while (( $# )); do case "$1" in --release-dir) NEW="${2:-}"; shift 2;; --dry-run) DRY=1; shift;; -h|--help) usage; exit 0;; *) echo "未知参数：$1" >&2; exit 2;; esac; done
[[ "$NEW" = /* && -d "$NEW" ]] || { echo '必须提供存在的绝对 --release-dir' >&2; exit 2; }
ROOT="${BILI_RELEASE_ROOT:-/home/ubuntu/bili-learning-hub-releases}"; OLD="${BILI_LEGACY_DIR:-/home/ubuntu/bili-learning-hub}"
WEB="${BILI_WEB_SERVICE:-bili-learning-hub.service}"; WORKER="${BILI_WORKER_SERVICE:-bili-worker.service}"
ENV_FILE="${BILI_RELEASE_ENV_FILE:-/etc/bili-learning-hub/release.env}"; BACKUPS="${BILI_BACKUP_ROOT:-/var/backups/bili-learning-hub}"
SYSD="${BILI_SYSTEMD_DIR:-/etc/systemd/system}"; SYS="${BILI_SYSTEMCTL_BIN:-systemctl}"; CURL="${BILI_CURL_BIN:-curl}"; LOCAL="${BILI_BOOTSTRAP_LOCAL:-0}"
WEB_EXEC="${BILI_BOOTSTRAP_WEB_EXECSTART:-}"; HEALTH="${BILI_HEALTH_URL:-http://127.0.0.1:18765/api/health}"
CURRENT="$ROOT/current"; SHARED="$ROOT/shared"; SNAP="$ROOT/bootstrap-unit-backup"
WEB_STEM="${WEB%.service}"; WORKER_STEM="${WORKER%.service}"
run(){ if ((DRY)); then printf '[dry-run] '; printf '%q ' "$@"; echo; else "$@"; fi; }
root(){ if ((DRY)); then printf '[dry-run sudo] '; printf '%q ' "$@"; echo; elif [[ "$LOCAL" == 1 ]]; then "$@"; else sudo -n "$@"; fi; }
sys(){ root "$SYS" "$@"; }
link(){ run ln -s "$1" "$2.next"; run python3 -c 'import os,sys;os.replace(sys.argv[1],sys.argv[2])' "$2.next" "$2"; }
stopped=0; switched=0
restore(){ local rc=$?; ((rc==0)) && return; if ((stopped)); then
  echo '首发失败：恢复旧 unit/drop-in 和 legacy 服务。' >&2; sys stop "$WEB" "$WORKER" || true
  if [[ -d "$SNAP" ]]; then root rm -rf "$SYSD/$WEB" "$SYSD/$WORKER" "$SYSD/${WEB_STEM}.service.d" "$SYSD/${WORKER_STEM}.service.d" || true; root cp -a "$SNAP/." "$SYSD/" || true; fi
  ((switched)) && link "$OLD" "$CURRENT" || true; sys daemon-reload || true; sys start "$WEB" "$WORKER" || true
 fi; exit "$rc"; }
trap restore EXIT
[[ -d "$OLD/data" && -d "$OLD/config" && -x "$OLD/.venv/bin/python" ]] || { echo 'legacy data/config/.venv 不完整' >&2; exit 1; }
[[ -n "$WEB_EXEC" ]] || { echo '缺 BILI_BOOTSTRAP_WEB_EXECSTART（必须来自只读探测）' >&2; exit 1; }
[[ -f "$ENV_FILE" && -r "$ENV_FILE" ]] || { echo "秘密文件缺失或当前发布用户不可读：$ENV_FILE" >&2; exit 1; }
perm="$(stat -c %a "$ENV_FILE" 2>/dev/null || stat -f %Lp "$ENV_FILE")"; [[ "$perm" == 600 ]] || { echo '秘密文件必须0600' >&2; exit 1; }
# 保留旧 unit 的 host/port/workers 参数，只替换 ExecStart 的解释器前缀。
# 不能用 ${var//a/b}：a/b 都含 /，Bash 会把它们误当作替换语法分隔符。
legacy_uvicorn="$OLD/.venv/bin/uvicorn"; shared_uvicorn="$SHARED/.venv/bin/uvicorn"
legacy_python="$OLD/.venv/bin/python"; shared_python="$SHARED/.venv/bin/python"
if [[ "$WEB_EXEC" == "$legacy_uvicorn"* ]]; then
  WEB_EXEC="${shared_uvicorn}${WEB_EXEC#"$legacy_uvicorn"}"
elif [[ "$WEB_EXEC" == "$legacy_python"* ]]; then
  WEB_EXEC="${shared_python}${WEB_EXEC#"$legacy_python"}"
fi
[[ "$WEB_EXEC" != *"$OLD/.venv"* ]] || { echo 'Web ExecStart 仍绑定 legacy venv，拒绝首发' >&2; exit 1; }
for x in data config .venv; do [[ ! -e "$NEW/$x" ]] || { echo "新 release 不得自带 $x" >&2; exit 1; }; done
# 在线阶段：构建/编译失败即零停机。
run python3 "$NEW/scripts/shared_build.py" build --release-dir "$NEW" --assets-root "${BILI_BUILD_ASSETS_ROOT:-$SHARED/build-assets}"; run "$OLD/.venv/bin/python" -m compileall "$NEW/server/app" >/dev/null
run bash "$NEW/scripts/manage_release_assets.sh" archive-release --release-dir "$NEW" --archive-root "${BILI_CODE_ARCHIVE_ROOT:-/var/backups/bili-learning-hub-code}" --name "$(basename "$NEW")"
run mkdir -p "$ROOT/releases" "$SHARED"
for x in data config .venv; do [[ -e "$SHARED/$x" ]] || run ln -s "$OLD/$x" "$SHARED/$x"; run ln -s "$SHARED/$x" "$NEW/$x"; done
((DRY)) && { trap - EXIT; echo 'dry-run 完成：未停服务、未更改系统配置。'; exit 0; }
"$OLD/.venv/bin/python" - "$OLD/data/app.db" <<'PY'
import sqlite3,sys
with sqlite3.connect(sys.argv[1]) as db: n=db.execute("select count(*) from jobs where status in ('queued','running')").fetchone()[0]
raise SystemExit(0 if n == 0 else 1)
PY
[[ -d "$BACKUPS" && -w "$BACKUPS" ]] || { echo "备份目录不可写：$BACKUPS" >&2; exit 1; }
root mkdir -p "$SNAP"
for p in "$SYSD/$WEB" "$SYSD/$WORKER" "$SYSD/${WEB_STEM}.service.d" "$SYSD/${WORKER_STEM}.service.d"; do [[ -e "$p" ]] && root cp -a "$p" "$SNAP/"; done
# 在 stop 之前就设恢复标志：第一个 stop 部分成功、第二个失败也必须拉回旧服务。
stopped=1; sys stop "$WEB" "$WORKER"
out="$(BILI_BACKUP_ROOT="$BACKUPS" bash "$NEW/scripts/backup_db.sh" --kind release --source-dir "$OLD/data" --config-dir "$OLD/config" --backup-root "$BACKUPS")"; setdir="$(printf '%s\n' "$out" | sed -n 's/^.*成功：//p' | tail -n 1)"; [[ -n "$setdir" && -f "$setdir/.complete.json" ]] || { echo '停机备份没有完成标记' >&2; exit 1; }
root cp "$NEW/deploy/systemd/bili-worker.service" "$SYSD/$WORKER"; root mkdir -p "$SYSD/${WEB_STEM}.service.d"
tmp="$(mktemp)"; cat >"$tmp" <<EOF
[Service]
WorkingDirectory=$CURRENT/server
EnvironmentFile=$ENV_FILE
ExecStart=
ExecStart=$WEB_EXEC
EOF
root install -m 0644 "$tmp" "$SYSD/${WEB_STEM}.service.d/zz-release-path.conf"; rm -f "$tmp"
link "$NEW" "$CURRENT"; switched=1; sys daemon-reload; sys start "$WEB" "$WORKER"; sys is-active --quiet "$WEB"; sys is-active --quiet "$WORKER"
for unit in "$WEB" "$WORKER"; do
  wd="$(sys show "$unit" -p WorkingDirectory --value)"
  [[ "$wd" == "$CURRENT/server" ]] || { echo "$unit 未从 current/server 启动：$wd" >&2; exit 1; }
done
effective_exec="$(sys show "$WEB" -p ExecStart --value)"
[[ "$effective_exec" == *"$SHARED/.venv/bin/uvicorn"* || "$effective_exec" == *"$SHARED/.venv/bin/python"* ]] || {
  echo "Web 有效 ExecStart 未使用 shared venv：$effective_exec" >&2; exit 1; }
wait_http(){ local label="$1" seconds deadline; shift; seconds="${BILI_BOOTSTRAP_HEALTH_WAIT_SECONDS:-45}"; [[ "$seconds" =~ ^[0-9]+$ ]] || return 2; deadline=$(( $(date +%s) + seconds )); while ! "$@" >/dev/null 2>&1; do (( $(date +%s) >= deadline )) && { echo "$label 在 ${seconds}s 内未就绪" >&2; return 1; }; sleep 2; done; }
wait_http health "$CURL" -fsS --max-time 10 "$HEALTH"; set -a; . "$ENV_FILE"; set +a; [[ -n "${BILI_MAINTENANCE_TOKEN:-}" ]] || exit 1
wait_http maintenance "$CURL" -fsS --max-time 10 -H "X-Maintenance-Token: ${BILI_MAINTENANCE_TOKEN}" "${BILI_MAINTENANCE_URL:-http://127.0.0.1:18765/api/admin/maintenance}"
trap - EXIT; echo "bootstrap 成功：${CURRENT} -> ${NEW}；恢复集：${setdir}"
