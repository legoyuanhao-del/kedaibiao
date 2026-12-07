# VPS 批量分析运维配方（18C / E10-A，2026-08-15 立）

> **唯一入口：VPS 上所有批量分析只由 `scripts/vps_batch.sh` 启动。**
> 不再允许临时 shell + `nohup` + 手工 export 令牌（2026-08-15 E5-2/C1 首次运行就是这么 401 零启动的）。
>
> ⚠️ **本入口不解决"Web 服务重启杀掉在跑 job"。** 分析执行仍在 uvicorn 线程内；
> `systemctl restart bili-learning-hub`、`sync_vps.sh --force` 都会当场中断批次。
> 根治是 E10-B（独立 worker/持久队列）。本配方只保证：批次一定带令牌启动、状态可查、断点可续、部署有机械拦截。

## 一次性安装（需 sudo）

```bash
cd /home/ubuntu/bili-learning-hub
bash scripts/vps_batch_install.sh
```

安装做三件事：拷贝 `deploy/systemd/bili-batch@.service` 到 `/etc/systemd/system/`、
把 Web 服务的令牌 drop-in（`/etc/systemd/system/bili-learning-hub.service.d/service-token.conf`）
**符号链接**到 `bili-batch@.service.d/`（令牌全机一份事实源，不复制）、daemon-reload。

**单元文件、命令行、journal、状态文件里都没有令牌。**

## 日常操作

```bash
cd /home/ubuntu/bili-learning-hub

# 启动（参数白名单：--file/--bvids/--classify-only/--force-classify/--fresh/
#  --dry-run*/--timeout/--poll/--server-poll/--server-grace/--max-retrigger）
# --file 清单允许空行 / # 注释 / 行首行尾空白 / CRLF，但每个实际条目必须是严格 BVID
#（BV + 10 位字母数字）；含非法行 → exit 4，批次不启动。
bash scripts/vps_batch.sh start <批次名> --file bvids.txt
bash scripts/vps_batch.sh start <批次名> --bvids BV1xx,BV1yy --classify-only

# 看状态（活跃批次列表 / 单批次 unit 状态 + 报告摘要）
bash scripts/vps_batch.sh status
bash scripts/vps_batch.sh status <批次名>

# 看日志（固定路径 data/batch-runs/<批次名>/batch.log）
bash scripts/vps_batch.sh log <批次名>

# 取消（进度已落盘；同名 start 即断点续跑）
bash scripts/vps_batch.sh stop <批次名>

# 机器可读活跃查询（部署脚本在用）：有活跃=打印名字+exit 0，无=exit 1
bash scripts/vps_batch.sh active
```

批次名规则：小写字母/数字/中横线，≤41 字符。

## 落盘布局（按批次名定位）

```
data/batch-runs/<批次名>/
  bvids.txt                    # 这批跑的 BVID（启动时快照，审计用）
  args.txt                     # 白名单参数，逐行（runner 不经 shell 展开读取）
  spec.json                    # 谁、什么时候、哪台机器启动的
  batch.log                    # 全部 stdout/stderr
  batch_run_<批次名>_state.json    # 断点续跑状态（每条即落盘）
  batch_run_<批次名>_report.json   # 收尾报告
```

## 失败语义

- 缺令牌 / 令牌值为空 / 读不到受保护配置 / 参数不在白名单 / BVID 清单含非法行 / 同名活跃 →
  **exit 4/5「批次未启动」，零 HTTP 调用**（systemctl start 都不会执行），不会留下"假装跑完"的记录。
- 令牌源校验：生产 drop-in 按 systemd `Environment=` 语法取值、去成对引号/转义后必须非空；
  只查到 key 名、值为空、引号空值（`BLIH_SERVICE_TOKEN=""` 等）一律视为缺失。
- 批次中途被重启打断 → state 在，`start <同名>` 续跑；逐条落库核对沿用
  `run_batch_new_pipeline.py` 既有语义。

## 部署协作

