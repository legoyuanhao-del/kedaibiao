export const reservedNames = new Set('admin administrator root system support security api auth login logout signup register account me help'.split(' '))
export function usernameError(value) {
  const name = String(value || '').trim()
  if (!/^[A-Za-z0-9_]{3,24}$/.test(name)) return '用户名须为3–24位英文字母、数字或下划线。'
  if (reservedNames.has(name.toLowerCase())) return '此用户名为系统保留名称，请换一个。'
}
