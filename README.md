<h1 align="center">课代表</h1>
<p align="center"><strong>为 B 站长视频补一层开源知识基建，让同好共享对视频的分析。</strong></p>
<p align="center">
  <img src="docs/media/badges/license.svg" alt="License · MIT">
  <img src="docs/media/badges/browser.svg" alt="Browser Extension · Chromium">
  <img src="docs/media/badges/chrome.svg" alt="Chrome Web Store · 可安装">
  <img src="docs/media/badges/edge.svg" alt="Edge Add-ons · 可安装">
  <img src="docs/media/badges/direct.svg" alt="官网直下 · 0.1.60">
</p>
<p align="center"><a href="https://kedaibiao.legogogogo.cn/">在线知识库</a> · <a href="#第一步-获取浏览器插件">获取浏览器插件</a></p>

## 课代表是什么？

课代表是一套配合 B 站原片使用的浏览器插件和在线知识库。看视频时，笔记就在播放器右侧。想找回一段内容，可以按学科、UP 主或字幕原话搜索。

## 第一步 获取浏览器插件

[Chrome Web Store 安装](https://chromewebstore.google.com/detail/kfodldmdflnganlijjablfghaplebmnd) · [Edge Add-ons 安装](https://microsoftedge.microsoft.com/addons/detail/kbjfnakjadpmlghlhjopagkkgfhamklb) · [官网下载 0.1.60 安装包](https://kedaibiao.legogogogo.cn/api/extension/download)。

官网下载包适用于支持加载本地扩展的 Chromium 内核浏览器。解压 ZIP，在扩展管理页打开开发者模式，加载含 `manifest.json` 的目录。

安装后，打开一条已整理的 B 站视频，右侧面板就会显示这期已有的资料。

使用官网版 0.1.60 时，登录[个人中心](https://kedaibiao.legogogogo.cn/me?tab=credits#plugin-connection)，在「积分与插件」里点击「连接插件」，无需手输连接码。升级后请刷新官网和已打开的 B 站页面。浏览器商店版本可能晚于官网。

- **收录**保存视频资料。只想看已有内容，可以直接阅读。
- **在网页深读**打开官网阅读页，适合看完整专题和大幅动画。

要在插件里申请分析，请在个人中心勾选「允许在插件中确认积分分析」再连接。打开「全文梳理」或「专题分析」，从缺少内容的页面发起申请。在弹窗核对分 P、可用积分和 AI 处理费。灰色「已有」行可直接阅读，不重复收费。两页都能查看进度，生成后自动显示结果。原连接仍可阅读、收录。

| 你想弄清什么 | 可以怎么看 |
|---|---|
| 这期值得看吗？ | 看**要点速览**，先扫主题、结构、逻辑和核心论点。 |
| 刚才那段没听清？ | 展开**分段概要**，点时间回到原片对应位置。 |
| 前面讲的例子和后面的结论有什么关系？ | 看**全文梳理**，按逻辑把散落在不同时间的内容放到一起。 |
| 讲者为什么这么判断？ | 打开**专题解读**，看论据、推理和分歧。新生成的专题会把人物、术语和需要核对的地方放在文末。 |

以下实录展示较早版本的阅读页签。顶部操作以安装版本为准。

<p align="center">
  <a href="docs/media/case-tabs.gif">
    <picture>
      <source media="(max-width: 600px)" srcset="docs/media/case-tabs-mobile.gif">
      <img src="docs/media/case-tabs.gif" width="1120" alt="两个真实视频在同一时刻切换页签。段落按章节定位，字幕核对原话，全文梳理回顾整期，专题分析展开推导或对比，重点动画分步展示难点。">
    </picture>
  </a>
</p>

技术篇把注意力公式拆成计算步骤，财经篇用并列组件解释收入结构，再用动画演示资金安排。[查看技术专题](https://kedaibiao.legogogogo.cn/video/BV1fX536iExn?p=1&tab=analysis) · [查看财经专题](https://kedaibiao.legogogogo.cn/video/BV1EDJWzNEXn?p=1&tab=analysis)

## 第二步 在浏览器中打开在线知识库

在浏览器插件里点「在网页深读」，就能在网页上继续读同一条视频、同一分 P 的资料。也可以直接打开[在线知识库](https://kedaibiao.legogogogo.cn/)，检索其他视频。

<table>
<thead><tr><th width="38%">浏览器插件 · 随片伴读</th><th width="62%">在线知识库 · 网页深读</th></tr></thead>
<tbody><tr>
<td valign="top"><a href="docs/media/panel-reading.webp"><img src="docs/media/panel-reading.webp" alt="财经案例在浏览器插件的全文梳理，开头是视频背景与系列说明"></a></td>
<td valign="top"><a href="docs/media/web-reading.webp"><img src="docs/media/web-reading.webp" alt="同一份财经案例全文梳理在网站展开，标题、首节与开头原文一致"></a></td>
</tr></tbody>
</table>

*两端打开的是《龟龟投资组合开篇》的同一份全文梳理，首节都是「视频背景与系列说明」。*

### 按学科找视频

![知识库主题地图：横轴从自然规律到社会情境，纵轴从理论原理到实践应用](docs/media/library-axes.webp)

*主题地图按两条坐标轴摆放学科：横向从自然规律到社会情境，纵向从理论原理到实践应用。*

## 为什么要共享分析？

同一期视频里，一位同好补过的分析，下一位打开就能免费读。资料始终关联原片：可以沿时间戳回去核对，也可以过一段时间再用字幕找回当时的讲解。

![浏览器插件、共享知识库和在线知识库之间的资料流向](docs/media/workflow-overview.webp)

*已有成品两端直接读，缺项成功生成并公开后，后续观众从任一端都可免费读取。*

| 比较维度 | 单人 AI 浏览器 / 侧边栏（个人会话） | 课代表（共享知识基建） |
| --- | --- | --- |
| Token 消耗 | 每位观众分别发起总结时，可能重复消耗 Token。 | 同一视频、同一分 P 的同一项成品只需生成一次，后来者免费读取。 |
| 使用方式 | 在侧边栏提供当前内容，按个人问题发起对话。 | 打开视频即查询已有资料；尚未收录时可一键提交。 |
| 整理深度 | 由提问和当前会话决定，可围绕个人问题追问。 | 全文梳理保留整期脉络，专题分析按内容类型组织论证与例证。 |
| 知识沉淀 | 结果保存在个人会话或自行导出的笔记中。 | 公开成品归回原视频，在两个入口共同更新、共同读取。 |
| 与原片关系 | 结合原片阅读，跳转能力随工具而异。 | 带时间的段落和字幕可跳回原片，核对原话及上下文。 |

### 不同视频怎样整理成可复用的资料？

分类、写作和组件选择集中在服务端，同一份字幕只需按统一规则处理，浏览器插件直接读取结果。收录只保存资料，缺少的分析项按需生成。

![从字幕与章节入库，经领域归类、骨架匹配和组件排版，到按需制作动画](docs/media/analysis-pipeline.webp)

*先识别知识内容，再按领域归类、按分析类型成文，段落关系决定组件，只有需要分步展示的难点才进入动画制作。*

**领域决定归档，分析类型决定写法，结构组件决定段内怎样读。** 分类树包含 23 个一级知识领域、83 个节点，判为非知识类的内容停止专题生成。知识内容匹配 10 种分析类型之一：例如科普讲解展开原理，深度访谈组织议题和问答。同一篇专题中的先后、差异和因果关系，再分别用流程、对比或因果组件呈现。

## 隐私、AI 处理费与开源范围

**隐私。** 课代表是独立第三方工具。打开视频时，浏览器插件用视频标识查询已有资料；主动点击收录或确认批量导入时，才上传视频资料、可用字幕与章节，保存的资料可能进入公开知识库。[隐私说明](https://kedaibiao.legogogogo.cn/privacy.html)

**AI 处理费。** 已有公开成品免费阅读。申请缺项时先预占积分，成功生成才结算相应的 AI 处理费，失败退回相应预占。官网支持匿名阅读。用手机号完成首次验证会自动注册。已有邮箱账号仍可登录。具体价格和字数分档见个人中心的「积分与插件」，以提交前的报价为准。

### 开发者自部署

<details>
<summary>展开本地启动、插件连接、模型配置与回归测试</summary>

### 从空库启动网站

在仓库根目录使用 Python 3.12 或更高版本、Node.js 22.12 或更高的 22.x 和 npm。以下命令适用于 macOS / Linux。空库首页可以直接打开，公开阅读无需模型密钥。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt pytest
cp .env.example .env
set -a
. ./.env
set +a
npm --prefix web ci
npm --prefix web run build
python -m uvicorn app.main:app --app-dir server --host 127.0.0.1 --port 8000
```

打开 `http://localhost:8000/`。首次启动会在示例的 `data/local-dev/` 创建 SQLite 库。访问 `/api/health` 检查后端，访问 `/api/auth-status` 查看账号开关。开源仓库仅含程序、公共播放器及测试夹具，首页最初没有已收录的视频。

改网页时，保留后端进程，在第二个终端从根目录运行 `npm --prefix web run dev`。打开 Vite 打印的本地地址。开发服务器将 `/api` 转发给后端，正式构建由 FastAPI 提供同源页面和接口。

### 从阅读到生成

- **插件**　在 Chrome 或 Edge 的扩展管理页开启开发者模式，加载 `extension/`。直接加载时会使用插件包内配置的服务。单独启动本地网站不会改变扩展连接目标。
- **账号**　默认关闭公众账号入口。自建完整账号服务需要 SuperTokens Core、它的 PostgreSQL、同源 API/网站配置和邮箱验证投递。安装与配置参考 [部署示例](deploy/production/README.md) 和 [发信说明](docs/account-mail-configuration.md)。
- **生成**　Web 负责入队，Worker 执行。先按 `config/llm.example.json` 在本机配置 `config/llm.json` 的厂商、模型和任务路由。另开终端，在相同根目录激活虚拟环境并加载同一份环境变量，然后执行 `PYTHONPATH=server python -m app.worker`。已有解读可免费阅读，成功生成缺项才结算 AI 处理费积分。
- **动画**　v2 动画从当前专题冻结输入，制作端通过固定接口交付。仓库提供框架和工具，作品单独保存。参见 [动画制作接口](docs/motion-maker-interface.md)。

### 配置入口

| 配置 | 用途 |
| --- | --- |
| `BLIH_DATA_DIR` | SQLite、资料与本机产物目录。Web 与 Worker 使用同一目录，自定义相对路径时从相同工作目录启动。 |
| `BLIH_PUBLIC_ACCOUNTS_ENABLED`、`BLIH_SUPERTOKENS_CONNECTION_URI` | 开放公众账号及连接身份服务。默认关闭。 |
| `BLIH_API_DOMAIN`、`BLIH_WEBSITE_DOMAIN` | 登录、验证邮件和重置链接使用的源站。 |
| `QWEN_API_KEY`、`DEEPSEEK_API_KEY` | 服务端访问模型的密钥。 |
| `BLIH_EMAIL_PROVIDER` | SMTP 或腾讯 SES 投递，配套变量见发信说明。 |
| `BLIH_PHASE1_PRICES_JSON`、`BLIH_SIGNUP_BONUS_AMOUNT` | 各生成步骤的积分配置与首次验证赠分。 |
| `VITE_CONTACT_EMAIL`、`VITE_AUTHOR_HOMEPAGE` | 网站构建时注入公开联系方式与作者链接。支持邮箱默认 `support@example.com`。修改后重新构建。 |

真实配置放在本机忽略的文件或进程环境中。`VITE_` 前缀只用于可以公开的信息。

### 运行回归

```sh
python -m pytest -q tests/test_core_regression.py tests/test_m0_schema.py tests/test_mature_auth_read_lock.py tests/test_identity_pg_backup.py tests/test_phase2_history_guard.py
npm --prefix web test
node --test tests/extension/*-test.mjs
npm --prefix web run build
```

核心回归使用临时目录、合成数据库和本机 Unix socket。模块边界、积分映射及数据库保护见 [架构导览](docs/ARCHITECTURE.md)，其他测试入口见 [测试说明](tests/README.md)。

</details>

### 许可与公开范围

项目自有源码采用 [MIT 许可](LICENSE)，第三方组件沿用[各自许可与版权声明](THIRD_PARTY_NOTICES.md)。线上文章、字幕、数据库、账号数据、独立动画及品牌素材不随源码分发。README 中的截图和动图节选仅作产品说明，原视频和展示素材的使用权另行授权。
