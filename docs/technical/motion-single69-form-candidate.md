# 69单页与制作填写表候选（未全局采用）

仅本地69、显式 `motionSample=69` 且当前来源/组件匹配启用；不是生产入口或已批准的全库框架。用户确认前不替换正式 Skill/kit，不创建任务或上传。

本地完整页：`http://127.0.0.1:8830/video/BV1ePG16nEzS?tab=motion&motionSample=69`。
加 `&sampleAssembly=1` 查看同一真实69经既有scene-only装配器运行的本地隔离夹具；保留原sandbox/CSP，不是新正式artifact。正式站/其它篇/未带参数不会选此方案。

## 制作方填写什么

工具 `scripts/motion_content_form.py` 接收冻结来源、内容表和制作者场景；自动生成文字层和现有v1数据。制作者不写按钮、外框或文字排印CSS。

| 表格格子 | 建议可见字符（标点计入） | 对应画内作用 |
| --- | --- | --- |
| theme | 8–18，通常≤24 | 核心主题，优先600字重 |
| steps[].name | 6–14，通常≤18 | 本步名称，步号自动生成 |
| summary | 15–35，通常≤50 | 简述，正常字重 |
| explanation | 25–60，通常≤80；可空 | 解释，与简述不同；69未凭空补写 |
| quote | 20–60；超过80提醒 | 冻结原文照录，可空，不自动截断 |
| speaker / note | 必要归属/限制，note建议≤30 | 次要文字，不能删重要限定 |
| fieldPaths | 准确原文定位，无篇幅限制 | 保存在数据，不把.items等内部路径当正文 |
| start / boundaryEnd / motionEnd / timeSource | 秒；可靠真实运动范围 | 一份时序，装配器自动生成runtime配置 |
| capabilities | inspect / theme / accent布尔值 | 原运行接口，不能虚报能力 |

视频标题/作者来自冻结来源，不能在表里另写。步号/总步数自动生成。建议字符数只给警告，不填满、不静默截短。不同字段最大值同时填满并不等于任意屏幕都能放下；69已实审原文映射，空解释保留为空，未来长解释组合须实际排版验收，不能据本示例冒全篇幅/全库覆盖。

## 实际命令

以下命令在当前C源码树执行；REPORT为项目内可写小型候选目录，须与maker输入隔离。输出目录须尚不存在，不能覆盖原作或sealed attempt。

```sh
python3 scripts/motion_content_form.py example69 --output-dir REPORT/forms
python3 scripts/motion_content_form.py compile --source-file REPORT/forms/source.json --form-file REPORT/forms/69-form.json --scene-file REPORT/forms/maker/scene.js --output-dir REPORT/forms/input --assemble-dir REPORT/forms/assembled
python3 scripts/motion_content_form.py verify REPORT/forms/assembled
python3 scripts/motion_scene_interface.py verify REPORT/forms/assembled
```

`example69` 真正生成空白 `blank-form.json`、逐字映射的 `69-form.json`、只读出处 `source.json` 和原场景API适配maker；不领取任务、不制造引文。`source.json` 明确标为离线原作示例，不是伪造task/lease。

正式制作的前置仍是已有获准任务、原 `motion_deliver.py prepare` 得到的 STATE/input.json；本轮没有领取/新建。可用 `new --source-file STATE/input.json --base-presentation BASE.json --output-file FORM.json` 生成空格，填后再compile。原冻结input已含video元数据和analysis.content_markdown，引用须为正文原句；若源没给必需元数据，明确失败，不由Agent补猜。

表格编译输出既有 `presentation.json`（title/name/text/sourceQuote/fieldPaths等v1原字段）与 `assets/content-slots.json/js` 候选sidecar。summary/explanation在v1 text兼容合并，独立字段仍在sidecar，由实际文字层直接读取渲染，不从旧DOM抽旧文字。sidecar属于包内普通assets，没有扩宽服务器v1校验或CSP。

工具自动把制作者scene及其assets放进maker子目录，自动生成root scene适配器/文字层。既有 `motion_scene_interface.py` 再装入原冻结entry/runtime/index/vendor并验证；runtime协议仍j28-standard-v1。制作者只实现 `prepareFrame(本步秒,步序号0起)`、`resize(CSS宽,CSS高)`；inspect为true须有rotate(有限dx/dy，[-0.5,0.5])、zoom(倍率)、reset。文字层自动跟同一步切换，无新播放器或新计时器。

69 maker仅桥接原 `scene.js/data.js` 及原GSAP时间线到既有API；原字节拷贝保全，不重做模型/导演动画。真实运动终点使用既有可靠presentation/timeline范围，未把data.js较长名义motion_end当新时序。

## 失败与校验边界

空必填、冻结来源变动、虚构引用、简述解释重复、非法时间、输入输出重叠均明确拒绝；超建议篇幅警告且保全全文。`verify`核候选公共文字层/root wrapper指纹；既有接口verify核冻结runtime/配置/内容清单。均为本地客户端校验，不冒服务器已新增公共件白名单。原服务器/QA/来源/租约门仍保持。

正式Skill、4a54接口kit、原不可变ZIP、原data/scene及正式v1校验器未修改。手机320的中段横滑是待用户审的可操作候选，原模型标签仍小，不能称手机整体成图已最终通过。
