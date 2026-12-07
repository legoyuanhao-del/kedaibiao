# 动画制作完成后的通用交付

`scripts/motion_deliver.py` 只负责「合格成品 → 封包 → 普通 HTTPS → 回执」，不调用模型，不使用 SSH，不要求 Codex、Kimi 或特定聊天工具。Python 3.10+ 与 `httpx` 即可运行。制作方式继续遵循现行 component-motion 技能；本文不新增逐篇人工审批或改写质量标准。

每个制作 Agent 使用管理员分配的独立、可撤销 `ma_…` 身份，只能领取自己的任务、读自己的输入和回执、心跳及上传自己的成品。管理员通过现有管理入口创建身份/指定任务；制作方不取得管理员会话、数据库或系统权限。Token 文件权限必须为 0600，保存在受保护目录，不能进成品或 Git。

## 一次准备，同一事务续接

以下环境变量仅表示调用者自己的路径；脚本没有机器或厂商目录约定。项目执行记录仍按本项目纪律放到 `data/reports/motion-delivery-20261106/`，冻结输入与私密记录不得提交。

```sh
python scripts/motion_deliver.py \
  --base-url "$PUBLIC_SITE_URL" \
  --token-file "$MOTION_TOKEN_FILE" \
  --state-dir "$MOTION_STATE_DIR" --video-id 69 \
  prepare --task-id "$MOTION_TASK_ID"
```

优先提供管理员分配的准确 task ID；领取接口是 `POST /api/motion-agent/v1/tasks/{taskId}/claim`。不指定时使用现有 `/claims`，但回执和冻结输入的 video ID 必须等于 `--video-id`，否则停止，不上传。`prepare` 持久保存 claimKey、uploadKey、claim 和 input.json；重跑沿用它们，不自动换任务。HTTP 204 表示没有可领取任务，不代表成品已发布。

若之后需要实际制作，先用同样公共参数调用 `heartbeat` 确认 producing；制作期间应在租约到期前继续心跳。过期或 execution_unknown 不得自行重新生成作品，按回执由管理员走现有停止确认/取消/重试入口。已经做好的库存仅领取并交付，不重新调用模型。

## QA与成品合同

成品目录只放本次实际提供的资源，根入口为 `index.html`；相对路径限 ASCII 字母、数字及 `._/-`，禁止链接、特殊文件、路径穿越和大小写重名。资源类型与现有服务端一致；最多500件资源、单件10MiB、压缩和展开总量各50MiB，manifest最多256KiB。服务端的实际容量门仍为最终依据，不因本地打包通过而保证上传一定有空间。内联脚本、外链资源等播放限制仍按现有隔离播放器/CSP合同执行，本工具不改写作品或放宽隔离。

制作方完成现有QA后提供普通JSON文件：

```json
{
  "schema": "motion-qa/v1",
  "passed": true,
  "articleSha256": "input.json中binding.articleSha256的原值",
  "filesSha256": "已核成品文件清单的SHA256"
}
```

`filesSha256` 的输入是按 `path` 升序的文件清单：每项 `{path,bytes,sha256}`，字段按键名排序，`ensure_ascii=False`，无缩进、分隔符为 `,` 和 `:`，UTF-8编码；对这份JSON原字节取SHA256。它绑定的是已经过QA的实际文件，不是空白批准标记。工具仅验证，不生成 `passed:true`。

若只取材于冻结组件的一部分，在QA中附 `binding`：原 `analysisId`、原 `articleSha256` 和实际使用的非空 `components` 子集，每个组件及指纹都必须出自冻结input。未附时代表全部冻结组件；不得借默认值虚报作品覆盖范围。QA原记录格式不同的，由制作侧准确映射、保留原记录出处，不重做作品、不伪造QA。

## 完成钩子与回执

制作程序在作品不再写入、QA通过之后直接执行同一条命令；Codex、Kimi Code或其它获准Agent调用方式相同：

```sh
python scripts/motion_deliver.py \
  --base-url "$PUBLIC_SITE_URL" \
  --token-file "$MOTION_TOKEN_FILE" \
  --state-dir "$MOTION_STATE_DIR" --video-id 69 \
  deliver --production-stopped \
  --assets-dir "$MOTION_ASSETS_DIR" --qa-file "$MOTION_QA_FILE" \
  --title '本次作品标题' --scope '本次实际解释范围' \
  --producer-name 'Kimi Code' --producer-version '本次制作工具版本'
```

工具先查原任务回执；相同包已经 integrated 就直接返回，不再PUT。否则确定性封包保存 package.zip 和摘要，先发送 `phase=produced` 心跳（带 packageSha256、uploadKey、productionStopped=true），再PUT `/artifact`，最后重新GET `/receipt`。请求头为 `X-Motion-Agent-Token`、`X-Motion-Lease-Id`、`X-Motion-Attempt`、`X-Motion-Package-Sha256`、`X-Motion-Upload-Key`。上传失败后保留原目录重跑同条命令，不删state、换ID或生成另一份包；失去响应先单独调用 `receipt`。已绑定包不能换字节。

`--production-stopped` 是调用方对制作已经结束的明确声明。已完成且封包绑定的传输租约可按原服务端协议续接；初次完成前过期、未知制作、撤销身份、来源变化一律停止，由服务器判定，不盲重制。一次本地状态目录有进程锁，禁止同目录多进程并写。不同身份必须用独立任务和状态目录。

回执保留 taskId、artifactId、status、errorCode、attempt、leaseExpired，并增加 videoId、inputSha256、packageSha256、articlePath、selected。网页入口沿服务器 `articlePath`，允许BV与分P，不自行拼接。`integrated`只说明服务器已整合，`selected:true`说明该版本是当前选择；二者都不能代替正式网页实测。`superseded/newer_version_integrated`、坏包拒收、来源过期和权限失败都不能报成功。

命令打印JSON；终态失败、execution_unknown或integrated但selected不为true退出2；网络/本地校验等错误退出1；正常操作/idle退出0。错误只打印异常类型，不输出凭据。更多细节查保留的receipt.json及服务端回执，避免把秘密写进普通日志。

本地Mock HTTP测试使用两种厂商可自定义producer值，能证明同合同可调用；不等于已在Kimi Code真实环境运行。真实69正式上传、网页播放与第二独立身份的实际结果由C最终报告给出。

## 证据与空间收尾

state目录包含冻结正文，不应当公开或提交。正常成功后的package.zip/input.json是本通道可再生成副本，完成网页验收并保留必要指纹/回执后按项目授权清理，默认不超过72小时；失败保原state与必要证据，交C登记负责人和期限，不能删唯一证据。脚本不会自动删除调用方的原始成品或QA。
