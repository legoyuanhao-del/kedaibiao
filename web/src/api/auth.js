import { accountActionError } from '@/auth/securityOperation.js'
import { accountJson } from '@/auth/request.js'
import { signIn, signOut, signUp, sendResetEmail } from '@/auth/supertokens.js'

export const login = signIn
export const register = signUp
export const resetPassword = sendResetEmail

export const logout = signOut

export function me() {
  return accountJson('/me')
}

export const account = () => accountJson('/me/account')
export async function accountAction(path, body) {
  const { withAuthTimeout } = await import('@/auth/request.js')
  return withAuthTimeout(async ({ signal }) => {
    const response = await fetch(`/api/me/${path}`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal })
    const result = await response.json().catch(() => ({}))
    if (!response.ok) throw accountActionError(result, response.status)
    return result
  }, '账号操作')
}
