export const SAFETY_STAGE_LABELS = {
  formal_summary: '全文梳理', paragraph: '分段概要', analysis: '专题解读',
}
export const SAFETY_STAGE_TABS = {
  formal_summary: 'formal', paragraph: 'quick', analysis: 'analysis',
}
export const SAFETY_REFUSAL_TITLE = '该环节触发模型安全限制，暂未自动生成'
export const SAFETY_REFUSAL_NOTE = '系统已自动记录并跳过本环节（不影响其他已完成步骤），管理员事后会尝试更换其他模型补充处理。'

export function safetyStages(refusals) {
  return Object.keys(SAFETY_STAGE_LABELS).filter(stage => refusals?.[stage])
}

export function blockedAnalysisScopes(refusals, isAdmin) {
  if (isAdmin) return []
  if (refusals?.formal_summary) return ['standardize', 'typed', 'both']
  return refusals?.analysis ? ['typed', 'both'] : []
}
