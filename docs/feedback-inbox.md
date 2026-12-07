# 用户来信：本地接口与部署接线

本轮仅交付源码和隔离验收，不代表生产已启用。只新增 `user_feedback` 表与限流索引；不改既有表。留言、联系方式、来源 BV+P 是私有管理数据，不进入公开读服务。

- `POST /api/feedback`：匿名 JSON，message 1–500 字，contact 最多 100 字，video_key 可空或准确 BV+P，source 为 extension/web，website 蜜罐须空。拒绝多余字段。相同 IP 滚动一小时最多 3 条，配额检查与写入同一 SQLite 事务；超限 429 + Retry-After。留言只作文本显示，不当 HTML 执行。
- `GET /api/auth-status`：可选 contact_email 来自 `CONTACT_EMAIL`，未配置为空。仅配置愿意公开的联系邮箱。
- `GET /api/admin/feedback?before=<id>&limit=30` 与 `POST /api/admin/feedback/{id}/read`：必须同时有有效独立管理员短期会话、既有私有代理 proof/source/owner 验证。旧公众令牌、普通用户和匿名均拒绝；不返回 IP 哈希。
- `/admin` 为收件箱界面，管理员短期会话仅在当前页内存；退出/离开清除，不写本地存储或 Cookie。页面本身不含来信，数据由受保护 API 取得。

## 下次受控部署前

1. 仍走既有受管发布与数据库安全快照；启用新增表后须把 M5 固定规则合同同步升级到同版（当前任务未修改任何正在运行的同步版本或调度）。`scripts/sync/datalib.py` 已将新表归为 operational/sensitive，备份完整保全而公开读服务不暴露。
2. 新的两个收件箱管理操作须加入现有固定私有入口合同，按精确 method/path 采用。不要把所有 /admin 放公网，也不要由浏览器伪造 proof。现有生产私有通道没有在本轮扩展；公网直接打开 /admin 不等于已取得管理权限。
3. `FEEDBACK_IP_HASH_KEY` 可配置至少 32 字符的稳定随机密钥；未配置时在持久 DATA_DIR 生成 0600 的 `.feedback-ip-key`，不得对外提供。不得每次请求换盐。报告/公开状态不得输出该值。
4. 限流使用 ASGI 客户端地址，不自行信任 X-Forwarded-For。生产须沿现有可信反代设置，仅接受已登记反代传来的真实客户端地址；部署验收应从两个真实来源验证配额隔离，避免所有来信被当成反代同一 IP。不扩大 trusted proxy 范围。
5. 插件匿名请求不附带账号凭据，15 秒超时，不自动重发留言；网络未知须提示用户核对。公众账号开关定期/打开菜单或页签时读取，关闭时禁用连接，开启后自动恢复。

本地真实浏览器验收使用合成库与受保护条件等价的合成管理会话，Chrome API 由隔离桥提供；不宣称完成安装版 Chrome 真机终验。
