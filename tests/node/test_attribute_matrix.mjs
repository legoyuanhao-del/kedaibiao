import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const { parse, compileScript, compileTemplate } = require('@vue/compiler-sfc')
const matrix = {
  component_id: 'compare_1',
  type: 'attribute_matrix',
  title: '属性矩阵',
  columns: [{ key: 'value', label: '指标' }],
  items: [
    { object_name: '甲', attributes: { value: 0 } },
    { object_name: '乙', attributes: [{ key: 'value', text: '历史值' }] },
  ],
  anchor: { excerpt: '这一段是可定位的正文。' },
}

test('网站要点对比直接使用横向滚动原表', () => {
  for (const name of ['AttributeMatrix', 'ComponentCard']) {
    const file = new URL(`../../web/src/components/analysis/${name}.vue`, import.meta.url)
    const { descriptor, errors } = parse(readFileSync(file, 'utf8'))
    assert.deepEqual(errors, [])
    const script = compileScript(descriptor, { id: name })
    const template = descriptor.template.content
    assert.deepEqual(compileTemplate({
      source: template, filename: file.pathname, id: name,
      compilerOptions: { bindingMetadata: script.bindings },
    }).errors, [])
    if (name === 'AttributeMatrix') {
      assert.match(template, /class="matrix-scroll"[^>]*>\s*<table/)
      assert.doesNotMatch(template, /字段对照|原表|mobile-matrix-field|<button/)
      assert.match(descriptor.styles[0].content, /\.matrix-scroll \{ overflow-x: auto/)
    } else {
      assert.match(script.content, /attribute_matrix: MATRIX_READING_TITLE/)
    }
  }
})

test('导出的现有属性矩阵用新标签，保留对象和历史字段', async (t) => {
  const { createServer } = await import(pathToFileURL(require.resolve('vite')).href)
  const root = fileURLToPath(new URL('../../web/', import.meta.url))
  const vite = await createServer({
    root, configFile: false,
    resolve: { alias: { '@': fileURLToPath(new URL('../../web/src', import.meta.url)) } },
    server: { middlewareMode: true, hmr: false, watch: null },
  })
  t.after(() => vite.close())
  const { buildAnalysisTabsHtml } = await vite.ssrLoadModule('/src/utils/export.js')
  const html = await buildAnalysisTabsHtml([{ label: '专题', source: {
    content_markdown: '## 对照\n\n这一段是可定位的正文。\n',
    content_json: { structure: { status: 'completed', components: [matrix] } },
  } }])
  assert.match(html, />要点对比<\//)
  assert.match(html, /<table class="matrix">/)
  assert.match(html, /<td>0<\/td>/)
  assert.match(html, /历史值/)
  assert.doesNotMatch(html, /属性矩阵|【要点对比】|字段对照|原表/)
})
