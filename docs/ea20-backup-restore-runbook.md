# EA-20 恢复集操作卡

此操作卡只描述备份与隔离恢复，不执行 VPS 部署。正式发布时由 A 在维护闸门已开启、运行任务自然完成后执行。

创建恢复集（生产目录实际路径由 A 在 VPS 只读探测后替换）：

```bash
cd /home/ubuntu/bili-learning-hub/current
scripts/backup_db.sh --backup-root /home/ubuntu/bili-learning-hub/backups
```

成功条件不是脚本退出或出现目录，而是目标恢复集同时存在 `manifest.json` 与 `.complete.json`。后者只会在两个 SQLite 通过隔离恢复与 `PRAGMA integrity_check` 后写入。缺少 `data/llm_calls.db` 会明确失败，防止形成只有主库的假恢复集。

检查某一恢复集，且把恢复内容保留到一个**不存在的隔离目录**供人工检查：

```bash
scripts/verify_backup_restore.sh \
  --backup-dir /home/ubuntu/bili-learning-hub/backups/recovery-YYYYMMDD-HHMMSS \
  --restore-dir /home/ubuntu/bili-learning-hub/restore-check-YYYYMMDD
```

恢复检查绝不覆盖运行中的 `data/`。恢复集包含：`app.db`、`llm_calls.db` 的一致性快照、约定的 `data/analyses`/`analysis`/`exports`/`export` 以及 `library` 产物目录，以及配置白名单。`config/llm.json`、`.env` 和密钥文件不进入备份；配置采用白名单而非“尽量排除”的黑名单。

固定名称的计划任务若发现没有 `.complete.json` 的同名目录，会清除该残缺目录并完整重做；已经有完成标记的目录绝不覆盖。先用 `--dry-run` 核对路径与动作，`--help` 可用于系统任务自检。
