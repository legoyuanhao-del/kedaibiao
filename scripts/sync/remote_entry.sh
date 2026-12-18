#!/bin/sh
# 源端固定受限入口（VPS）。四个动作，参数里**不接受任何路径**：
#
#   export <rid>        在 $BILI_SYNC_EXPORT_BASE/h-<rid>/ 生成一个小时批次
#   weekly <YYYY-Www>   生成/复用周恢复点 $BILI_SYNC_EXPORT_BASE/w-<week>/
#   prune <keep>        只保留最新 keep 个**小时批次**（h-*）；周点一个都不动
#   prune-weekly <keep> 只保留最新 keep 个**完整周点**（w-* + .complete），最新一份永不删
#
# 命名空间分开是硬要求：小时清理按 mtime 排序，周点的 mtime 是"抓到的时间"，
# 一旦混在同一堆里，两次小时清理就会把周恢复点删掉（第五轮复核实测）。
#
# 周点不可变：`w-<week>` 一旦写好 `.complete`，同编号**永不重写**；客户端拿到的是
# 该点冻结的 contentId/snapshotId。源端内容变了但同一周再跑 → 仍然回原点，
# 这样"同编号 = 同一份可恢复内容"才成立。
#
# 并发：四个动作全部在同一把锁（$BILI_SYNC_EXPORT_BASE/.sync-entry.lock）内执行，
# 覆盖"检查已有点 → 创建 → 清理"整个判断-动作区间；两个同周调用不可能同时越过
# .complete 检查，prune 也不会删掉正在创建的周点。
#
# 部署方式（二选一）：
#   A. 强制入口（推荐，客户端用默认 --remote-forced）
#      ~vps-sync/.ssh/authorized_keys（导出身份）:
#      command="/opt/bili/scripts/sync/remote_entry.sh",no-pty,no-port-forwarding,no-agent-forwarding ssh-ed25519 AAAA... sync-export@local
#      客户端只发 "export <rid>"，真实参数在 $SSH_ORIGINAL_COMMAND。
#   B. 普通账号 + 脚本模式（客户端加 --remote-script-mode）
#      ssh host "sh /opt/bili/scripts/sync/remote_entry.sh export <rid>"
#      （解释器用 --remote-interpreter 指定，默认 sh；这个文件是 shell 脚本）
#
# 只读传输是**另一把钥匙**，单独一条 authorized_keys 限制在同一个批次根：
#   command="rrsync -ro /path/to/sync-batches",no-pty ssh-ed25519 AAAA... sync-rsync@local
#   → 客户端用 --rsync-host/--rsync-ssh-opt 指定，路径相对批次根（如 w-2026-W48/bundle.json）。
#   导出入口只认 export/weekly/prune*/，rsync 发的是 --server 命令，两者不能共用一条 key。
#
# 环境变量（写进 systemd/ssh 用户的 Environment 或 wrapper）：
#   BILI_SYNC_DATA_ROOT     数据根（含 app.db/library/motion），必填
#   BILI_SYNC_EXPORT_BASE   批次根，必填（rrsync 也限制在这一层）
#   BILI_SYNC_EXPORT_SCRIPT 导出脚本，默认 /opt/bili/scripts/sync/export_bundle.py
#   BILI_SYNC_REPO          业务基线仓库根，默认 /opt/bili
#   BILI_SYNC_PYTHON        默认 python3
#   BILI_SYNC_MOUNT         数据/批次所在的真实挂载点，默认 /
#   BILI_SYNC_ALLOW_PARTIAL 仅隔离环境置 1（生产不得设）
#   BILI_SYNC_LOCK_WAIT     等待批次根互斥锁的秒数，默认 600
set -eu

: "${BILI_SYNC_DATA_ROOT:?BILI_SYNC_DATA_ROOT 未配置}"
: "${BILI_SYNC_EXPORT_BASE:?BILI_SYNC_EXPORT_BASE 未配置}"
BILI_SYNC_EXPORT_SCRIPT="${BILI_SYNC_EXPORT_SCRIPT:-/opt/bili/scripts/sync/export_bundle.py}"
BILI_SYNC_REPO="${BILI_SYNC_REPO:-/opt/bili}"
BILI_SYNC_PYTHON="${BILI_SYNC_PYTHON:-python3}"
BILI_SYNC_MOUNT="${BILI_SYNC_MOUNT:-/}"
BILI_SYNC_ALLOW_PARTIAL="${BILI_SYNC_ALLOW_PARTIAL:-0}"

deny() { echo "denied: $1" >&2; exit 64; }

