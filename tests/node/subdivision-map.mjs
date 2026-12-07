import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const require = createRequire(new URL('../../web/package.json', import.meta.url))
const vue = require('vue')
const compiler = require('@vue/compiler-sfc')
const nodes = [
  { node_id: 1, name: '根', depth: 1, parent_id: null, count: 1, x: 0, y: 0 },
  { node_id: 2, name: '二级', depth: 2, parent_id: 1, count: 1, x: 0.5, y: 0.5 },
  { node_id: 3, name: '三级', depth: 3, parent_id: 2, count: 1, x: 1, y: 1 },
]

function component(file, props, exports) {
  const url = new URL(file, import.meta.url)
  const { descriptor, errors } = compiler.parse(fs.readFileSync(url, 'utf8'))
  assert.deepEqual(errors, [])
  const script = compiler.compileScript(descriptor, { id: 'subdivision' })
  assert.deepEqual(compiler.compileTemplate({ source: descriptor.template.content, filename: url.pathname,
    id: 'subdivision', compilerOptions: { bindingMetadata: script.bindings } }).errors, [])
  const context = vm.createContext({ ...vue, defineProps: () => props, defineEmits: () => () => {},
    defineExpose: () => {}, onMounted: () => {}, onBeforeUnmount: () => {}, onDeactivated: () => {},
    lookupPrototypeCoord: () => null, DEFAULT_NODE_RADIUS: { 1: { rx: 1, ry: 1 }, 2: { rx: .5, ry: .5 } },
  })
  const source = descriptor.scriptSetup.content.replace(/^import .*\n/gm, '')
  vm.runInContext(source + '\nglobalThis.result={' + exports.join(',') + '}', context)
  return context.result
}

test('桌面坐标图只绘到二级，列表仍能精确筛三级', () => {
  const desktop = component('../../web/src/components/map/KnowledgeMap.vue', {
    nodes, state: { focusL1: 1, focusL2: 2, selL3: 3 }, floatingDetails: true,
  }, ['plan', 'selectedNode'])
  assert.equal(desktop.selectedNode.value.node_id, 2)
  assert.deepEqual(Array.from(desktop.plan.value.items, i => i.n.node_id), [1, 2])
  const filters = component('../../web/src/components/library/DesktopLibraryFilters.vue', {
    nodes, lib: { nodeId: 3 },
  }, ['subtopics', 'selectedChain'])
  assert.deepEqual(Array.from(filters.subtopics.value, n => n.node_id), [3])
  assert.deepEqual(Array.from(filters.selectedChain.value, n => n.node_id), [1, 2, 3])
})

test('手机坐标图留在二级，列表与面包屑可选三级', () => {
  const props = vue.reactive({ nodes, selectedId: 2, counts: null })
  const mobile = component('../../web/src/components/library/MobileTopicMap.vue', props,
    ['mapCandidates', 'rows', 'path', 'geometry', 'query'])
  assert.deepEqual(Array.from(mobile.geometry.value.points, p => p.n.node_id), [2])
  assert.deepEqual(Array.from(mobile.rows.value, n => n.node_id), [3])
  props.selectedId = 3
  assert.deepEqual(Array.from(mobile.path.value, n => n.node_id), [1, 2, 3])
  mobile.query.value = '三级'
  assert.deepEqual(Array.from(mobile.rows.value, n => n.node_id), [3])
  assert.deepEqual(Array.from(mobile.geometry.value.points, p => p.n.node_id), [2])
})

test('UP 主内容分布能展开三级并显示篇数', () => {
  const filename = new URL('../../web/src/views/CreatorHomeView.vue', import.meta.url)
  const { descriptor } = compiler.parse(fs.readFileSync(filename, 'utf8'))
  const source = descriptor.scriptSetup.content
  const context = vm.createContext({
    ref: vue.ref, computed: vue.computed,
    profile: vue.ref({ domain_tree: [{ name: '根', depth: 1, count: 7, children: [
      { name: '二级', depth: 2, count: 5, children: [{ name: '三级', depth: 3, count: 3 }] },
    ] }] }),
  })
  vm.runInContext(source.slice(source.indexOf('const expandedDomains'), source.indexOf('function pctText'))
    + '\nglobalThis.result={domainRows,toggleDomain}', context)
  const { domainRows, toggleDomain } = context.result
  assert.deepEqual(Array.from(domainRows.value, n => n.name), ['根'])
  toggleDomain(domainRows.value[0]._key)
  toggleDomain(domainRows.value[1]._key)
  assert.deepEqual(Array.from(domainRows.value, n => n.name), ['根', '二级', '三级'])
  assert.equal(domainRows.value[2].count, 3)
})
