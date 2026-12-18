// 只翻译真实合同值，不推断任务成功或修改账本。
export const ledgerTypes = Object.freeze({
  opening: '期初余额', reserve: '预占', settle: '结算', release: '退款（退回预占）',
  admin_adjust: '管理员调整', refund_reversal: '退款冲正',
})
export const analysisStates = Object.freeze({
  queued: '分析排队中', running: '分析处理中', succeeded: '分析已完成',
  failed: '分析失败', partial: '分析部分完成', cancelled: '分析已取消',
})
export const motionStates = Object.freeze({
  queued: '动画排队中', retry_wait: '等待重试', leased: '已领取，等待制作',
  producing: '动画制作中', produced: '已制作，待上传或验收', uploaded: '已上传，待验收',
  validating: '动画验收中', execution_unknown: '制作执行结果未知，待确认',
  integrated: '动画已交付', failed: '动画失败', cancelled: '动画已取消',
  rejected: '动画验收未通过', superseded: '已被新版本替代',
})
const rawValue = value => typeof value === 'string' && value ? `（${value}）` : ''
export function ledgerEntryText(entry, userId, hasPhone = false) {
  const type = entry?.entry_type
  if (type === 'admin_adjust' && /^voucher:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(entry.billing_key || '')) {
    return '卡密兑换'
  }
  // 唯一可靠的赠分身份是当前用户的稳定billing_key，不能凭金额或备注猜。
  const id = String(userId ?? '')
  if (type === 'admin_adjust' && /^[1-9]\d*$/.test(id) && entry.billing_key === `signup_bonus:${id}`) {
    return hasPhone ? '手机号验证赠分' : '邮箱验证赠分'
  }
  return typeof type === 'string' && Object.hasOwn(ledgerTypes, type) ? ledgerTypes[type] : '未知积分类型' + rawValue(type)
}
export function requestStatusText(record) {
  const states = record?.kind === 'motion' ? motionStates : analysisStates
  return typeof record?.status === 'string' && Object.hasOwn(states, record.status) ? states[record.status] : '状态待确认' + rawValue(record?.status)
}

export function accountDisplayName(user) {
  if (user?.display_pref === 'bili' && user.bili_name) return user.bili_name
  if (user?.display_pref === 'nickname' && user.nickname) return user.nickname
  return user?.phone_masked || user?.username || user?.nickname || user?.bili_name || '我'
}

export function maskedAccountIdentity(user) {
  if (user?.phone_masked) return user.phone_masked
  const split = user?.email?.lastIndexOf('@') ?? -1
  if (split < 1) return ''
  return `${Array.from(user.email.slice(0, split))[0]}***${user.email.slice(split)}`
}

export function formatAccountDate(value) {
  if (!value) return ''
  const utc = String(value).match(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.(\d+))?$/)
  const iso = utc ? `${utc[1]}T${utc[2]}.${(utc[3] || '').padEnd(3, '0').slice(0, 3)}Z` : value
  const time = new Date(iso)
  return Number.isNaN(time.getTime()) ? '' : time.toLocaleString('zh-CN', { hour12: false })
}

export function accountCenterTab(route, needsSetup = false) {
  if (route.hash === '#voucher-redeem' || route.hash === '#plugin-connection') return 'credits'
  const tab = route.query.tab
  if (['articles', 'credits', 'settings'].includes(tab)) return tab
  if (route.query.plugin_connect === '1') return 'credits'
  if (tab === 'account' || needsSetup) return 'settings'
  return 'articles'
}
