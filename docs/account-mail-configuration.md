# 邮箱账号与发信配置

本文件描述程序接入合同。外部真实收信及正式账号设施须由部署方核实。`GET /api/auth-status` 提供公网账号开关、服务可用状态、中文提示及注册赠分 `signup_bonus_credits`，并保留 `signup_bonus_amount` 供现有客户端读取。发信服务地址、账号邮箱、凭据与底层错误不在响应中。

## 腾讯SES API（本轮候选支持，尚未真实投递）

- `BLIH_EMAIL_PROVIDER=tencent_ses`
- `BLIH_SES_REGION`：按开通地区设置，如`ap-guangzhou`，也支持`ap-hongkong`；默认不猜地区。
- `BLIH_SES_FROM`：SES已核验的发件身份；可按官方格式填`B站课代表 <已验证的发件邮箱>`。候选域名未经核验不能当成可用配置。
- `BLIH_SES_VERIFY_TEMPLATE_ID`、`BLIH_SES_RESET_TEMPLATE_ID`：两份已审核模板的正整数ID，不使用示例ID上线。
- `BLIH_SES_TEMPLATE_ORIGIN`：腾讯云要求模板链接固定域名时使用。设为两份 HTML 模板所写的 HTTPS 站点来源，省略端口，并与 `BLIH_WEBSITE_DOMAIN` 相同。配置不一致时发信不可用。留空沿用已批准的完整链接变量模板。
- `BLIH_SES_PRODUCT_NAME`：邮件主题使用的产品名。固定来源模板须明确设置，HTML 正文直接写产品名，发件人显示名在 SES 发信身份和 `BLIH_SES_FROM` 中分别配置。原完整链接模板沿用现有默认名。
- `BLIH_SES_SECRET_ID_FILE`、`BLIH_SES_SECRET_KEY_FILE`：分别指向SecretId和SecretKey纯文本文件，不能是软链接，权限600或更严，目录700，服务进程有读取权限。由设备/VPS管理通过受保护配置挂载，不写Git、普通报告或浏览器。程序不写/打印密钥。最小权限限定SES SendEmail。
- 固定HTTPS端点`ses.tencentcloudapi.com`、Action=SendEmail、Version=2020-10-02；现成httpx加标准库TC3签名，无新增包。
- 缺配置/模板/可读密钥时，注册和重发明确不可用；只要Core可用，已有账号仍可登录。8秒发信总时限；拒绝/缺MessageId为失败，超时说明结果未知。MessageId只证明服务接受，不证明送达收件箱。

## 模板变量合同

| 变量 | 含义 |
| --- | --- |
| `product_name` | 完整链接模板中的产品名。固定来源模板直接在 HTML 写明署名 |
| `action_url` | 未设置 `BLIH_SES_TEMPLATE_ORIGIN` 时，发送经校验的一次性完整链接 |
| `action_path` | 设置固定来源时用于验证模板。包含站内验证或换邮箱路径及查询参数，开头无需斜杠 |
| `action_query` | 设置固定来源时用于找回密码模板。包含一次性链接的查询参数，开头无需问号 |

固定来源的模板直接在 HTML 中写入正式网站来源。将下面示例中的 `https://example.invalid` 替换为 `BLIH_SES_TEMPLATE_ORIGIN`。程序校验来源及相应路径，并保留一次性链接的查询参数。

```html
<p><a href="https://example.invalid/{{action_path}}">验证邮箱</a></p>
<p><a href="https://example.invalid/auth/reset-password?{{action_query}}">重置密码</a></p>
```

以下是沿用完整链接变量时的 HTML 示例。

验证模板HTML（须在SES控制台审核）：

```html
<p>请验证你的 {{product_name}} 邮箱。</p>
<p><a href="{{action_url}}">验证邮箱</a></p>
<p>如果这不是你本人操作，请忽略本邮件。</p>
```

找回密码模板HTML：

```html
<p>你正在重置 {{product_name}} 的账号密码。</p>
<p><a href="{{action_url}}">重置密码</a></p>
<p>如果这不是你本人操作，请忽略本邮件。</p>
```

不在模板编造有效时长；是否有效由Core消费令牌的结果决定。

## Core和网站域名

- `BLIH_SUPERTOKENS_CONNECTION_URI`：仅服务端可达的Core地址。Core必须使用持久PG数据卷并纳入备份；重启不丢身份/会话/令牌，不能用临时PG替换已有正式身份。
- `BLIH_API_DOMAIN`、`BLIH_WEBSITE_DOMAIN`：实际正式HTTPS网站地址，与反向代理、Cookie和允许来源一致。
- `BLIH_ALLOWED_ORIGINS`：明确网站来源，不能任意`*`与Cookie组合。
- 验证链接路径`/auth/verify-email`；找回路径`/auth/reset-password`，均需SPA回退至当前Web入口。
- 正式环境不设置`BLIH_LOCAL_MAILBOX_DIR`。该变量优先启用本地测试收件箱，只接受`@preview.example`，状态不声明真实邮件可用。
- 启用Core但邮件未配置仍允许正常登录；未验证账号不能申请分析/消费积分。首次验证默认赠送 300 积分，可通过 BLIH_SIGNUP_BONUS_AMOUNT 覆盖。修改金额不会重复给已领用户发放。

## 可选SMTP兼容

`BLIH_EMAIL_PROVIDER=smtp`（兼容已有配置的默认值）；`BLIH_SMTP_HOST`、`BLIH_SMTP_FROM`必填，`BLIH_SMTP_PORT`、`BLIH_SMTP_USERNAME`、`BLIH_SMTP_PASSWORD`由部署方安全注入。`BLIH_SMTP_USE_TLS=true`时465使用直接TLS，其余端口STARTTLS，校验证书。`BLIH_SMTP_FROM_NAME`默认B站课代表。它是另一种已支持通道，不代表腾讯新账号支持SMTP。

## 依据

- [腾讯SES SendEmail接口](https://cloud.tencent.com/document/product/1288/51034)
- [SES模板变量结构](https://cloud.tencent.com/document/api/1288/51053)
- [SES地域与公共参数](https://cloud.tencent.com/document/api/1288/51056)
- [腾讯云TC3签名规则](https://cloud.tencent.com/document/product/362/32489)
