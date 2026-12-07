// SHA-256（Web Crypto 封装）。非安全上下文（如纯 http 局域网）下 crypto.subtle 不可用，返回 null。
export async function sha256Hex(text) {
  if (!globalThis.crypto?.subtle) return null
  const data = new TextEncoder().encode(String(text ?? ''))
  const digest = await globalThis.crypto.subtle.digest('SHA-256', data)
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
}
