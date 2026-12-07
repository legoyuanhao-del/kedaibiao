#!/usr/bin/env bash
# EA-19：在目标主机执行的 release 构建、维护等待、原子切换及回滚。
# 不接受 --force；绑定与服务恢复得到确认后才关闭维护闸门。
set -euo pipefail

usage() {
  cat <<'EOF'
用法：release_remote.sh activate --release-dir <绝对路径> [--dry-run]
      release_remote.sh rollback --release-dir <已存在 release> [--dry-run]

环境变量（生产由 A 在受保护 systemd/终端环境提供）：
  BILI_RELEASE_ROOT              release 根目录，默认 current 的父目录
  BILI_WEB_SERVICE               默认 bili-learning-hub.service
  BILI_WORKER_SERVICE            默认 bili-worker.service
  BILI_MAINTENANCE_URL           维护闸门 API，默认 http://127.0.0.1:18765/api/admin/maintenance
  BILI_RELEASE_ENV_FILE          生产秘密唯一来源，默认 /etc/bili-learning-hub/release.env（0600）
  BILI_RELEASE_WAIT_SECONDS      等待活跃写任务秒数，默认 1800
  BILI_RELEASE_BACKUP_COMMAND    覆盖恢复集命令（仅隔离演练/受控运维）
  BILI_BACKUP_ROOT               恢复集目标目录，交给长期受控备份链；生产应为独立备份盘
  BILI_LONGTERM_ENTRY           长期受控入口，默认 /home/ubuntu/bili-learning-hub/scripts/manage_backup.sh
  BILI_LONGTERM_CONFIG          长期受控配置，默认 /etc/bili-learning-hub/longterm-backup.json
  BILI_RELEASE_PYTHON            release 共用虚拟环境 Python，默认 <root>/shared/.venv/bin/python
  BILI_PERSISTENT_DATA_DIR       release 外持久 data，默认 <root>/shared/data
  BILI_PERSISTENT_CONFIG_DIR     release 外持久非密钥 config，默认 <root>/shared/config
  BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK
                                仅隔离演练跳过服务是否指向 current 的校验
  BILI_RELEASE_LOCAL_GATE_FILE   仅隔离演练：本地 gate 状态文件，不能在生产设置
  BILI_RELEASE_LOCAL_ACTIVE_FILE 仅隔离演练：写入活跃任务数，不能在生产设置
  BILI_CODE_ARCHIVE_ROOT          独立pinned代码恢复点引用根，默认 /var/backups/bili-learning-hub-code
  BILI_BUILD_ASSETS_ROOT          按依赖及环境身份共享的构建资产，默认 <root>/shared/build-assets
  BILI_RELEASE_BUILD_COMMAND / BILI_RELEASE_VALIDATE_COMMAND
                                仅隔离演练可覆盖构建/校验命令
EOF
}

MODE="${1:-}"; shift || true
RELEASE_DIR=""; DRY_RUN=0; PROTECTION_REQUEST=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --protection-request) PROTECTION_REQUEST="${2:-}"; shift 2 ;;
    --release-dir) RELEASE_DIR="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done
