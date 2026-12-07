// 仅供C核对的明确结构例建议；未改展厅文件，也不是站内真实文章。
export function suggestedLegacyText(id, size = 'short') {
  const sentence = '这里按原有顺序说明条件、作用过程和结果。较长内容仍保持完整，读者可以逐项核对，不省略任何字段。'
  const text = size === 'long' ? Array(6).fill(sentence).join('') : '先记录条件，再核对结果。'
  const interviewFull = `【受访者一】记录与判断\n核心观点：先区分记录和推测。\n支撑依据：${text}\n数据/例子：一张清楚的记录表。\n风险/待核验：仍有未检查的情况。\n\n【受访者二】检查边界\n核心观点：不能只检查最常见的一条路。\n支撑依据：${text}\n数据/例子：空记录与多条记录。\n风险/待核验：来源有时间边界。`
  return {
    'legacy.logic-ring':`## 推理过程\n\n第一环：记录条件\n主张：先确认输入。\n机制：${text}\n证据：记录表中的具体条目。\n性质：待核验，不能把推测当成确证。\n\n第二环：检查结果\n主张：再检查输出。\n机制：${text}\n证据：重复检查得到的记录。\n性质：有支撑但仍有边界。`,
    'legacy.viewpoint-support':`### 核心观点\n\n核心观点：明确条件后再下判断。\n支撑依据：${text}\n数据/例子：对照两份可核查的记录。\n风险/待核验：样本并不等于全部情况。`,
    // light入口不能让前8行命中章节观点检测；首句仍交给原splitInterviewLineGroups归入claim。
    'legacy.interview-light':`### 讨论记录\n\n${interviewFull.replaceAll('核心观点：', '')}`,
    // full入口不加Markdown章节标题，令显式受访者块留在preSectionLines→renderStructuredBody。
    'legacy.interview-full':interviewFull,
    // 这一额外支路只有full body且看见引导词才执行。不要套在默认general/light章节内。
    'legacy.steps-numbered':`关键步骤\n\n1. **整理资料**\n${text}\n\n2. **核对记录**\n${text}`,
    // 同源识别器支持主张/论点，不支持“论断”这个表头，改结构例，不改parser判据。
    'legacy.evidence-grid':`| 主张 | 证据等级 |\n|---|---|\n| 条件已经确认 | 确证（逐条记录） |\n| 结果可能相同 | 推测（${text}） |`,
    'legacy.evidence-rows':`| 主张 | 证据等级 | 来源 |\n|---|---|---|\n| 条件已经确认 | 确证（逐条记录） | ${text} |\n| 结果可能相同 | 推测（需要进一步核对） | 当前记录 |`,
    'legacy.section-h3-h4':`### 子章节\n\n${text}\n\n#### 更细的一节\n\n${text}`,
    'legacy.finance-inline':`上涨与下跌是结构例中的明确词语。${text}回撤与反弹仍需保留文字，不能只靠颜色。`,
  }[id]
}
