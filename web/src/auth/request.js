// 给身份请求设置总时限；同时取消底层 fetch，避免界面永久停在“处理中”。
export async function withAuthTimeout(operation, label = '账号请求', timeoutMs = 12000) {
  const controller = new AbortController()
  let timer
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort()
      const error = new Error(`${label}超时，结果尚未确认。请稍后重试；注册时请先尝试登录，避免重复提交。`)
      error.code = 'AUTH_TIMEOUT'
      reject(error)
    }, timeoutMs)
  })
  const options = { preAPIHook: async ({ url, requestInit }) => ({ url, requestInit: { ...requestInit, signal: controller.signal } }) }
  try { return await Promise.race([Promise.resolve().then(() => operation({ signal: controller.signal, options })), timeout]) }
  catch (error) {
    if (error.code === 'AUTH_TIMEOUT' || /超时/.test(error.message || '')) throw error
    if (error instanceof TypeError || error.name === 'AbortError') throw new Error('无法连接账号服务，请检查网络后重试。')
    // SDK的非2xx错误可能只含英文/响应对象，不向读者输出内部栈或服务地址。
    if (!/[\u4e00-\u9fff]/.test(error.message || '')) throw new Error('账号服务暂时不可用，请稍后重试。')
    throw error
  } finally { clearTimeout(timer) }
}

export function accountJson(path) {
  return withAuthTimeout(async ({ signal }) => {
    const response = await fetch(`/api${path}`, { signal, credentials: 'include', cache: 'no-store' })
    if (!response.ok) throw new Error('暂时无法读取账号状态，请稍后重试。')
    return response.json()
  })
}

export const getAccountServiceStatus = () => accountJson('/auth-status')

let sessionTail = Promise.resolve()
let activeSessionSignal = null

// Session SDK不接受单次options；使用其真正支持的初始化hook为底层请求加取消信号。
export async function sessionPreAPIHook({ url, requestInit }) {
  const signal = activeSessionSignal || AbortSignal.timeout(12000)
  return { url, requestInit: { ...requestInit, signal } }
}

export function sessionRequest(operation, label) {
  return withAuthTimeout(({ signal }) => {
    const work = sessionTail.then(async () => {
      if (signal.aborted) throw new Error(`${label}超时，结果尚未确认，请稍后重试。`)
      activeSessionSignal = signal
      try { return await operation({ signal }) }
      finally { if (activeSessionSignal === signal) activeSessionSignal = null }
    })
    // 队列跟随SDK真正结束，不能跟随仅UI超时的race提前放行下一次会话操作。
    sessionTail = work.catch(() => {})
    return work
  }, label)
}
