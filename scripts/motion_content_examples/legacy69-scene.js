// Adapter only: original model, data and director timeline are copied byte-exact.
const asset=p=>new URL('./assets/legacy/'+p,import.meta.url).href;
const stylesheet=document.createElement('link');stylesheet.rel='stylesheet';stylesheet.href=asset('fonts/fonts.css');document.head.append(stylesheet);
for(const file of ['bootstrap-0.js','runtime/om-engine.js','vendor/gsap.min.js','vendor/three.min.js','runtime/om.js','runtime/cm-components.js','runtime/cm-3d-fx.js','data.js','scene.js','inspect-controls.js']){
  await new Promise((resolve,reject)=>{const script=document.createElement('script');script.src=asset(file);script.onload=resolve;script.onerror=reject;document.head.append(script);});
}
await document.fonts.ready;
const config=window.cmJ28Config,portrait=config.height>config.width;
const width=portrait?720:1120,height=portrait?1120:720;
const host=document.createElement('div');host.id='legacy69-composition';host.dataset.width=String(width);host.dataset.height=String(height);
host.style.cssText=`position:absolute;width:${width}px;height:${height}px;overflow:hidden;background:#EFECE2;transform-origin:0 0;`;
const style=document.createElement('style');style.textContent='#legacy69-composition>canvas{position:absolute;display:block}#legacy69-composition>.chrome{position:absolute;inset:0;pointer-events:none}';document.head.append(style);
document.querySelector('#scene').append(host);
const scene=HUASHU_SCENES['69'].build(host,{data:HUASHU_DATA['69'],THREE,gsap,OM,CM3});
window.HUASHU_CURRENT=scene;
// Reuse the original camera helper without its canvas event handlers. The
// fixed public runtime owns pointer/wheel input; applying both doubles gestures.
const cameraView=Object.create(scene);
cameraView.renderer={domElement:{style:scene.renderer.domElement.style,addEventListener(){}},
  render:scene.renderer.render.bind(scene.renderer)};
const inspection=CMInspect.create({HUASHU_CURRENT:cameraView,THREE},()=>{});
let lastTime=null,lastIndex=null;
await document.fonts.ready;
export default {
  prepareFrame(time,index){
    const step=config.steps[index],absolute=step.start+time;
    const end=step.motionEnd!==null&&Math.abs(absolute-step.motionEnd)<.0001;
    // The runtime calls prepare again after each camera action. A same-frame
    // paint must retain the helper's rendered user view, not redraw the director.
    if(time===lastTime&&index===lastIndex&&inspection.isActive())return;
    if(inspection.isActive())inspection.disable();
    scene.timeline.pause(absolute,false);scene.draw(absolute);
    if(end)inspection.enable();
    lastTime=time;lastIndex=index;
  },
  resize(w,h){const scale=Math.min(w/width,h/height);host.style.left=(w-width*scale)/2+'px';host.style.top=(h-height*scale)/2+'px';host.style.transform=`scale(${scale})`;scene.renderer.render(scene.scene,scene.camera);},
  setTheme(value){host.style.background=value==='dark'?'#1c242c':'#EFECE2';},
  rotate(dx,dy){inspection.rotate(dx,dy);},
  zoom(factor){inspection.zoomBy(factor);},
  reset(){inspection.reset();}
};
