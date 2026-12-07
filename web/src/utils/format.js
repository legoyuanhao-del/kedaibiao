// 通用格式化工具

export function formatDateShort(value) {
  if (!value) return ''
  let d
  const s = String(value).trim()
  if (/^\d+$/.test(s)) {
    // unix 秒时间戳
    d = new Date(Number(s) * 1000)
  } else {
    d = new Date(s)
  }
  if (Number.isNaN(d.getTime())) return s
  return `${String(d.getFullYear()).slice(2)}/${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')}`
}

export function formatTimestamp(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds || 0) || 0))
  const hours = Math.floor(value / 3600)
  const minutes = Math.floor((value % 3600) / 60)
  const sec = value % 60
  const pad = (item) => String(item).padStart(2, '0')
  return hours ? `${pad(hours)}:${pad(minutes)}:${pad(sec)}` : `${pad(minutes)}:${pad(sec)}`
}

export function formatDuration(seconds) {
  if (!seconds && seconds !== 0) return ''
  const total = Math.floor(Number(seconds))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  if (h > 0) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  }
  return `${m}:${String(s).padStart(2, '0')}`
}
