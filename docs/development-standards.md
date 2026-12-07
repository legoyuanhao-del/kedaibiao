# 全项目开发规范文档（v1 草案 · 2026-08-16）

> 本文件是「代码结构梳理」任务的定稿方向：统一命名、统一 I/O、按功能拆分大文件。
> 由管理线程起草，产品方确认后，作为后续机械重构的开发 agent 的**唯一执行标准**。
> 重构只动结构与命名，**不改任何业务语义、prompt、分类判据、数据模型**。

## 0. 现状盘点（基线，重构前快照）

- `server/app/` 共 **907 个函数 / 约 3.3 万行**。
- 超长文件（>1500 行，重构对象）：

| 文件 | 行数 | 职责 | 拆分方向 |
|---|---|---|---|
| `services/analysis_protocol.py` | 3936 | 结构化 pass 清洗/锚定/覆盖/修复 | ✅ 已拆 4：anchoring / cleaning / coverage / repair |
| `api/shared.py` | 3334 | 地基：imports + helper + 写作 pass + 结构化 pass | 拆 3：保留 helpers；抽出 writing_pass / structuring_pass |
| `api/routes_analysis.py` | 3128 | 分析路由 + 20+ 个 job handler | 按 handler 组拆（generate / classify / custom / sweep） |
| `services/knowledge.py` | 2615 | 观点卡/概念/碰撞 | 拆 3：cards / concepts / comparison |
| `api/routes_admin.py` | 2310 | 管理路由 + handler | 按功能组拆（batch / correction / content） |
| `api/routes_video.py` | 1907 | 视频路由 + handler | 按功能组拆（list/detail / upload / dashboard） |
| `core/database.py` | 1708 | schema + 迁移 | 保留单文件（schema 天然集中），迁移段拆 `migrations.py` |

## 1. 命名规范（统一后强制）

- **函数**：`动词_名词` 小写下划线。动词白名单：
  `get/list/build/update/save/create/delete/merge/generate/extract/resolve/validate/parse/normalize/compose/load/fetch/run/backfill`。
  其余一律归入最近的白名单动词（例 `do_x` → 按语义改 `run_x` 或 `build_x`）。
- **私有**：单下划线 `_` 前缀；模块内不跨文件调用的私有函数不得被 import。
- **job handler**（E10-B 起）：统一 `_job_<kind>`，用 `@register_handler("<kind>")` 注册，
  handler 文件归属与 kind 前缀一致。
- **模块**：`api/` 下 `routes_<域>.py`；`services/` 下 `<域>.py`（一个域一个文件，不跨域混放）。
- **变量/类**：变量英文驼峰、类 PascalCase；常量全大写。

## 2. I/O 标准（统一后强制）

- **函数签名**：入参带类型注解，返回带类型注解（`dict[str, Any]` 或具体类型）。
- **返回约定**：
  - API 端点返回 JSON 可序列化 dict/list；
  - service 层返回结构化 dict（不直接返回 `sqlite3.Row`，除非明确是内部）；
  - 「找不到/非法」用异常表达（HTTP 层 `HTTPException`，域层 `ValueError`，LLM 层 `LLMError`），
    **不用「返回 None 表示错误」**（易静默）。
- **副作用标注**：会写库的函数，docstring 首行注明「写库」与事务边界（谁提交）。
- **身份/上下文**：不靠闭包/request contextvars 传身份（E10-B 已定：入参显式传或持久化）。

## 3. 文件组织标准

- 单文件**建议 < 800 行**，硬上限 1500 行；超过即按功能拆分。
- 拆分后：原文件名保留为「聚合层」（仅 import + 导出 + 路由挂载），实现下放子模块。
- 每个子模块头部写「职责 + 对外的 I/O 契约」，并链接回本规范文档。

## 4. 执行方式（分阶段，每阶段独立回归）

- **每阶段**：先做「原文件顶层名 vs 拆分后」全量对比扫描（防丢函数/常量）→ 浏览器实跑触发 →
  `test_batch_driver.py` + 相关 e2e + `npm run build`。
- **顺序**（风险从低到高，地基最后）：
  1. `services/analysis_protocol.py` 拆 4；
  2. `services/knowledge.py` 拆 3；
  3. `api/routes_analysis.py` / `routes_admin.py` / `routes_video.py` 按功能组拆；
  4. `api/shared.py` 拆 3（地基，最后、最小步）；
  5. `core/database.py` 迁移段拆出 `migrations.py`。
- **禁止**：边拆分边改业务逻辑；一次拆多文件不回归；重命名后留下旧名兼容层而不清理。

## 5. 关联性检查（本次梳理顺带查）

- 全项目搜 `TODO/FIXME/未实现/降级/兼容` 与「抛 NotImplemented / return None 静默」，
  列出「该连未连」的功能断点（如：某端点写了一半、某 helper 无人调用、某开关无消费方）。
- 产出「功能断点清单」交管理线程逐一判定：接上 or 删除 or 标废弃。
