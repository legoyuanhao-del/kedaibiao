// 离线交互样例：复用正式组件、目录和导航逻辑；可传入只读 source.json 验证真实文章。
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'
import vue from '@vitejs/plugin-vue'
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const output = process.argv[2]
if (!output) throw new Error('用法：node web/scripts/build-component-directory-demo.mjs 输出.html [专题source.json]')
const paragraphs = Array.from({ length: 44 }, (_, i) => `这是第${i + 1}段隔离长文，用来核对远距离定位。目录跳到具体组件时应立即到达，抵达后才看到短促描边。`).join('\n\n')
const synthetic = {
  content_markdown: '## 一、试验缘由\n\n起点是比较两次测量。\n\n## 二、长文核对\n\n' + paragraphs + '\n\n## 三、结尾\n\n这里保留最后的观察。',
  content_json: { structure: { status: 'completed', mode: 'backfill', components: [
    ...['林工程师', '吴研究员', '赵观察员'].map((name, i) => ({ component_id: 'role-' + i, type: 'role_relation', title: '人物与立场', items: [{ role_name: name, function: '说明自己参与的工作。' }, { role_name: '记录员', function: '记录本次讨论。' }] })),
    { component_id: 'concept', type: 'concept_collection', title: '关键概念', items: [{ canonical_name: '采样间隔', context: '两次记录之间的时间。', importance_reason: '用来比较读数。' }] },
  ] } },
}
const supplied = process.argv[3] ? JSON.parse(readFileSync(process.argv[3], 'utf8')) : null
const source = supplied?.source?.content_markdown ? supplied.source : supplied?.content_markdown ? supplied : synthetic
const entry = `import { createApp, ref, computed, h } from 'vue'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'
import ReadingDirectory from '@/components/reading/ReadingDirectory.vue'
import { useReadingDirectory } from '@/composables/useReadingDirectory.js'
import '@/styles/themes.css'
const source=${JSON.stringify(source)}
createApp({ setup() {
 const contentRef=ref(null), componentTargets=ref(true), legacy=ref(false), night=ref(false)
 const current=computed(()=>legacy.value?{content_markdown:source.content_markdown}:source)
 const sourceKey=computed(()=>String(legacy.value))
 const {entries,currentId,navigate}=useReadingDirectory({contentRef,enabled:ref(true),sourceKey,componentTargets})
 function fold(){contentRef.value?.querySelectorAll('.analysis-fold-toggle[aria-expanded="true"]').forEach(el=>el.click())}
 return ()=>h('main',{class:['reader-shell',{'fixture-night':night.value}]},[
  h('header',{class:'fixture-controls'},[h('strong','专题目录 · 交互试用'),h('label',[h('input',{type:'checkbox',checked:componentTargets.value,onChange:e=>componentTargets.value=e.target.checked}),'组件标签']),h('label',[h('input',{type:'checkbox',checked:legacy.value,onChange:e=>legacy.value=e.target.checked}),'无组件旧文']),h('label',[h('input',{type:'checkbox',checked:night.value,onChange:e=>night.value=e.target.checked}),'夜间预览']),h('button',{onClick:fold},'收起全部正文'),h('small','使用真实目录与正文组件；章名旁标签可连续跳转；章名整行可折叠，保留原正文。')]),
  h('div',{class:'fixture-grid'},[h('aside',[h(ReadingDirectory,{desktop:true,entries:entries.value,currentId:currentId.value,onNavigate:navigate})]),h('article',{ref:contentRef},[h(StructuredAnalysis,{source:current.value})])])
 ])
}}).mount('#app')`
const plugin = { name: 'directory-fixture', resolveId(id) { if (id === 'directory-demo') return root + '/directory-demo.js' }, load(id) { if (id === root + '/directory-demo.js') return entry } }
const result = await build({ configFile: false, root, plugins: [plugin, vue()], resolve: { alias: { '@': root + '/src' } }, publicDir: false, build: { write: false, assetsInlineLimit: 999999, cssCodeSplit: false, rollupOptions: { input: 'directory-demo', output: { format: 'iife' } } }, logLevel: 'error' })
const css = result.output.filter(item => item.fileName.endsWith('.css')).map(item => item.source).join('\n')
const js = result.output.find(item => item.type === 'chunk').code
writeFileSync(output, `<!doctype html><html lang="zh-CN" data-theme="warm-paper"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>组件目录独立样例</title><style>${css}
.fixture-night{--ui-canvas:#252321;--ui-card:#302d29;--ui-soft:#3d3832;--ui-text:#eee5d8;--ui-prose:#e2d8cb;--ui-secondary:#c5b8a7;--ui-line:#625344;--ui-accent-hover:#f0aa91;--paper-contrast-ink:#cfb5e4;--ui-accent-soft:#513a32;--ui-focus:#e9b879;--ui-muted:#baad9e;--paper-text:var(--ui-text);--paper-link:#e9b879;--paper-line:var(--ui-line);--paper-card:var(--ui-card);--paper-soft:var(--ui-soft);--paper-secondary:var(--ui-secondary)}body:has(.fixture-night){background:#252321}body{margin:0;background:var(--ui-canvas);color:var(--ui-text);font:16px/1.8 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}main{max-width:1100px;margin:auto;padding:20px}.fixture-controls{display:flex;flex-wrap:wrap;align-items:center;gap:15px;padding:12px;background:var(--ui-card);border:1px solid var(--ui-line);margin-bottom:15px}.fixture-controls small{flex-basis:100%;color:var(--ui-secondary)}.fixture-grid{display:grid;grid-template-columns:270px minmax(0,1fr);gap:25px}.fixture-grid>aside{position:sticky;top:12px;align-self:start}article{min-width:0;background:var(--ui-card);padding:20px;border-radius:8px}button{cursor:pointer}label{cursor:pointer}@media(max-width:700px){.fixture-grid{grid-template-columns:1fr}.fixture-grid>aside{z-index:10}}
</style><div id="app"></div><script>${js.replaceAll('</script', '<\\/script')}</script></html>`)
console.log(output)
