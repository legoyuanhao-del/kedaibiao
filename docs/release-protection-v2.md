# 发布保护 v2：代码回退与数据备份分开

本机客户端启动前设置 `BILI_VPS_HOST` 为获授权的目标主机；该值须与私有客户端配置中的 `host` 一致，SSH 同时核验固定的 known_hosts。


新发布默认 `--protection sqlite --change code`，只做在线 SQLite 安全快照；有数据库迁移时显式使用 `--protection full --change migration`。模式在 prepare 的 plan 中冻结，activate/rollback 不能改。旧 v1 事务仍可查询，不能用新请求继续触发旧 Restic 写流程。

`scripts/release_control/` 来自本轮只读采集的现役 root/worker 基线。不要拿仓库历史 `scripts/release_channel.py` 覆盖线上入口。`release_remote_m4.sh`、Restic 引擎、保留脚本、历史第 94 代保持原样。新 shell 是独立的 `release_remote_v2.sh`。

- sqlite：每个 request/action 一份主库完整快照，记录来源 inode、plan SHA、文件 SHA、integrity。SQLite backup 包含已提交 WAL，副本收成独立 DELETE journal 文件。发布和显式 rollback 各有自己的切前保险；代码回退不把数据库回灌。
- full：固定 M5 导出/传输/周点/恢复验证模块，写 `/var/backups/bili-release-full-v2/<request>-<action>`，保留双库与全部引用附件，记录代码树、Python/Node 指纹。内部周号只用于该独立目录，不接触 M5 的正式周点/调度。配置与执行模块均外置固定 SHA。
- 根入口核真实 systemd invocation 与终态后才结算。切换日志独立于旧 Restic binding；不确定状态保留预约，同 request 查回执，不重复发布。
- 全局 sqlite 保留 5 份、full 保留 2 份。根入口结算后再按精确清单裁旧；当前/直接回退最新关联点、明确 hold、未结算点受保护，无法满足上限时拒绝继续分配并报告。旧独立 SQLite 副本须逐份核原回执、SHA、完整性及引用后纳管，不递归删除旧日期目录。
- 新代码实体另有 root `code-records` 可信发布证明。腾槽时仍核五槽、inode、当前/回退/M5/进程/数据库/配置引用；新槽查可信代码证明，旧槽仍查原 archive/index。保留原历史锚点，不删 Restic 对象。

## 成组安装与回退

先 `python3 scripts/release_control/fix_pins.py` 生成 helper/shell → worker → root 单向 PIN。安装使用 `group_install.py` 的固定六文件组，锁顺序 dispatcher → serial，无活跃事务；逐件 CAS 核旧 SHA，旧原件/权限写 root 回退目录，root 最后替换。仅管理 SSH 能调用安装器，项目发布身份仍只有四个固定动作。

外部 policy 升至 `bili-release-channel-policy/v2` 并保留旧 cachedAssetId、空间/历史/回退字段；新增 `releaseProtection` 固定 sqlite/full 根及 5/2 上限。新保护根 root:1001/0750；仅本 request 输出目录预建为 ubuntu:1001/0700；完成后 root 封存。protection.lock root:1001/0660。full-operations-pins.json 固定 M5 实体规则及所有执行模块和 Python/Node SHA，不引用漂移 main/current。

回退控制组前必须先用新工具正规回退代码到采用前实体，确认 ledger inactive 和 M5 固定实体仍在，再双锁还原整组。不能在 v2 请求未结算时只覆盖旧 root。安装中断的 prepared 记录仅允许每件仍精确等于 before/after 时复原。

## 本地验证

```
BILIUP_TEST_REPORT_DIR=<SSD2具名报告目录> python3 -B -m unittest discover -s tests/release_control -v
TMPDIR=<SSD2具名报告目录> python3 -B tests/unit_cases/release_channel.py ChannelTests
```

测试真实 SQLite、原子换链、根收尾、文件裁旧、完整 M5 恢复、成组安装/回退；systemd/HTTP/属主由隔离替身提供。Bash 演练只重定位固定 helper/verifier 路径，实际执行相同 shell 控制流与保护 CLI。历史 92–94 实采解析和旧失败/produced 兼容源码的独立复核记录在本轮不进 Git 报告。测试通过不代替生产发布/rollback/M5 回执。
