# M5 生产受控联调与定时切换操作卡

本卡是**待批准的操作方案**。M5 本轮只完成本地诊断、离线契约和恢复演练；没有连接生产执行发布、生成备份、改认证、改定时任务。实际执行者为唯一主开发 Codex；Gemini 独立复核，老板批准生产窗口后才执行以下切换。

## 1. 固定规则与停止条件

- 生产 VPS 是唯一数据事实源。每小时检查一次；没有内容变化则不传业务字节。动画发布后不追加同步。正在制作、上传、验证中的作品不能进入可用成品集合。
- 同步缓存不是周备。每周冻结一次；本地保留最近五个自然周，缺周明确显示，不能把一次新备份冒充过去缺的周。VPS 保留一份已完整验证的周点；本地验证成功后才允许清理远端旧点。
- 代码只在发布更新时归档，不做周期代码备份。最多五个代码实体；现役、直接回退目标、恢复链引用不能盲删。只含 data 链接的兼容壳不算旧网站代码。
- **代码回滚不回滚数据库**。数据恢复先落独立目录；覆盖生产库必须另行审批、排空写入并核对新写数据损失范围。
- 无挂载、规则指纹不一致、未知表、缺件、坏清单、混批、未知发布状态、过期认证均停止。严禁 `--allow-unverified-mount`、`--allow-partial-schema`、`--allow-shared-identity` 出现在生产调度。
- 本地只读服务不是完整网站后台，不提供任务、账号、积分写入。静态资产按 M4 登记及当前来源匹配提供，动态包保留 sandbox/CSP；HTTP 资源验证不等于全部作品的视觉验收。

## 2. 先做只读盘点，填完本次窗口记录

记录 Git 提交、现役 current、直接回退版本、源 data/config 实体、生产 Python/Node、发布入口与 PIN、在途任务/租约、维护状态、预约状态、保护点、磁盘余量、远端批次根。不得用本地历史 `release_channel.py` 的旧 12 路径/PIN 模型代替现役通道。

记录本机三份 plist、所调用脚本的 SHA、`launchctl print gui/$(id -u)/<label>`、日志末次成功时间，以及 SSD2 `mount/df/stat` 身份。不打印 EnvironmentVariables、凭据或配置正文。原脚本受 PIN 保护，改脚本与原受保护配置必须成组采用，不能仅更新 Git 就认为定时入口生效。

截至 2026-11-25 的本机只读诊断：

| 旧任务 | 真实观察 | 切换处置 |
|---|---|---|
| com.lego.bili-vps-restic-backup | 每小时，exit 1；内部 mirror-status 明确 SOURCE_INDEX / PROCESS_FAILED，子进程 exit 1，stdout 0B、stderr 26B，复制尚未开始；本地脚本 PIN 匹配 | 保留原任务与旧副本。未来经原受限身份只读核 `bili-backup-index-v1` 的服务端拒因，再决定修原入口或由 M5 替代 |
| com.lego.bili-vps-backup | 每小时，exit 1；日志明确远端快照生成失败 | 保留，不能称它正在成功备份；新通道完整验通后再退役 |
| com.biliup.pull-vps-data | 每日 05:00，exit 69；明确 BILI_LEGACY_EXPORT_DISABLED | 原固定 /tmp 导出已停用，不重开旧覆盖式导出；新镜像写独立目录 |

Restic 原始错误正文没有被旧有界采集器保留，不能从 26 字节猜成封号、容量或 SSH 认证问题。已确证的直接原因是**远端索引命令非零导致本机主动拒绝复制**；更下层原因须生产只读诊断，未关闭该待联调项。旧副本显示 stale，最近验证为 2026-11-06 06:42:26（北京时间），不能宣称无备份空窗。

## 3. M4 资产迁移和发布前置

先封存旧代码 Tag 和已验证数据保护点。用**旧 current 真实** `web/public/component-motion` 或对应完整历史目录作为来源，预先批准真实目标与冷存档地址：

```sh
python3 scripts/migrate_static_motions.py --source "$OLD_COMPONENT_MOTION" \
  --data "$PERSISTENT_DATA/motion/static" --archive "$COLD_STATIC_ARCHIVE"
python3 scripts/verify_static_migration.py --data "$PERSISTENT_DATA/motion/static"
```

这两个命令分别复制保全、只读核验。迁移遇已有不同字节必须停止，不覆盖。核原文件数/字节/全 SHA、绑定、清单，记录两个副本；不要删除旧件。新版 activate 在开维护/切 current 前再执行只读核验，缺清单、缺件、篡改或软链即拒绝。

正常发布仍走项目现役 `prepare → status → activate → receipt` 受管入口。部署新运维脚本前，需核现役服务端采用的对应 PIN/白名单/源前像，成组升级；本地历史模型不直接覆盖 VPS。明确把 `verify_static_migration.py` 纳入新候选，不能只复制 shell。`release_deploy.sh --dry-run` 可审过滤，但不是绕过现役受限入口的通用 SSH 授权。

发布源码排除 data/config、作品目录、报告和 `.workbuddy`；构建遇误放 public 的旧作品直接拒绝，代码归档发现作品或工具记忆也拒绝。公共框架、源码和自动测试留在 Git。

