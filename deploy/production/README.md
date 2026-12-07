# biliup 生产配置模板（C1 开放注册）

> **执行人是 A，不是 D/C1。** D2 只交模板、脚本与预演证据；部署、密钥注入、
> 维护窗口与合并 main 均由 A 在验收后执行。

## 1. 这套配置解决什么

开放注册和商店上架，首次完成邮箱验证默认赠送 300 积分。
身份系统采用自托管 SuperTokens；版本与 C5/C6/C7 正式候选一致：

| 组件 | 版本 | 说明 |
|---|---|---|
| SuperTokens Core | `12.2.0` | `supertokens/supertokens-postgresql:12.2.0` |
| PostgreSQL | `16.10-alpine` | 身份库专用 |
| Python SDK | `0.31.3` | 由 `base/requirements.txt` 固定 |
| 生产域名 | `https://reader.example.org` | `legacy.example.org` 仅 301 兼容入口 |

**旧 `11.2.0 + 0.30.3` 不得进入生产。**

## 2. 架构边界（禁止混用）

```
                    ┌─────────────────────────────┐
  浏览器/插件  ───►  │ 反代 (TLS 终止)              │
                    │ reader.example.org     │
                    └──────────────┬──────────────┘
                                   │ 127.0.0.1:8765
                    ┌──────────────▼──────────────┐
                    │ api  (FastAPI + SuperTokens) │
                    │ 业务 SQLite  /state/data     │
                    └───────┬──────────────┬──────┘
                            │              │
              ┌─────────────▼──┐    ┌──────▼──────────────┐
              │ core           │    │ 业务 data/app.db    │
              │ SuperTokens    │    │ users/ledger/jobs   │
              │ 12.2.0         │    │ 产物/配置           │
              └─────────────┬──┘    └─────────────────────┘
                            │
              ┌─────────────▼──┐
              │ postgres       │
              │ 16.10-alpine   │
              │ 只放身份/会话  │
              └────────────────┘
```

- **身份库 = PostgreSQL**：会话、密码、验证令牌、找回密码。
- **业务库 = biliup SQLite**：`users.credits`、`ledger_entries`、任务、产物、审计。
  SuperTokens **不**保存余额；余额只在业务库，通过 L7 不可变账本对账。
- **禁止半套身份半套业务**：Core 不可用时受保护接口返回 503，不得回退手机号/PBKDF2。

## 3. 文件清单

| 文件 | 用途 |
|---|---|
| `docker-compose.yaml` | 生产栈模板：postgres + core + api（worker 可选注释） |
| `.env.example` | 密钥/路径占位模板；`cp` 成 `.env` 后由 A 注入真实值 |
| `api.Dockerfile` | 生产 API 镜像（web 内构建 + SuperTokens Python 0.31.3） |
| `base/` | 生产 API 基础镜像构建文件和固定版本依赖 |
| `CUTOVER.md` | **交 A 的维护窗口操作清单**（只读探测→备份→迁移→发布→健康检查→回滚） |
| `../../tests/test_core_regression.py` | 当前离线回归入口，覆盖账户、账本迁移和业务回归 |

从仓库根目录构建。第一条只在本地缺少 `biliup-c5-auth-poc-api:latest` 时运行。这个镜像标签沿用已有发布配置。

```bash
docker build -t biliup-c5-auth-poc-api:latest deploy/production/base
docker build -f deploy/production/api.Dockerfile -t biliup-prod-api:latest .
```

## 4. 密钥与占位说明

`.env.example` 中所有 `CHANGE_ME_*` 与空 SMTP 值都是占位。**D2 不写真实密钥。**

| 变量 | 谁提供 | 缺失时行为 |
|---|---|---|
| `POSTGRES_PASSWORD` | A 生成强随机串 | compose 启动失败（模板已强制） |
| `BLIH_TRUSTED_PROXY_PROOF` | A 生成 | 管理员操作全部 403 |
| `BLIH_SERVICE_TOKEN` | A 生成 | 内部批量脚本无法鉴权 |
| `SMTP_*` | **产品方** | 验证邮件不发出；开放注册无法完成验证后发放 |
| `HOST_DATA_DIR` | A 按 VPS 实际路径 | 业务库挂载错误 |

> ⚠️ SMTP 未到位前，**不得**把本地 mailbox 替身或占位密钥当已上线。
> 产品方输入清单见 `docs/spec-c1-open-signup-store-20260911.md` §5。

## 5. 与现有 systemd 部署的关系

当前生产是 `bili-learning-hub.service` + `bili-worker.service`（venv + SQLite）。
本模板是 SuperTokens 身份栈的目标形态。A 可按维护窗口选择：

**方案 A（推荐首发）——混合**：只把 postgres+core 放进 compose，API 仍走 systemd，
环境变量加 `BLIH_SUPERTOKENS_CONNECTION_URI=http://127.0.0.1:3567`，并打开 Core 的
`127.0.0.1:3567` 端口映射。业务 data 实体不动。

**方案 B——全容器**：`docker compose up` 起齐 api；先停用 systemd web，
worker 可继续 systemd（共用挂载的 data）或改为 compose worker（二选一，禁止双 worker）。

两种方案都必须：
1. 切换前完成身份 dump + 业务完整恢复集（见 `CUTOVER.md`）。
2. 切换后验证 Core `/users` 与 API `/api/health`。
3. 失败时按 `CUTOVER.md` 回滚到切换前可服务状态。

## 6. 离线回归与历史预演

```bash
python3 -m pytest -q tests/test_core_regression.py
```

D2 的历史隔离预演脚本可用 `git show 0ba85b34:scripts/c1_production_rehearsal.py` 查阅，证据位于 `data/reports/c1-open-signup-store/d2-production/`。生产切换仍按 `CUTOVER.md` 核验 PostgreSQL、Core 和业务数据恢复。

## 7. 健康检查口径

| 检查 | 命令/端点 | 预期 |
|---|---|---|
| PostgreSQL | `pg_isready` | accepting connections |
| Core 进程+DB | `GET :3567/users` | `{"status":"OK",...}` |
| Core 仅进程 | `GET :3567/hello` | `Hello`（**不足以**判定可接注册） |
| API | `GET /api/health` | 200 |
| 公开读 | `GET /api/videos` 匿名 | 200 |
| 受保护写 | 无会话 `POST /api/me/extension-authorizations` | 401 |

Core healthcheck 必须用 `/users`，不能只用 `/hello`——后者不访问 PostgreSQL，
也不完成 public tenant 初始化，早期并发注册会与初始化抢建 tenant。
