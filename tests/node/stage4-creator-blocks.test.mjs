import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createRequire} from 'node:module'
const require=createRequire(new URL('../../web/package.json',import.meta.url)),compiler=require('@vue/compiler-sfc')
const read=p=>readFileSync(new URL('../../'+p,import.meta.url),'utf8')
test('申诉面板按 mid 管理，三状态可撤回，敏感备注不当 HTML',()=>{
 const s=read('web/src/components/admin/CreatorBlocks.vue')
 for(const state of ['pending_hidden','blocked','withdrawn'])assert.match(s,new RegExp(`change\\('${state}'\\)`))
 assert.match(s,/creator-blocks/);assert.match(s,/result.mid/);assert.doesNotMatch(s,/v-html/)
 for(const file of ['CreatorBlocks','OpsSettings','VoucherAdmin']){
  const source=read(`web/src/components/admin/${file}.vue`),{descriptor,errors}=compiler.parse(source)
  assert.deepEqual(errors,[]);const script=compiler.compileScript(descriptor,{id:file})
  assert.deepEqual(compiler.compileTemplate({source:descriptor.template.content,filename:file,id:file,compilerOptions:{bindingMetadata:script.bindings}}).errors,[])
 }
})