# 回执：客户端只认最后一行 JSON。$1=批次目录名 $2=frozen(0/1) $3=reused(0/1)
receipt() {
  "$BILI_SYNC_PYTHON" - "$BILI_SYNC_EXPORT_BASE/$1" "$1" "$2" "$3" <<'PY'
import json, pathlib, sys
d = pathlib.Path(sys.argv[1])
bundle = json.loads((d / "bundle.json").read_text(encoding="utf-8"))
auth = {}
if (d / "authority.json").is_file():
    auth = json.loads((d / "authority.json").read_text(encoding="utf-8"))
print(json.dumps({
    "status": "ok",
    "batch": sys.argv[2],
    "contentId": bundle.get("contentId"),
    "snapshotId": bundle.get("snapshotId"),
    "contentFingerprint": bundle.get("contentFingerprint"),
    "complete": bool(bundle.get("complete")),
    "assetBytes": bundle.get("assetBytes"),
    "diskReuse": bundle.get("diskReuse"),
    "files": len(bundle.get("files") or {}),
    "ruleFingerprint": (bundle.get("baseline") or {}).get("ruleFingerprint"),
    "createdAt": bundle.get("createdAt"),
    "expiresAt": auth.get("expiresAt"),
    "refGaps": (bundle.get("refGaps") or [])[:10],
    "frozen": sys.argv[3] == "1",
    "reused": sys.argv[4] == "1",
}, ensure_ascii=False))
PY
}

