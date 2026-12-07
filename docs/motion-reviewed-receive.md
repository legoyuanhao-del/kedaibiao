# 接收已有审稿成品的单组件视图

这是本地执行者用于已有26/258作品的兼容入口，不改变服务器、v1表格、固定运行框架或分发kit。新制作默认继续使用正式任务导出的完整input。

```sh
python scripts/motion_local_delivery.py receive --state-dir STATE --handoff-dir HANDOFF --reviewed-source ORIGINAL_REVIEWED_SOURCE
```

正式任务input始终是唯一冻结来源。可选视图必须来自项目报告目录：视频身份及全部正式视频字段、文章全文和SHA、analysis ID、唯一且非空的组件指纹子集、逐字引文全部核入正式input；未知根字段/视频字段或编译内容拒绝。旧视图中已识别的惰性资料字段只保留在私有来源快照，不参与编译，不提供新的事实。固定文字层实际读取的标题和作者必须与input完全一致。

COMPLETE仍绑定收到的原scene/form/job字节。接收端保存不可变视图快照，使用正式input.video固定12字段生成私有编译视图，仅为其派生form更新sourceSha256；原form不改。所选组件、全文和文字不变。父task/attempt/input/framework、原视图和规范视图SHA记录在接收结果及恢复资料，重试、accepted中断恢复和sealed均不能换视图；外部文件后改会拒绝。

26/258旧预览把47字段的公开video详情放入slots，正式服务器要求slots.video与input.video相等，所以原包会得到CONTENT_FORM_VIDEO。规范编译会改变资料声明及其派生摘要，不能继续借用旧filesSHA。原场景、框架、标题作者、逐步文案和时序逐件比较后，才可引用原版本的视觉/交互证据；另建绑定新集合和来源复核的新QA，原QA永久保持原样。

之后仍走qa-ready、publish、receipt及正式网页验收。只有真实integrated、selected、视频/来源/包指纹一致才算更新。来源不同就停止，不能重签指纹、删声明或放宽服务器校验。
