# C1 开放注册｜生产切换 Runbook（**执行人是 A，不是 D/C1**）

> 维护窗口操作清单。D/C1 只准备模板与预演；**不部署、不连 VPS、不重启线上服务**。
> 任一步失败 → 按该步「失败即回退」执行，不要硬做下一步。
>
> 前置：C1 联合验收通过；产品方已提供 SMTP 密钥；`deploy/production/.env` 已在 VPS
> 填好真实值（权限 600，不进 Git）；本预演证据已归档：
> `data/reports/c1-open-signup-store/d2-production/`。

---

## 0. 角色与窗口

| 项 | 值 |
|---|---|
| 执行人 | **A 管理线程**（人工在 VPS 操作） |
| 不执行人 | D1/D2/C1（开发线程不部署） |
| 建议窗口 | 低峰时段；预留 ≥ 90 分钟 |
| 通信 | 窗口开始/结束通知产品方；失败立即回滚并记录 |

**窗口开始前 24h**：确认无人在跑批量（`jobs` 表 queued/running = 0 或协调停跑）。

---

## 1. 只读探测（不停服）

在 VPS 记录现状，**不要修改**：

```bash
# 服务与版本
systemctl cat bili-learning-hub.service bili-worker.service
docker --version && docker-compose --version
ss -ltnp | grep -E '18765|3567|5432' || true

# 业务库完整性
cd /home/ubuntu/bili-learning-hub   # 按实际路径
sqlite3 data/app.db "PRAGMA integrity_check;"
sqlite3 data/app.db "SELECT COUNT(*) FROM users; SELECT COUNT(*) FROM ledger_entries;"

# 是否已有 SuperTokens 卷（首次切换应为空）
docker volume ls | grep -i biliup || true

# 磁盘
df -h /home/ubuntu /var/backups /var/lib/docker
```

**预期**：`integrity_check=ok`；磁盘剩余 ≥ 业务库大小 × 2 + 5GB。

**失败即回退**：完整性不是 ok → **停止切换**，先修复业务库（不在本 runbook 范围）。

---

## 2. 备份（身份 + 业务）

### 2.1 业务完整恢复集（SQLite）

```bash
# 使用项目既有 EA-20 脚本；成功目录含 .complete.json
bash scripts/backup_db.sh \
  --source-dir /home/ubuntu/bili-learning-hub/data \
  --config-dir /home/ubuntu/bili-learning-hub/config \
  --backup-root /var/backups/bili-learning-hub \
  --name "pre-cutover-$(date +%Y%m%d-%H%M%S)"

# 隔离恢复验证（不写运行中的 data/）
bash scripts/verify_backup_restore.sh \
  --backup-dir /var/backups/bili-learning-hub/pre-cutover-<时间戳>
```

**预期**：输出「验证通过」；恢复集含 `.complete.json`。

**失败即回退**：备份或恢复验证失败 → **停止切换**，服务保持原样。

### 2.2 身份库 dump（首次切换前可能尚无 Core 数据；有则必须 dump）

```bash
# 若 postgres 容器已在运行（混合方案预启动或上次半切换）
POSTGRES_CTN=$(docker ps --filter name=postgres --format '{{.Names}}' | head -1)
if [ -n "$POSTGRES_CTN" ]; then
  docker exec -T "$POSTGRES_CTN" pg_dump -U biliup_auth -d supertokens -Fc \
    > /var/backups/bili-learning-hub/identity-pre-cutover.dump
  ls -l /var/backups/bili-learning-hub/identity-pre-cutover.dump
fi
```

**预期**：dump 文件非空。首次切换无 Core 数据时记录「首次切换，无身份 dump」。

**失败即回退**：dump 失败且已有在用身份数据 → 停止切换。

---

## 3. 迁移与发布

### 3.1 业务库结构迁移（期初账本）

业务库迁移在 API 启动时由 `init_db()` 幂等执行（含 `_migrate_account_and_ledger`）。
期初余额需显式调用一次：

