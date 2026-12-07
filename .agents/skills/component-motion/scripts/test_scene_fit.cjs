'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../assets/runtime/scene-fit.js'),'utf8');
function boot({embed=true,compact=false,width=1120,height=720}={}){
 const scene={dataset:{width:String(width),height:String(height)},style:{width:width+'px',height:height+'px'}},listeners={};
 const ctx={innerWidth:width,innerHeight:height,URLSearchParams,location:{hash:'#cmNonce='+'a'.repeat(32)},document:{querySelectorAll:()=>[scene],documentElement:{style:{}},body:{style:{}}},addEventListener(n,f){listeners[n]=f;}};
 ctx.window=ctx;ctx.parent=embed?{}:ctx;if(compact)ctx.cmViewportAdapter={resize(){}};
 vm.runInNewContext(source,ctx);return {ctx,scene,listeners};
}
test('native SVG and intact3D reserve real52/64 CSS pixels without cropping geometry',()=>{
 for(const [w,h] of [[1254,561],[352,646],[629,203]]){
  const f=boot();assert.equal(f.ctx.cmViewportAdapter.resize(w,h),true);const d=f.ctx.cmViewportAdapter.diagnostic();
  assert.equal(Number(f.scene.dataset.width),w);assert.equal(Number(f.scene.dataset.height),h);
  assert.equal(f.scene.style.width,'1120px');assert.equal(f.scene.style.height,'720px');
  assert.ok(d.content.top+d.content.height<=h-d.controlInsetBottom+1e-9);
  assert.ok(d.content.left>=0&&d.content.left+d.content.width<=w+1e-9);
  assert.ok(Math.abs(d.content.width/d.content.height-1120/720)<1e-9);
  assert.equal(d.controlInsetBottom,w<540?64:52);
  const before=f.scene.style.transform;f.listeners.resize();assert.equal(f.scene.style.transform,before);
 }
});
test('standalone and explicit compact adapter retain original fit behavior; invalid/tiny viewport rejected',()=>{
 const native=boot({embed:false});assert.equal(native.ctx.cmViewportAdapter,undefined);assert.equal(native.scene.style.transform,'translate(0px,0px) scale(1)');
 const compact=boot({compact:true});assert.equal(compact.ctx.cmViewportAdapter.diagnostic,undefined);
 const later=boot();later.ctx.cmViewportAdapter={resize(){}};later.scene.dataset.width='320';later.scene.dataset.height='203';later.ctx.innerWidth=320;later.ctx.innerHeight=203;later.listeners.resize();assert.equal(later.scene.style.transform,'translate(0px,0px) scale(1)');
 const f=boot();for(const [w,h] of [[0,720],[NaN,720],[99999,720],[300,40],[1120,52]])assert.equal(f.ctx.cmViewportAdapter.resize(w,h),false);
 assert.equal(f.scene.dataset.width,'1120');assert.equal(f.ctx.cmViewportAdapter.diagnostic().active,false);
});

test('measured control height changes at same slot reflow safely, zero valid, malformed inset rejected',()=>{
 const f=boot();for(const inset of [46,102,0,512]){assert.equal(f.ctx.cmViewportAdapter.resize(1254,561,inset),true);const d=f.ctx.cmViewportAdapter.diagnostic();assert.equal(d.controlInsetBottom,inset);assert.ok(d.content.top+d.content.height<=561-inset+1e-9);}
 for(const inset of [-1,513,NaN,'46',null])assert.equal(f.ctx.cmViewportAdapter.resize(1254,561,inset),false);
});
