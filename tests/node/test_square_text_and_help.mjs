import test from 'node:test';import assert from 'node:assert/strict';import fs from 'node:fs';
import {mount} from '../../web/public/component-motion/runtime/form-content-layer.js';
class Element {
 constructor(){this.children=[];this.style={setProperty(){}};this.dataset={};this.hidden=false;this.offsetHeight=24;this.textContent='';}
 append(...els){this.children.push(...els)} prepend(...els){this.children.unshift(...els)} setAttribute(){} addEventListener(k,f){this[k]=f} getBoundingClientRect(){return {width:1120,height:720}}
}
function fixture(mode='full'){
 const doc={head:new Element(),createElement:()=>new Element()},host=new Element(),calls=[];
 const steps=[{name:'第一步',summary:'简述',explanation:'解释',quote:'引文',speaker:'来源',note:'限定',sourceSection:'3.3 真实章节'},{name:'第二步',summary:'短句',explanation:'',quote:'',speaker:'',note:'',sourceSection:''}];
 const slots={schema:'motion-content-slots/v1',video:{title:'原标题',creator_name:'保留的数据作者'},steps};
 return {slots,calls,layer:mount({document:doc},slots,{host,mode,onJumpSection:x=>calls.push(x)})};
}
test('四处文字统一：不展示作者、各模式步数、按内容显示说明、出处分行仍可跳',()=>{
 for(const mode of ['full','plugin']){
 const {layer,slots,calls}=fixture(mode),g=layer.groups;
 assert.equal(slots.video.creator_name,'保留的数据作者');assert.equal(g.title.children[1].hidden,true);
 assert.equal(g.step.children[0].textContent,'1/2 第一步');
 assert.equal(g.explanation.children[0].textContent,'说明');assert.equal(g.explanation.hidden,mode==='plugin');
 assert.equal(g.note.children[0].textContent,'出处');assert.equal(g.note.children[1].textContent,'3.3 真实章节 ↗');assert.equal(g.note.hidden,mode==='plugin');
 if(mode==='full'){g.note.children[1].click();assert.deepEqual(calls,['3.3 真实章节']);}
 const square=layer.geometry;layer.update(1);assert.deepEqual(layer.geometry,square);assert.equal(g.step.children[0].textContent,'2/2 第二步');assert.equal(g.explanation.hidden,true);assert.equal(g.note.hidden,true);
 }
});
const read=p=>fs.readFileSync('web/src/'+p,'utf8');
test('详情页只留集中说明，安全slot粗体分段；页头跟随根字号与标题首行中线对齐',()=>{
 const view=read('views/VideoDetailView.vue'),help=read('components/HelpTooltip.vue');
 assert.equal((view.match(/<HelpTooltip\b/g)||[]).length,1);
 for(const label of ['资料','全文梳理','专题解读','重点逻辑动画'])assert.ok(view.includes('<strong>'+label+'</strong>'));
 assert.match(help,/<slot>\{\{ text \}\}<\/slot>/);assert.doesNotMatch(help,/v-html/);
 assert.match(view,/\.tabs>\.detail-help\{margin-left:auto/);
 assert.equal((view.match(/\.back \{/g)||[]).length,1);assert.match(view,/\.back \{\s*margin: 0;\s*height: 1\.75rem/);
 assert.match(view,/\.head-top \{[^}]*align-items: flex-start/);
 assert.doesNotMatch(read('components/OfficialAnalysisRequest.vue'),/HelpTooltip/);
});
test('桌面主题面板与整条容器同宽，只拉高桌面坐标，不拉伸节点椭圆',()=>{
 const filter=read('components/library/DesktopLibraryFilters.vue'),map=read('components/map/KnowledgeMap.vue');
 assert.match(filter,/\.filter-popover.topic\{top:100%;left:-1px;right:-1px;width:calc\(100% \+ 2px\)/);
 assert.match(map,/props.floatingDetails \? 820 : VB.h/);assert.match(map,/'-150 0 1300 820'/);
 assert.match(map,/mapHeight.value - VB.padTop/);assert.match(map,/const ry = g.ry \* 40/);
});