# 强制入口时参数来自 SSH_ORIGINAL_COMMAND；不做 eval，只做空白切分
CMD="${SSH_ORIGINAL_COMMAND:-$*}"
set -- $CMD
[ $# -eq 2 ] || deny "exactly two arguments required (action, value)"
ACTION="$1"
ARG="$2"

mkdir -p -- "$BILI_SYNC_EXPORT_BASE"

# ---------------------------------------------------------------------------
# 单一互斥边界（第七轮复核 P2）：创建 / 已有点检查 / 清理 全部在同一把锁内。
# 源端定时任务与本地请求都只能走这个入口，所以一把锁就能盖住"看-建-删"的竞态：
#   - 两个同周调用不会同时越过 .complete 检查（否则第二个会清掉第一个的现场）；
#   - prune / prune-weekly 不会删掉另一个调用正在创建的 w-* / h-*。
# 默认阻塞等待（可配 BILI_SYNC_LOCK_WAIT），拿不到锁就明确失败，绝不硬闯。
# ---------------------------------------------------------------------------
LOCKF="$BILI_SYNC_EXPORT_BASE/.sync-entry.lock"
LOCKDIR="$BILI_SYNC_EXPORT_BASE/.sync-entry.lock.d"
LOCK_WAIT="${BILI_SYNC_LOCK_WAIT:-600}"
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCKF" || deny "cannot open lock file: $LOCKF"
  flock -w "$LOCK_WAIT" 9 || deny "another sync action holds the export-base lock"
else
  # 无 flock 的环境退化为 mkdir 锁（同一目录上的原子创建）。锁目录里记持有者 PID：
  # 持有者进程已消失（被 kill/断连）时直接接手，避免一个僵死锁把周备卡到超时。
  n=0
  while :; do
    if mkdir "$LOCKDIR" 2>/dev/null; then
      printf '%s\n' "$$" > "$LOCKDIR/pid" 2>/dev/null || true
      trap 'rm -rf -- "$LOCKDIR" 2>/dev/null || true' EXIT INT TERM
      break
    fi
    holder=""
    [ -f "$LOCKDIR/pid" ] && holder=$(cat "$LOCKDIR/pid" 2>/dev/null || true)
    if [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; then
      rm -rf -- "$LOCKDIR" 2>/dev/null || true
      continue
    fi
    n=$((n + 1))
    [ "$n" -lt "$LOCK_WAIT" ] || deny "another sync action holds the export-base lock (timeout)"
    sleep 1
  done
fi

case "$ACTION" in
  export)
    # 批次编号：字母数字开头，仅 . _ -，≤64 字符（与客户端 RID_RE 一致）
    case "$ARG" in
      ''|*[!A-Za-z0-9._-]*) deny "bad request id" ;;
      [!A-Za-z0-9]*) deny "bad request id" ;;
    esac
    [ ${#ARG} -le 64 ] || deny "bad request id (too long)"
    BATCH="h-$ARG"
    OUT="$BILI_SYNC_EXPORT_BASE/$BATCH"
    case "$OUT" in
      "$BILI_SYNC_EXPORT_BASE"/*) : ;;
      *) deny "batch path outside export base" ;;
    esac
    set -- --data "$BILI_SYNC_DATA_ROOT" --out "$OUT" --repo "$BILI_SYNC_REPO" \
           --allowed-mount "$BILI_SYNC_MOUNT" --reuse-frozen-batches
    if [ "$BILI_SYNC_ALLOW_PARTIAL" = "1" ]; then
      set -- "$@" --allow-partial-schema
    fi
    ERR=$(mktemp)
    set +e
    "$BILI_SYNC_PYTHON" "$BILI_SYNC_EXPORT_SCRIPT" "$@" >/dev/null 2>"$ERR"
    RC=$?
    set -e
    if [ "$RC" -ne 0 ] && [ "$RC" -ne 3 ]; then
      rm -rf -- "$OUT"
      echo "export failed (exit=$RC): $(tail -c 400 "$ERR" 2>/dev/null)" >&2
      rm -f -- "$ERR"
      exit "$RC"
    fi
    rm -f -- "$ERR"
    receipt "$BATCH" 0 0
    # 3 = 批次已生成但源端引用有缺口；客户端按"不可用于完整恢复点"处理
    exit "$RC"
    ;;

  weekly)
    # 周编号：YYYY-Www，长度固定，不接路径
    case "$ARG" in
      [0-9][0-9][0-9][0-9]-W[0-9][0-9]) : ;;
      *) deny "bad week (expect YYYY-Www)" ;;
    esac
    BATCH="w-$ARG"
    POINT="$BILI_SYNC_EXPORT_BASE/$BATCH"
    # 已冻结的周点：原样回报冻结指纹，不重跑导出、不改任何字节
    if [ -f "$POINT/.complete" ] && [ -f "$POINT/bundle.json" ]; then
      receipt "$BATCH" 1 1
      exit 0
    fi
    # 未完成的同名点（上次失败/中断）不继承，先清掉再重建
    rm -rf -- "$POINT"
    set -- --data "$BILI_SYNC_DATA_ROOT" --out "$POINT" --repo "$BILI_SYNC_REPO" \
           --allowed-mount "$BILI_SYNC_MOUNT" --reuse-frozen-batches
    if [ "$BILI_SYNC_ALLOW_PARTIAL" = "1" ]; then
      set -- "$@" --allow-partial-schema
    fi
    ERR=$(mktemp)
    set +e
    "$BILI_SYNC_PYTHON" "$BILI_SYNC_EXPORT_SCRIPT" "$@" >/dev/null 2>"$ERR"
    RC=$?
    set -e
    if [ "$RC" -ne 0 ] && [ "$RC" -ne 3 ]; then
      rm -rf -- "$POINT"
      echo "weekly export failed (exit=$RC): $(tail -c 400 "$ERR" 2>/dev/null)" >&2
      rm -f -- "$ERR"
      exit "$RC"
    fi
    rm -f -- "$ERR"
    # 恢复集合不完整 → 不是合格周点：先回一条 complete=false 的回执（客户端据此
    # 报出缺口），再删除半成品，绝不留"看起来像周点"的目录
    if ! "$BILI_SYNC_PYTHON" -c 'import json,sys; b=json.load(open(sys.argv[1])); sys.exit(0 if b.get("complete") else 1)' "$POINT/bundle.json"; then
      receipt "$BATCH" 0 0
      rm -rf -- "$POINT"
      echo "weekly incomplete: restore set has gaps, point discarded" >&2
      exit 3
    fi
    : > "$POINT/.complete"
    receipt "$BATCH" 1 0
    ;;

  prune)
    case "$ARG" in
      ''|*[!0-9]*) deny "bad keep count" ;;
    esac
    [ "$ARG" -ge 1 ] && [ "$ARG" -le 20 ] || deny "keep count out of range"
    # 只动 h-*（小时工作批次）；w-* 周恢复点一个都不碰
    COUNT=0
    ls -1dt "$BILI_SYNC_EXPORT_BASE"/h-*/ 2>/dev/null | while IFS= read -r DIR; do
      COUNT=$((COUNT + 1))
      if [ "$COUNT" -gt "$ARG" ]; then
        rm -rf -- "$DIR"
      fi
    done || true
    printf '{"status":"pruned","scope":"hourly","keep":%s}\n' "$ARG"
    ;;

  prune-weekly)
    case "$ARG" in
      ''|*[!0-9]*) deny "bad keep count" ;;
    esac
    [ "$ARG" -ge 1 ] && [ "$ARG" -le 20 ] || deny "keep count out of range"
    # 半成品周点目录（没有 .complete）先清掉：它们本来就不可恢复
    for DIR in "$BILI_SYNC_EXPORT_BASE"/w-*/; do
      [ -d "$DIR" ] || continue
      [ -f "$DIR/.complete" ] || rm -rf -- "$DIR"
    done
    # 完整周点按编号倒序保留最新 ARG 个；编号即周，永不按 mtime 判断新旧
    ls -1d "$BILI_SYNC_EXPORT_BASE"/w-*/ 2>/dev/null \
      | sed 's:/*$::' | sort -r | tail -n +"$((ARG + 1))" \
      | while IFS= read -r DIR; do rm -rf -- "$DIR"; done || true
    printf '{"status":"pruned","scope":"weekly","keep":%s}\n' "$ARG"
    ;;

  *)
    deny "unknown action: $ACTION"
    ;;
esac
