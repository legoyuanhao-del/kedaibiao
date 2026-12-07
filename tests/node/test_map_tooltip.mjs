import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { mapNodeDetails } from '../../web/src/utils/mapTooltip.js'
test('完整三级链、说明或下级概览、不从选中节点误读悬停内容',()=>{
 const nodes=[{node_id:1,name:'科学',desc:'观察并验证规律。'},{node_id:2,parent_id:1,name:'物理'},{node_id:3,parent_id:2,name:'力学'}]
 assert.deepEqual(mapNodeDetails(nodes[0],nodes),{path:'科学',description:'观察并验证规律。'})
 assert.deepEqual(mapNodeDetails(nodes[1],nodes),{path:'科学 > 物理',description:'下级细分：力学'})
 assert.equal(mapNodeDetails(nodes[2],nodes).path,'科学 > 物理 > 力学')
 assert.match(mapNodeDetails(nodes[2],nodes).description,/暂无补充说明/)
})
test('桌面三等分全宽热区；浮窗模式不渲染右栏；原模式和手机隔离',()=>{
 const read=f=>fs.readFileSync(new URL('../../web/src/'+f,import.meta.url),'utf8')
 const d=read('components/library/DesktopLibraryFilters.vue'),m=read('components/map/KnowledgeMap.vue')
 assert.match(d,/36px repeat\(3,minmax\(0,1fr\)\) auto/)
 assert.match(d,/\.trigger-group\{[^}]*width:100%/)
 assert.match(d,/\.trigger-group>button\{[^}]*justify-content:space-between;width:100%/)
 assert.match(d,/<KnowledgeMap[^>]* floating-details/)
 assert.match(m,/<aside v-if="!floatingDetails" class="sidecol">/)
 assert.match(m,/floatingDetails: \{ type: Boolean, default: false \}/)
 assert.match(m,/pointer-events: none/)
 assert.match(m,/tip\.path/);assert.match(m,/tip\.desc/)
 assert.match(m,/dockSide/)
 assert.doesNotMatch(read('components/library/MobileLibrary.vue'),/KnowledgeMap|floatingDetails/)
})
