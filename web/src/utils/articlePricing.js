export function subtitleTierLabel(price) {
  const label = { long: '长视频', extra_long: '超长视频' }[price?.tier]
  if (!label || !Number.isSafeInteger(price.subtitle_chars) || !Number.isSafeInteger(price.multiplier)) return ''
  const chars = new Intl.NumberFormat('zh-CN').format(price.subtitle_chars)
  return `字幕 ${chars} 字 · ${label} ${price.multiplier}×`
}

export function signupBonusCopy(value) {
  return Number.isSafeInteger(value) && value > 0 ? `${value.toLocaleString('zh-CN')} 积分` : '站内积分'
}
