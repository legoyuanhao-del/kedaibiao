# 阶段四第一批：链接、运营名额、积分卡密与 UP 主申诉

本批只在隔离工作树开发，四个提交待 Gemini 和老板验收；未合入 main、未部署、未开启公众账号，插件候选为 0.1.55（未打标签）。

## 接口和使用方式

- `POST /api/videos/resolve-link`：`{text}`。返回 `found / choose_part / not_found / blocked / invalid / resolve_failed`；已收录多 P 不猜 P1。手机列表顶部、桌面左栏提供入口。未收录时给电脑端安装步骤和现有插件下载入口。
- `GET /api/ops-status`：公开运营开关、按北京时间每日 03:20 切换的今日名额及分析/动画队列人数；0 表示不限，限额未启用不展示余量。
- `GET/PUT /api/admin/ops-settings`：独立管理员运营面板。配置存在数据库，即时生效并留审计。关闭动画申请只挡新 POST，不影响已有播放器。
- `GET/POST /api/admin/redemption/batches`：批次列表/生成；单次 1–500 张。
- `GET /api/admin/redemption/batches/{batch_id}`：仅掩码及核销状态。
- `POST /api/admin/redemption/batches/{batch_id}/void` 和 `POST /api/admin/redemption/batches/{batch_id}/codes/{code_id}/void`：整批/单张作废未核销卡密。
- `POST /api/me/redemption` 接收 `{code, expected_user_id?}`，正常已验证用户核销。新版网页附上当前账号编号，若会话已在其他页面切换则拒绝核销。收款账号始终取自服务端会话。沿用公众账号开关及 M0 登录门禁。账号页成功后刷新余额、流水。卡密不存在、已用、作废或过期用同一错误提示。
- `GET/PUT /api/admin/creator-blocks/{mid}`：查询/修改申诉状态。输入 `status: pending_hidden | blocked | withdrawn`、`reason`、`evidence_note`。仅按数字 mid，改昵称不绕过。后台可核对原作者和收录篇数、查看审计。
- `/api/videos/by-bvid/{bvid}/status`：屏蔽时返回 `creator_blocked: true`；可带 `mid` 判断尚未收录的当前作者。公开详情隐藏返回 404 + `CREATOR_BLOCKED`，收录/分析/动画写入返回 403 + 同代码。插件缓存这一明确拒绝，不回退 B 站、不自动重试。换视频/身份或刷新页面后重新核验。

管理接口沿用独立管理员会话与私有来源 proof，普通账号不能调用。新精确 method/route 已加入应用 registry；**未来部署仍须同步现役私有桥精确路由合同，本轮没有改服务器桥或扩大公网入口**。管理页面复用原 `/admin` 独立会话入口。所有本批响应禁止缓存，卡密明文只在生成响应和本次页面内存下载中出现；遗失响应不能再次取明文，可核对批次后作废重建，不能盲重发生成请求。

## 八张新增表，既有表不改

| 模块 | 独立新增表 |
|---|---|
| 运营 | runtime_ops_settings、runtime_daily_admissions、runtime_ops_audit |
| 卡密 | redemption_batches、redemption_codes、redemption_failures |
| 申诉 | creator_blocks、creator_block_audit |

DDL 唯一放在 `server/app/core/stage4_schema.py`，启动只执行独立 `CREATE TABLE/INDEX IF NOT EXISTS`，不对现有 81 张 SQLite 表增列、改约束或删除数据。日名额占用与任务、账本预占共享同一 `BEGIN IMMEDIATE`；重复使用在途任务不占新名额，失败事务回滚不扣积分。注册明确失败释放占名及名额，Core 返回未知时保留占名，避免同一身份重复创建。

卡密核销在同一事务内由 active 原子转 redeemed，然后走原积分账本 `voucher:{code_id}`；失败整体回滚。失败计数按用户与 IP 双维度独立持久化：10 分钟 5 次后锁 15 分钟。IP 使用服务器已建立的可信反代来源，不读取任意客户端伪造头。生成只保存 HMAC 与掩码，不存明文卡密。

屏蔽只改新增状态表。公开读统一消费 `_visible_video_condition`，原文章/字幕/分析/动画文件均保留；原导入者也不能绕过屏蔽。后台可查询管理，撤回恢复原结果。动态播放器/嵌播沿现有冻结来源判据拒绝，静态作品路由按所属视频拦截，公共播放器代码本身仍可读取。

## 外部配置与同步边界

- `BLIH_VOUCHER_PURCHASE_URL`：可选 http(s) 购买链接，不填隐藏；不硬编码发卡店或个人账号。
- `BLIH_VOUCHER_HMAC_KEY`：至少 32 字符的受保护实例密钥；未设置时生成数据根 `.redemption-key`（当前用户持有、0600、原子生成）。上线前应配置稳定密钥并在受保护配置备份中保全。**M5 数据库/业务附件同步不等于密钥备份**；丢失/擅自更换密钥会使未核销卡密无法验证。密钥不得写 Git、普通报告、CSV 或日志。
- 新八表已纳入 M5 operational/sensitive 合同，不经只读网站暴露；按固定版本规则锁更新后才能读取新全量库。原 2026-W48 周点及生产定时均未动。同步源码继续使用真实应用可见性函数，屏蔽后的文章/动画不会进入公开投影。
- 链接解析不使用 Cookie、不访问非白名单跳转，DNS 全地址检查后固定 IP 连接；每个请求最多 2 跳、3 秒总等待。轻量 IP 限流是单服务进程有界内存（20 次/分钟，最多 4096 来源），重启会清空；不是跨多实例风控服务。

## 验证入口

`bash tests/run-core.sh`（Python + 网站 Node + 插件 Node）；`npm --prefix web run build`。

四模块定点：`tests/test_stage4_link.py`、`tests/test_stage4_ops.py`、`tests/test_stage4_vouchers.py`、`tests/test_stage4_creator_blocks.py`。合成真库、真播放器、合法私有管理员会话与同事务账本用于验边界；不会连接生产 VPS、真实业务库或付费模型。页面 Node/编译校验不代替 Gemini 黑盒与老板界面终验。

## 周期预算（2026-11-29）

`cycle_budget_articles=0` 不启用、`cycle_alert_ratio=0.8`；开启预算或后台「开启新周期」由服务器记录 UTC 起点 `cycle_started_at`。按该周期 `jobs.succeeded` 的正式分析链任务去重 `video_id` 计数，A/B与重试不重复计篇，失败/在途不计；这是完成篇数预警，不是 Token 账单或新限流。相同秒内已完成任务记录在设置 JSON 的内部边界集合，重置不会误计旧任务，也不删任务/文章。后台显示比例及提醒，公开申请和日名额判据均不依赖预算；配置持久化复用原表，无新增DDL。
