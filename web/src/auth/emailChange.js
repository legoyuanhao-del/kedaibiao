// 邮件令牌仅驻留内存，跨页面登录继续；刷新后须重新打开邮件，不写浏览器存储。
let pendingToken = ''
export function rememberEmailChangeToken(token) { if (token) pendingToken = token }
export function emailChangeToken() { return pendingToken }
export function clearEmailChangeToken() { pendingToken = '' }