[[ "$MODE" == activate || "$MODE" == rollback ]] || { usage >&2; exit 2; }
[[ -n "$RELEASE_DIR" && "$RELEASE_DIR" = /* && -d "$RELEASE_DIR" ]] || { echo "release 目录不存在或不是绝对路径" >&2; exit 2; }

RELEASE_ROOT="${BILI_RELEASE_ROOT:-$(dirname "$(readlink -f "$RELEASE_DIR")")/..}"
RELEASE_ROOT="$(readlink -f "$RELEASE_ROOT")"
RELEASE_DIR="$(readlink -f "$RELEASE_DIR")"
case "$RELEASE_DIR" in "$RELEASE_ROOT"/releases/*) ;; *) echo "release 必须位于 $RELEASE_ROOT/releases/ 下" >&2; exit 2;; esac
[[ "$PROTECTION_REQUEST" =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo INVALID_PROTECTION_REQUEST >&2; exit 2; }
CURRENT="$RELEASE_ROOT/current"
WEB_SERVICE="${BILI_WEB_SERVICE:-bili-learning-hub.service}"
WORKER_SERVICE="${BILI_WORKER_SERVICE:-bili-worker.service}"
RELEASE_PYTHON="${BILI_RELEASE_PYTHON:-$RELEASE_ROOT/shared/.venv/bin/python}"
PERSISTENT_DATA_DIR="${BILI_PERSISTENT_DATA_DIR:-$RELEASE_ROOT/shared/data}"
PERSISTENT_CONFIG_DIR="${BILI_PERSISTENT_CONFIG_DIR:-$RELEASE_ROOT/shared/config}"
BACKUP_ROOT="${BILI_BACKUP_ROOT:-/var/backups/bili-learning-hub}"
CODE_ARCHIVE_ROOT="${BILI_CODE_ARCHIVE_ROOT:-/var/backups/bili-learning-hub-code}"
ENV_FILE="${BILI_RELEASE_ENV_FILE:-/etc/bili-learning-hub/release.env}"
WAIT_SECONDS="${BILI_RELEASE_WAIT_SECONDS:-1800}"
READY_WAIT_SECONDS="${BILI_RELEASE_READY_WAIT_SECONDS:-60}"
[[ "$WAIT_SECONDS" =~ ^[0-9]+$ ]] || { echo "BILI_RELEASE_WAIT_SECONDS 必须是非负整数" >&2; exit 2; }
[[ "$READY_WAIT_SECONDS" =~ ^[0-9]+$ ]] || { echo "BILI_RELEASE_READY_WAIT_SECONDS 必须是非负整数" >&2; exit 2; }

old_target=""
if [[ -L "$CURRENT" ]]; then old_target="$(readlink -f "$CURRENT")"; fi
switched=0
binding_started=0
recovery_in_progress=0
gate_open=0

run() { if (( DRY_RUN )); then printf '[dry-run] '; printf '%q ' "$@"; printf '\n'; else "$@"; fi; }
systemctl_run() { if [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]]; then systemctl "$@"; else sudo -n systemctl "$@"; fi; }
file_mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
load_release_env() {
  [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]] && return 0
  [[ -f "$ENV_FILE" && "$(file_mode "$ENV_FILE")" == 600 ]] || { echo "发布秘密文件缺失或非 0600：$ENV_FILE" >&2; return 1; }
  set -a; . "$ENV_FILE"; set +a
  [[ -n "${BILI_MAINTENANCE_TOKEN:-}" ]] || { echo '发布秘密中缺少维护令牌。' >&2; return 1; }
}

# mv -T 在常见 Linux VPS 上可用，但 macOS 没有该选项，导致本地隔离演练与生产
# 走不同代码。os.replace 是同一文件系统内的 rename(2)，可原子替换 current 链接。
swap_current() {
  local target="$1"
  (( DRY_RUN )) && { echo "[dry-run] 原子替换 $CURRENT -> $target"; return 0; }
  ln -s "$target" "$CURRENT.next"
  python3 -c 'import os,sys; os.replace(sys.argv[1], sys.argv[2])' "$CURRENT.next" "$CURRENT"
}

gate_set() {
  local enabled="$1" reason="$2"
  if [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]]; then
    (( DRY_RUN )) || printf '%s\n' "$enabled" >"$BILI_RELEASE_LOCAL_GATE_FILE"
    return 0
  fi
  local url="${BILI_MAINTENANCE_URL:-http://127.0.0.1:18765/api/admin/maintenance}"
  [[ -n "${BILI_MAINTENANCE_TOKEN:-}" ]] || { echo '维护闸门令牌缺失，安全拒绝发布。' >&2; return 1; }
  local args=(-fsS --max-time 10 -X POST "$url" -H 'Content-Type: application/json' -H "X-Maintenance-Token: ${BILI_MAINTENANCE_TOKEN}" --data "{\"enabled\":$enabled,\"reason\":\"$reason\"}")
  run curl "${args[@]}" >/dev/null
}

active_writes() {
  # dry-run 的契约是零远端/零网络副作用；把它当作“已无活跃任务”的展示路径即可。
  if (( DRY_RUN )); then printf '0\n'; return 0; fi
  if [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]]; then
    if [[ -n "${BILI_RELEASE_LOCAL_ACTIVE_FILE:-}" ]]; then cat "$BILI_RELEASE_LOCAL_ACTIVE_FILE"; else printf '0\n'; fi
    return 0
  fi
  local url="${BILI_MAINTENANCE_URL:-http://127.0.0.1:18765/api/admin/maintenance}"
  [[ -n "${BILI_MAINTENANCE_TOKEN:-}" ]] || { echo '维护闸门令牌缺失，安全拒绝发布。' >&2; return 1; }
  local args=(-fsS --max-time 10 "$url" -H "X-Maintenance-Token: ${BILI_MAINTENANCE_TOKEN}")
  local body
  body="$(curl "${args[@]}")" || return 1
  python3 -c 'import json,sys; x=json.load(sys.stdin); n=x.get("active_write_jobs"); assert isinstance(n,int) and n >= 0; print(n)' <<<"$body"
}

maintenance_enabled_is() {
  local wanted="$1"
  [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]] && [[ "$(cat "$BILI_RELEASE_LOCAL_GATE_FILE" 2>/dev/null || true)" == "$wanted" ]] && return 0
  local url="${BILI_MAINTENANCE_URL:-http://127.0.0.1:18765/api/admin/maintenance}" body
  body="$(curl -fsS --max-time 10 "$url" -H "X-Maintenance-Token: ${BILI_MAINTENANCE_TOKEN:?}")" || return 1
  python3 -c 'import json,sys; x=json.load(sys.stdin); raise SystemExit(0 if x.get("enabled") == (sys.argv[1] == "true") else 1)' "$wanted" <<<"$body"
}

wait_for_ready() {
  [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]] && return 0
  local deadline=$(( $(date +%s) + READY_WAIT_SECONDS )) health="${BILI_RELEASE_HEALTH_URL:-http://127.0.0.1:18765/api/health}"
  while ! curl -fsS --max-time 10 "$health" >/dev/null 2>&1 || ! maintenance_enabled_is true; do
    (( $(date +%s) >= deadline )) && { echo "服务或维护接口在 ${READY_WAIT_SECONDS}s 内未就绪，发布取消。" >&2; return 1; }
    sleep 2
  done
}

close_gate() {
  (( gate_open )) || return 0
  local deadline=$(( $(date +%s) + READY_WAIT_SECONDS ))
  while true; do
    if gate_set false "release-finish" && maintenance_enabled_is false; then gate_open=0; return 0; fi
    if (( $(date +%s) >= deadline )); then
      echo '⛔ 维护闸门未确认关闭：发布按失败处理，绝不能宣称成功。请在服务已就绪后用受保护 release.env 的 token 调用 POST /api/admin/maintenance {"enabled":false,"reason":"emergency-close"}，再 GET 确认 enabled=false。' >&2
      return 1
    fi
    sleep 2
  done
}

protection_v2_action() {
  run /usr/bin/python3 -I -S -B /usr/local/libexec/bili-release-channel/release_protection.py "$PROTECTION_REQUEST" "$MODE" "$1"
}
create_recovery_set() { protection_v2_action prepare; }
binding_action() { protection_v2_action "$1"; }

ensure_runtime_link() {
  local name="$1" target="$2" path
  path="$RELEASE_DIR/$name"
  [[ -d "$target" ]] || { echo "持久 $name 目录不存在：$target" >&2; return 1; }
  if [[ -L "$path" ]]; then
    [[ "$(readlink -f "$path")" == "$(readlink -f "$target")" ]] || {
      echo "release 内 $name 链接没有指向约定持久目录，拒绝发布。" >&2; return 1; }
  elif [[ -e "$path" ]]; then
    echo "release 内发现实体 $name 目录，拒绝发布以免覆盖持久数据。" >&2; return 1
  else
    (( DRY_RUN )) || ln -s "$target" "$path"
  fi
}

check_units_release_aware() {
  [[ "${BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK:-0}" == 1 ]] && return 0
  local unit wd expected="$RELEASE_ROOT/current/server"
  for unit in "$WEB_SERVICE" "$WORKER_SERVICE"; do
    wd="$(systemctl_run show "$unit" -p WorkingDirectory --value)" || {
      echo "无法读取 $unit 的 WorkingDirectory，拒绝切换。" >&2; return 1; }
    if [[ "$wd" != "$expected" ]]; then
      echo "$unit 尚未迁移到 release current 路径（当前：${wd:-空}；要求：$expected），拒绝切换。" >&2
      echo '请先按 deploy/systemd/ 的 EA-19 模板更新单元并 daemon-reload；不能在旧硬编码目录上假装原子发布。' >&2
      return 1
    fi
  done
}

preflight() {
  load_release_env
  # 隔离演练使用临时目录/假 systemd，不把生产权限与磁盘阈值混为一谈。
  [[ -n "${BILI_RELEASE_LOCAL_GATE_FILE:-}" ]] && return 0
  [[ -d "$PERSISTENT_DATA_DIR" && -d "$PERSISTENT_CONFIG_DIR" && -x "$RELEASE_PYTHON" ]] || { echo 'shared data/config/python 不完整。' >&2; return 1; }
  [[ -d /var/backups/bili-db-pre-release-v2 ]] || return 1
  command -v npm >/dev/null || { echo '缺少 npm。' >&2; return 1; }
  local p; for p in "$RELEASE_ROOT" "$PERSISTENT_DATA_DIR" /var/backups/bili-db-pre-release-v2; do df -Pk "$p" | awk 'NR==2{exit !($4>=2097152)}' || { echo "磁盘余量不足 2GiB：$p" >&2; return 1; }; done
}

rollback_after_failure() {
  local rc="$1"
  if (( recovery_in_progress )); then
    echo '恢复集创建未确认完成，保留维护与事务现场，等待核查。' >&2
    trap - EXIT
    exit "$rc"
  fi
  if (( binding_started )); then
    if [[ -z "$old_target" || ! -d "$old_target" ]]; then
      echo '上一版本目标无法确认，保留维护与事务现场。' >&2
      trap - EXIT
      exit "$rc"
    fi
    echo "发布失败，回滚到上一 release：$old_target" >&2
    if (( ! DRY_RUN )); then
      if ! binding_action rollback; then
        echo "版本绑定回退未确认，保留维护与现场，停止自动操作。" >&2
        trap - EXIT
        exit "$rc"
      fi
      if ! systemctl_run restart "$WEB_SERVICE" "$WORKER_SERVICE" ||
         ! systemctl_run is-active --quiet "$WEB_SERVICE" ||
         ! systemctl_run is-active --quiet "$WORKER_SERVICE" ||
         ! wait_for_ready; then
        echo '回退后的服务就绪未确认，保留维护与事务现场。' >&2
        trap - EXIT
        exit "$rc"
      fi
    fi
  fi
  close_gate
  exit "$rc"
}
trap 'rc=$?; [[ $rc -eq 0 ]] || rollback_after_failure "$rc"' EXIT

if [[ "$MODE" == rollback ]]; then
  # 回滚同样要调用维护 API；远端非交互 shell 不会自动继承 A 本地的 token。
  # 不跑 npm/构建类 activate preflight，但秘密与 current 单元路径必须 fail-closed。
  load_release_env
  check_units_release_aware
fi

if [[ "$MODE" == activate ]]; then
  preflight
  check_units_release_aware
  [[ -x "$RELEASE_PYTHON" ]] || { echo "release 共用 Python 不可执行：$RELEASE_PYTHON" >&2; exit 1; }
  # data/config/.venv 都在 release 外：新代码只读它们；release/rollback 绝不 rsync 或覆盖它们。
  # M4: fixed, pinned verifier runs before any maintenance gate or runtime linking.
  run /usr/bin/python3 -I -S -B /usr/local/libexec/bili-release-channel/verify_static_migration.py --data /home/ubuntu/bili-learning-hub/data/motion/static
  ensure_runtime_link data "$PERSISTENT_DATA_DIR"
  ensure_runtime_link config "$PERSISTENT_CONFIG_DIR"
  echo "准备独立 release：$RELEASE_DIR"
  if [[ -n "${BILI_RELEASE_BUILD_COMMAND:-}" ]]; then
    run bash -lc "cd '$RELEASE_DIR' && $BILI_RELEASE_BUILD_COMMAND"
  elif [[ -f "$RELEASE_DIR/web/dist/release-build.json" ]]; then
    run "$RELEASE_PYTHON" "$RELEASE_DIR/scripts/release_assets.py" inspect --release-dir "$RELEASE_DIR"
  else
    run python3 "$RELEASE_DIR/scripts/shared_build.py" build \
      --release-dir "$RELEASE_DIR" \
      --assets-root "${BILI_BUILD_ASSETS_ROOT:-$RELEASE_ROOT/shared/build-assets}"
  fi
  if [[ -n "${BILI_RELEASE_VALIDATE_COMMAND:-}" ]]; then
    run bash -lc "cd '$RELEASE_DIR' && $BILI_RELEASE_VALIDATE_COMMAND"
  else
    run "$RELEASE_PYTHON" -m compileall "$RELEASE_DIR/server/app"
  fi
fi

echo '开启维护闸门，拒绝新的写/分析任务；公开读取继续由 API 提供。'
gate_set true "release-$(basename "$RELEASE_DIR")"
gate_open=1

deadline=$(( $(date +%s) + WAIT_SECONDS ))
while true; do
  active="$(active_writes)" || { echo '无法读取维护闸门活跃写任务数，安全退出。' >&2; exit 1; }
  [[ "$active" =~ ^[0-9]+$ ]] || { echo "维护闸门返回非法 active_write_jobs：$active" >&2; exit 1; }
  if (( active == 0 )); then break; fi
  if (( $(date +%s) >= deadline )); then
    echo "等待 $active 个活跃任务自然结束超时；没有强杀，发布取消。" >&2
    exit 1
  fi
  echo "仍有 $active 个活跃写任务，等待自然完成…" >&2
  sleep 5
done

echo '活跃写任务已清零；创建发布前 SQLite 安全快照。'
recovery_in_progress=1
create_recovery_set
binding_started=1
recovery_in_progress=0

echo "原子切换 current -> $RELEASE_DIR"
binding_action activate
switched=1
echo '重启 web 与 worker，使二者同时从新的 current 路径加载。'
run systemctl_run restart "$WEB_SERVICE" "$WORKER_SERVICE"
if (( ! DRY_RUN )); then
  systemctl_run is-active --quiet "$WEB_SERVICE"
  systemctl_run is-active --quiet "$WORKER_SERVICE"
fi
wait_for_ready
binding_action commit
binding_started=0
close_gate
trap - EXIT
echo "发布成功：$(readlink -f "$CURRENT")"
