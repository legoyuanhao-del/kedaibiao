// 注册先显示验证/投递状态；普通登录仍回到用户原来要读的页面。
export function afterLoginRoute(register, destination) {
  const returnTo = typeof destination === 'string' && destination.startsWith('/') && !destination.startsWith('//') ? destination : '/me'
  return register ? { path: '/me', query: returnTo === '/me' ? {} : { returnTo } } : returnTo
}

const RETURN_KEY = 'biliup.account.reading-return'
export function safeAccountDestination(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || /[\\\u0000-\u001f\u007f]/.test(value)) return null
  let decoded
  try { decoded = decodeURIComponent(value) } catch { return null }
  if (decoded.startsWith('//') || /[\\\u0000-\u001f\u007f]/.test(decoded)) return null
  const url = new URL(value, 'https://local.invalid')
  if (url.origin !== 'https://local.invalid') return null
  if (/^\/(?:auth|login)(?:\/|$)/.test(url.pathname) && !(url.pathname === '/auth/change-email' && !url.search && !url.hash)) return null
  if ([...url.searchParams.keys()].some(key => /token|secret|password|authorization/i.test(key))) return null
  return url.pathname + url.search + url.hash
}
export function rememberAccountDestination(value) {
  const destination = safeAccountDestination(value)
  if (destination && destination !== '/me' && destination !== '/auth/change-email') {
    try { sessionStorage.setItem(RETURN_KEY, destination) } catch {}
  }
  return destination
}
export function accountDestination(value) {
  const direct = rememberAccountDestination(value)
  if (direct) return direct
  try { return safeAccountDestination(sessionStorage.getItem(RETURN_KEY)) || '/me' } catch { return '/me' }
}
export function clearCompletedPluginReturn(path) {
  try {
    if (sessionStorage.getItem(RETURN_KEY) === path) sessionStorage.removeItem(RETURN_KEY)
  } catch { /* 无可用会话存储 */ }
}
export function accountPageDestination(value) {
  const destination = accountDestination(value)
  // 插件确认卡本身就在账号页；保留原查询参数及锚点。
  const url = new URL(destination, 'https://local.invalid')
  if (url.pathname === '/me' && url.searchParams.get('plugin_connect') === '1') return destination
  return '/me' + (destination !== '/me' ? '?returnTo=' + encodeURIComponent(destination) : '')
}
export function hasVerifiedIdentity(user) {
  return (user?.identity_verified ?? user?.email_verified) === true
}
export function phoneLoginDestination(value, user) {
  const destination = accountDestination(value)
  if (destination === '/auth/change-email') return '/me'
  if (!hasVerifiedIdentity(user) || user?.username_required || user?.pending_security_operation) {
    return accountPageDestination(destination)
  }
  return destination
}
export function voucherTopUpDestination(value, auth, reason, available, required) {
  if (auth.accountsClosed || !auth.isLoggedIn || !hasVerifiedIdentity(auth.user) || auth.user?.username_required ||
      !/^积分不足[。.]?$/.test(reason || '') || !Number.isFinite(available) || !Number.isFinite(required) ||
      available >= required) return null
  const destination = safeAccountDestination(value)
  if (!destination?.startsWith('/video/')) return null
  return { path: '/me', query: { returnTo: destination }, hash: '#voucher-redeem' }
}
export function verifiedAccountNotice(user, notice) {
  return user?.email_verified && /尚未验证|验证邮件|账号已创建/.test(notice || '') ? '邮箱已验证，账号状态已更新。' : notice
}
