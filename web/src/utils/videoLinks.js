// 与 core/video_key.py 同合同；数字ID只用于旧路由解析，不生成新页面链接。
export function isVideoBvid(value) {
  return /^BV[0-9A-Za-z]{10}(::[0-9A-Za-z_-]+)?$/i.test(String(value || ''))
}

export function parseVideoKey(value) {
  const raw = String(value || '')
  const exact = raw.match(/^(.+)_p([1-9]\d*)$/)
  if (exact && isVideoBvid(exact[1]) && Number.isSafeInteger(Number(exact[2]))) return { bvid: exact[1], page: Number(exact[2]) }
  const legacy = raw.match(/^(BV[0-9A-Za-z]{10})::p([1-9]\d*)$/i)
  if (legacy && Number.isSafeInteger(Number(legacy[2]))) return { bvid: legacy[1], page: Number(legacy[2]) }
  return isVideoBvid(raw) && !/(?:_p|::p)[0-9]+$/.test(raw) ? { bvid: raw, page: null } : null
}

export function videoKey(videoOrKey) {
  if (videoOrKey && typeof videoOrKey === 'object') {
    const saved = parseVideoKey(videoOrKey.video_key || videoOrKey.videoKey)
    const bvid = videoOrKey.bvid || videoOrKey.video_bvid || saved?.bvid
    const page = videoOrKey.page_number ?? videoOrKey.pageNumber ?? saved?.page
    if (!isVideoBvid(bvid) || !/^[1-9]\d*$/.test(String(page)) || !Number.isSafeInteger(Number(page))) return ''
    return `${bvid}_p${page}`
  }
  const parsed = parseVideoKey(videoOrKey)
  return parsed?.page ? `${parsed.bvid}_p${parsed.page}` : ''
}

export function videoPath(videoOrKey, { tab, query = {}, hash = '', suffix = '' } = {}) {
  const parsed = parseVideoKey(videoKey(videoOrKey) || (typeof videoOrKey === 'string' ? videoOrKey : ''))
  if (!parsed) return '/library'
  const requested = query.p ?? parsed.page
  if (requested != null && (!/^[1-9]\d*$/.test(String(requested)) || Array.isArray(requested) || !Number.isSafeInteger(Number(requested)))) return '/library'
  if (parsed.page && requested != null && Number(requested) !== parsed.page) return '/library'
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries({ ...query, ...(requested != null ? { p: requested } : {}), ...(tab ? { tab } : {}) })) {
    for (const item of Array.isArray(value) ? value : [value]) if (item != null) params.append(name, String(item))
  }
  const search = params.toString()
  return `/video/${encodeURIComponent(parsed.bvid)}${suffix}${search ? `?${search}` : ''}${hash ? (hash.startsWith('#') ? hash : `#${hash}`) : ''}`
}

export async function canonicalVideoRoute(to, getVideo, getVideoByBvid) {
  if (!['VideoDetail', 'VideoCompare', 'OfficialVersionChain'].includes(to.name)) return null
  const raw = String(to.params.key || '')
  const parsed = parseVideoKey(raw)
  if (!/^\d+$/.test(raw) && (!parsed?.page || raw === parsed.bvid)) return null
  try {
    const original = (await getVideo(raw))?.video
    if (!original || !isVideoBvid(original.bvid) || !Number.isInteger(original.page_number) || original.page_number < 1) return null
    if (/^\d+$/.test(raw) && String(original.id) !== raw) return null
    if (parsed?.page && (parsed.bvid !== original.bvid || parsed.page !== original.page_number)) return null
    // 旧数字地址以其真实所属P为准；不让额外query将它挪到另一篇。
    const page = original.page_number
    const resolved = (await getVideoByBvid(original.bvid, page))?.video
    if (!resolved || String(resolved.id) !== String(original.id)) return null
    return { name: to.name, params: { ...to.params, key: original.bvid }, query: { ...to.query, p: String(page) }, hash: to.hash, replace: true }
  } catch { return null }
}

// 网页统一回到 B 站。合并稿的时间先还原到原分 P，再取整。
export function sourceVideoUrl(video, seconds, parts = []) {
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  let bvid = video?.bvid
  let page = video?.page_number
  if (parts.length) {
    const part = parts.findLast(p => Number.isFinite(p?.time_offset_sec) && p.time_offset_sec <= seconds)
    if (!part) return ''
    bvid = part.source_bvid
    page = part.page_number
    seconds = seconds - part.time_offset_sec + (part.src_from_sec ?? 0)
    if (!Number.isFinite(seconds) || seconds < 0 || (part.src_to_sec != null && seconds >= part.src_to_sec)) return ''
  } else {
    const key = parseVideoKey(bvid || video?.video_key)
    bvid = key?.bvid
    page ??= key?.page
    if (!bvid || page == null) {
      try {
        const url = new URL(video?.url)
        const id = url.pathname.match(/^\/video\/(BV[0-9A-Za-z]{10})\/?$/i)?.[1]
        if (!/^(www\.)?bilibili\.com$/.test(url.hostname) || !id || (bvid && id !== bvid)) return ''
        bvid = id
        page ??= url.searchParams.get('p') ?? 1
      } catch { return '' }
    }
  }
  if (!/^BV[0-9A-Za-z]{10}$/i.test(bvid) || !/^[1-9]\d*$/.test(String(page)) || !Number.isSafeInteger(Number(page))) return ''
  return `https://www.bilibili.com/video/${bvid}?p=${page}&t=${Math.floor(seconds)}`
}
