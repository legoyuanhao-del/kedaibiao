import { withAuthTimeout, sessionPreAPIHook, sessionRequest } from './request.js'
import EmailPassword from 'supertokens-web-js/recipe/emailpassword'
import EmailVerification from 'supertokens-web-js/recipe/emailverification'
import Session from 'supertokens-web-js/recipe/session'

import ReactSuperTokens from 'supertokens-auth-react'
import ReactEmailPassword from 'supertokens-auth-react/recipe/emailpassword'
import ReactEmailVerification from 'supertokens-auth-react/recipe/emailverification'
import ReactSession from 'supertokens-auth-react/recipe/session'
import { boundedRecipes, reportAuthRequest } from './officialRequest.js'
import { usernameError } from './username.js'
import { accountDestination, accountPageDestination } from './navigation.js'
import { zh } from './zh.js'
import { SITE_NAME } from '../config/brand.js'

let navigate = (path) => window.location.assign(path)
let afterAuth = async () => {}
let returnTo = '/me'
let signedOut = () => {}
export function setAuthBridge(bridge) { navigate = bridge.navigate; afterAuth = bridge.afterAuth; returnTo = accountDestination(bridge.returnTo); signedOut = bridge.signedOut || (() => {}) }
export const authRecipes = [ReactEmailPassword, ReactEmailVerification]

// 只初始化一次：React官方界面内部初始化的就是站内调用所用的web-js recipe。
let initialized = false
export function initialiseAccountSdk() {
if (initialized) return
ReactSuperTokens.init({
  appInfo: { appName: SITE_NAME, apiDomain: window.location.origin, websiteDomain: window.location.origin, apiBasePath: '/api/auth', websiteBasePath: '/auth' },
  useShadowDom: false,
  languageTranslations: { defaultLanguage: 'zh', translations: { zh } },
  getRedirectionURL: async (context) => {
    if (context.action === 'SUCCESS') {
      const restored = await afterAuth(context)
      if (restored === false) { navigate('/auth?result=accepted'); return null }
      // 注册须先看账号/验证状态；登录也先补名或验证，不触发收费动作。
      const current = await fetch('/api/me', { credentials: 'include', signal: AbortSignal.timeout(12000) }).then(r => r.ok ? r.json() : null).catch(() => null)
      returnTo = accountDestination(returnTo)
      const path = context.recipeId === 'emailverification' || context.createdNewUser || !current || current.pending_security_operation || current.username_required || !current.email_verified ? accountPageDestination(returnTo) : returnTo
      navigate(path)
      return null
    }
    if (context.action === 'TO_AUTH') { navigate('/auth' + (returnTo !== '/me' ? '?redirect=' + encodeURIComponent(returnTo) : '')); return null }
    return undefined
  },
  recipeList: [
    ReactEmailPassword.init({
      signInAndUpFeature: {
        signUpForm: { formFields: [
          { id: 'username', label: '用户名（3–24位字母、数字或下划线）', placeholder: '注册后不能修改', validate: async value => usernameError(value) },
          { id: 'email', label: '绑定邮箱（必须验证）' },
        ] },
        signInForm: { formFields: [{ id: 'email', label: '用户名或邮箱', placeholder: '忘记用户名可用邮箱登录', validate: async value => value.trim() ? undefined : '请输入用户名或邮箱。' }] },
      },
      override: { functions: original => boundedRecipes(original, { signIn: '登录', signUp: '注册', sendPasswordResetEmail: '发送找回邮件', submitNewPassword: '重置密码' }) },
    }),
    ReactEmailVerification.init({ mode: 'OPTIONAL', override: { functions: original => boundedRecipes(original, { isEmailVerified: '读取邮箱验证状态', verifyEmail: '验证邮箱', sendVerificationEmail: '发送验证邮件' }) } }),
    ReactSession.init({ preAPIHook: sessionPreAPIHook,
      onHandleEvent: event => { if (event.action === 'SIGN_OUT') signedOut() },
      override: { functions: original => ({ ...original, signOut: async input => {
        reportAuthRequest({ busy: true, message: '正在退出登录…' })
        try { const result = await sessionRequest(() => original.signOut(input), '退出登录'); reportAuthRequest({ busy: false, message: '已退出登录。' }); return result }
        catch (error) { reportAuthRequest({ busy: false, message: '退出结果尚未确认，请重试。' + error.message }); throw error }
      } }) },
    }),
  ],
})
initialized = true
}

const fields = (email, password) => [
  { id: 'email', value: String(email || '').trim() },
  { id: 'password', value: String(password || '') },
]

export const signIn = (email, password) => withAuthTimeout(({ options }) => EmailPassword.signIn({ formFields: fields(email, password), options }), '登录')
export const signUp = (email, password) => withAuthTimeout(({ options }) => EmailPassword.signUp({ formFields: fields(email, password), options }), '注册')
export const signOut = () => Session.signOut()
export const restoreSession = () => sessionRequest(() => Session.doesSessionExist(), '恢复登录')
export const sendResetEmail = (email) => withAuthTimeout(({ options }) => EmailPassword.sendPasswordResetEmail({ formFields: [{ id: 'email', value: String(email || '').trim() }], options }), '发送重置邮件')
export const submitNewPassword = (password) => withAuthTimeout(({ options }) => EmailPassword.submitNewPassword({ formFields: [{ id: 'password', value: String(password || '') }], options }), '重置密码')
// 链接中的 token 只交给 Core 校验；前端不解析、不保存它。
export const verifyEmail = () => withAuthTimeout(({ options }) => EmailVerification.verifyEmail({ options }), '邮箱验证')
export const sendVerificationEmail = () => withAuthTimeout(({ options }) => EmailVerification.sendVerificationEmail({ options }), '发送验证邮件')
