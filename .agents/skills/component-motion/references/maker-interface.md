# 平台执行者 · 动画收件与发布接口（保留 v1）

状态：固定画内填表协议已接入项目。运行环境是否支持，以 receipt.contentFormSupport 实际回执核对；M4 资产迁移尚需按部署说明在各环境就位。已开通本机专用投递身份的制作线程可通过机器审片自动发布离线 v2 作品。下文的人工收件流程继续用于已分配 job 的交付。

工具要求 Python≥3.10 和 Node；Python 离线编译用标准库，配色审计调用同版 Node 模块。联网命令复用项目既有 httpx 环境，不自动安装。

制作方收到一个request目录（source.json、job.json、content-form.json）及同版工具包。
只交scene.js、assets/、填写后的content-form.json、原job.json。凭据和租约由本地执行者保管；制作方无需服务器账号或VPS权限。

## 动画选题

Mac 本地执行者在新作取得准确分 P 的冻结来源后、交制作方之前，执行一次下列步骤。离线制作从导出的 input.json 开始，已有任务用 request/source.json。将镜像根目录设为本机已登记的 M5 镜像位置，报告保存在单独的本次工作目录。沿用已有项目环境，不需要启动服务器。

```bash
.venv/bin/python scripts/motion_topic_selection.py \
  --video "$VIDEO_KEY" --mirror "$M5_MIRROR" --source "$FROZEN_SOURCE" \
  --state-dir "$HOME/Library/Application Support/Biliup/motion-topics" \
  --out "$WORK_DIR/topic-selection.json"
```

VIDEO_KEY 采用精确的 BV号_p分P。WORK_DIR 为每次任务新建的私有目录。初次使用需本机已有获准的两家模型配置，不能向制作方索要或发送密钥。此步骤只在本机读公开材料，不向网站索取身份。未取得正式来源前可省略 --source 预研，正式选题必须重新带来源校验，不能复用其他任务的文件。加 --offline 可只查缓存。

把 recommended 的 primary 和不同机制的 backup 连同原文依据交给制作方复核。skip 表示建议放弃自动推荐，manual 表示本次不具备自动判断条件。两者都允许手动选题。输出文件不可覆盖，如需对新版来源复核请用新工作目录。授权、租约和心跳仍由原本地执行流程负责。不得为了等待模型阻塞心跳或提前申请任务。

## 制作方永久规范（唯一源）

制作方从 [极简总入口](kimi-v2-migration-brief.md) 读取两份职责分离规范：

- [01 字段输出与入库准入规则](motion-agent/01-form-and-admission-rules.md)：字段/长度、来源、时间、文件与合法任务。
- [02 动画制作与运行时规则](motion-agent/02-scene-and-runtime-rules.md)：场景接口、透明画布、实时舞台、配色和真实宿主检查。

本文件仅维护本地执行者的任务、租约、收件与发布操作，不再复制制作字段表与运行时规则。v1原包及指纹继续保留；v2迁移须重装配/真实QA，不能靠服务器改配置替旧包换壳。

## 本地执行者：先有合法任务，再交文件

以下路径均为项目内独立目录。TOKEN留在受保护目录；STATE保留同一次任务原claim/uploadKey，不删后重领。

```bash
python3 scripts/motion_deliver.py --base-url ORIGIN --token-file TOKEN --state-dir STATE --video BV1MKbY6JECF_p1 prepare --task-id TASK
python3 scripts/motion_local_delivery.py request --video BV1MKbY6JECF_p1 --state-dir STATE --output-dir REQUEST
```

本机自动投递使用完整仓库的 `scripts/motion_auto_publish.py --video BV号_p分P --input 离线request/input.json --maker 成品目录 --state-dir 私有事务目录`。配置 `PUBLIC_SITE_URL` 和 `MOTION_TOKEN_FILE` 后可由制作线程直接运行。机器通过才建单并上传；复用同一目录查询、续办。

普通制作身份的 TASK 由项目分配，不能用随机ID新建收费任务。prepare成功才有STATE/input.json及state.json；idle不是可制作状态。request只导出公共来源/任务轮次/框架标识，不导出token/lease/uploadKey。

租约120秒。原收发器没有贯穿离线制作的常驻心跳；本地执行者可在独立前台运行有截止时间的session，复用原heartbeat，默认每30秒续租。它在整合/失败/截止/手动停止时退出，不创建服务或替代任务，也不自动绕过QA发布。离线太久、身份撤销、来源改变或execution_unknown，先查receipt并停止，不上传过期state。

```bash
python3 scripts/motion_local_delivery.py session --state-dir STATE --token-file TOKEN --seconds 3600 --interval 30
# 若不运行前台session，本地执行者须主动续租；单次续租：
python3 scripts/motion_local_delivery.py heartbeat --state-dir STATE --token-file TOKEN
python3 scripts/motion_local_delivery.py receipt --state-dir STATE --token-file TOKEN
```

