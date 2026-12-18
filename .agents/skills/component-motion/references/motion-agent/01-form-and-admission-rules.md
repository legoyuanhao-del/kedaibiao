# 01 · 字段输出与入库准入规则

本机专用投递身份已启用时，离线 v2 成品可通过完整仓库的 `scripts/motion_auto_publish.py` 自动检测与上传，命令见制作接口。下文中的人工收件与发布分工适用于指定任务路径。

适用 Kimi 及任意可插拔动画 Agent 的新 v2 制作和旧作移植。本文件只管来源、填表、文件交接与准入；场景实现和真实画面检查只读 [02 动画制作与运行时规则](02-scene-and-runtime-rules.md)。Git 唯一源为 `docs/motion-agent/`，技能镜像与工作包副本由工具生成，不分别修改。历史 v1 包保留既有校验，不按本规则回写。

## 1. 先确认输入身份

- 每篇以精确 `BV号_p分P` 为身份；使用本篇 `request/source.json`，保留完整原标题、作者、专题正文、`binding.analysisId/articleSha256/components` 和全部原始字节，不扩大组件范围、不自行改 SHA 绕过来源变化。
- `request/job.json` 是合法任务交接单：`schema=motion-local-handoff/v1`，携带 taskId、attempt、inputSha256、frameworkSha256 及 videoId/videoKey/bvid/pageNumber 等导出身份字段。整份原样复制，不造字段、不删字段；本地收件器与同一次 STATE 的任务、轮次、来源及框架逐项比对。
- 只有 `SNAPSHOT_ONLY.json` 时是离线预制作：可做场景、填表和离线编译，不能伪造 job、领取任务、submit 或发布。交给本地执行者取得合法 request，核对冻结正文与组件仍一致后重新绑定、装配和 QA。时间戳/导出路径改变也可能改变输入 SHA，不能用“看起来一样”替代字节和内容复核。
- 来源标题 `video.title` 最多80字、作者 `video.creator_name` 最多30字，必须是字符串。超出 v2 收件预算时报给本地执行者处理，制作方不得截断或改写冻结来源。

### 制作前先选难点

新作在填表前先看本地执行者给的选题建议。若由你在完整 Mac 项目中执行，按制作接口文档中“动画选题”一节先运行一次。外部制作包不携带密钥。用户指定的讲解问题优先，返工和旧作移植不重新选题。

- 先看同一件事中，哪些对象、条件和前后变化必须同时看，支持跨章节寻找依据。核对每一步的时间、数字、语气和原句，尤其区分开始变化和发生后果的时间。若一个表格即可讲清，不必强做动画。
- 推荐项和备选项只辅助选择。若推荐明显有误或静态说明更清楚，可以改选或跳过，记录原因。无结果、无模型或服务中断时沿原有人工流程选题。没有正式专题的板书只作预研。
- 建议不能代替冻结原文、组件 ID、引用或正式任务。只引用本次冻结来源中的正文和组件，选题报告留在本地工作记录中，禁止放进 maker、request 或上传包。

## 2. content-form.json 完整字段表

使用 request 中的空表。长度按 Unicode 字符数（含标点、空格），不是 UTF-8 字节；JSON 不得有重复键、NaN/Infinity。v2 根对象仅含下列字段；每步除可省略的 sourceSection 外必须齐全，可空字符串仍写 `""`，不加自定义键。

| 位置 / 字段 | 必填、类型与现行机器限制 | 制作含义 |
|---|---|---|
| 根 schema | 字符串，固定 `motion-content-form/v1` | 内容表版本，不是画内框架版本 |
| 根 framework | 字符串，固定 `motion-picture-form/v2` | 不省略；缺省会走旧 v1，不算升级 |
| 根 sourceSha256 | 精确等于本篇冻结 source.json 原字节 SHA256 | 沿 request 保留 |
| 根 theme | v2 可省略或字符串；**新制作统一留空** | 平台取冻结原标题。兼容既有非空值≤24字；等于原标题可≤80字，这不是鼓励另编标题 |
| 根 capabilities | 恰好 `inspect/theme/accent` 三个布尔键 | `theme` 必须 true；inspect 仅真实三维查看为 true；accent 仅真实切换配色为 true；对应方法见02 |
| 根 steps | 数组，1–256步 | 保持原案步骤与内容 |
| 每步 name | 非空字符串，≤18字 | 本步动作/逻辑标题 |
| 每步 summary | 非空字符串，≤50字 | 一句主要说明 |
| 每步 explanation | 字符串，≤80字，可空 | 必要解释；非空时去首尾空白后不得与 summary 完全相同 |
| 每步 quote | 字符串，≤80字，可空 | 冻结专题正文中的连续逐字引文，不拼接、不意译 |
| 每步 speaker | 字符串，≤80字，可空 | 原文真实归属；不确定就空，不编说话者 |
| 每步 sourceSection | 可省略或字符串，≤60字，可空；非空必须精确命中冻结章节标题 | 出处标题的显示文本，规则见下 |
| 每步 note | 字符串，≤30字，可空 | 限定或短解释，不替代出处 |
| 每步 fieldPaths | 1–256个非空字符串，每项≤500字 | 使用本篇冻结组件的真实字段路径；机器形状通过不等于语义溯源通过 |
| 每步 start | 有限数字（不能是布尔值），0–86400 | 本步累计开始秒数 |
| 每步 boundaryEnd | 有限数字，0–86400，严格大于 start | 步骤边界，后步 start 不得早于前步 boundaryEnd |
| 每步 motionEnd | v2 必填有限数字，`start ≤ motionEnd ≤ boundaryEnd` | 实际最后动作帧的累计秒数 |
| 每步 timeSource | `authored` 或 `timeline` | 人工明确标定或从原时间线取得；v2 不接受 null/unknown 终点 |