失败时先查同一 request 的可信回执及真实 current、维护、保护点、预约，未知不重发。已激活后需要回退代码时，用**原 state** 的正常 rollback 动作；原脚本保留健康验证及失败回退。恢复数据库不是该动作的一部分。

## 4. 首次真实单向联调（先手动，后定时）

远端导出身份仅允许 `export RID / weekly WEEK / prune N / prune-weekly N`，不接受路径；另一身份限制为批次根下 `rrsync -ro`。禁用通用 shell、转发、PTY，不共用两把身份。源端显式登记 BILI_SYNC_DATA_ROOT / EXPORT_BASE / REPO / PYTHON / MOUNT，生产 ALLOW_PARTIAL=0。冻结 M0–M4 规则和公共框架指纹，两端一致。

**必须只有一个客户端和一个串行调度器**。小时、周备共享同一 root/cache 和整链锁；从生成批次到拉取、校验、接受之前，不允许另一个设备、cron 或手工入口并发 prune。源端的动作锁不覆盖客户端 rsync 时段，不能靠它声称跨机已互斥。若要第二客户端，先实现有界 inflight 租约及清理避让反例，不能直接开调度。

以下变量先由本次盘点填入，未填不可执行；路径是互不包含的 SSD2 独立目录，严禁指向开发 data：

```sh
python3 scripts/sync/sync_once.py hourly --mode ssh \
  --root "$M5_ROOT" --cache "$M5_CACHE" --export-dir "$M5_EXPORT" \
  --allowed-root "$M5_PARENT" --allowed-mount "$M5_MOUNT" \
  --repo "$PINNED_REPO" --host "$EXPORT_SSH_ALIAS" \
  --rsync-host "$READONLY_RSYNC_ALIAS" --remote-export "$REMOTE_BATCH_ROOT" \
  --remote-data "$REMOTE_DATA_ROOT" --remote-keep 2
```

两 SSH alias 必须已在受保护配置绑定独立身份；不能使用普通账号回退。先校验同 rid/contentId/snapshotId/ruleFingerprint、双库完整性、全部引用/静态 inventory/选中作品 SHA、在途不可见。立即第二次执行应零业务字节/nochange。只读服务离线读字幕、梳理、专题、附件和两类动画资源；秘密/库/清单/未发布内容404，写请求405。抽检新动画与正式页 selected 包指纹一致。

首次周备同参数将 `hourly` 改 `weekly --week YYYY-Www --keep 5 --remote-keep 1`。确认远端冻结周号与本地一致；反复执行同周不改字节。远端旧点清理必须在本地完整恢复验证之后。无法建立完整恢复点则停止切换，不拿缺包的本机旧库替代生产全量验收。

实际恢复到独立空目录（先登记 SSD2 路径、空间预算）：

```sh
python3 scripts/sync/restore_point.py --point "$M5_ROOT/weekly/$WEEK" \
  --target "$RESTORE_NEW_DIR" --allowed-root "$RESTORE_PARENT" --allowed-mount "$M5_MOUNT"
```

核双库 integrity、逐文件 SHA、静态清单、完整文件数与周点完全一致，再启动仅回环只读消费者抽检。恢复工具不允许覆盖已有目标。完成后只清本次具名临时恢复目录，保留周点及小回执；不删任何历史资产。

## 5. launchd 平滑切换与回退（本轮未执行）

1. 只读保存三份原 plist 和 SHA，保留原配置、脚本、数据路径。先生成新 plist 候选，绝不覆盖旧 label。新调度只调用同一个受保护包装器、固定上述参数；每小时一次及每周固定一次，同 root 整链互斥。SSD2 缺失直接失败，不在内置盘创建同名目录。
2. 新通道手动完成两个小时批次（含一次 nochange）、一个真实周点及独立恢复、只读服务换代后，Gemini 核回执，老板批准退旧窗口。未满足时旧项原状，不把已加载当已健康。
3. 精确采用新 plist 后 `launchctl bootstrap gui/$(id -u) "$NEW_PLIST"`，核下一次真实触发成功。不要同时运行第二套 M5 root/cache。
4. 核旧任务无正在运行 PID 后，逐个 `launchctl bootout gui/$(id -u) "$OLD_PLIST"`；不删除旧 plist/脚本/备份。每条有回执，禁止 wildcard 批量停用。
5. 回退：先 `launchctl bootout gui/$(id -u) "$NEW_PLIST"`，确认新执行者已退出、无正在传输，再逐条 `launchctl bootstrap gui/$(id -u) "$OLD_PLIST"`。保留新镜像和周点供调查，不反向同步、不回写开发/生产库。**旧入口当前仍有已知失败，恢复旧调度不等于恢复成功备份**；必须核其首个成功回执，否则报数据保护降级。

## 6. 开放调度前验收清单

真实生产 SSH/rrsync、当前全量双库与全部动画、两端同规则、唯一串行调度、同周冻结/五周与远端一份、真实完整恢复、断网/脱盘/缺件保前代、读服务换代、原发布失败回滚、日志脱敏及容量界限，都需要逐项记录。M5 离线测试不能代替这些未执行的生产验收。