## 制作方交付与本地接收

```bash
python3 scripts/motion_local_delivery.py submit --input-dir MAKER --output-dir HANDOFF
python3 scripts/motion_local_delivery.py receive --state-dir STATE --handoff-dir HANDOFF
```

submit先写临时目录，最后写COMPLETE.json再原子交接；receive独立复核集合、大小、SHA、任务/轮次/来源/框架，并把已核字节快照到私有工作目录后编译。COMPLETE缺失或文件有改动即拒收。公共运行件/文字层/生成配置自动带入；输出在STATE/accepted/assembled，制作方不维护这些文件。

同一完整包重复submit/receive复用原输出；不同包不覆盖同次已接收或封存事务。中断后先运行同一receive，已原子接收的完整输出可恢复登记；未完成临时目录没有成功标记，保留现场核查，不手改COMPLETE假装完成。

## 真实QA之后固定上传

必须在实际网站宿主检查横竖、每步文字/来源、模型、末态/重播、三维操作。QA沿motion-qa/v1绑定最终全部文件，evidence必须包含visual/interaction/source三类真实文件（各含kind/path/sha256），testFixture不能通过本地qa-ready。工具校验文件与摘要，不能自动代替人的语义/画面判断。

```bash
python3 scripts/motion_local_delivery.py qa-ready --state-dir STATE --qa-file QA
python3 scripts/motion_local_delivery.py publish --state-dir STATE --token-file TOKEN
python3 scripts/motion_local_delivery.py receipt --state-dir STATE --token-file TOKEN
```

publish 先核原 receipt 返回的 contentFormSupport 或 contentFormCompatibility 中与实际作品版本对应的精确框架 SHA；旧服务器未部署该能力即停止，不发送新表格包。通过后沿原motion_deliver及已有HTTPS API。网络不明保留STATE/package.zip，先同state receipt；不删state、不换任务/上传键。只有真实回执status=integrated且selected=true、包SHA/作品ID正确，local-result才为updated；未选中的已整合包标integrated_not_selected，不冒当前页面已更新。读者HTML离线导出与制作ZIP交付是两条用途不同的链路。

## 同版工具与校验边界

内容表 motion-content-form/v1、画内 slots v1；新任务默认 framework=motion-picture-form/v2，旧表缺 framework 时严格按 v1 编译（绝不冒升级）。固定框架同时保留 v1 原 SHA 和 v2 独立 SHA；公共运行件仍j28-standard-v1，没有第二个播放器。服务器对可选contentForm声明逐包核框架指纹/同包文字/生成配置/冻结原文才通过API返回，前端才采用画内单份呈现。声明缺失的旧成品仍走兼容显示，声明有错明确拒绝。网站与后端须同版采用；本地测试通过不代表某个远端环境已部署。历史数据迁移与框架唯一源见 `motion-assets-and-framework.md`。

旧scene-only presentation入口和motion_deliver保留合法旧CLI兼容，旧ZIP不改；新制作方只读两份永久规范，本文件面向平台执行者。来源安全、隔离sandbox、nonce、CSP和既有租约权限不放宽。

## 对外视频身份（BV+P）

唯一业务键为`{bvid}_p{page_number}`，例如`BV1MKbY6JECF_p2`。合并单元保留原合成bvid再加`_pN`；不改数据库内部id，也不重命名历史动画目录。网页入口使用`/video/{bvid}?p=N`。裸BV不能猜多P，错误P明确失败。

本地执行者优先用`motion_deliver.py --video BV..._pN ... prepare --task-id TASK`；它先用原制作身份读取已分配任务回执核对BV和P，再领取，不扫描随机队列。旧`--video-id`继续兼容。后续receipt/heartbeat/deliver使用同一选择参数与原state；不得换号绕过未知结果。

`motion_local_delivery.py`各动作接受`--video BV..._pN`（兼容`--video-id`），在收件/上传之前与冻结source或job逐一核对。新source.json、job.json、state.json及任务回执携带videoKey、bvid、pageNumber，同时保留内部ID。旧冻结input及旧包不能回写；旧无新增字段的交接单仍按原任务/来源SHA检查。

## 只读移植包导出

```sh
python3 scripts/export_motion_migration_kit.py --video BV1AsNC6CELD_p1 --request-dir /合法request --reference-dir /原作品只读目录 --output-dir /新隔离工作包
```

也支持 `--snapshot /独立只读快照/app.db --data-root /对应data`。快照模式无正式job，需合法request再重核；脚本不领取任务、不写库、不联网。每包顶层含 request/、reference-readonly/、README.md、两份永久规则与kit-manifest.json。README/manifest记录本篇A/B类别；已是v2或未知声明不会被误标为旧作。
