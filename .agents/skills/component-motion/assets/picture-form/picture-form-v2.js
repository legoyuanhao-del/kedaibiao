import * as maker from './assets/maker/scene.js';
import slots from './assets/content-slots.js';
import {mount} from './assets/form-content-layer.js';
import {adapt,skin} from './assets/palette-rules.js';
import {mountPanZoom} from './assets/panzoom-2d.js';
const query=new URLSearchParams(location.search),hash=new URLSearchParams(location.hash.slice(1));
const mode=(query.get('mode')||hash.get('cmMode'))==='plugin'?'plugin':'full';
const layout=mode==='plugin'||window.cmJ28Config.height>window.cmJ28Config.width?'portrait':'landscape';
const nonce=hash.get('cmNonce');
const onJumpSection=mode!=='plugin'&&hash.get('cmJump')==='1'&&window.parent!==window&&/^[a-f0-9]{32}$/.test(nonce||'')
  ?section=>window.parent.postMessage({cm:'jumpSection',nonce,section},'*'):null;
const layer=mount(window,slots,{host:document.querySelector('#scene'),mode,layout,onJumpSection});
const panzoom=window.cmJ28Config.capabilities.inspect===false?mountPanZoom(layer.sceneHost,()=>layer.geometry):null;
addEventListener('pagehide',()=>panzoom?.dispose(),{once:true});
let theme='light',time=0,step=0,lastGeometry='';
const ctx={stageHost:layer.stageHost,host:layer.stageHost,mode,get theme(){return theme;},get lights(){return skin(theme).lightLevels;},
  get safeRect(){return layer.geometry.safeRect;},get viewport(){return layer.geometry;},
  color:(hex,role='graphic')=>adapt(hex,theme,role),get background(){return skin(theme).bg;}};
if(typeof maker.createScene!=='function')throw Error('v2 maker must export createScene(ctx)');
const scene=await maker.createScene(ctx);
if(!scene||!['prepareFrame','resize'].every(k=>typeof scene[k]==='function'))throw Error('v2 scene interface');
if(window.cmJ28Config.capabilities.inspect && !['rotate','zoom','reset'].every(k=>typeof scene[k]==='function'))throw Error('inspect requires rotate/zoom/reset');
if(window.cmJ28Config.capabilities.accent && typeof scene.setAccent!=='function')throw Error('accent requires real scene.setAccent(index,ctx)');
if(window.cmJ28Config.capabilities.theme && typeof scene.setTheme!=='function')throw Error('theme requires real scene.setTheme(ctx)');
function fit(){const geometry=layer.measure(),key=JSON.stringify(geometry);if(geometry.width>0&&geometry.height>0&&key!==lastGeometry){lastGeometry=key;panzoom?.reset();scene.resize(geometry.width,geometry.height);return true;}return false;}
function draw(){fit();scene.prepareFrame(time,step);}
const observer=new ResizeObserver(()=>{if(fit())scene.prepareFrame(time,step);});observer.observe(layer.root);for(const group of Object.values(layer.groups))observer.observe(group);
document.fonts?.ready.then(()=>{if(fit())scene.prepareFrame(time,step);});
fit();scene.setTheme?.(ctx);draw();
export default {...scene,
  setPlaybackState(state){panzoom?.setPlaybackState(state);},
  prepareFrame(t,index){if(index!==step)panzoom?.reset();time=t;step=index;layer.update(index);draw();},
  resize(){panzoom?.reset();draw();},
  setTheme(value){theme=value;layer.setTheme(value);scene.setTheme(ctx);draw();},
  setAccent(index){scene.setAccent?.(index,ctx);draw();}
};
