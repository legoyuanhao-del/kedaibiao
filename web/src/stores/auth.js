import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import * as authApi from '@/api/auth.js'
import { restoreSession, sendVerificationEmail, initialiseAccountSdk } from '@/auth/supertokens.js'
import { verifiedAccountNotice } from '@/auth/navigation.js'
import { getAccountServiceStatus } from '@/auth/request.js'

export const useAuthStore = defineStore('auth', () => {
  const user = ref(null)
  const loading = ref(false)
  const error = ref('')
  const notice = ref('')
  const phase = ref('')
  const mailLoading = ref(false)
  const resendAt = ref(0)
  const serviceStatus = ref(null)
  const serviceCheck = ref('unknown')
  let identityEpoch = 0
  let checkingService = null

  function checkService() {
    if (checkingService) return checkingService
    serviceCheck.value = 'loading'
    checkingService = Promise.resolve().then(getAccountServiceStatus).then(state => {
      if (![state?.public_accounts_enabled, state?.login_available, state?.phone_available].some(value => typeof value === 'boolean')) {
        throw new Error('账号服务暂不可用，请稍后重试。')
      }
      serviceStatus.value = state
      serviceCheck.value = 'ready'
      return state
    }).catch(error => {
      serviceStatus.value = null
      serviceCheck.value = 'error'
      throw error
    }).finally(() => { checkingService = null })
    return checkingService
  }

  async function resendVerification() {
    if (mailLoading.value || Date.now() < resendAt.value) return false
    mailLoading.value = true
    error.value = ''
    // 失败也短暂节流，避免连点；成功或超时（结果未知）等待一分钟。
    resendAt.value = Date.now() + 5000
    try {
      const state = await checkService()
      if (!state.email_available || !state.login_available) throw new Error(state.message || '验证邮件服务暂不可用，请稍后重试。')
      const result = await sendVerificationEmail()
      if (result.status === 'EMAIL_ALREADY_VERIFIED_ERROR') {
        await restore()
        notice.value = '邮箱已经验证，无需重新发送。'
        return true
      }
      if (result.status !== 'OK') throw new Error('验证邮件发送未完成，请稍后重试。')
      resendAt.value = Date.now() + 60000
      notice.value = '验证邮件已交给邮件服务，请查收邮箱（也可查看垃圾邮件）。'
      return true
    } catch (e) {
      if (e.code === 'AUTH_TIMEOUT') resendAt.value = Date.now() + 60000
      error.value = e.code === 'AUTH_TIMEOUT' ? `验证邮件请求超时，发送结果未知，请稍后重试。${e.message}` : `验证邮件发送未确认，请稍后重试发信，无需重新注册。${e.message}`
      return false
    } finally { mailLoading.value = false }
  }

  const accountsClosed = computed(() => serviceStatus.value?.public_accounts_enabled === false)
  const accountServicePhase = computed(() => {
    if (serviceCheck.value !== 'ready') return serviceCheck.value
    if (accountsClosed.value) return 'closed'
    const state = serviceStatus.value
    return state?.login_available === true || state?.phone_available === true ? 'open' : 'error'
  })
  const accountActionsReady = computed(() => accountServicePhase.value === 'open' && !loading.value)
  const isLoggedIn = computed(() => !!user.value?.id)
  const isAdmin = computed(() => user.value?.role === 'admin')

  async function restore() {
    const owner = ++identityEpoch
    try {
      loading.value = true
      const state = await checkService()
      if (owner !== identityEpoch) return false
      if (state.public_accounts_enabled === false) { user.value = null; notice.value = state.message; return false }
      if (accountServicePhase.value !== 'open') throw new Error('账号服务暂时不可用，请稍后重试。')
      initialiseAccountSdk()
      const active = await restoreSession()
      if (owner !== identityEpoch) return false
      if (!active) { user.value = null; return false }
      const current = await authApi.me()
      if (!current?.id) throw new Error('登录状态暂未确认，请重新读取账号或重新登录。')
      if (owner === identityEpoch) { user.value = current; notice.value = verifiedAccountNotice(current, notice.value); return true }
      return false
    } catch (e) {
      if (owner === identityEpoch) { user.value = null; error.value = e.message }
      return false
    } finally {
      if (owner === identityEpoch) loading.value = false
    }
  }

  async function login(email, password, register = false) {
    if (loading.value) return false
    const owner = ++identityEpoch
    loading.value = true
    error.value = ''
    notice.value = ''
    phase.value = '正在检查账号服务…'
    let accountAccepted = false
    try {
      const state = await checkService()
      if (!state.login_available || (register && !state.registration_available)) throw new Error(state.message || '账号服务暂不可用，请稍后重试。')
      initialiseAccountSdk()
      phase.value = register ? '正在创建账号…' : '正在登录…'
      const res = register ? await authApi.register(email, password) : await authApi.login(email, password)
      if (res.status !== 'OK') {
        const duplicate = res.status === 'FIELD_ERROR' && res.formFields?.some(field => field.id === 'email' && /already|exist|已/i.test(field.error))
        throw new Error(duplicate ? '这个邮箱已经注册，请登录后重新发送验证邮件，或使用找回密码。' : res.status === 'WRONG_CREDENTIALS_ERROR' ? '邮箱或密码不正确，请检查后重试。' : '邮箱或密码不符合要求，请使用至少8位、含字母和数字的密码。')
      }
      accountAccepted = true
      phase.value = '正在读取账号…'
      const current = await authApi.me()
      if (owner !== identityEpoch) return false
      user.value = current
      if (register) {
        notice.value = '账号已创建，邮箱尚未验证。'
        phase.value = '正在发送验证邮件…'
        if (!await resendVerification()) notice.value = '账号已创建，邮箱尚未验证。请稍后在本页重新发送验证邮件。'
      }
      return owner === identityEpoch
    } catch (e) {
      if (owner !== identityEpoch) return false
      error.value = accountAccepted ? `账号请求已成功，但后续状态暂未读取完成。请先尝试登录，不要重复注册。${e.message}` : e.message
      return false
    } finally {
      if (owner === identityEpoch) { loading.value = false; phase.value = '' }
    }
  }

  async function logout() {
    const owner = ++identityEpoch
    loading.value = true
    phase.value = '正在退出登录…'
    error.value = ''
    try {
      await authApi.logout()
      if (owner !== identityEpoch) return false
      user.value = null
      notice.value = ''
      return true
    } catch (e) {
      if (owner === identityEpoch) error.value = `退出结果尚未确认，请重试。${e.message || ''}`
      return false
    } finally {
      if (owner === identityEpoch) { loading.value = false; phase.value = '' }
    }
  }

  async function finishSecurityChange() {
    // 服务端敏感操作已成功；先使旧restore结果失效，再经官方SDK完成客户端退出。
    // 失败只表示客户端退出结果未知，不撤回已成功的改密/换邮箱事实。
    user.value = null
    return logout()
  }

  return {
    user,
    loading,
    error,
    notice,
    phase,
    mailLoading,
    resendAt,
    serviceStatus,
    accountsClosed,
    accountServicePhase,
    accountActionsReady,
    checkService,
    resendVerification,
    isLoggedIn,
    isAdmin,
    restore,
    login,
    logout,
    finishSecurityChange,
  }
})
