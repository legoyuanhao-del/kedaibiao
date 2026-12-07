#!/usr/bin/env bash
# 18C / E10-A：安装 bili-batch@ 模板单元 + 令牌 drop-in 符号链接（幂等，可重复跑）。
# 原则：BLIH_SERVICE_TOKEN 全机只有一份事实源（Web 服务的 service-token.conf），
# 批次单元用符号链接共享，绝不复制出第二份。
set -euo pipefail

# 安装 unit 时也只取 current，避免发布后把旧 checkout 的模板重新装回去。
ROOT_DIR="${BILI_BATCH_ROOT:-/home/ubuntu/bili-learning-hub-releases/current}"
TOKEN_SRC="/etc/systemd/system/bili-learning-hub.service.d/service-token.conf"
DROPIN_DIR="/etc/systemd/system/bili-batch@.service.d"

[[ -f "$ROOT_DIR/deploy/systemd/bili-batch@.service" ]] || { echo "找不到单元文件（先在 VPS 上同步代码）" >&2; exit 1; }
[[ -f "$TOKEN_SRC" ]] || { echo "找不到令牌 drop-in $TOKEN_SRC——Web 服务自己都还没配令牌，先解决那个" >&2; exit 1; }

sudo -n cp "$ROOT_DIR/deploy/systemd/bili-batch@.service" /etc/systemd/system/bili-batch@.service
sudo -n mkdir -p "$DROPIN_DIR"
sudo -n ln -sfn "$TOKEN_SRC" "$DROPIN_DIR/service-token.conf"
sudo -n systemctl daemon-reload

# 自检：取值并去成对双/单引号与转义后判非空（与 vps_batch.sh token_value 同口径；只打路径，不打内容）
if ! sudo -n cat "$TOKEN_SRC" 2>/dev/null \
  | sed -nE '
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
    ' | grep -q .; then
  echo "⚠️ $TOKEN_SRC 里 BLIH_SERVICE_TOKEN 缺失或为空（含双/单引号空值）" >&2
  exit 1
fi
echo "令牌源 OK（key 存在且值非空，值未读取）"
systemctl show -p DropInPaths "bili-batch@installcheck.service" | grep -q "bili-batch@.service.d/service-token.conf" \
  && echo "drop-in 已挂载到模板" \
  || { echo "⚠️ drop-in 未被模板识别" >&2; exit 1; }
echo "安装完成。自检：bash scripts/vps_batch.sh start selftest --bvids BV0000000000 --dry-run"
