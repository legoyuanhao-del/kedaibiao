# 02 · 动画制作与运行时规则

本机专用投递身份已启用时，离线 v2 成品可通过完整仓库的 `scripts/motion_auto_publish.py` 自动检测与上传，命令见制作接口。下文中的人工收件与发布分工适用于指定任务路径。

## 工位红绿灯（只动 3 样 / 绝不碰 7 样）

🟢 **只做三件事**：填 `content-form.json`；写 `scene.js`（含必要自有素材）；运行平台官方轻量自检并目视三张图。

🔴 **绝不碰七项**：① 播放器壳；② 公共文字层；③ 2D 缩放拖拽；④ 配色算法；⑤ 文章宿主出处测试；⑥ 自写预览/全量 QA 脚本；⑦ 上传、改分支或生产部署。后四项需要接线时交平台执行者，不另造工具或模拟通过。

**文字底板铁律：凡承托文字的卡片/底板，2D 与 3D 一律走 `ctx.color(seed, 'fill')`，严禁走 `'graphic'`；其上文字走 `'text'`。** 仍须目视最终搭配，不能把角色合规当作实拍反差合格。


适用 Kimi 及任意可插拔动画 Agent。这里只管场景实现、公共框架边界与真实宿主检查；填表字段/长度/来源/任务/提交只读 [01 字段输出与入库准入规则](01-form-and-admission-rules.md)，不在本文件重复定义。唯一源 `docs/motion-agent/`，技能及工作包是自动副本。

## 1. 先读工作包的移植类别

- **A 类：v1 动态薄套壳。** 保留原创意、模型、几何、分镜、步骤、动作与图内对象标签；拆出重复的公共长文填表，接 v2 工厂和真实主题/尺寸接口。不是重做一篇动画。
- **B 类：旧作原案保底拆字换壳。** 保留原观点与导演方案，只拆公共文字、剥硬底色并适配场景接口。依赖缺失或无法拆分就逐项报缺口，不重新编分镜、不以“原HTML能开”当迁移通过。
- 当前框架已支持的 v2 作品不再假装成 v1 原件。迁移类别由本地导出器根据参考包声明记录在 README/manifest；制作方不修改分类或只读参考原件。

## 2. 场景工厂与生命周期

`scene.js` 使用命名导出 `createScene(ctx)`（可 async），返回场景对象。现役装配位置为 `assets/maker/scene.js`，固定 Three 导入 **`../../vendor/three.module.min.js`**，自有素材 `./assets/...`；不引入另一份 Three/runtime。

| 方法 | 实际接口与责任 |
|---|---|
| prepareFrame(localSeconds, stepIndex) | 本步**局部秒**、0起步号；同步画出确定帧。表中的 motionEnd 是累计秒，运行时传入的是当前累计时刻减 start，不重复减 start |
| resize(width,height) | 正方形舞台 CSS 像素宽高（width=height）；等比绘制同一套构图，保留当前步/时刻与手动相机 |
| setTheme(ctx) | v2 必须返回真实函数，读当前 ctx，更新图形/图内文字/材质/灯光并重绘，不仅修改外框 |
| rotate(dx,dy)、zoom(factor)、reset() | inspect=true 时三个都必须实际可用；dx/dy 各[-0.5,0.5]，factor [0.5,2]，场景自行限幅；reset恢复导演相机 |
| setAccent(index,ctx) | 仅声明accent=true时必须实现，index为0–2；不能声明支持却无效果 |

每步自然播放一次停末态，重播才重放；不用自己的循环、暂停、按钮或计时器驱动第二条时间线。同一步末态查看后再prepareFrame/resize/setTheme，不能偷偷覆盖用户相机；换步/重播按平台reset回导演视角。原案的移动/缩放不能被缓存坐标写回而失效，需真实播放检查。

2D 查看手势统一由平台提供，规则见下一节。

## 3. 一套 1:1 正方形舞台

- **新制作和 B 类旧改只做一套 1:1 构图**。正式废除“350/375必须重排”和“小屏字号可读性判定”；不再为手机/插件改分镜、改版式或破坏比例。平台负责舞台位置、缩放和压字，制作方不补第二套移动布局。
- 画布挂 `ctx.stageHost`；兼容入口 `ctx.host` 是同一个挂点。`ctx.safeRect={x:0,y:0,width:S,height:S}`、`ctx.viewport.width/height` 和 `resize(width,height)` 都是正方形局部 CSS 像素。每次 resize/prepareFrame 实时读取，SVG viewBox 用 `0 0 width height`；不混入devicePixelRatio或旧720×1120坐标。
- 舞台由容器尺寸固定计算，不随每步文字行数变化。横版居中偏右、边长约组件高度79%；竖版/插件近满宽，位于上下文字之间。
- SVG透明底、`overflow:visible`；WebGL使用 `alpha:true`、透明清屏、`scene.background=null`、相机 `aspect=1`，无需偏移相机。图形可越出舞台压绿/红文字，整体由平台组件边界裁切；原标题在上层，左下出处仍可点。不要加内部裁切墙或不透明全幅底板。
- 2D 末态桌面滚轮/左键拖移、触屏两指1–4倍缩放/放大后单指拖移均由公共层提供；制作方不得自写。1倍单指滑动交给网页，切步/重播/尺寸变化复位。
- 插件模式隐藏标题/解释/出处等公共内容，不改变这套正方形构图。只画对象、对象名、公式和图例；公共文字和按钮交平台。