- `sync_vps.sh` 部署前自动查 `vps_batch.sh active`（老部署无此脚本则回退 pgrep），**fail-closed**：
  - 明确有活跃批次 → **拒绝部署（exit 3）**；
  - SSH 连接失败、`active` 查询异常、输出无法解析（exit 1 但输出非空）→ **同样拒绝部署（exit 3）**，
    绝不把"检查坏了"当成"没有活跃批次"；
  - 只有明确确认"无活跃批次（exit 1 且输出为空）"才允许同步。
  post-commit autosync 走同一检查。
- 被拦时的选择：① 等批次跑完；② `vps_batch.sh stop <名>` 主动停（state 已落盘，
  部署完同名 start 续跑）；③ 确认可弃 → `sync_vps.sh --force`（跳过检查、会杀批次，慎点）。

## 自检（不花钱）

```bash
# 干运行：零 HTTP/LLM，只走状态机——验证安装、落盘、续跑
bash scripts/vps_batch.sh start selftest --bvids BV0000000000,BV0000000001 --dry-run --dry-run-sleep 2
bash scripts/vps_batch.sh status selftest
bash scripts/vps_batch.sh stop selftest    # 或等它自己跑完
```

---

# E10-B 独立分析 worker（持久任务队列）

> 2026-08-15 立。**Web 只入队，worker 只执行**——Web 重启不再杀掉 queued/running job；
> worker 崩溃由租约过期 + 重排恢复。SQLite 持久队列，不引入 Redis/Celery。

## 架构与状态机

```
用户/批量 → Web API → create_job(kind, params) 入队（payload_json 持久化，立即返回 job_id）
                                   ↓
                          jobs 表 status='queued'
                                   ↓
                 bili-worker.service（独立 systemd，python -m app.worker）
                    原子认领（BEGIN IMMEDIATE + lease）→ status='running'
                    心跳续租（每 lease/3 秒）→ worker 崩溃后 lease 过期
                    执行 handler（从 payload 重建身份，不依赖 request contextvars）
                    终态：succeeded / failed（异常一律落 failed，绝不静默变成功）
```

- **原子认领**：`jobs.claim_next_jobs()` 用 `BEGIN IMMEDIATE` 拿 SQLite 写锁，多 worker
  进程并发时只有一方拿到 queued 任务，同一 job 同一时刻只有一个 worker 持有。
- **租约与恢复**：`recover_stale_jobs()`（worker 启动 + 周期巡检）把租约过期的 running job
  重排回 queued（attempts+1）；超过 `WORKER_MAX_ATTEMPTS`（默认 3）标 failed（可读日志）。
- **身份持久化**：入队时把 user 快照 + service_token_request 标记写进 payload_json；
  worker 执行时重建 `_current_user()`，不序列化闭包。API 层不返回 payload（含用户快照）。
- **至少一次执行**：崩溃重跑产生的新版本由 18B 版本链承接（新候选 supersede 旧版），
  不会有两个 worker 同时发布同一产物 id；租约丢失时执行结果不落 succeeded。

## 安装与运维

```bash
# 安装（幂等；worker 无令牌面，无需 drop-in）
bash scripts/vps_worker_install.sh
sudo systemctl start bili-worker.service
systemctl status bili-worker.service
journalctl -u bili-worker.service -f

# 环境变量（默认值）
WORKER_CONCURRENCY=1      # 并发槽位数（2 核 VPS 默认 1）
WORKER_POLL_INTERVAL=2    # 无任务轮询间隔（秒）
WORKER_LEASE_SECONDS=900  # 单 job 租约
WORKER_STALE_AFTER=1800   # 租约过期判定失联
WORKER_MAX_ATTEMPTS=3     # 单 job 最多重试
```

## 部署护栏（sync_vps.sh 更新）

- 普通同步先查两件事：`vps_batch.sh active`（批次）+ `check_worker_active`（读 VPS 本地库，
  统计 `status='running' AND lease_until >= now` 的 job 数）。**任一活跃 → exit 3 拒绝**，
  发生在 rsync 之前。
- `--force` 会跳过两道检查并重启 web + worker——会中断在跑 job，风险显式承担。
- 同步完成后自动 `systemctl restart bili-worker.service`（普通路径已确认无活跃 job，安全）。
- 过渡兼容：老库 jobs 表无 `lease_until` 列时 `check_worker_active` 视为 0（老系统无 worker），
  部署后新代码首启自动补列。
