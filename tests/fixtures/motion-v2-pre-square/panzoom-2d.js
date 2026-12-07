// Platform-owned inspection of a held 2D frame. Never changes scene time or text layers.
export function mountPanZoom(host, viewport, win=window) {
  let held=false, drag=null, raf=null, disposed=false;
  let current={scale:1,x:0,y:0}, target={...current};
  const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
  function bound(value) {
    const {width,height}=viewport();
    value.scale=clamp(value.scale,1,4);
    value.x=clamp(value.x,width*(1-value.scale),0);
    value.y=clamp(value.y,height*(1-value.scale),0);
    return value;
  }
  function paint() {
    host.style.transformOrigin='0 0';
    host.style.transform=`translate(${current.x}px, ${current.y}px) scale(${current.scale})`;
    host.style.cursor=held&&current.scale>1.001?(drag?'grabbing':'grab'):'';
    host.dataset.panzoomScale=String(current.scale);
    host.dataset.panzoomX=String(current.x);host.dataset.panzoomY=String(current.y);
    host.dataset.panzoomHeld=String(held);
  }
  function tick() {
    raf=null;
    let moving=false;
    for(const key of ['scale','x','y']) {
      const delta=target[key]-current[key];
      if(Math.abs(delta)>(key==='scale'?.0001:.05)){current[key]+=delta*.35;moving=true;}
      else current[key]=target[key];
    }
    bound(current);paint();
    if(moving&&!disposed)raf=win.requestAnimationFrame(tick);
  }
  function animate(){if(raf===null&&!disposed)raf=win.requestAnimationFrame(tick);}
  function release(){if(drag){const id=drag.id;drag=null;if(host.hasPointerCapture?.(id))host.releasePointerCapture(id);}paint();}
  function reset(){release();target={scale:1,x:0,y:0};animate();}
  function wheel(e) {
    if(!held||e.ctrlKey||!Number.isFinite(e.deltaY)||e.deltaY===0)return;
    if(e.deltaY>0&&target.scale===1&&current.scale<=1.001)return; // Let the article scroll at 1x.
    e.preventDefault();
    const rect=host.parentElement.getBoundingClientRect();
    const x=e.clientX-rect.left,y=e.clientY-rect.top;
    const delta=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?rect.height:1);
    const scale=clamp(target.scale*Math.exp(-clamp(delta,-600,600)*.002),1,4);
    target=bound({scale,x:x-(x-target.x)*scale/target.scale,y:y-(y-target.y)*scale/target.scale});
    animate();
  }
  function down(e){
    if(!held||target.scale<=1||e.pointerType!=='mouse'||e.button!==0||e.isPrimary===false)return;
    e.preventDefault();drag={id:e.pointerId,x:e.clientX,y:e.clientY};host.setPointerCapture(e.pointerId);paint();
  }
  function move(e){
    if(!drag||drag.id!==e.pointerId)return;
    e.preventDefault();target=bound({...target,x:target.x+e.clientX-drag.x,y:target.y+e.clientY-drag.y});
    drag.x=e.clientX;drag.y=e.clientY;animate();
  }
  function doubleClick(e){if(held&&e.button===0){e.preventDefault();reset();}}
  const listeners={wheel,pointerdown:down,pointermove:move,pointerup:release,pointercancel:release,lostpointercapture:release,dblclick:doubleClick};
  for(const [name,fn] of Object.entries(listeners))host.addEventListener(name,fn,{passive:false});
  paint();
  return {
    setPlaybackState(state){const next=state.held===true&&state.playing===false;if(!next&&held)reset();held=next;paint();},
    reset,
    dispose(){disposed=true;release();if(raf!==null)win.cancelAnimationFrame(raf);for(const [name,fn] of Object.entries(listeners))host.removeEventListener(name,fn);host.style.transform='';host.style.cursor='';}
  };
}
