# 组件渲染样本（给前端本地开发/验收）

> 配合 [`../task-kimi-component-render.md`](../task-kimi-component-render.md) 使用。字段定义以那份任务书 §3-§6 为权威。

## 为什么有这份样本

新两段流水线的**组件数据（新格式：`structure.components` + `article-anchor-v1`）目前还没有落进 `analyses` 表的正式记录**——能产出，但要等依赖链接入（PRD §2.1，Codex）把新流水线接进正式分析入口才会有真实数据。在那之前，前端渲染开发用这份 fixture，覆盖验收所需的全部场景，不依赖生产库。

（注：`shadow_items` 表里 2026-07-22 的影子数据是**旧格式** `sections`+`placement.section_id`，与任务书的新 `anchor.heading_path` 不通用，别拿它对。）

## 文件

- `analysis-components-fixture.json` —— 4 个样本：
  1. `fixture-full`：**九类组件齐全 + 两层嵌套**（`causal_chain` 第一环带 `children`=`evidence_check`）+ `concept_collection` 末尾。`evidence_check` 覆盖 verified/supported/uncertain/disputed/opinion 五种 status。
  2. `fixture-failed`：`structure.status="failed"` → 只渲正文，不得有任何异常提示。
  3. `fixture-stale`：`anchor.article_sha256` 与正文对不上 → 只渲正文、组件丢弃（不得错位挂载）。
  4. `fixture-plain`：旧一体式分析（无 `structure`）→ 走前端现有渲染。

## 已保证的正确性

- 每个组件 `anchor.article_sha256` = `sha256(content_markdown 全文 utf-8)` 真值，可用于校验"指纹不符则不渲染"。
- 每个 `anchor.heading_path` 与正文标题层级严格对应；`excerpt` 是正文逐字片段，可直接 `indexOf` 定位。

## 两个已定的处理原则

1. **双渲染**：以"有没有新组件数据"为唯一开关，二选一、不叠加。
   `structure.status==="completed"` 且 `components` 非空 → 正文走**纯 Markdown 渲染**、结构一律走新组件卡片；否则（旧分析 / 非 completed）→ 保留现有 `renderAnalysisRichBody` 启发式兜底。
2. **真实数据回归**：Codex 接入依赖链、真实组件数据落库后，再用真实分析回归一遍。
