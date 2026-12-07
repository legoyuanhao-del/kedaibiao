// API 客户端底层封装
// 从旧站 app_core.js 的 api() 函数迁移而来：
// - 自动加 /api 前缀
// - 使用 SuperTokens HttpOnly cookie（不保存 Bearer token）
// - 非 2xx 时抛出带 detail 的 Error

const API_BASE = import.meta.env.VITE_API_BASE || '/api'

// 兼容旧调用点的空函数：正式会话绝不写 localStorage。
export const getToken = () => ''
export const setToken = () => {}
export const clearToken = () => {}

export async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) }

  const url = `${API_BASE}${path}`
  const res = await fetch(url, { ...options, headers, credentials: 'include' })

  if (!res.ok) {
    const text = await res.text()
    let msg = text
    let code = ''
    try {
      const j = JSON.parse(text)
      if (j && j.detail) {
        if (typeof j.detail === 'object') {
          msg = j.detail.message || text
          code = j.detail.code || ''
        } else {
          msg = j.detail
        }
      }
    } catch (_e) {}
    const err = new Error(msg || `请求失败 ${res.status}`)
    err.status = res.status
    err.url = url
    if (code) err.code = code
    throw err
  }

  // 204 No Content 等可能没有 body
  if (res.status === 204) return null
  return res.json()
}

export function get(path, params) {
  const qs = params ? '?' + new URLSearchParams(params).toString() : ''
  return request(path + qs, { method: 'GET' })
}

export function post(path, body, options = {}) {
  return request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    body: body ? JSON.stringify(body) : undefined,
    ...options,
  })
}

export function put(path, body, options = {}) {
  return request(path, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    body: body ? JSON.stringify(body) : undefined,
    ...options,
  })
}

export function del(path, options = {}) {
  return request(path, { method: 'DELETE', ...options })
}
