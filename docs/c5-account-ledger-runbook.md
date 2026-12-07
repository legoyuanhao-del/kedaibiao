# C5 账号与积分上线手册（不执行部署）

## 上线前

1. 先备份 VPS 的 `app.db`，并在副本上运行迁移和对账；不在本开发工作树触碰 VPS。
2. 设置 `BLIH_SUPERTOKENS_CONNECTION_URI`、`BLIH_API_DOMAIN`、`BLIH_WEBSITE_DOMAIN`。Core 使用 12.2，Python SDK 固定 `0.31.3`，两者 CDI 都是 5.4。
3. 私有反代必须剥离来自公网的 `X-BLIH-Proxy-Proof` 和 `X-BLIH-Verified-Source`，仅由反代重新注入；服务设置随机的 `BLIH_TRUSTED_PROXY_PROOF`。
4. 存量手机号和 PBKDF2 密码只作迁移资料，绝不当作验证过的邮箱身份。用户通过验证邮件和找回密码进入新账户。

## 验收与恢复

- 对每位有余额用户运行 `migrate_opening_balances` 一次，再用 `reconcile_user` 验证余额等于不可变流水总和。
- 任务会在入队预占，成功在产物公开同一事务结算，失败/取消/封禁释放；同一 `billing_key` 重复回调不会二扣或二退。
- 管理员变更积分只走 `/api/admin/credits/adjust`，必须有操作键与原因，并进入 `account_audit`。
- 忘记可信管理员设备时，仅在 VPS 本机、已备份数据库后运行 `scripts/recover_owner_trusted_source.py --confirm-local-vps ...`；它会撤销旧来源，不能从浏览器调用。
