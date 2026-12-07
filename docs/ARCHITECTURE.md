# 课代表架构导览

## 先跟一条读者路径

1. 插件在 B 站视频页拿到 BV、分 P 和字幕，读者确认收录。
2. Web 后端把来源、视频、字幕和归宿写入 SQLite。
3. 读者打开视频详情，接口按身份、归宿与当前正式版本返回可读内容。
4. 生成请求带上目标视频和缺失步骤，服务端报价、预占积分并登记任务。
5. Worker 从同一个 SQLite 队列领任务，调用模型，保存正式产物并结算。
6. 网站和插件可以读取同一份正式解读。动画另有制作、装配与来源校验。

建议前十分钟读下面的目录和术语，再跟一次入队与结算，最后看同步和测试。

## 目录与责任

| 目录 | 从哪里开始 | 它负责什么 |
| --- | --- | --- |
| `server/app/main.py` | `create_app` | 初始化数据库，安装中间件，挂载 API 与构建后的站点。 |
| `server/app/api/` | `routes.py`、`shared.py` | HTTP 路由、身份上下文和共享的公开可见性判据。 |
| `server/app/core/` | `config.py`、`database.py` | 运行目录、配置、SQLite 连接及事务提交。 |
| `server/app/services/` | 按下表中的业务名检索 | 分段、分类、解读、账本与动画各自维护写入规则。 |
| `server/app/worker.py` | `Worker` | 独立进程消费持久任务，负责认领、续租与停止。 |
| `web/src/` | `main.js`、`motion-embed.js` | 主站 Vue 应用和插件嵌入动画的独立入口。 |
| `web/public/component-motion/` | 公共脚本、字体、许可 | 随网站发布、可按指纹核验的公共播放器。 |
| `extension/` | `manifest.json` | 浏览器内容脚本、后台服务、阅读渲染与选项页。 |
| `scripts/sync/` | `baseline.py`、`sync_once.py` | 从源端导出、单向传输与恢复点，复用正式可见性规则。 |
| `scripts/release_control/` | `release_channel.py`、`release_protection.py` | 对代码发布计划、保护方式、激活和回滚做校验。 |
| `scripts/identity_backup/` | `backup.py` | PostgreSQL 身份库的日备与独立拉取。 |
| `config/` | `llm.example.json` | 可分发的示例与提示词；真实模型配置在本机。 |
| `tests/` | `test_core_regression.py` | 合成业务场景、接口合同、队列和存储回归。 |

业务资产根由 `BLIH_DATA_DIR` 决定。SQLite 主文件为 `app.db`。
开源克隆首次启动时生成自己的数据目录。动画作品、归档和交付回执另存。
账号身份数据库由 Core 管理。仅复制业务 SQLite 无法恢复邮箱登录能力。

## 页面、代码与数据库词典

| 读者看到的名称 | 在代码里找 | 持久化和判据 |
| --- | --- | --- |
| 分段概要 | `paragraph_summary.py`、`paragraphSummary` | `summaries` 中的 `quick`、`paragraph`、`paragraph_complete` 由服务组合为概要和时间轴。 |
| 要点速览 | 详情页 `points`、`StructuredSummary.vue` | 读取正式梳理的 `summaries.content_json` 结构字段，与旧观点卡分开。 |
| 全文梳理 | `formalSummary`、`formal_summary` | `summaries.summary_type='formal'` 对应 Markdown 正文及结构数据。 |
| 专题解读 | `typed_analysis`、`version_chain.py` | `analyses` 保存正文和结构，按视频取当前正式版本。 |
| 重点逻辑动画 | `motion_tasks.py`、`MotionEmbed.vue` | `motion_tasks` 记录任务，`motion_attempts` 记录尝试，`motion_artifacts` 指向作品。 |
| 非知识类 | `classification_v2.py`、`isNonKnowledge` | 当前 `video_classifications.knowledge_status='non_knowledge'`；旧数据另有显示回退。 |

“专题组件”是专题解读里的结构化阅读内容。“动画”需要额外的制作输入与对应来源。
页面的 `quick`、计费的 `P`、视频来源的第几 P 分属不同字段。
查一条记录时先用 BV 和页码确认对象，再看它关联的内部 ID 和当前版本。

## M0 身份与 AI 处理费

