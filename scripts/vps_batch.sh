#!/usr/bin/env bash
# 18C / E10-A：VPS 批次分析的**唯一受控启动入口**。
#
#   scripts/vps_batch.sh start <name> (--file <bvids.txt> | --bvids BV..,BV..) [开关…]
#   scripts/vps_batch.sh status [name]     # 看状态/报告摘要
#   scripts/vps_batch.sh log <name>        # tail 固定日志
#   scripts/vps_batch.sh stop <name>       # 中止（state 已落盘，同名 start 即续跑）
#   scripts/vps_batch.sh active            # 机器可读：活跃批次名逐行输出；有=exit 0，无=exit 1
#
# 铁律：
# - 令牌只从受保护 systemd 配置（drop-in 符号链接）进子进程环境；本脚本永不打印/落盘/传递令牌本体。
# - 缺令牌/缺配置 → 在零 HTTP 调用前 exit 4「批次未启动」，绝不伪装 completed。
# - 参数白名单化；批次名合法化；同名活跃批次拒绝重复启动。
# - ⚠️ 本入口不解决"Web 服务重启杀掉在跑 job"——那是 E10-B（独立 worker）。
#   systemctl restart bili-learning-hub 或 sync_vps.sh --force 仍会中断批次。
set -uo pipefail

# 唯一默认入口是 release 的 current 软链接。发布切换后，新启动批次自然使用
# 同一份 current runner；若需隔离演练，可显式传 BILI_BATCH_ROOT 覆盖。
ROOT_DIR="${BILI_BATCH_ROOT:-/home/ubuntu/bili-learning-hub-releases/current}"
UNIT_PREFIX="bili-batch"
RUNS_DIR="$ROOT_DIR/data/batch-runs"

die() { echo "$*" >&2; exit "${2:-1}"; }

valid_name() { [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,40}$ ]]; }

unit_name() { echo "${UNIT_PREFIX}@$1.service"; }

is_active() { systemctl is-active --quiet "$(unit_name "$1")" 2>/dev/null; }

# 零 HTTP 的令牌预检：只确认令牌源里存在 BLIH_SERVICE_TOKEN 这个 key，绝不输出其值。
# 生产令牌源 = Web 服务的 systemd drop-in（批次单元经符号链接共享同一份）；
# 本地/测试可用 BILI_BATCH_ENV_FILE 指向替代文件。
TOKEN_SRC="${BILI_BATCH_TOKEN_SRC:-/etc/systemd/system/bili-learning-hub.service.d/service-token.conf}"
# 从 stdin 取 BLIH_SERVICE_TOKEN 的值并去成对引号/转义后判非空。堵三类绕过：
# ① 只查到 key 名就放行（值可能为空）；② `BLIH_SERVICE_TOKEN=""` / `BLIH_SERVICE_TOKEN=''` 带引号空值；
# ③ 残缺引号残留（如 `Environment='BLIH_SERVICE_TOKEN='` 只剩一个引号）。
# 成对双引号与单引号都支持；去引号后为空 → 一律拒绝。值只在管道/变量里，不落命令行、不打印；不 source 不 eval。
token_value() {
  sed -nE '
    /BLIH_SERVICE_TOKEN=/ {
      s/^.*BLIH_SERVICE_TOKEN=//
      s/^[[:space:]]+//
      s/[[:space:]]+$//
      s/^"(.*)"$/\1/
      s/^'\''(.*)'\''$/\1/
      s/\\"/_Q_/g
      s/_Q_//g
      h
      s/[[:space:]"'\''"]//g
      /^$/d
      g
      p
      q
    }
  ' 2>/dev/null
}
preflight_token() {
  local val=""
  if [[ -n "${BILI_BATCH_ENV_FILE:-}" ]]; then
    if [[ ! -r "$BILI_BATCH_ENV_FILE" ]]; then
      die "批次未启动：读不到受保护环境文件 ${BILI_BATCH_ENV_FILE}（权限/路径异常）。令牌应由受保护配置提供，不要手工 export。" 4
    fi
    val="$(token_value < "$BILI_BATCH_ENV_FILE")"
    [[ -n "$val" ]] || die "批次未启动：${BILI_BATCH_ENV_FILE} 里没有 BLIH_SERVICE_TOKEN 或值为空（含引号空值）。请先补齐受保护配置，不要在命令行带令牌。" 4
    return 0
  fi
  val="$(sudo -n cat "$TOKEN_SRC" 2>/dev/null | token_value)"
  [[ -n "$val" ]] || die "批次未启动：令牌源 $TOKEN_SRC 缺失、不含 BLIH_SERVICE_TOKEN 或值为空（含引号空值）。先跑 scripts/vps_batch_install.sh；不要在命令行/nohup 里带令牌。" 4
}