```bash
# 在 API 容器或 venv 中执行；调用现役 migrate_opening_balances
# 同一用户只生成一笔 opening，重跑会 skip
cd /home/ubuntu/bili-learning-hub-releases/current/server
../shared/.venv/bin/python - <<'PY'
from app.core.database import get_db
from app.services.credit_ledger import migrate_opening_balances, reconcile_user
with get_db() as db:
    result = migrate_opening_balances(db)
    db.commit()
    print("opening:", result)
    rows = db.execute("SELECT id FROM users ORDER BY id").fetchall()
    bad = []
    for row in rows:
        r = reconcile_user(db, int(row["id"]))
        if not r["ok"]:
            bad.append(r)
    print("reconcile_failed:", len(bad))
    for item in bad[:20]:
        print(item)
    if bad:
        raise SystemExit("对账未通过，停止切换")
PY
```

**预期**：`opening: {"migrated": N, "skipped": 0}`（首次）或 `skipped` 为主（重跑）；
`reconcile_failed: 0`。

**失败即回退**：对账失败 → 停止发布；业务库未改身份栈则服务仍可用。

**反例**：只改 `users.credits` 不写 ledger → 直接判失败。

### 3.2 注入 .env 并启动身份栈

```bash
cd /home/ubuntu/bili-learning-hub   # compose 与 .env 所在目录
# 确认 .env 权限与非空密钥
stat -c '%a %n' .env   # 期望 600
grep -E 'CHANGE_ME|^SMTP_PASSWORD=$|^BLIH_TRUSTED_PROXY_PROOF=$' .env && echo "存在占位/空值" && exit 1

# 方案 A 混合：只起 postgres+core
docker-compose --env-file .env -f deploy/production/docker-compose.yaml up -d postgres core
# 方案 B 全容器：再起 api（先停 systemd web）
# sudo systemctl stop bili-learning-hub.service
# docker-compose --env-file .env -f deploy/production/docker-compose.yaml up -d

# 健康检查：必须用 /users，不能只用 /hello
for i in $(seq 1 30); do
  if docker-compose -f deploy/production/docker-compose.yaml exec -T core \
     curl -fsS http://localhost:3567/users | grep -q '"status":"OK"'; then
    echo "Core ready"; break
  fi
  sleep 2
done
```

**预期**：`Core ready`；`docker-compose ps` 中 postgres/core 为 healthy。

**失败即回退**：
- Core 起不来 → `docker-compose logs core postgres`；修不好则 `docker-compose down`（**不要** `--volumes` 除非确认卷可丢），回到旧 systemd 路径。
- 若已停 systemd web 且 Core 失败 → 立即 `sudo systemctl start bili-learning-hub.service`。

### 3.3 业务库挂载与 API（方案 A：systemd API 接 Core）

```bash
# 在 web 服务的 EnvironmentFile 或 drop-in 中增加：
#   BLIH_SUPERTOKENS_CONNECTION_URI=http://127.0.0.1:3567
#   BLIH_API_DOMAIN=https://reader.example.org
#   BLIH_WEBSITE_DOMAIN=https://reader.example.org
#   BLIH_ALLOWED_ORIGINS=https://reader.example.org
#   BLIH_TRUSTED_PROXY_PROOF=<与反代一致>
#   SMTP_*=<产品方密钥>
#   （不要设置 BLIH_LOCAL_MAILBOX_DIR）
sudo systemctl daemon-reload
sudo systemctl restart bili-learning-hub.service
sleep 3
curl -fsS http://127.0.0.1:18765/api/health && echo
```

**预期**：`/api/health` 200。

**失败即回退**：API 不健康 → 去掉 SuperTokens 相关环境变量并 restart，回到切换前配置。

---

## 4. 发布后健康检查

```bash
BASE=https://reader.example.org

# 公开读
curl -fsS -o /dev/null -w '%{http_code}\n' "$BASE/api/health"          # 200
curl -fsS -o /dev/null -w '%{http_code}\n' "$BASE/api/config/public"   # 200

# 无会话受保护写应 401（不是 500）
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$BASE/api/me/extension-authorizations"  # 401

# Core 仍健康
docker-compose -f deploy/production/docker-compose.yaml exec -T core \
  curl -fsS http://localhost:3567/users
```

**产品级冒烟（A 或指定测试账号）**：

