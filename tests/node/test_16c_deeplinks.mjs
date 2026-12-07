// 16C：openLibrary / openLibraryForCreator 的 URL 组装逻辑测试（node 直接跑，无浏览器）。
// 从 extension/content.js 抽出两个函数实码，mock 依赖后验证输出地址。
import { readFileSync } from 'node:fs'

const src = readFileSync(new URL('../../extension/content.js', import.meta.url), 'utf-8')
const start = src.indexOf('// 打开分析站：')
const end = src.indexOf('async function buildCapturePayload(', start)
if (start < 0 || end < 0) throw new Error('函数区段定位失败')
const fnSrc = src.slice(start, end)

// 可替换的 mock 场景
const scenarios = []
function makeCtx({ bvid, stored, inLibrary, creators, page = 1, returnedPage = page }) {
  const opened = []
  const ctx = {
    DEFAULT_SERVER: 'https://reader.example.org',
    getServerUrl: async () => stored,
    getFromServer: async (path) => {
      if (path.startsWith('/videos/by-bvid/')) {
        if (!inLibrary) throw new Error('404')
        if (path !== `/videos/by-bvid/${encodeURIComponent(bvid)}/detail?p=${page}`) throw new Error('wrong detail path')
        return { video: { bvid, page_number: returnedPage } }
      }
      if (path === '/creators') return creators || []
      throw new Error('unexpected ' + path)
    },
    getBvid: () => bvid,
    getPageNumber: () => page,
    window: { open: (url) => opened.push(url) },
  }
  return { ctx, opened }
}

async function run(name, opts, expectFn) {
  const { ctx, opened } = makeCtx(opts)
  const fn = new Function(
    ...Object.keys(ctx),
    `${fnSrc}; return { openLibrary, openLibraryForCreator };`,
  )(...Object.values(ctx))
  await (opts.mode === 'creator'
    ? fn.openLibraryForCreator(opts.creatorName, opts.mid)
    : fn.openLibrary())
  const url = opened[0] || null
  const ok = expectFn(url)
  scenarios.push({ name, url, ok })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}\n     -> ${url}`)
  return ok
}

const results = [
  // 1. 已入库视频：直达 /video/<bvid>?tab=overview&p=1
  await run('已入库视频直达分析概览', { bvid: 'BV1T8YfzCENs', stored: 'https://reader.example.org', inLibrary: true },
    (u) => u === 'https://reader.example.org/video/BV1T8YfzCENs?tab=overview&p=1'),
  // 2. 根地址带末尾 /：不能出现 //video
  await run('根地址带末尾斜杠不双斜杠', { bvid: 'BV1T8YfzCENs', stored: 'https://reader.example.org/', inLibrary: true },
    (u) => u === 'https://reader.example.org/video/BV1T8YfzCENs?tab=overview&p=1'),
  await run('多 P 直达当前分 P', { bvid: 'BV1T8YfzCENs', stored: 'https://reader.example.org', inLibrary: true, page: 2 },
    (u) => u === 'https://reader.example.org/video/BV1T8YfzCENs?tab=overview&p=2'),
  await run('P2 不能使用 P1 的入库记录', { bvid: 'BV1T8YfzCENs', stored: 'https://reader.example.org', inLibrary: true, page: 2, returnedPage: 1 },
    (u) => u === 'https://reader.example.org'),
  // 3. 未入库 BVID：回分析站首页
  await run('未入库视频回首页', { bvid: 'BV1notinlibrary', stored: 'https://reader.example.org', inLibrary: false },
    (u) => u === 'https://reader.example.org'),
  // 4. 页面取不到 BVID：回首页
  await run('无 BVID 回首页', { bvid: null, stored: 'https://reader.example.org', inLibrary: true },
    (u) => u === 'https://reader.example.org'),
  // 5. UP 主有 mid：/creator/<mid>
  await run('UP主 mid 直达', { mode: 'creator', creatorName: '铁锤观察室', mid: 1257954297, stored: 'https://reader.example.org' },
    (u) => u === 'https://reader.example.org/creator/1257954297'),
  // 6. mid 缺失：按名字查库兜底
  await run('UP主缺 mid 按名兜底', { mode: 'creator', creatorName: '铁锤观察室', mid: '', stored: 'https://reader.example.org/', creators: [{ id: 8, mid: '1257954297', name: '铁锤观察室' }] },
    (u) => u === 'https://reader.example.org/creator/1257954297'),
  // 7. mid 缺失且查不到名字：回首页
  await run('UP主无 mid 查无名回首页', { mode: 'creator', creatorName: '不存在的人', mid: '', stored: 'https://reader.example.org', creators: [] },
    (u) => u === 'https://reader.example.org'),
]

const passed = results.filter(Boolean).length
console.log(`\n${passed}/${results.length} 通过`)
process.exit(passed === results.length ? 0 : 1)
