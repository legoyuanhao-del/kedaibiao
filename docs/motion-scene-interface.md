# 当前制作入口

新制作采用[画内填表与本地交付](motion-maker-interface.md)。下文scene-only底层接口保留兼容；画内声明的同包校验与框架支持，以当前服务端receipt.contentFormSupport为准。

# 动画场景接入

制作方只交一个输入目录：

```text
INPUT/
  scene.js             # default export 场景对象
  presentation.json    # 步骤文字、来源绑定、真实时间、能力的唯一来源
  assets/              # 场景素材、辅助代码、CSS、许可；包内相对路径
```

可用输入示例：`data/motion/examples/scene-interface-example/`（本机迁移后的数据样例，不随 Git 分发）。它用小适配层复用258原画面；不是新生产成品或新任务授权。复制示例用于别篇时，须替换真实来源和场景，不能冒用258绑定。

`scene.js` 默认导出下列对象。计时、产品控件、消息通信由固定 `j28-standard-v1` 运行件负责，制作方不重复实现。

| 方法 | 输入与调用时机 |
| --- | --- |
| `prepareFrame(localSeconds, stepIndex)` | 同步画出确定帧；本步局部秒，步骤从0开始，保留当前观察角。 |
| `resize(width,height)` | 有限正数CSS像素、每边不超过8192；只调布局/相机并重绘，不改变步骤、时间或观察角。 |
| `rotate(dx,dy)` | 末态视角旋转；dx/dy均为有限数值增量、范围[-0.5,0.5]，推荐映射角度。不推进时间，runtime随后调用prepareFrame重绘。258原作yaw为弧度，pitch加在camera y；示例保持原作映射。 |
| `zoom(factor)` | 末态相机距离比例；factor范围[0.5,2]，场景自行限幅，不推进时间。 |
| `reset()` | 恢复导演视角；runtime在重播、换步、seek前调用；手动复位不重播。 |
| `setTheme(value)` / `setAccent(value)` | 可选；能力声明为真时提供，分别接受light/dark及0–2。 |

先准备包内素材，再提供同步绘帧接口。自动壳给`<div id="scene">`；需要Three.js时用`./vendor/three.module.min.js`（assets下辅助源码相应为`../vendor/...`），固定Three与core由工具注入。不得访问父页面、外网或自己画按钮/整段文章；必要对象标签/公式/图例保留。

`presentation.json`遵`motion-presentation/v1`：每步稳定id、标题/说明/引文/来源路径，逐步start/boundaryEnd/motionEnd/timeSource与能力；时间是整篇累计秒，绘帧接口收的是减去start后的局部秒。未知终点明确null/unknown，不填统一假时长。

正式前置：项目先分配制作身份与既有手工任务。沿原命令领取并下载冻结输入：

```bash
python3 scripts/motion_deliver.py --base-url ORIGIN --token-file TOKEN \
  --state-dir STATE --video BV1MKbY6JECF_p1 prepare --task-id TASK
```

标准业务键必须准确包含分P；旧`--video-id`仅作兼容。`TOKEN`是已分配的私密文件，不写进代码/聊天；`TASK`不是自己生成的ID。成功后STATE有state.json（任务/attempt/lease）及input.json（SHA绑定）。队列空返回idle/204则没有可制作任务，不能拿空目录继续或换ID重试。装配只核本地冻结SHA/未封存状态，不联网验活或续租；制作期间沿原heartbeat/receipt维持/核对租约，原deliver及服务器继续校验实际权限/租约。正式账号、Core或发件申请不是这个入口前置。

装配命令：

```bash
python3 scripts/motion_deliver.py assemble \
  --state-dir STATE --scene-dir INPUT --output-dir OUTPUT
```

portable包可离线装配：

```bash
python3 assemble.py assemble \
  --source-file SOURCE.json --scene-dir INPUT --output-dir OUTPUT
```

离线组装只要求SOURCE.binding必要字段；正式交付使用上方motion_deliver assemble核对STATE冻结输入。

装配器从presentation派生运行配置，自动带入固定index/entry/runtime/scene.css/vendor，制作方不双填runtime-config，不改这些公共文件。输出到隔离新目录；命令不上传、不激活、不创建生产任务。

装配后按原链执行真实当前网站宿主QA、`qa`和`deliver`。QA绑定最终输出全部字节；界面/目录文字、末态/重播、手动3D、手机布局实际验通后，用已有获准身份与同一STATE交付；失败保留准确回执。参数沿`python3 scripts/motion_deliver.py --help`和相应子命令`--help`，不另开上传器或VPS通道。静态示例可加载不代表普通artifact或正式上线通过。


强校验实际分层：装配器先检查输入范围、公共源硬指纹、字面资源闭包，再生成配置及interface-lock；制作方不提供公共文件。QA须基于最终OUTPUT逐文件SHA及真实宿主检查。原deliver在本地重新检查锁/公共输出/生成配置/STATE与QA；服务器仍是已有文件SHA/来源/QA/租约/权限/CSP校验，本轮没有部署服务器运行件指纹白名单。字面依赖检查不能证明任意JavaScript无动态外链，原包内CSP和宿主实测仍不可省。

常见失败：SCENE_PREPARE_REQUIRED先完成原prepare；SCENE_SOURCE_SHA_MISMATCH是冻结输入被改；SCENE_INPUT_EDITABLE_FILES_ONLY拒绝制作方提交runtime/entry/index等；SCENE_INPUT_OUTPUT_OVERLAP要求输出独立；SCENE_FROZEN_OUTPUT_CHANGED或SCENE_FRAMEWORK_FINGERPRINT_MISMATCH须取同版公共件；SCENE_GENERATED_CONFIG_CHANGED不能手填配置；SCENE_EXTERNAL_REFERENCE/SCENE_REFERENCED_ASSET_MISSING须补包内资源；SCENE_ATTEMPT_ALREADY_SEALED保持旧封存状态，不自动另建任务。全部装配失败不发网络请求。
