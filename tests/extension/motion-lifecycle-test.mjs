import { withSettings } from './fixtures/extension-scripts.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
const context=vm.createContext({URL});vm.runInContext(readFileSync('extension/reading-renderer.js','utf8'),context)
const events=[],children=[]
const slot={ownerDocument:{createElement(tag){assert.equal(tag,'iframe');return {attrs:{},set src(v){events.push(['src',v]);this.url=v},setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){events.push(['unset',k])},remove(){events.push(['remove']);children.splice(children.indexOf(this),1)}}}},appendChild(v){children.push(v)}}
const controller=context.BlihReading.createMotionEmbedController()
const item={videoKey:'BV1A12345678_p2',artifactId:'12345678-1234-1234-1234-123456789abc',title:'2D'}
assert.equal(children.length,0,'创建控制器不会预载')
controller.mount(slot,'https://reader.example.org',item)
assert.equal(children.length,1);assert.equal(children[0].url,'https://reader.example.org/embed/motion/BV1A12345678_p2?mode=plugin&artifact=12345678-1234-1234-1234-123456789abc')
assert.equal(children[0].attrs.sandbox,'allow-scripts allow-same-origin')
controller.mount(slot,'https://reader.example.org',{...item,title:'3D'})
assert.equal(children.length,1);assert.deepEqual(events.slice(1,4),[['src','about:blank'],['unset','src'],['remove']])
controller.destroy();assert.equal(children.length,0);controller.destroy();assert.equal(children.length,0)
controller.mount(slot,'javascript:alert(1)',item);assert.equal(children.length,0)
controller.mount(slot,'https://evil:password@example.com',item);assert.equal(children.length,0)
controller.mount(slot,'https://example.com',{...item,videoKey:'258'});assert.equal(children.length,0)
// Invoke the real lifecycle functions; DOM/API are inert, not a substitute for browser QA.
const source=readFileSync('extension/content.js','utf8');let destroyed=0,mounted=0,collapsed=false
const c=vm.createContext({URL,console,setTimeout,clearTimeout,location:{pathname:'/video/BV1A12345678',href:'https://www.bilibili.com/video/BV1A12345678?p=2'},document:{readyState:'loading',addEventListener(){},querySelector(){return null}},window:{addEventListener(){},setTimeout,clearTimeout},chrome:{storage:{onChanged:{addListener(){}}}}})
vm.runInContext(withSettings(source),c);c.fake={destroy(){destroyed++}};c.cl=()=>collapsed;c.mark=()=>mounted++
vm.runInContext(`motionEmbed=fake;panel={classList:{contains:()=>cl()}};activePanelTab='motion';renderMotionTab=async()=>mark()`,c)
collapsed=true;vm.runInContext('motionPanelVisibilityChanged()',c);assert.equal(destroyed,1);assert.equal(mounted,0)
collapsed=false;vm.runInContext('motionPanelVisibilityChanged()',c);assert.equal(destroyed,2);assert.equal(mounted,1)
vm.runInContext("activePanelTab='analysis';motionPanelVisibilityChanged()",c);assert.equal(destroyed,3);assert.equal(mounted,1)
// Core synchronous boundaries cannot wait for remote responses before destruction.
assert.match(source,/async function switchPanelTab\(tab, [^\n]+\) \{\s*createPanel\(\);\s*destroyMotionEmbed\(\)/)
assert.match(source,/nextPage !== currentPageNumber\)\) \{[\s\S]{0,120}destroyMotionEmbed\(\)/)
assert.match(source,/function refreshReaderIdentity[\s\S]{0,220}destroyMotionEmbed\(\)/)
console.log('iframe懒加载/清src再移除/替换/收起/恢复/身份及SPA销毁边界通过')