active_list() {
  systemctl list-units --type=service --state=active,activating --no-legend --plain "${UNIT_PREFIX}@*.service" 2>/dev/null \
    | awk '{print $1}' | sed -E "s/^${UNIT_PREFIX}@(.*)\.service$/\1/"
}

cmd_start() {
  local name="${1:-}"
  shift || true
  [[ -n "$name" ]] || die "用法：vps_batch.sh start <name> (--file F | --bvids L) [开关…]" 2
  valid_name "$name" || die "批次未启动：非法批次名 '$name'（允许小写字母/数字/中横线，≤41 字符）" 4

  local file="" bvids="" dry_run_sleep=""
  local -a flags=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --file) file="${2:-}"; shift 2 ;;
      --bvids) bvids="${2:-}"; shift 2 ;;
      --classify-only|--force-classify|--fresh|--dry-run) flags+=("$1"); shift ;;
      --dry-run-sleep|--timeout|--poll|--server-poll|--server-grace|--max-retrigger)
        [[ "${2:-}" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "批次未启动：$1 需要数值参数" 4
        flags+=("$1" "$2"); shift 2 ;;
      *) die "批次未启动：参数 '$1' 不在白名单（允许 --file/--bvids/--classify-only/--force-classify/--fresh/--dry-run/--dry-run-sleep/--timeout/--poll/--server-poll/--server-grace/--max-retrigger）" 4 ;;
    esac
  done
  [[ -n "$file" || -n "$bvids" ]] || die "批次未启动：必须给 --file 或 --bvids" 4

  # 同名活跃拒绝（同名非活跃 = 断点续跑，复用既有 run dir 与 state）
  if is_active "$name"; then
    die "批次未启动：同名批次 '$name' 正在运行。看状态：vps_batch.sh status ${name}；要重来先 vps_batch.sh stop ${name}" 5
  fi

  # dry-run 不需要令牌（不发 HTTP）；真实批次先过令牌预检——零 HTTP 前失败
  local dry=0
  for f in ${flags[@]+"${flags[@]}"}; do [[ "$f" == "--dry-run" ]] && dry=1; done
  [[ "$dry" == "1" ]] || preflight_token

  local run_dir="$RUNS_DIR/$name"
  mkdir -p "$run_dir"

  # BVID 输入固定落到 run dir（审计：这批到底跑了哪些视频）
  # --file 逐行解析：允许空行 / # 注释 / 行首行尾空白 / CRLF；
  # 每个实际条目必须严格匹配 BV+10 位字母数字，非法条目 exit 4（零 HTTP、systemctl start 零调用）。
  if [[ -n "$file" ]]; then
    [[ -r "$file" ]] || die "批次未启动：BVID 清单 $file 不存在或不可读" 4
    local tmp="$run_dir/.bvids.$$.tmp"
    : > "$tmp"
    local lineno=0 line=""
    while IFS= read -r line || [[ -n "$line" ]]; do
      lineno=$((lineno + 1))
      line="${line%$'\r'}"
      line="${line#"${line%%[![:space:]]*}"}"
      line="${line%"${line##*[![:space:]]}"}"
      [[ -z "$line" ]] && continue
      [[ "$line" == \#* ]] && continue
      if [[ ! "$line" =~ ^BV[A-Za-z0-9]{10}$ ]]; then
        rm -f "$tmp"
        die "批次未启动：BVID 清单 $file 第 ${lineno} 行非法：'$line'（须严格匹配 BV+10 位字母数字）" 4
      fi
      echo "$line" >> "$tmp"
    done < "$file"
    mv "$tmp" "$run_dir/bvids.txt"
  else
    local old_ifs="$IFS"
    IFS=','
    local -a arr=($bvids)
    IFS="$old_ifs"
    : > "$run_dir/bvids.txt"
    local b
    for b in ${arr[@]+"${arr[@]}"}; do
      b="$(echo "$b" | tr -d '[:space:]')"
      [[ "$b" =~ ^BV[A-Za-z0-9]{10}$ ]] || die "批次未启动：非法 BVID '$b'" 4
      echo "$b" >> "$run_dir/bvids.txt"
    done
  fi
  [[ -s "$run_dir/bvids.txt" ]] || die "批次未启动：BVID 清单为空" 4

  # 参数逐行落盘（runner 用 mapfile 读，不经 shell 展开），另存一份人读 spec
  : > "$run_dir/args.txt"
  local f
  for f in ${flags[@]+"${flags[@]}"}; do echo "$f" >> "$run_dir/args.txt"; done
  cat > "$run_dir/spec.json" <<EOF
{"name": "$name", "created_by": "${USER:-unknown}", "created_at": "$(date '+%F %T')",
 "host": "$(hostname)", "args": [$(sed 's/.*/"&"/' "$run_dir/args.txt" | paste -sd, -)],
 "bvids": $(grep -c . "$run_dir/bvids.txt"), "note": "令牌不经由本文件；见 docs/ops/batch-ops.md"}
EOF

  sudo -n systemctl start "$(unit_name "$name")" \
    || die "批次未启动：systemctl start $(unit_name "$name") 失败（单元未安装？见 docs/ops/batch-ops.md 安装一节）" 6
  echo "批次已启动：$name"
  echo "  状态：bash scripts/vps_batch.sh status $name"
  echo "  日志：bash scripts/vps_batch.sh log $name"
  echo "  落盘：$run_dir/（state/report/batch.log/bvids.txt/spec.json）"
}

cmd_status() {
  local name="${1:-}"
  if [[ -z "$name" ]]; then
    echo "== 活跃批次 =="
    local a; a="$(active_list)"
    [[ -n "$a" ]] && echo "$a" || echo "（无）"
    echo "== 已有批次（$RUNS_DIR）=="
    ls -1 "$RUNS_DIR" 2>/dev/null || echo "（无）"
    return 0
  fi
  systemctl status "$(unit_name "$name")" --no-pager -l 2>&1 | head -12
  local report="$RUNS_DIR/$name/batch_run_${name}_report.json"
  if [[ -f "$report" ]]; then
    echo "== 报告摘要 =="
    python3 -c "
import json
r = json.load(open('$report'))
print(json.dumps({k: r.get(k) for k in ('name','generated_at','total','completed_count','skipped_count','failed_count','non_terminal_count','fallback_count','dry_run')}, ensure_ascii=False))
"
  else
    local state="$RUNS_DIR/$name/batch_run_${name}_state.json"
    [[ -f "$state" ]] && echo "（批次进行中：$(python3 -c "import json;s=json.load(open('$state'));print(len(s.get('items',{})),'条已处理'))" 2>/dev/null)）" || echo "（尚无 state/report）"
  fi
}

cmd_active() {
  # fail-closed：systemctl 查询异常时必须返回非 0/1 的 exit code，
  # 让 sync_vps.sh 把它判为“无法确认”而拒绝部署，而不是误判成“无活跃批次”。
  local a rc
  a="$(active_list)"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "active 查询失败：systemctl list-units 异常（rc=$rc）" >&2
    exit 2
  fi
  if [[ -n "$a" ]]; then echo "$a"; exit 0; fi
  exit 1
}

cmd_log() {
  local name="${1:-}"
  valid_name "$name" || die "非法批次名" 2
  tail -n 60 -f "$RUNS_DIR/$name/batch.log"
}

cmd_stop() {
  local name="${1:-}"
  valid_name "$name" || die "非法批次名" 2
  sudo -n systemctl stop "$(unit_name "$name")" || die "stop 失败" 6
  echo "已停止 ${name}（进度在 $RUNS_DIR/$name/，同名 start 即断点续跑）"
}

case "${1:-}" in
  start)  shift; cmd_start "$@" ;;
  status) shift || true; cmd_status "${1:-}" ;;
  log)    shift; cmd_log "${1:-}" ;;
  stop)   shift; cmd_stop "${1:-}" ;;
  active) cmd_active ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