所有文字使用纯文本，不注入 HTML/脚本；展示字段不含非法控制字符（章节标题连换行/制表符也不允许）。机器会校验长度、形状和绑定，观点归属与字段路径真实性仍须 source QA。

### 引文与章节的不同判据

- quote 必须在冻结 `analysis.content_markdown` 中原样出现。即使本地编译接受 quoteChoices 项，服务器仍核正文包含；不得拿孤立候选引文绕过正文。
- sourceSection 精确复制 Markdown 真实章节的**显示文本**：不带 `##`、强调/行内代码符号或链接目标；保留标题编号。支持 ATX/Setext 标题，代码围栏中的假标题不算；禁止首尾空白/控制字符。同名标题定位第一处，必要时由本地执行者确认目标，不自行造锚点。
- 正文句子不等于标题。字段空就不生成出处按钮；有出处时由平台执行者做实际点击检查，分工见02。speaker 的长度受检，但真实性不能由长度校验代替。

### 真实时长，不用边界冒动作终点

从0起安排时间线；机器允许步骤间空档，不能因此增加停顿或改原案。`start=8`、本步动作2秒结束时填 `motionEnd=10`，即使 boundaryEnd=15也不能填15冒真实终点。逐步记录最后动作帧，不统一套6秒，不改几个小数逃避警告。

**硬拒收**：v2 缺终点、非有限数、范围/顺序不合法。**警告而非自动拒收**：多步时长全部相同且均≥5秒，输出 `MOTION_END_UNIFORM_LONG`；必须真实逐步核对，不伪称机器证明了真实动作时长。帧时间接口见02。

## 3. 文件交接与资源边界

正式 maker 目录只交四件套：

```text
maker/
  scene.js
  content-form.json
  job.json              # 合法 request 原件，快照阶段没有它
  assets/               # 自有包内素材，可为空
```

- 工作包顶层的 README、两份规则、kit-manifest、request 与 reference-readonly 都不放进 maker。旧原件只读参考；不复制公共播放器、文字层、皮肤、Three 依赖、按钮、HTML 或上传器作为自制框架。
- 不带凭据、状态文件、租约、Cookie、日志、源库、QA报告或自制 COMPLETE。正式交接每个文件≤10 MiB、合计≤50 MiB、最多450文件；公共装配还有独立总包限制，收件失败交本地执行者，不删校验器。
- 全路径无软链接、无大小写同名碰撞。相对文件名≤240字符，以字母/数字开头，仅字母数字及 `._/-`，路径段不能为空、`.` 或 `..`。使用小写扩展名 `.js .css .json .svg .png .jpg .jpeg .webp .gif .woff .woff2 .txt`。
- 所有引用必须是包内相对路径且文件存在；无外链/CDN/裸模块名/绝对路径/逃出包的引用。固定依赖的正确导入路径归02。脚本字面引用扫描不涵盖所有动态构造，真实 CSP/宿主仍会阻止越界。
- 输入输出使用不互相包含的独立目录；不能覆盖已有不同交接包。submit 校验文件集并最后生成 COMPLETE.json，receive 再核文件SHA、任务/来源/框架后编译；submit 成功本身不代表填表编译或画面通过。

有合法 job 后，在项目同版工具环境执行：

```sh
python3 scripts/motion_local_delivery.py submit --input-dir /绝对路径/maker --output-dir /绝对路径/handoff
```

快照制作完成只交 maker 中场景/表/素材，等待合法任务；不运行上述正式提交。公共 presentation、slots、contentForm 声明、runtime-config 与 interface-lock 均由平台生成，严禁手改绕过冻结 SHA。服务器对声明、公共文件、文字、时间与来源再次核验。

## 4. 完成标准与责任

制作方交成品与02规定的官方轻量自检结果及三图目视记录；本地执行者负责 prepare/request、receive、QA证据绑定、publish、receipt。QA绑定最终文件集合，含 visual/interaction/source 三类真实证据及各自SHA，testFixture 不能冒正式QA；改任何成品字节都要重新核对证据适用范围。

本地脚本不是“扔包即自动上线”。仅同任务、来源、包SHA及作品ID一致，回执 `integrated` 且 `selected=true` 才算正式更新；integrated_not_selected 不算当前成品。未知结果沿原事务查 receipt，不换号重传。远端框架能力/SHA不匹配时停止，由本地执行者接通同版环境；制作方不接管生产权限。

本规则覆盖现行内容表、presentation、收件/装配校验与正式准入；不把机械校验、真实宿主QA和老板最终验收混为一件事。
