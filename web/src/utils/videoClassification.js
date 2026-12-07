// 新分类是唯一事实；synthesized=true 仅是“无新记录”的显示占位。
export function isNonKnowledge(video) {
  const c = video?.classification
  if (c && typeof c === 'object' && !c.synthesized) return c.knowledge_status === 'non_knowledge'
  if (video?.knowledge_status) return video.knowledge_status === 'non_knowledge'
  return video?.sub_category === '非知识类' && video?.sub_category_status === 'not_recommended'
}

export const NON_KNOWLEDGE_HINT = '模型初判为非知识类，暂不自动分析'
