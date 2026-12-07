// 只翻译真实合同值，不推断任务成功或修改账本。
export const ledgerTypes = Object.freeze({
  opening: '期初余额', reserve: '预占', settle: '结算', release: '退款（退回预占）',
  admin_adjust: '管理员调整', refund_reversal: '退款冲正',
})
export const analysisStates = Object.freeze({
  queued: '分析排队中', running: '分析处理中', succeeded: '分析已完成',
  failed: '分析失败', cancelled: '分析已取消',
})
export const motionStates = Object.freeze({
  queued: '动画排队中', retry_wait: '等待重试', leased: '已领取，等待制作',
  producing: '动画制作中', produced: '已制作，待上传或验收', uploaded: '已上传，待验收',
  validating: '动画验收中', execution_unknown: '制作执行结果未知，待确认',
  integrated: '动画已交付', failed: '动画失败', cancelled: '动画已取消',
  rejected: '动画验收未通过', superseded: '已被新版本替代',
})
const rawValue = value => typeof value === 'string' && value ? `（${value}）` : ''
export function ledgerEntryText(entry, userId) {
  const type = entry?.entry_type
  // 唯一可靠的赠分身份是当前用户的稳定billing_key，不能凭金额或备注猜。
  const id = String(userId ?? '')
  if (type === 'admin_adjust' && /^[1-9]\d*$/.test(id) && entry.billing_key === `signup_bonus:${id}`) return '邮箱验证赠分'
  return typeof type === 'string' && Object.hasOwn(ledgerTypes, type) ? ledgerTypes[type] : '未知积分类型' + rawValue(type)
}
export function requestStatusText(record) {
  const states = record?.kind === 'motion' ? motionStates : analysisStates
  return typeof record?.status === 'string' && Object.hasOwn(states, record.status) ? states[record.status] : '状态待确认' + rawValue(record?.status)
}