- 账号会话经 SuperTokens。网站使用 HttpOnly 会话，浏览器端的扩展授权有单独的作用域和撤销路径。
- 默认 `BLIH_PUBLIC_ACCOUNTS_ENABLED=false`。读者仍可检索和阅读现有公开内容。
- 管理权限还经过私有反代的设备证明，判据在 `mature_auth.require_private_proxy_owner`。
- `mature_auth.py` 负责身份映射。读取已有账号时应避免在 SQLite 上争写锁。
- 拿到账号、完成邮箱验证、获赠积分是不同状态；重复验证不能重复赠分。

计费入口在 `services/credit_ledger.py`。一次生成先产生报价快照，再预占可用积分。
现有成品直接读；只对缺失步骤报价，成功交付才结算，失败按结算规则释放预占。
价格按入库字幕字数分档。回看一单时使用当次快照，后续调价不会回写旧单。

| 业务步骤 | 对外分项 | 查账时注意 |
| --- | --- | --- |
| 分段概要 | `P` | 旧账本字段的约束要求物理存为 `A`，计费键以 `:P` 结束，报价快照保留 `P`。 |
| 全文梳理与分类 | `A` | 普通 `A` 档按其报价处理；非知识结算按规则退款。 |
| 专题解读与组件 | `B` | 已有正式产物时不能重复收费。 |

展示账务分项复用 `LEDGER_DISPLAY_SEGMENT`，仅按物理列汇总会把分段费用算进全文。
变更该流程时同时核对预占、积分流水、账户余额与重复请求。

## M1 收录与多 P 归宿

插件页面脚本识别 BV/P，后台代理受限请求。服务端再次核对页码和来源。
公开业务键与内部行 ID 的转换在 `server/app/core/video_key.py`。
上传字幕与查询已收录状态要区分同一 BV 的不同 P。
多 P 是否已知还要看来源声明，不能仅凭“目前只收了一页”判断为单 P。

- 已知多 P 且归宿未定时，原始分 P 是临时原料，对公开列表与读者详情隐藏。
- 选择合并后对外展示合并单元，原始分 P 继续用于来源追溯。
- 明确独立转正的分 P 作为资产可读可分析，明确废弃的分 P 仍隐藏。
- 普通单 P 仍可见。`source_type='part'` 单独不足以决定隐藏。
- 共用判据在 `api/shared.py` 的 `_visible_video_condition`，还会检查作者屏蔽状态。

## M2 / M3 分析、分类与版本

分段服务优先利用可用官方材料，按来源标注概要和章节。
全文梳理生成后，分类结果绑定到有效的分类树。
知识类视频须有当前已发布树上的有效节点，深度 `depth >= 2` 才可放行专题。
一级学科需要细分；二级内容簇可放行；三级用于更细的检索。
核对 `classification_v2.py` 中的节点有效性和祖先关系。

非知识类保留收录状态并显示说明，停止自动生成，读者可以向管理员留言。
模型安全拒答会成为独立的复核事项，消费端读取拒答状态，避免重复提交。
专题写作和结构整理分步进行，`prompt_composer.py` 为它们组装输入。
`version_chain.py` 维护正式线与当前版本，`analyses.id` 最大本身不能证明可见。
切换当前版本后，动画也要重新核对来源绑定。

## Worker 与事务提交

1. Web 保存 `jobs` 记录和任务参数，返回任务 ID。
2. Worker 原子认领任务，记录执行者与租约到期时间。
3. 执行时绑定当前任务的租约上下文，心跳续租。
4. 业务产物提交前，`core/job_lease.py` 在原事务连接上检查执行者、运行状态和有效期。
5. 失去租约会回滚这次业务写入；新的执行者可处理过期任务。
6. 重启 Web 不应取消 Worker 已认领的任务。

排查排队时间先看 Worker 是否与 Web 指向同一个数据目录，再看并发、重试和租约。
仅看模型请求成功不足以判定交付，继续核对产物、任务状态和结算记录。

## M4 动画与两种前端构建

制作输入冻结当前专题和来源指纹。制作端交固定文字块、画内场景与步骤。
收件器验证结构、来源和文件，重复提交按同一任务及尝试处理。
已整合、当前被选中、读者宿主实际可播是三个可分别验证的状态。
v2 使用固定的画内表单和运行框架；历史作品按原版本、原指纹解释。

