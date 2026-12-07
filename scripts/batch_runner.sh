#!/usr/bin/env bash
# 18C / E10-A：批次 runner——systemd 单元 bili-batch@<name> 的 ExecStart。
# 职责只有三件事：① 零 HTTP 的令牌预检；② 从白名单参数文件组装命令；③ 固定落盘。
# 令牌来自单元的 drop-in（符号链接共享 bili-learning-hub.service 的 service-token.conf，单一事实源），
# 只以子进程环境变量交给 python——命令行、日志、状态文件里都没有它。
# 本脚本不做参数解析（参数在 vps_batch.sh start 时已白名单校验并逐行写入 args.txt），
# 这里用 mapfile 读行、不 eval，杜绝注入。
set -uo pipefail

NAME="${1:-}"
# 与 systemd 模板、vps_batch.sh 同一 release-aware 默认值；不再回退到旧 checkout。
ROOT_DIR="${BILI_BATCH_ROOT:-/home/ubuntu/bili-learning-hub-releases/current}"
# `current` 是 releases 目录下的软链接；运行时环境由所有 release 共用，不能从
# 当前 release 内寻找 .venv，否则发布目录没有复制虚拟环境时会在 exec 阶段误报失败。
RELEASES_ROOT="$(dirname "$ROOT_DIR")"
PYTHON="$RELEASES_ROOT/shared/.venv/bin/python"

if ! [[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{0,40}$ ]]; then
  echo "批次未启动：非法批次名 '$NAME'（允许小写字母/数字/中横线，≤41 字符）" >&2
  exit 4
fi

RUN_DIR="$ROOT_DIR/data/batch-runs/$NAME"
ARGS_FILE="$RUN_DIR/args.txt"
BVIDS_FILE="$RUN_DIR/bvids.txt"
LOG="$RUN_DIR/batch.log"

if [[ ! -f "$ARGS_FILE" || ! -f "$BVIDS_FILE" ]]; then
  echo "批次未启动：$RUN_DIR 缺少 args.txt / bvids.txt——批次只能由 scripts/vps_batch.sh start 创建" >&2
  exit 4
fi

EXTRA_ARGS=()
while IFS= read -r line; do
  [[ -n "$line" ]] && EXTRA_ARGS+=("$line")
done < "$ARGS_FILE"

# 令牌预检（dry-run 不发任何 HTTP，豁免）：缺令牌在 exec python 之前失败，零 HTTP 调用。
DRY=0
for a in "${EXTRA_ARGS[@]}"; do [[ "$a" == "--dry-run" ]] && DRY=1; done
if [[ "$DRY" != "1" && -z "${BLIH_SERVICE_TOKEN:-}" ]]; then
  echo "批次未启动：读不到 BLIH_SERVICE_TOKEN（单元应挂令牌 drop-in；不要用临时 shell 手启）。" >&2
  exit 4
fi

cd "$ROOT_DIR" || { echo "批次未启动：$ROOT_DIR 不存在" >&2; exit 4; }

if [[ ! -x "$PYTHON" ]]; then
  echo "批次未启动：找不到共享 Python $PYTHON（release 的同级 shared/.venv/bin/python 应存在）" >&2
  exit 4
fi

{
  echo "===== $(date '+%F %T') batch $NAME 启动（runner pid $$）====="
  # 故意只打印参数白名单，绝不打印环境
  echo "args: --name $NAME --state-dir $RUN_DIR --file bvids.txt ${EXTRA_ARGS[*]}"
} >> "$LOG"

exec "$PYTHON" "$ROOT_DIR/scripts/run_batch_new_pipeline.py" \
  --name "$NAME" --state-dir "$RUN_DIR" --file "$BVIDS_FILE" \
  "${EXTRA_ARGS[@]}" >> "$LOG" 2>&1
