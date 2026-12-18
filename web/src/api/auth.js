import { accountActionError } from '@/auth/securityOperation.js'
import { accountJson, sessionRequest, withAuthTimeout } from '@/auth/request.js'
import { initialiseAccountSdk, signIn, signOut, signUp, sendResetEmail } from '@/auth/supertokens.js'

export const login = signIn
export const register = signUp
export const resetPassword = sendResetEmail

export const logout = signOut

export function me() {
  return accountJson('/me')
}

export const account = () => accountJson('/me/account')
export const accountArticles = (params) => accountJson('/me/articles?' + new URLSearchParams(params))

async function phoneRequest(action, body, signal) {
  // 初始化会话 SDK 后再调用 fetch，由其接收服务端 Cookie 对应的会话响应头。
  initialiseAccountSdk()
  const response = await fetch(`/api/auth/phone/${action}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', 'st-auth-mode': 'cookie' },
    body: JSON.stringify(body),
    signal,
  })
  const result = await response.json().catch(() => ({}))
  if (!response.ok || result.status !== 'OK') {
    const error = accountActionError(result, response.status)
    const retryAfter = Number(error.details?.retry_after ?? response.headers.get('Retry-After'))
    if (Number.isFinite(retryAfter) && retryAfter > 0) error.retryAfter = retryAfter
    throw error
  }
  return result
}

export const sendPhoneCode = (phone, attemptId) => withAuthTimeout(({ signal }) => phoneRequest('send', { phone, attempt_id: attemptId }, signal), '发送短信')
export const verifyPhoneCode = (phone, challengeId, code) => sessionRequest(
  ({ signal }) => phoneRequest('verify', { phone, challenge_id: challengeId, code }, signal),
  '验证短信',
)

export async function accountAction(path, body) {
  return withAuthTimeout(async ({ signal }) => {
    const response = await fetch(`/api/me/${path}`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal })
    const result = await response.json().catch(() => ({}))
    if (!response.ok) throw accountActionError(result, response.status)
    return result
  }, '账号操作')
}