- 网站构建由 `web/vite.config.js` 生成主站及 `motion-embed` 两个入口。
- 嵌入入口单独启动，只读页面提供的动画数据，不初始化网站账号和路由。
- 插件阅读面板的源码在 `extension/reader/`，打包入口为 `build.mjs`。
- 插件打包复用 `web/node_modules` 的 Rolldown 与 PostCSS，产物是扩展自身的 JS/CSS。
- 改网站后运行 Vite 不会自动重打商店插件。插件有独立的版本、权限与打包周期。

## M5 发布、同步与恢复

发布计划经本机客户端交给受控通道，服务端核对清单、基线、目标及回执。
代码更新与数据库结构变更采用不同的发布保护方式，见 [发布保护](release-protection-v2.md)。
同步侧从源库按正式可见性规则选数据，动画还要核对来源绑定与依赖。
`scripts/sync/baseline.py` 计算业务规则及播放器文件的指纹；改到这些文件会改变同步基线。
恢复投影失败时核对缺失依赖和回执，再从受控入口重试。

业务镜像与周恢复点由 `scripts/sync/` 管理。身份库单独走 PostgreSQL 日备。
服务端校验导出归档，本地客户端按日期和 SHA 拉取，重复同一归档可复用。
`pg_restore --list` 检查归档目录，恢复后能否登录还需要独立恢复环境验证。
配置与保留规则见 [身份备份手册](identity-backup-runbook.md)。

## 环境变量速查

| 分组 | 变量 | 读取位置 / 生效时间 |
| --- | --- | --- |
| 业务数据 | `BLIH_DATA_DIR` | `core/config.py`，Web 与 Worker 启动时。 |
| 公众账号 | `BLIH_PUBLIC_ACCOUNTS_ENABLED`、`BLIH_SUPERTOKENS_CONNECTION_URI` | `public_account_mode.py`、`mature_auth.py`。 |
| 站点源 | `BLIH_API_DOMAIN`、`BLIH_WEBSITE_DOMAIN`、`BLIH_ALLOWED_ORIGINS` | 身份回调与跨域配置。 |
| 站点展示 | `VITE_AUTHOR_HOMEPAGE`、`VITE_CONTACT_EMAIL` | 构建网站时，由部署方提供公开值。 |
| 赠分与定价 | `BLIH_SIGNUP_BONUS_AMOUNT`、`BLIH_PHASE1_PRICES_JSON` | 积分服务。 |
| 投递 | `BLIH_EMAIL_PROVIDER`、`BLIH_SMTP_*`、`BLIH_SES_*` | 账号投递适配层，见 [发信说明](account-mail-configuration.md)。 |
| 模型 | `QWEN_API_KEY`、`DEEPSEEK_API_KEY`、`MIMO_API_KEY` | 文本模型配置解析；正式路由另由任务配置指定。 |
| 队列 | `WORKER_CONCURRENCY`、`WORKER_LEASE_SECONDS`、`WORKER_MAX_ATTEMPTS` | Worker 进程启动时。 |
| 本地开发 | `API_TARGET`、`VITE_API_BASE` | Vite 开发代理目标与网页 API 前缀。 |

## 修改前查哪组证据

- **历史数据**　21 张二期历史表只读保留。改启动、迁移、删除或清理时，检查旧表结构和历史行，运行 `test_phase2_history_guard.py`。
- **新旧建库一致性**　`test_m0_schema.py` 对照固定旧版源码，用新库和合成旧库比较列、约束、索引与行摘要。
- **认证与备份**　`test_mature_auth_read_lock.py` 检查已有身份读取，`test_identity_pg_backup.py` 覆盖日备与拉取边界。
- **跨模块行为**　`test_core_regression.py` 启动隔离进程，覆盖真实 API、任务链、同步和恢复。
- **读者页面**　执行 `npm --prefix web test` 与 `npm --prefix web run build`，后者验证两个网站入口。
- **插件契约**　执行 `node --test tests/extension/*-test.mjs`，涵盖授权、收录和阅读展示。
- **数据与代码交付**　仅分发跟踪的代码、示例和测试夹具。业务数据库、密钥、动画作品和现场报告另存。
