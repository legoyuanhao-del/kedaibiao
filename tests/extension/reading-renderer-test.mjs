import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import path from 'node:path'
import vm from 'node:vm'
import { webcrypto } from 'node:crypto'
import { visibleComponentValues, dispatcherSource } from '../../docs/design/mobile-component-lab/case-renderer.js'
import { selectSample, edgeSample } from '../../docs/design/mobile-component-lab/lab-data.js'
import { missingLegacyClasses } from '../../docs/design/mobile-component-lab/branch-contracts.js'
const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const source = readFileSync(path.join(repo,'extension/reading-renderer.js'),'utf8')
const context = { crypto:webcrypto, TextEncoder, URL, console }
vm.runInNewContext(source,context,{timeout:10000})
const api=context.BlihReading
const checks=[]
const check=(id,pass,extra={})=>checks.push({id,pass:Boolean(pass),...extra})
const normalize=x=>String(x).replace(/\s+/g,' ').trim()
const text=html=>normalize(String(html).replace(/<[^>]*>/g,' ').replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&quot;/g,'"').replace(/&#(?:0?39);/g,"'").replace(/&amp;/g,'&'))
const root=html=>String(html).startsWith('<div class="blih-reading-content">')&&String(html).endsWith('</div></div>')
check('reader-api-reading-functions',['readingGuide','renderAnalysis','renderMarkdown','desktopParagraphOverview','bind','playableMotionCards','createMotionEmbedController','groupTranscript','readingChapters','searchTranscript','storedReadingChapters','transcriptOriginal','transcriptTime'].every(k=>typeof api[k]==='function')&&Object.keys(api).length===13)
const roleIntro = '甲提议重新审议，乙主张暂时搁置。'
const people = {
  type: 'role_relation', component_id: 'people', anchor: { excerpt: roleIntro },
  items: [{ role_name: '甲', function: '提议重新审议' }, { role_name: '乙', function: '主张暂时搁置' }],
}
async function renderPeople(overrides, body = roleIntro) {
  return api.renderAnalysis({ content_markdown: body, content_json: {
    structure: { mode: 'full_pipeline', status: 'completed', components: [{ ...people, ...overrides }] },
  } })
}
const visiblePeople = await renderPeople({}, roleIntro + '\n\n正文结束')
check('people-after-analysis', text(visiblePeople).indexOf('正文结束') > 0
  && text(visiblePeople).indexOf('正文结束') < text(visiblePeople).indexOf('笔记附页')
  && text(visiblePeople).indexOf('笔记附页') < text(visiblePeople).indexOf('人物与立场'))
const formerlyInline = await renderPeople({coverage: {
  schema_version: 'article-coverage-v1', mode: 'replace', start_offset: 0, end_offset: roleIntro.length, excerpt: roleIntro,
}}, roleIntro + '\n\n正文结束')
check('old-people-keep-source', text(formerlyInline).includes(roleIntro)
  && text(formerlyInline).indexOf('正文结束') < text(formerlyInline).indexOf('笔记附页'))
check('people-append-once-preserve-body', text(visiblePeople).includes(roleIntro)
  && (visiblePeople.match(/data-component-type="role_relation"/g) || []).length === 1
  && text(visiblePeople).includes('人物与立场'))
for (const [id, overrides, body] of [
  ['wrong-name', { items: [people.items[0], { role_name: '丙', function: '搁置' }] }],
  ['duplicate-name', { items: [people.items[0], people.items[0]] }],
  ['no-anchor', { anchor: {} }],
  ['ambiguous', {}, roleIntro + '\n\n' + roleIntro],
  ['invalid-replacement', { coverage: { start_offset: 900, end_offset: 999 } }],
  ['incomplete', { items: [people.items[0], { role_name: '乙' }] }],
  ['stale', { anchor: { excerpt: roleIntro, article_sha256: 'f'.repeat(64) } }],
  ['other-relation', { type: 'generic_progression', items: [{ title: '甲', content: '第一项' }, { title: '乙', content: '第二项' }] }],
]) {
  const html = await renderPeople(overrides, body)
  check('people-guard-' + id, !html.includes('data-component-type=') && text(html).includes(roleIntro))
}
const guide=api.readingGuide({content_markdown:'## 归因有前提\n正反案例放在一起',content_json:{
 '主题':'比较','视频结构':'前提 → 修正','逻辑来源':'对照','核心论点':'条件改变判断',
 reading_guide:{titles:['归因有前提'],sources:[['最初讲到的事例','二十分钟后修正']],claims:[0],structure:['最初讲到的事例','二十分钟后修正']}
}},{segments_json:[{start:0,text:'最初讲到的事例'},{start:1200,text:'二十分钟后修正'}]})
check('reader-links-separated-evidence',guide.sections[0].times.join(',')==='0,1200' && guide.claims[0].target===0)
check('bundle-no-network-or-samples',!(/\b(?:fetch|XMLHttpRequest|WebSocket|localStorage|indexedDB)\s*\(/.test(source))&&!source.includes('source_db')&&!source.includes('samples.json'))
const read=name=>JSON.parse(readFileSync(path.join(repo,'docs/design/mobile-component-lab',name),'utf8'))
const catalog=read('samples.json'), inventory=read('inventory.json')
const types=new Set()
for(const sample of catalog.samples){
 const html=await api.renderAnalysis({content_json:{structure:{status:'completed',components:[sample.payload]}}})
 types.add(sample.type)
 const values=visibleComponentValues(sample.payload)
 const absent=values.filter(value=>!text(html).includes(normalize(value)))
 check('canonical.'+sample.key,root(html)&&html.includes(`data-component-type="${sample.type}"`)&&html.includes('data-render-path="body"')&&!absent.length,{absent})
}
check('canonical-13-distinct-types',types.size===13)
for(const bundle of read('reader-bundles.json').bundles){
 const html=await api.renderAnalysis(bundle.analysis)
 check('full-record.'+bundle.video_id,root(html)&&!html.includes('data-reading-original')&&html.includes('component-card'))
}
const lab={catalog,inventory,readingSamples:read('reading-samples.json')}
for(const entry of inventory.legacy_heuristic_variants){
 for(const size of ['short','long']){
  const sample=selectSample(lab,{...entry,group:'legacy'},size)
  const html=await api.renderAnalysis({content_markdown:sample.payload})
  const missing=missingLegacyClasses(entry.id,html)
  check(`${entry.id}.${size}`,root(html)&&!html.includes('data-reading-original')&&!missing.length,{missing})
  check(`${entry.id}.${size}.no-duplicate-original`,!html.includes('完整原文对照') && text(html).length>0)

 }
}
for(const entry of inventory.dispatcher_branches){
 const analysis=dispatcherSource(entry.id,'long')
 const html=await api.renderAnalysis(analysis)
 const main=html.split('<details class="original-material"')[0]
 let valid=root(html)
 if(entry.id==='content_json.missing_or_invalid')valid&&=main.includes('sa-section')
 if(entry.id==='markdown.empty')valid&&=main.includes('暂无正文')&&main.includes('cc-type-causal_chain')
 if(entry.id==='quotes.only')valid&&=main.includes('analysis-inline-quote')&&main.includes('后续检查')&&!text(main).includes('==')
 if(entry.id==='tail.fixed')valid&&=main.includes('cc-type-concept_collection')
 if(entry.id==='coverage.conflict')valid&&=(main.match(/cc-type-causal_chain/g)||[]).length===1&&main.includes('unresolved-fallback')
 if(entry.id==='anchor.resolve')valid&&=main.includes('cc-type-causal_chain')&&main.includes('这是需要核对的原文段落。')
 if(entry.id==='anchor.unresolved')valid&&=main.includes('unresolved-fallback')&&main.includes('原文降级')
 if(entry.id==='hash.stale')valid&&=!main.includes('component-card')
 if(entry.id==='coverage.valid')valid&&=main.includes('cc-type-causal_chain')&&!main.includes('这是需要核对的原文段落。')
 if(entry.id==='coverage.full_pipeline.hide')valid&&=!main.includes('component-card')&&main.includes('这是需要核对的原文段落。')
 if(entry.id==='nested.dynamic')valid&&=main.includes('data-depth="1"')&&main.includes('data-parent-label')
 if(entry.id==='card.unknown_or_invalid')valid&&=main.includes('data-render-path="fallback"')
 check('dispatcher.'+entry.id,valid)
}
for(const id of ['edge.nested','edge.empty','edge.missing','edge.unknown','edge.concept-states','edge.long-token']){
 const sample=edgeSample(id,'long')
 const html=await api.renderAnalysis({content_json:{structure:{status:'completed',components:[sample.payload]}}})
 check(id,root(html)&&html.includes('component-card'))
}
const concept={type:'concept_collection',items:[{canonical_name:'已存',context:'原文语境',importance_reason:'必要原因',definition_snapshot:'完整定义',definition_source:'https://example.com/definition'},{canonical_name:'加载中',context:'语境二',importance_reason:'原因二',definition_status:'loading'},{canonical_name:'尚缺',context:'语境三',importance_reason:'原因三'}]}
let conceptHtml=await api.renderAnalysis({content_json:{structure:{status:'completed',components:[concept]}}})
check('concept-three-real-data-states',['loaded','loading','missing'].every(state=>conceptHtml.includes(`data-definition-state="${state}"`))&&conceptHtml.includes('完整定义')&&conceptHtml.includes('原文语境')&&conceptHtml.includes('必要原因'))
const cyclic={type:'causal_chain',items:[{label:'父环',input_or_cause:'输入',mechanism:'机制',result:'输出'}]};cyclic.items[0].children=[cyclic]
const cyclicHtml=await api.renderAnalysis({content_json:{structure:{status:'completed',components:[cyclic]}}})
check('recursive-cycle-has-safe-finite-fallback',cyclicHtml.includes('重复引用')&&cyclicHtml.length<20000)
const md='# 标题\n\n[安全链接](https://example.com/a?q=1&b=2) [危险](javascript:alert(1))\n\n| 一 | 二 |\n|---|---|\n| A | B | 未命名尾列不能丢 |\n\n> 引用一\n> 引用二\n\n1. 第一项\n2. 第二项\n\n- 项A\n- 项B\n\n```html\n<script>alert(1)</script>\n```\n\n`<img src=x onerror=alert(1)>`\n\n20:29 时间点'
let html=api.renderMarkdown(md)
check('markdown-safe-link',html.includes('href="https://example.com/a?q=1&amp;b=2"')&&html.includes('rel="noopener noreferrer"')&&!html.includes('href="javascript:'))
check('markdown-table-extra-cells-retained',html.includes('未命名尾列不能丢')&&html.includes('<table')&&html.includes('<th'))
check('markdown-code-quote-list-time',html.includes('<blockquote>')&&html.includes('引用一<br>引用二')&&html.includes('<ol>')&&html.includes('<ul>')&&html.includes('code-block')&&html.includes('data-seek="1229"'))
check('markdown-no-active-markup',!/<(?:script|img|iframe|svg)\b/i.test(html)&&html.includes('&lt;script&gt;')&&root(html))
const attack='"><img src=x onerror="alert(1)"><script>bad()</script><svg/onload=alert(1)>'
for(const type of ['markdown','analysis','saved-structure']){
 html=type==='markdown'?api.renderMarkdown(attack):type==='analysis'?await api.renderAnalysis({content_markdown:attack,content_json:{structure:{status:'completed',components:[{type:attack,title:attack,items:[],anchor:{excerpt:attack}}]}}}):await api.renderAnalysis({content_json:{主题:attack,额外字段:attack}})
 check('escape.'+type,!/<(?:script|img|iframe|svg)\b/i.test(html)&&!/(?:href|src)="(?:javascript|data):/i.test(html))
}
for(const bad of ['javascript:alert(1)','data:text/html,<script>bad</script>',' https://example.com/" onmouseover="x']){
 html=api.renderMarkdown(`[链接](${bad})`)
 check('href.'+bad.slice(0,12),!/<a[^>]+(?:onmouseover|href="(?:javascript|data):)/i.test(html))
}
// 每种正式类型的真实字段递归替入注入字符串，保留合法shape再走实际bundle。
for(const sample of catalog.samples.filter((sample,index,all)=>all.findIndex(x=>x.type===sample.type)===index)) {
 const poison=value=>typeof value==='string'?attack:Array.isArray(value)?value.map(poison):value&&typeof value==='object'?Object.fromEntries(Object.entries(value).map(([key,item])=>[key,['type','component_id','key','status','position_status','definition_status'].includes(key)?item:poison(item)])):value
 const component=poison(sample.payload)
 html=await api.renderAnalysis({content_json:{structure:{status:'completed',components:[component]}}})
 check('escape.canonical.'+sample.type,!/<(?:script|img|iframe|svg)\b/i.test(html)&&!/(?:href|src)="(?:javascript|data):/i.test(html))
}
check('markdown-source-numbering-preserved',api.renderMarkdown('7. 第七步\n9. 第九步').includes('<li value="7">')&&api.renderMarkdown('7. 第七步\n9. 第九步').includes('<li value="9">'))
const paragraph = { overview: { id: 4 }, outline_summary: { id: 4 }, outline: [{ title: '原章节' }] }
check('shared-record-no-second-timeline',api.desktopParagraphOverview(paragraph,'00:02 原章节','00:02 原章节')==='')
check('distinct-overview-kept',api.desktopParagraphOverview({...paragraph, overview:{id:3}},'完整摘要','章节')==='完整摘要')
check('summary-no-empty-legacy-cards',!('renderSummary' in api) && !api.renderMarkdown('## 主题').includes('data-summary-field'))
check('empty-invalid-json-safe',root(await api.renderAnalysis({content_json:'{broken'}))&&root(api.renderMarkdown('')))
const savedCases=[
 ['unrecognized-object',JSON.stringify({主题:'ONLY_SAVED_SUBJECT',核心论点:['ONLY_SAVED_ARGUMENT']}),['ONLY_SAVED_SUBJECT','ONLY_SAVED_ARGUMENT']],
 ['unrecognized-object-value',{主题:'OBJECT_SAVED_SUBJECT',核心论点:['OBJECT_SAVED_ARGUMENT']},['OBJECT_SAVED_SUBJECT','OBJECT_SAVED_ARGUMENT']],
 ['unrecognized-array',JSON.stringify([{主张:'ARRAY_SAVED_CLAIM'},{证据:'ARRAY_SAVED_EVIDENCE'}]),['ARRAY_SAVED_CLAIM','ARRAY_SAVED_EVIDENCE']],
 ['invalid-json-string','{invalid: "RAW_SAVED_STRING" <script>inert()</script>',['RAW_SAVED_STRING','&lt;script&gt;']],
]
for(const [id,raw,values]of savedCases){
 const output=await api.renderAnalysis({content_markdown:'',content_json:raw})
 check('empty-markdown-saved.'+id,root(output)&&output.includes('原始已保存结构')&&values.every(value=>output.includes(value))&&!output.includes('component-card')&&!/<script\b/i.test(output))
}
for(const [id,raw]of [['empty-object','{}'],['empty-object-value',{}],['empty-array','[]'],['blank-string','   ']]){
 const output=await api.renderAnalysis({content_markdown:'',content_json:raw})
 check('empty-markdown-empty.'+id,root(output)&&output.includes('reading-empty')&&!output.includes('原始已保存结构')&&!output.includes('component-card'))
}
// 最小DOM替身只验证委托交互/嵌套归属，不冒充浏览器布局。
class Node{
 constructor(classes='',dataset={}){this.classes=new Set(classes.split(' ').filter(Boolean));this.dataset=dataset;this.children=[];this.parent=null;this.attrs={};this.listeners=new Map();this.hidden=false}
 add(...nodes){for(const node of nodes){node.parent=this;this.children.push(node)}return this}
 matches(s){if(s.startsWith('.'))return this.classes.has(s.slice(1));if(s==='button[data-cc-action]')return this.tag==='button'&&this.dataset.ccAction;if(s==='[data-concept-panel]')return this.dataset.conceptPanel!=null;if(s==='[data-cc-action="concept"]')return this.dataset.ccAction==='concept';return false}
 closest(s){return this.matches(s)?this:this.parent?.closest(s)||null}
 contains(node){return node===this||this.children.some(child=>child.contains(node))}
 querySelectorAll(s){return this.children.flatMap(child=>[...(child.matches(s)?[child]:[]),...child.querySelectorAll(s)])}
 setAttribute(k,v){this.attrs[k]=String(v)}getAttribute(k){return this.attrs[k]??null}
 addEventListener(name,fn){const set=this.listeners.get(name)||new Set();set.add(fn);this.listeners.set(name,set)}removeEventListener(name,fn){this.listeners.get(name)?.delete(fn)}
 click(target){for(const fn of this.listeners.get('click')||[])fn({target})}
}
const button=data=>Object.assign(new Node('',data),{tag:'button'})
const matrix = {
 type: 'attribute_matrix', title: '属性矩阵', columns: [{ key: 'value', label: '指标' }],
 items: [{ object_name: '甲', attributes: { value: 0 } }, { object_name: '乙', attributes: [{ key: 'value', text: '历史值' }] }],
}
const matrixHtml = await api.renderAnalysis({content_json:{structure:{status:'completed',components:[matrix]}}})
check('matrix-table-visible-without-toggle', matrixHtml.includes('>要点对比<') && !matrixHtml.includes('【要点对比】') &&
 /<div class="cc-table-scroll"[^>]*><table>/.test(matrixHtml) &&
 matrixHtml.includes('历史值') && />0<\//.test(matrixHtml) &&
 !/字段对照|原表|cc-matrix-field|data-cc-view|data-cc-action="matrix"/.test(matrixHtml))
const host=new Node('host'),container=new Node('blih-reading-content')
host.add(container)
let cleanup=api.bind(host)
const concepts=new Node('component-card'),cb=button({ccAction:'concept',conceptIndex:'0'}),cp=new Node('',{conceptPanel:'0'});cp.hidden=true;concepts.add(cb,cp);container.add(concepts)
container.click(cb);check('bind-concept-opens-real-field-panel',!cp.hidden&&cb.attrs['aria-expanded']==='true')
container.click(cb);check('bind-concept-closes',cp.hidden&&cb.attrs['aria-expanded']==='false')
cleanup=api.bind(host);check('bind-repeat-cleans-old-delegation',(container.listeners.get('click')?.size||0)===1)
cleanup();check('bind-cleanup',(container.listeners.get('click')?.size||0)===0)
const require=createRequire(path.join(repo,'web/package.json'));const css=require('postcss').parse(readFileSync(path.join(repo,'extension/reading-renderer.css'),'utf8'))
const leaks=[];css.walkRules(rule=>{if(rule.parent.type==='atrule'&&/keyframes$/.test(rule.parent.name))return;let depth=0;for(const branch of rule.selector.replace(/\([^)]*\)/g,'(inside)').split(','))if(!branch.trim().startsWith('.blih-reading-content'))leaks.push(rule.selector)})
check('css-all-selectors-scoped',!leaks.length,{leaks})
const failed=checks.filter(x=>!x.pass).map(x=>x.id).sort()
console.log(JSON.stringify({checks:checks.length,canonicalTypes:types.size,failed}))
process.exitCode=failed.length?1:0
