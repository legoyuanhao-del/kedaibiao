# EA-19 首次迁移操作卡（仅 A 执行）

首次迁移不能调用普通 `release_deploy.sh`：旧版没有 maintenance API。唯一入口是
`scripts/bootstrap_release.sh`；它先在线构建，最后才短暂停 web/worker，并在失败时恢复
原 systemd 配置与旧服务。它**不会移动、复制或覆盖**旧 `data/config/.venv` 实体。

## 先只读探测

在 VPS 记录（不要修改）：

```bash
systemctl cat bili-learning-hub.service
systemctl cat bili-worker.service
systemctl show bili-learning-hub.service -p WorkingDirectory -p ExecStart
ss -ltnp | grep 18765
df -h /home/ubuntu /var/backups
```

从 Web 原 unit 的 `ExecStart` 取完整命令，原样作为下述变量值；脚本只会把其中
`/home/ubuntu/bili-learning-hub/.venv/bin/uvicorn`（或 Python）替换为
`/home/ubuntu/bili-learning-hub-releases/shared/.venv/bin/...`，host、port、workers 和其余参数不改。

## 准备与演练

新代码先由 A 上传到独立 `releases/<ID>`。创建受保护秘密文件（不得进入 release、备份、命令行日志）：

```bash
# 目录归 root 管理，但 ubuntu 必须有 x 权限穿越目录读取自己的 0600 文件。
sudo install -d -o root -g ubuntu -m 0750 /etc/bili-learning-hub
sudo sh -c 'umask 077; printf "%s\n" "BILI_MAINTENANCE_TOKEN=<由受保护渠道生成>" > /etc/bili-learning-hub/release.env'
sudo chown ubuntu:ubuntu /etc/bili-learning-hub/release.env
sudo chmod 600 /etc/bili-learning-hub/release.env
sudo -u ubuntu test -r /etc/bili-learning-hub/release.env
sudo install -d -o ubuntu -g ubuntu /var/backups/bili-learning-hub
```

先 dry-run；它不停止服务：

```bash
BILI_BOOTSTRAP_WEB_EXECSTART='<从 systemctl cat 得到的完整 ExecStart>' \
bash scripts/bootstrap_release.sh --release-dir /home/ubuntu/bili-learning-hub-releases/releases/<ID> --dry-run
```

## 首发与回滚点

在明确维护窗口执行同一条命令，去掉 `--dry-run`。脚本按顺序：在线 build/compile → 确认
`jobs` 的 queued/running 为零 → 停两个服务 → 生成含 `.complete.json` 的双库恢复集 → 建
`shared/{data,config,.venv}` 指向仍留在 legacy 的实体 → 安装 Web/worker 的 current 路径配置
（Web 同时注入 `EnvironmentFile`，且使用字典序最后的 `zz-release-path.conf` 覆盖遗留 drop-in）
→ 原子 `current` → start，并核验两个 WorkingDirectory 与 Web 有效 ExecStart 都指向 shared venv，再 health/token GET。

停机后的任何失败都会停止新 unit、恢复原 unit/drop-in、daemon-reload 并启动旧服务；数据库
实体不回写。最近一次完整恢复集在 `/var/backups/bili-learning-hub/`，仅在另行隔离验证后才可人工恢复。
首发成功后，后续才使用 `scripts/release_deploy.sh` 的 maintenance gate、等待自然收尾和原子回滚。