## 4. 双主题、颜色与DOM永久红线

皮肤仅 `light/#EFECE2`（浅暖纸）和 `dark/#1c242c`（深石板）。使用平台 `ctx.color(hex,role)` 与 `ctx.lights`，不复制配色算法或改公共皮肤。种子色为合法 `#RGB`/`#RRGGBB`，每次切换从稳定原始种子重新取色，不能用上次适配色再次适配。

**role仅允许 `'graphic' | 'text' | 'fill'`，严禁传颜色名。**

| 用途 | 唯一正确角色 | 注意 |
|---|---|---|
| 所有静态/动态SVG文字，包含text/tspan、数值、单位、比例注释、镜头标签 | `text` | 初始创建、每步新增、主题回切全部走该角色；目标对公共底色对比≥4.5，实际有底板/透明度仍须看最终画面 |
| 关键图形、连线、边框 | `graphic` | 仅对比<2.2或融底禁区触发明度调整，其余原色保留；不能用它画正文 |
| 大面积底座、所有承托文字的卡片/底板（2D/3D） | `fill` | 低对比承托角色，约1.45；不能用它画关键文字/线条 |

**固有色铁律**：生物、植物、地形、装备等具象物体深色模式保留本体种子色；贴底时以 `ctx.color(浅色种子, 'graphic')` 画细外轮廓/亮边，不改本体色。抽象图形才交 `graphic`：够远原样保留，贴底由平台清爽提亮。平台不能凭一个色号猜物体语义。

浅暖/浅灰 `fill` 在深色映射为干净冷石板灰蓝，避免暖白压暗成泥色。

按**节点语义**记录种子色和角色，严禁按同一色号全局替换：文字和底板可以恰好同原色，但用途不同。识别SVG节点用 `node.localName` 或规范化 `node.tagName`；**严禁 `node.name`**，真实SVG中它可能undefined，导致文字误走graphic。例如：

```js
const tag = String(node.localName || node.tagName || '').toLowerCase();
const isText = tag === 'text' || tag === 'tspan';
// 非文字节点由创建处按用途指定 graphic/fill，不按颜色猜。
const role = isText ? 'text' : node.dataset.colorRole;
node.setAttribute('fill', ctx.color(node.dataset.baseFill, role));
```

此片段只示范已登记填充色的节点；stroke、继承文字、动态创建节点也要按用途接线，不盲目给所有节点填色。自有文字绘在承托面上时，检查实际文字与该承托面的反差；ctx.color不替任意底板组合担保可读。

DOM属性用合法驼峰 `node.dataset.baseFill` / `colorRole`，或 `setAttribute('data-base-fill',hex)`；严禁 `dataset['base-fill']`。切换主题须包含动态镜头标签及后续步骤新增节点，不能只处理初始化时的querySelectorAll结果。

3D在setTheme(ctx)重新读取 `ctx.lights.ambient/dir/hemi` 并应用到实际灯光；所有材质与图内文字同步适配，防止只换公共背景或材质过曝。文字使用text角色，不因是canvas/Three标签而省略。

收件裸色审计只报告位置、浅/深对比及建议色，**是警告，不是完整静态分析或自动修色**；动态拼色、材质、贴图和透明度仍靠实际宿主检查。严禁将“扫描无报警”写成深色可读已通过。

## 5. 官方轻量自检与平台验收的分工

制作方只调用同版项目的官方工具，不自写 preview/qa 脚本、不测试文章宿主、不上传：

```sh
/项目绝对路径/.venv/bin/python /项目绝对路径/scripts/motion_agent_selfcheck.py --source-file /工作包/request/source.json --maker-dir /输出/maker --output-dir /新的自检结果目录
```

无需构建网站、安装依赖或启动常驻服务。工具复用同版编译器、校验器、隔离播放器与 runtime，使用已安装 ego-browser；在回环临时端口检查桌面浅、桌面深、350px插件深三种模式的全部步骤自然停驻与脚本错误，每篇只拍三图。默认拍第1步；可加 `--shot-step N` 选本篇最关键步骤（图数仍为3）。输出目录必须全新且在输入之外，失败看原结果，不覆盖或伪改通过。预览与中间装配用完自动清。

制作方必须目视三图：深色文字/底板/线条可辨、场景没有硬错误、同一正方形构图在三图中保持比例。小屏不另设字号门槛，允许舞台边缘压字，需查看细节由平台缩放承担。`passed=true` 只代表机器轻量自检通过，不是语义正确、深色可读或正式准入的自动判定。脚本通过本地响应前置错误监听捕获 error/unhandledrejection/console.error 与原 runtime failure；不改原 scene/装配文件，不重定义公共协议。检查结果不是可直接用于发布的 motion-qa/v1。

交付 maker、新 scene SHA 和自检结果目录即可，标清尚未目视/未覆盖项目。平台执行者独立负责真实文章出处跳转、七钮与手势、主题回切/必要窄屏复验、合法任务及最终 QA 证据绑定、publish/receipt；外围制作方不重复跑这些全量检查。硬脚本错误、深色明显不可读、实际出处失败仍拦截，不因轻量自检取代准入底线。浏览器只用 ego lite，不占用户 Chrome、不安装别的自动化框架。
