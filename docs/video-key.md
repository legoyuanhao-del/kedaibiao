# 视频业务键与旧逻辑图退役

对外使用 `{bvid}_p{page_number}`，如 `BV1MKbY6JECF_p2`。合并单元保持原有合成 bvid，再追加 `_pN`；不改数据库主键、外键、历史动画目录或成品包。

Python 权威实现是 `server/app/core/video_key.py`，数据库解析由 `shared._resolve_video_id` 使用。浏览器对齐实现为 `web/src/utils/videoLinks.js`，共同边界由 Python/Node 契约测试覆盖。

- 标准键准确查相同 bvid 和 P；不存在返回 404。P 必须为无前导零的正整数。
- 数字 ID 与旧 `BV::pN` 保留读取兼容。裸 BV 仅在数据库能够确认单 P 时解析；多 P 不默认选 P1。
- 新网页链接一律 `/video/{bvid}?p=N`；直接访问数字/标准键网页时按查到的真实身份规范跳转，保留页签与锚点。额外错误 `p` 不能把数字 ID 指向另一篇。
- 详情、视频列表、个人任务、动画 GET/POST、制作回执附加 `video_key`、`bvid`、`page_number`；动画制作侧同时带 `videoKey`、`pageNumber`。旧 `id`、`video_id`、`videoId` 保留。
- 内部 API 可以继续接受数字 ID，但网页不再用数字生成链接。缺少 BV/P 的记录不猜 P1、不拿任务 ID 冒充视频 ID。
- MD、HTML 和插件全文导出名包含 BV/P，避免同标题多 P 覆盖。

制作参数见 `motion-maker-interface.md`。新的 `--video BV..._pN prepare --task-id TASK` 在领取前先核任务回执的 BV/P；旧 `--video-id` 兼容。原文 SHA、组件绑定计算规则与内部 video.id 不变；新 input 含新增身份字段，其 inputSha256 按实际新字节计算。旧冻结 input、已接收任务包不可为了补字段而改写。

网站不再提供历史逻辑图的 UI、生成路由、模型提示词入口或后台生成任务。历史 `artifacts` 表与文件保持；其他合法 artifact 的网页只读接口继续按原权限访问。插件已无图片消费者，因此其专用旧逻辑图读取权限一并退役，不扩大访问能力。历史迁移中保留的相关字段不是现役生成入口。
