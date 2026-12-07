#!/usr/bin/env bash
# E10-B：安装 bili-worker.service（幂等，可重复跑）。
# worker 不需要令牌（无 HTTP 面，直接调库），所以没有 drop-in 符号链接步骤；
# 只拷贝单元 + daemon-reload + enable。
set -euo pipefail

ROOT_DIR="${BILI_BATCH_ROOT:-/home/ubuntu/bili-learning-hub}"

[[ -f "$ROOT_DIR/deploy/systemd/bili-worker.service" ]] || { echo "找不到单元文件（先在 VPS 上同步代码）" >&2; exit 1; }

sudo -n cp "$ROOT_DIR/deploy/systemd/bili-worker.service" /etc/systemd/system/bili-worker.service
sudo -n systemctl daemon-reload
sudo -n systemctl enable bili-worker.service

# 自检：单元已挂载 + 语法可解析
if ! systemctl show -p FragmentPath bili-worker.service | grep -q "bili-worker.service"; then
  echo "⚠️ bili-worker.service 未被 systemd 识别" >&2
  exit 1
fi
echo "安装完成。"
echo "  启动：sudo systemctl start bili-worker.service"
echo "  状态：systemctl status bili-worker.service"
echo "  日志：journalctl -u bili-worker.service -f"
echo "  ⚠️ 部署顺序：sync_vps.sh 会先确认无活跃 job，再重启 web + worker；"
echo "     活跃 job 存在时普通同步拒绝，需 --force 并人工确认风险。"
