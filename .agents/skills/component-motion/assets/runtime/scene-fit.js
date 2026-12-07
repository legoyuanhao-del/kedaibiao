'use strict';
(function(){
const roots=document.querySelectorAll('[data-composition-id]');if(roots.length!==1)throw Error('composition identity ambiguous');const scene=roots[0];
const native={width:Number(scene.dataset.width),height:Number(scene.dataset.height)};
let slot=null;
function fitMotion(){
 const framed=slot&&window.cmViewportAdapter===nativeAdapter;
 const w=framed?native.width:Number(scene.dataset.width),h=framed?native.height:Number(scene.dataset.height);if(!(w>0&&h>0))return;
 const width=framed?slot.width:innerWidth,height=framed?slot.height-slot.inset:innerHeight;
 const s=Math.max(0,Math.min(width/w,height/h));scene.style.position='absolute';scene.style.transformOrigin='0 0';
 scene.style.transform=`translate(${(width-w*s)/2}px,${(height-h*s)/2}px) scale(${s})`;
}
// v3 fallback for intact SVG/native scenes only. A subsequent explicit compact
// adapter owns viewport instead. Metadata describes the full iframe/background;
// original geometry and CSS dimensions stay native inside its safe content area.
const nativeAdapter={resize(width,height,controlInsetBottom){
 if(![width,height].every(n=>typeof n==='number'&&Number.isFinite(n)&&n>0&&n<=8192))return false;
 width=Math.max(1,Math.floor(width));height=Math.max(1,Math.floor(height));
 if(controlInsetBottom!==undefined&&!(typeof controlInsetBottom==='number'&&Number.isFinite(controlInsetBottom)&&controlInsetBottom>=0&&controlInsetBottom<=512))return false;
 const inset=controlInsetBottom===undefined?(width<540?64:52):controlInsetBottom;
 if(height<=inset)return false;
 if(slot&&slot.width===width&&slot.height===height&&slot.inset===inset)return false;
 slot={width,height,inset};scene.dataset.width=String(width);scene.dataset.height=String(height);fitMotion();return true;
},diagnostic(){
 if(!slot)return {active:false,native};
 const scale=Math.max(0,Math.min(slot.width/native.width,(slot.height-slot.inset)/native.height));
 return {active:window.cmViewportAdapter===nativeAdapter,native,slot,scale,content:{left:(slot.width-native.width*scale)/2,top:(slot.height-slot.inset-native.height*scale)/2,width:native.width*scale,height:native.height*scale},controlInsetBottom:slot.inset};
}};
const nonce=new URLSearchParams(location.hash.slice(1)).get('cmNonce');
if(parent!==window&&/^[a-f0-9]{32}$/.test(nonce||'')&&!window.cmViewportAdapter)window.cmViewportAdapter=nativeAdapter;
document.documentElement.style.overflow='hidden';document.body.style.overflow='hidden';
addEventListener('resize',fitMotion);fitMotion();
})();
