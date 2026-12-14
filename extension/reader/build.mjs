// 复用仓库已安装工具；不安装、不打包样本、不访问网络。
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { existsSync } from 'node:fs'
import path from 'node:path'
const here = path.dirname(fileURLToPath(import.meta.url))
const repo = path.resolve(here, '../..')
const candidates = [path.join(repo, 'web/node_modules'), path.resolve(repo, '../../../web/node_modules')]
const modules = candidates.find(dir => existsSync(path.join(dir, 'rolldown/package.json')))
if (!modules) throw new Error('未找到已有web/node_modules；按边界不安装依赖。')
const require = createRequire(path.join(modules, 'rolldown/package.json'))
const { rolldown } = await import(pathToFileURL(require.resolve('rolldown')).href)
const postcss = require('postcss')
const bundle = await rolldown({ input: path.join(here, 'index.js'), resolve: { alias: { "@": path.join(repo, "web/src") } }, treeshake: true })
await bundle.write({ file: path.join(repo, 'extension/reading-renderer.js'), format: 'iife', name: 'BlihReading', exports: 'named', sourcemap: false })
await bundle.close()
const prefix = '.blih-reading-content'
const rules = []
const split = selector => {
  const result = []; let start = 0, depth = 0, quote = ''
  for (let i = 0; i < selector.length; i++) {
    const char = selector[i]
    if (quote) { if (char === quote && selector[i - 1] !== '\\') quote = ''; continue }
    if (char === '"' || char === "'") { quote = char; continue }
    if (char === '(' || char === '[') depth++
    if (char === ')' || char === ']') depth--
    if (char === ',' && depth === 0) { result.push(selector.slice(start, i).trim()); start = i + 1 }
  }
  result.push(selector.slice(start).trim()); return result
}
for (const file of ['reading-base.css', 'legacy-layout.css', 'component-layout.css', 'plugin-layout.css', '../../web/src/styles/reading-notes.css']) {
  const css = postcss.parse(await readFile(path.join(here, file), 'utf8'))
  const keyframes = new Map()
  css.walkAtRules(/keyframes$/, rule => { const old = rule.params; rule.params = `blih-reader-${old}`; keyframes.set(old, rule.params) })
  css.walkRules(rule => {
    if (rule.parent.type === 'atrule' && /keyframes$/.test(rule.parent.name)) return
    rule.selector = split(rule.selector).map(selector => {
      const adapted = selector.replace(/^(?::root|html|body)(?=$|[\s:.#\[])/, prefix)
      return adapted.startsWith(prefix) ? adapted : `${prefix} ${adapted}`
    }).join(',')
  })
  css.walkDecls(decl => {
    if (/^animation(?:-name)?$/.test(decl.prop)) for (const [old, name] of keyframes) decl.value = decl.value.replace(new RegExp(`\\b${old}\\b`, 'g'), name)
    if (decl.prop === 'font-size' && /^\d+(?:\.\d+)?px$/.test(decl.value)) {
      const size = Number.parseFloat(decl.value)
      // 组件正文统一13px，标签12px；标题仍可辨。rem按网页通常16px根换算。
      const next = size > 12 && size < 16 ? 13 : size >= 18 ? 17 : size
      decl.value = `${next / 16}rem`
    }
  })
  rules.push(`/* ${file}: strictly scoped */\n${css.toString()}`)
}
await writeFile(path.join(repo, 'extension/reading-renderer.css'), rules.join('\n'))
console.log('BlihReading IIFE + scoped CSS built; no sample imports.')
