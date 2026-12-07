// 固定定位相对视口；窄窗口和边缘触发器也不会把说明裁出画面。
export function tooltipPosition(anchor, size, viewport) {
  const gap = 8, margin = 10
  const width = Math.min(size.width, Math.max(0, viewport.width - margin * 2))
  const height = Math.min(size.height, Math.max(0, viewport.height - margin * 2))
  const left = Math.max(margin, Math.min(anchor.left, viewport.width - width - margin))
  const below = anchor.bottom + gap
  const top = below + height <= viewport.height - margin ? below : Math.max(margin, anchor.top - height - gap)
  return { left, top, maxWidth: Math.max(0, viewport.width - margin * 2), maxHeight: Math.max(0, viewport.height - margin * 2) }
}
export const CONCEPT_HELP = {
  points: '用七个要点先看主题、背景和关键结论，适合快速判断这篇值不值得细读。',
  quick: '按视频时间顺序概括各段内容，方便定位想看的片段；来源会注明是 B 站提供还是站内整理。',
  formal: '把整段视频整理成连贯、可阅读的文章，保留完整内容脉络。',
  analysis: '围绕核心问题拆开观点、证据和推理，帮助理解结论为什么成立。',
  motion: '用分步图示演示难懂的关系或过程；每步播完停住，可翻页和重播。',
  deep: '除了标题，也在已收录的字幕和正文中找关键词；未收录的内容搜不到。',
  types: '按内容怎样展开来筛选，例如观点论证或机制解释；与主题所属学科不同。',
}
