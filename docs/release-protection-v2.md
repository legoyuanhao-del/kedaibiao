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

## 结案备份的同内容共用

两个发版备份根各自共用 SHA-256 和字节数完全相同的载荷。SQLite 根只处理结案点的 `app.db`。FULL 根只处理 `point/` 里的结案载荷，清单、元数据、SQLite WAL/SHM/回滚日志保持原件。带非空边车文件的 FULL 数据库也保留独立实体。旧 Restic、历史迁出点、其他业务根和普通小时及周备走各自的规则。

根结案前已生成 SQLite、随后在代码切换和 FULL 保护点创建前失败的交易，可能拥有一份已验收的 SQLite 备用件，同时保留原失败结果。仅在根签发的失败结案、切换前退出审计、原回执和备份登记全部吻合时，接受这份独立 SQLite 并计入原来的五点。它保留原 inode，永久排除共享，缺失或篡改上述凭证时停止相应去重。 `audit` 在 `independentPreswitchSQLitePoints` 单列这类点的数量。

发布保护仍保留 5 个 SQLite 点和 2 个 FULL 点。备份路径、登记、原回执和回退指向继续有效。备份文件发生受控实体变化时，root 在该备份根的 `deduplication.json` 记下原 SQLite 回执的摘要以及物理文件的设备和 inode。程序核实文件名册、所有权、只读权限、准确链接数和 SHA。存在额外链接、未结案输出或物理文件变化时拒绝继续。共享文件是 root:1001/0440，普通 `file_pin()` 继续拒绝任何多链接文件。

管理端本地固定入口使用已安装的保护助手。它取得 dispatcher → worker serial → protection 三把已有锁，并核准发布预约为空。控制组先按上一节安装，安装阶段不打开数据去重。

```
/usr/bin/python3 -I -B /usr/local/libexec/bili-release-channel/release_protection.py --backup-sharing audit
/usr/bin/python3 -I -B /usr/local/libexec/bili-release-channel/release_protection.py --backup-sharing plan
/usr/bin/python3 -I -B /usr/local/libexec/bili-release-channel/release_protection.py --backup-sharing merge
/usr/bin/python3 -I -B /usr/local/libexec/bili-release-channel/release_protection.py --backup-sharing audit
```

`audit` 逐件复核登记、原回执和双库完整性。首次转换前它沿用单链接及原 inode 验证。 `plan` 只读，报告可合并文件数量和逻辑字节。实际腾出的磁盘分配块单独实测。 `merge` 分根保存操作计划，再逐个原子更换文件。首轮前保留根的登记和审计报告，逐点核审核过的备份身份和原回执摘要。首次转换后在隔离目标复原两个 FULL 点和五个 SQLite 点，再对照原始清单与摘要。后续在已有成功结算的轮换末尾自动复用重复文件。

`merge` 中断时使用相同命令续跑。 `resume-retention` 接续已登记且被移入退役暂存目录的清理，再按原保留数进行核验。遇到内容或边界报错，保留现场，复核具体文件和账本后恢复。 `disable` 停止下一次自动共用，已共用备份继续受新验证器读取。 `split` 关闭自动共用并恢复成独立文件。它先核剩余实际磁盘空间足以容纳额外完整副本和 1 GiB 余量，并持久记录每份已核副本的实体；中断时重复 `split`。

旧控制组只认识原 SQLite inode。拆分能够恢复独立的同字节文件，已经被文件系统回收的旧 inode 仍需用新验证器读取根内转换记录。回退到不识别该记录的控制组之前，须等最后一条迁移后的 SQLite 记录依正常策略退出轮换，或回退到包含新验证器的兼容控制组。新版分组安装器会对此做检查。
