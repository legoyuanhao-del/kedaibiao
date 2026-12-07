# M0 本机实启复验

在有仓库根目录 Python 和 Web 依赖的版本上执行。Mac 的专用 Colima 实例需已在运行，Docker context 必须是本机 Unix socket，且已有 `supertokens/supertokens-postgresql:12.2.0` 和 `postgres:16.10-alpine`。脚本使用现有虚拟机和镜像，每次建一套独立容器、内部 Docker 网、内存 PostgreSQL 和临时 SQLite。退出会关停当次服务并清理这些资源。

```sh
npm --prefix web run build
mkdir -p data/reports/m0-closure-20261125/live
.venv/bin/python tests/m0-live.py check \
  --report data/reports/m0-closure-20261125/live/gemini-checks.json
```

默认使用本机回环 `8815` 提供站点，`8826` 转发到当次新 Core。两者需空闲。换环境可用 `--docker-context`、`--ssh-config`、`--ssh-host`、`--app-port` 和 `--core-port`。当前项目默认从根目录向上查找已有 Colima 配置 `data/reports/auth-rt-1023/_lima/colima-a/ssh.config`。搬迁后直接传独立 VM 的配置路径即可。

## 独立操作开关双态

```sh
.venv/bin/python tests/m0-live.py open --interactive \
  --report data/reports/m0-closure-20261125/live/gemini-open.json

.venv/bin/python tests/m0-live.py closed --interactive \
  --report data/reports/m0-closure-20261125/live/gemini-closed.json
```

每次启动会显示站点地址、临时账号文件和本机测试收件箱。两条命令可依次运行，或给第二条指定另一对空闲端口。开放态可在网页上注册自定用户名，邮箱必须以 `@preview.example` 结尾。验证、换邮和找回邮件均经过应用正式 SMTP 适配器发送到当次回环收件箱。打开箱内最新 `.eml` 的正文，复制测试链接到当前站点。邮件和账号文件仅供本次进程使用，退出时销毁。关闭态可直接验证注册、登录、分析和动画申请的拒绝结果。独立管理员的两项证明头取自临时账号文件，随管理员登录和后续 HTTP 请求发送。

去掉 `--interactive` 就运行只读预览。若要复看完整闭环生成的**已发布合成动画**，在一键自检命令后追加 `--hold closed` 或 `--hold open`，结束后会留下对应只读页面 `/video/801?tab=motion`，按 Ctrl+C 退出。单独开 `open` 或 `closed` 会创建新库，只有合成文章和未转正原料样本。

## 自检口径

真实 Uvicorn 同时提供生产构建、页面路由和 API。自动自检用 HTTP 驱动身份、邮箱、受限授权、动画制品校验和积分账本。改密清理恢复使用预先写入临时库的中断状态，恢复请求与密码确认通过真实应用和 Core。动画场景与验收材料均为合成夹具，验证的是封包、权限、可读性和账本，不代表作品视觉验收。自动报告只保留断言和 HTTP 状态。
