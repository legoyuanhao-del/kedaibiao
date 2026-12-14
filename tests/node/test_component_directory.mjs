import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildComponentDirectory, revealDirectoryTarget } from '../../web/src/utils/componentDirectory.js'

function node(tag, { card = false, appendix = false, title = '', id = '', excluded = false, inCard = false } = {}) {
  return { tagName: tag, id, parentElement: null, position: 0,
    matches(selector) { return selector.split(',').some(s => s === 'section.component-card' ? card : s === '.note-appendix' ? appendix : false) },
    closest(selector) { return selector === '.component-card' ? (inCard || card ? this : null) : excluded ? this : null },
    querySelector() { return { textContent: title } },
    cloneNode() { return { textContent: title, querySelectorAll: () => [] } },
    compareDocumentPosition(other) { return this.position < other.position ? 4 : 2 },
  }
}
function rootFor(nodes) { nodes.forEach((n, i) => n.position = i); return { querySelectorAll: () => nodes } }

test('同节多组、跨节同名和内嵌组件各有唯一目标；目录按实际顺序挂在章节下', () => {
  const h1 = node('H2', { title: '一、来由', id: 'shared' })
  const a = node('SECTION', { card: true, title: '递进关系', id: 'shared' })
  const innerHeading = node('H3', { title: '卡片内标题', inCard: true })
  const b = node('SECTION', { card: true, title: '递进关系' })
  const nested = node('SECTION', { card: true, inCard: true, title: '对照' })
  const h2 = node('H2', { title: '二、结果' })
  const c = node('SECTION', { card: true, title: '递进关系' })
  const hiddenOriginal = node('H2', { title: '原始 Markdown 复制', excluded: true })
  const plan = buildComponentDirectory(rootFor([h1,a,innerHeading,b,nested,h2,c,hiddenOriginal]), 'test')
  assert.deepEqual(plan.entries.map(e => e.title), ['一、来由','二、结果'])
  assert.deepEqual(plan.entries[0].children.map(e => e.title), ['1. 递进关系','2. 递进关系','3. 对照'])
  assert.equal(plan.entries[1].children[0].title, '1. 递进关系')
  const ids = plan.entries.flatMap(e => [e.id, ...e.children.map(c => c.id)])
  assert.equal(new Set(ids).size, ids.length)
  assert.deepEqual(plan.elements, [h1,a,b,nested,h2,c])
  assert.equal(plan.elements.find(n => n.id === plan.entries[0].children[1].id), b)
})

test('开篇和笔记附页有各自分组；没有组件的旧文返回原目录', () => {
  const a = node('SECTION', { card: true, title: '关键概念' })
  const appendix = node('ASIDE', { appendix: true })
  const b = node('SECTION', { card: true, title: '人物与立场' })
  const plan = buildComponentDirectory(rootFor([a,appendix,b]), 'test')
  assert.deepEqual(plan.entries.map(e => [e.title,e.children.length]), [['正文开篇',1],['笔记附页',1]])
  assert.equal(buildComponentDirectory(rootFor([node('H2', { title: '旧文' })]), 'test'), null)
})

test('目标位于折叠章节及 details 内：只展开它所在的章节和祖先，不打开别节', () => {
  const h1 = node('H2'), a = node('SECTION', { card: true }), h2 = node('H2'), b = node('SECTION', { card: true })
  const nodes = [h1,a,h2,b]; rootFor(nodes)
  const clicks = []
  const details = { tagName: 'DETAILS', open: false }; a.parentElement = details
  const root = { querySelectorAll: () => [h1,h2].map((h,i) => ({ closest: () => h, click: () => clicks.push(i) })) }
  details.parentElement = root
  revealDirectoryTarget(root, a, nodes)
  assert.deepEqual(clicks, [0]); assert.equal(details.open, true)
})

test('同名人物组件带短人名提示，普通组件优先用子标题，不抓段落或嵌套人物', async () => {
  const { componentDirectoryTitle } = await import('../../web/src/utils/componentDirectory.js')
  const card = node('SECTION', { card: true, title: '人物与立场' })
  card.dataset = { componentType: 'role_relation' }
  card.querySelectorAll = () => [
    { textContent: '林工程师', closest: () => card },
    { textContent: '吴研究员', closest: () => card },
    { textContent: '不属于本组件的人', closest: () => ({}) },
  ]
  assert.equal(componentDirectoryTitle(card), '人物与立场 · 林工程师 / 吴研究员')
  card.dataset.componentType = 'generic_progression'
  card.querySelector = () => ({ textContent: '递进关系' })
  card.querySelectorAll = () => [{ textContent: '从样机到量产', closest: () => card }]
  assert.equal(componentDirectoryTitle(card), '递进 · 从样机到量产')
  card.querySelector = () => ({ textContent: '读数变化的三个阶段' })
  assert.equal(componentDirectoryTitle(card), '递进 · 读数变化的三个阶段')
  card.querySelector = () => ({ textContent: '递进关系' }); card.querySelectorAll = () => []
  assert.equal(componentDirectoryTitle(card), '递进')
  card.querySelectorAll = () => [{ textContent: '这是一段很长很长的标题'.repeat(10), closest: () => card }]
  assert.ok(componentDirectoryTitle(card).length < 40)
})


test('目录同行标签按同类分别编号，悬停说明保留短内容标题', () => {
  const h = node('H2', { title: '同一章' })
  const cards = ['generic_parallel','generic_progression','generic_parallel','insight_card'].map(type => {
    const card = node('SECTION', {card:true,title:type==='generic_parallel'?'两套办法':'短标题'})
    card.dataset={componentType:type}; return card
  })
  const {entries}=buildComponentDirectory(rootFor([h,...cards]),'labels')
  assert.deepEqual(entries[0].children.map(x=>x.label),['并列1','递进','并列2','洞见'])
  assert.match(entries[0].children[0].title,/两套办法/)
  assert.equal(new Set(entries[0].children.map(x=>x.id)).size,4)
})


test('同节人物只提供首组入口，原节点均保留，其他同类仍逐组编号',()=>{
 const h=node('H2',{title:'本节'})
 const cards=['role_relation','generic_parallel','role_relation','generic_parallel'].map(type=>{
  const card=node('SECTION',{card:true,title:'组件'});card.dataset={componentType:type};return card
 })
 const plan=buildComponentDirectory(rootFor([h,...cards]),'roles')
 assert.equal(plan.elements.length,5)
 assert.deepEqual(plan.entries[0].children.map(c=>c.label),['人物','并列1','并列2'])
 assert.equal(plan.entries[0].children[0].id,cards[0].id)
 assert.deepEqual(plan.entries[0].children[0].targets,[cards[0].id,cards[2].id])
})

test('多条纠错只对应附页里一个目录入口', () => {
  const heading = node('H2', { title: '正文' })
  const appendix = node('ASIDE', { appendix: true })
  const card = node('SECTION', { card: true, title: '校对与纠错' })
  card.dataset = { componentType: 'correction_notes' }
  const { entries } = buildComponentDirectory(rootFor([heading, appendix, card]), 'notes')
  assert.deepEqual(entries.map(entry => [entry.title, entry.children.map(item => item.label)]), [
    ['正文', []],
    ['笔记附页', ['校对与纠错']],
  ])
})
