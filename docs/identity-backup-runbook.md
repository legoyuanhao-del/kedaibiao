# SuperTokens 身份库日备

这条任务读取容器中的身份 PostgreSQL，和站点 SQLite、M5 小时同步及网站发版分开。每天 03:40（北京时间）服务器备份，Mac 在本地时区 04:10 拉取最新日备。两端以日期目录为一次提交点，内含定权的归档、校验文件和验证摘要。

## 服务端

1. 复制 `scripts/identity_backup/server.example.json` 为受保护的实际配置，填写独立身份库的容器名、数据库、备份目录和容量。根目录须由运行用户持有且权限为 `0700`，配置和归档为 `0600`。从容器 Unix socket 用既有库角色运行 PostgreSQL 工具。程序不读取密码文件。
2. 安装 `backup.py` 及两个 systemd 文件。服务环境应指定 `BILI_IDENTITY_BACKUP_CONFIG`。管理员手动触发 service 并核对 journal 后再启用 timer。
3. 给拉取端一个独立 SSH 公钥。服务端对该公钥设置 `restrict,command="固定的 ssh-read.sh 路径"`。为该读取身份的 sudoers 规则只允许 `ssh-read.sh` 内的整条 Python 命令，含固定 `export` 和配置路径。脚本与配置须由 root 管理。客户端只能请求 `latest` 或 `archive YYYY-MM-DD SHA256`，后者只返回校验匹配的日备。禁止给读取身份额外 sudo 或源目录写权限。

VPS 保留 7 份日备，目录上限 512 MiB。旧的非日期基线同样占用容量，轮换时保留。新归档前按 PostgreSQL 当前占用预留两倍加 8 MiB，并为目录和少量元数据预留空间。实际导出受预约字节限制，超过目录上限或磁盘余量不足会非零退出，记录到 systemd journal。

## Mac 拉取

1. 在指定 SSD 的现有挂载点下单独建立 `0700` 父目录，填写受保护的客户端配置及卷 UUID。具体备份目录必须是父目录的直接子目录。启动时核验真实挂载、卷标识及设备号；父目录只由交付时创建。
   若物理卷关闭了所有者权限检查，先在该 SSD 的独立目录创建加密 APFS sparsebundle，用 `hdiutil attach -stdinpass -nobrowse -owners on` 挂载并在加密卷里建存储父目录。用 `encrypted_storage` 提供 `image`、映像卷的 `mount`、`volume_uuid` 和受保护的 `key_file`，顶层 `mount` 仍是物理 SSD。脚本仅在物理盘已挂载时才解锁映像，并复核映像实际来源、加密和所有者权限。映像挂载路径由系统管理，备份字节实际落在 SSD 的映像里。
2. 配置单独的 SSH host alias、只读密钥和已核对的 host key。运行 `python3 -I -B backup.py pull --config <客户端配置>`。归档 SHA-256 和同包校验文件须一致，有本机 `pg_restore` 时再比对目录表数。若本机没装工具，收据标明仅核了远端目录校验和本机哈希。
3. 将 launchd 示例的三个路径替换为实际值，用对应用户的 LaunchAgents 安装，查看 last exit 和系统日志中的 `bili-identity-backup`。备份根不含日志目录。重复运行且日期、哈希均一致时跳过归档下载和写入。SSD 默认保留 30 份，目录上限 2 GiB。使用容量为 2 GiB 的加密映像时，将内卷余量另设为 64 MiB，物理盘仍保留 1 GiB 空闲，以容纳文件系统开销及在途写入。

手动和定时运行走同一入口。失败时保持最后一份合格恢复点，未完成的暂存不会成为正式日期目录。发现格式未知或被篡改的目录时程序拒绝继续。检查结果至少应有日期、SHA-256、验证模式、保留数和实际占用。

## 恢复核对

在授权的隔离环境先用 `sha256sum -c identity.pgcustom.sha256`（macOS 使用 `shasum -a 256 -c`），再执行 `pg_restore --list identity.pgcustom`，与摘要中记录的表数核对。需要恢复演练时使用独立 PostgreSQL 和不同数据目录，先准备所需角色。身份库中包含认证材料，恢复点和恢复输出均按私密数据处理。