1. 新邮箱注册 → 收到验证邮件（SMTP 真实投递，不是本地 mailbox）。
2. 未验证时不得发放 500；验证通过后账本恰好一次 500，`SUM(ledger)=credits`。
3. 登录/刷新/退出；改密后旧会话 401。
4. 管理员页仅经受信反代可进。

**失败即回退**：任一产品级冒烟失败且 15 分钟内无法定位 → 执行 §5 回滚。

---

## 5. 回滚（切换失败）

目标：恢复到**切换前可服务状态**。禁止「半套身份、半套业务」。

### 5.1 仅身份栈失败、业务库未动

```bash
cd /home/ubuntu/bili-learning-hub
docker-compose -f deploy/production/docker-compose.yaml down
# 恢复 systemd API 的切换前环境变量（去掉 BLIH_SUPERTOKENS_CONNECTION_URI 等）
sudo systemctl restart bili-learning-hub.service
curl -fsS http://127.0.0.1:18765/api/health
```

**验证**：旧登录路径（若仍有）或公开读正常；受保护接口回到切换前行为。

### 5.2 业务库被错误迁移/对账失败

```bash
# 停 API/worker
sudo systemctl stop bili-worker.service bili-learning-hub.service

# 用 §2.1 的 pre-cutover 恢复集替换（先备份当前错误态）
mv /home/ubuntu/bili-learning-hub/data/app.db /home/ubuntu/bili-learning-hub/data/app.db.failed-$(date +%s)
# 从 verify_backup_restore 的隔离恢复目录复制，或：
bash scripts/verify_backup_restore.sh \
  --backup-dir /var/backups/bili-learning-hub/pre-cutover-<时间戳> \
  --restore-dir /tmp/c1-rollback-restore
cp /tmp/c1-rollback-restore/data/app.db /home/ubuntu/bili-learning-hub/data/app.db
# llm_calls.db 与产物目录同理按恢复集还原

sudo systemctl start bili-learning-hub.service bili-worker.service
curl -fsS http://127.0.0.1:18765/api/health
```

**验证**：`PRAGMA integrity_check=ok`；用户数/分录数与探测记录一致。

### 5.3 已产生新账本分录后的前向恢复

**不能**把 pre-cutover 旧库直接当继续营业的状态。应：
1. 恢复到已验证的 post-cutover 恢复集；或
2. 从 pre-cutover 副本按审计到的 `billing_key` 前向重放业务事件（与 C5 预演同语义）。

---

## 6. 窗口收尾清单

- [ ] 只读探测记录已存档
- [ ] 业务完整恢复集 `.complete.json` 存在且隔离恢复验证通过
- [ ] 身份 dump 存在（或记录「首次无身份数据」）
- [ ] 期初迁移每人一次；逐用户对账 0 失败
- [ ] Core `/users` OK；API `/api/health` 200
- [ ] 公开读 200；无会话受保护写 401
- [ ] 注册→验证邮件（真实 SMTP）→登录→500 赠送账本对账通过
- [ ] 改密旧会话失效；封禁立即失效
- [ ] 回滚路径已演练或书面确认可执行
- [ ] 证据目录已通知 C1/A 归档

---

## 7. 与 D2 预演的对应关系

| 本 runbook 步骤 | 预演脚本覆盖 | 未覆盖（需 A 窗口实做） |
|---|---|---|
| §1 只读探测 | 合成库 integrity_check | 真实 VPS 路径与 systemd |
| §2 业务备份 | `backup_db.sh` + 隔离恢复 | 生产 data 规模与权限 |
| §2 身份 dump | Docker `pg_dump -Fc` + 全新卷 `pg_restore` | 生产网络/磁盘 |
| §3 期初迁移 | 现役 `migrate_opening_balances` + `reconcile_user` | 真实用户集合 |
| §3 发布 | Core+`/users` 健康检查 | 反代 TLS、SMTP 真实投递 |
| §4 产品冒烟 | 部分（身份用户存在性） | 全浏览器链（C6/C7 已在隔离栈验收） |
| §5 回滚 | 业务 pre-cutover 恢复 + 卷销毁重建 | VPS systemd 回切 |

完整证据：`data/reports/c1-open-signup-store/d2-production/`。
