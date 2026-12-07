import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const web = fileURLToPath(new URL('../../web/', import.meta.url))
const require = createRequire(path.join(web, 'package.json'))
const load = (name) => import(pathToFileURL(require.resolve(name)).href)

// BV1t21iz2Eov 的生产速览为顶层四个非空字符串。这里保留当次实际字段形状和短摘句。
const liveFourFields = {
  主题: '年底打工人压力最集中的渡劫期',
  视频结构: '年终考核 → 工作量增加 → 身心压力 → 应对建议',
  逻辑来源: '讲述者本人及身边同事的经历',
  核心论点: '分清优先级、守住健康底线',
}

test('生产四字段速览在网站桌面和手机都没有三项旧字段空卡', async () => {
  const { createServer } = await load('vite')
  const { createSSRApp, h } = await load('vue')
  const { renderToString } = await load('vue/server-renderer')
  const vue = (await load('@vitejs/plugin-vue')).default
  const vite = await createServer({
    root: web,
    configFile: false,
    logLevel: 'error',
    optimizeDeps: { noDiscovery: true, include: [] },
    plugins: [vue()],
    resolve: { alias: { '@': path.join(web, 'src') } },
    server: { middlewareMode: true, ws: false, watch: null },
  })
  try {
    const { default: Summary } = await vite.ssrLoadModule('/src/components/StructuredSummary.vue')
    const render = (data, mobile) => {
      const app = createSSRApp({ render: () => h(Summary, { contentJson: JSON.stringify(data) }) })
      app.provide('mobileReadOnly', mobile)
      return renderToString(app)
    }
    for (const mobile of [false, true]) {
      const current = await render(liveFourFields, mobile)
      const labelPattern = mobile ? /<summary(?:\s[^>]*)?>([^<]+)<\/summary>/g : /<h3(?:\s[^>]*)?>([^<]+)<\/h3>/g
      assert.deepEqual([...current.matchAll(labelPattern)].map(match => match[1]), Object.keys(liveFourFields))
      assert.doesNotMatch(current, /暂无(?:背景|例子细节|视频关键论点)/)

      const historical = await render({
        标准总结: { ...liveFourFields, 背景: '保存的背景', 例子细节: '保存的例子', 视频关键论点: '' },
      }, mobile)
      assert.match(historical, /保存的背景/)
      assert.match(historical, /保存的例子/)
      assert.match(historical, /暂无视频关键论点/)
    }
  } finally {
    await vite.close()
  }
})
