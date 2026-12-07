# 本机只读终验

在主仓根目录执行：

```sh
.venv/bin/python scripts/local_readonly_preview.py
# 明确选其它已登记空闲端口时：
.venv/bin/python scripts/local_readonly_preview.py --port 18825
```

默认只监听 `127.0.0.1:18825`，端口占用立即拒绝，不关闭其它服务。先构建 `npm --prefix web run build`。没有 `.venv` 时可使用已装项目依赖的 `python3`，脚本不安装依赖、不访问 VPS。

源 `data/app.db` 只以文件读取方式复制 DB 和 WAL，核 inode、大小、mtime、ctime 跨复制完全稳定后，仅在临时目录使用 SQLite 生成一致快照（包括已提交 WAL）；有并发变化或回滚日志时拒绝启动。不会在源目录生成 SHM/WAL 辅助文件，放入本仓 SSD2 的 `data/reports/.readonly-preview-*`。应用只在该临时库初始化，`library`、`motion` 通过只读入口使用原资产；公共框架仍取本版 `web/dist`，静态作品指定原 `data/motion/static`。不启动 worker、不继承管理/邮件/服务身份，不允许主动网络连接。进程内写入护栏拒绝隔离目录外的文件写入及数据库连接；HTTP 写方法统一 405，后台和配置 GET 拒绝。它用于公开阅读终验，不能登录、收录、制作或上传。

终端会给出视频库与 `/api/extension/download` 链接，下载的是当前源码中的 0.1.51 插件包。插件安装收录须另接正式受控入口，不能向只读预览提交。此脚本不改变浏览器已安装插件。

按 Ctrl+C 正常停止，会删除当次临时副本并释放端口，不删除原数据。SIGTERM 同样正常退出。强制断电或 SIGKILL 无法执行清理；这种情况下仅检查对应 `.readonly-preview-*` 是否还有进程持有，再由项目方处理，脚本不会扫描删除其它旧现场。`--data-dir` 供合成测试/已确认本地数据路径，不接受远端 URL；它始终只读输入。

## 二期历史保护

一期启动只给历史观点表补结构，不再补写概念别名、归一化旧空值、来源、主次或发布状态。既有值和行数保留。管理员 `analysis-data` 清理不删除观点或观点—概念关联。若 J21 表引用目标分析，返回 `409 PHASE2_HISTORY_REFERENCED`，本次清理没有任何数据变更；不能以删除二期历史引用来解除阻塞。原字幕及 transcript 附件继续保留。

`tests/test_phase2_history_guard.py` 覆盖旧结构加列、两次启动、普通清理与 J21 引用拒绝；`tests/test_local_readonly_preview.py` 覆盖 WAL 快照、源资产写入拒绝、真实 HTTP/插件包与退出清理。完整运行入口仍是 `bash tests/run-core.sh`。
