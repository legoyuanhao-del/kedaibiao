export function createScene(ctx){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('aria-label','双通道示意动画');ctx.host.append(svg);
  let width=600,height=400,time=0,step=0;

  function report(extra={}){const root=ctx.host.closest('.picture-form');const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,scrollWidth:e.scrollWidth,scrollHeight:e.scrollHeight,fontSize:getComputedStyle(e).fontSize};};window.top.postMessage({v2FixtureEvidence:true,theme:ctx.theme,mode:ctx.mode,panzoom:{...ctx.host.dataset},transform:getComputedStyle(ctx.host).transform,canvas:rect(ctx.host),safeRect:ctx.safeRect,viewport:ctx.viewport,groups:Object.fromEntries([...root.querySelectorAll('.picture-title,.picture-step,.picture-explanation,.picture-note')].map(e=>[e.className,{...rect(e),hidden:e.hidden,zIndex:getComputedStyle(e).zIndex,pointerEvents:getComputedStyle(e).pointerEvents}])),frame:{width:innerWidth,height:innerHeight},slots:[...root.querySelectorAll('[data-content-slot]')].map(e=>({role:e.dataset.contentSlot,hidden:e.hidden,text:e.textContent,...rect(e)})),...extra},'*');}
  new MutationObserver(()=>report({time,step})).observe(ctx.host,{attributes:true,attributeFilter:['style','data-panzoom-held']});
  function render(){
    const safe=ctx.safeRect,x=safe.x+safe.width*.2,y=safe.y+safe.height*.45,r=safe.width*.14,end=safe.x+safe.width*.8;
    const p=Math.min(1,time/1.2);
    svg.setAttribute('viewBox',`0 0 ${width} ${height}`);
    svg.innerHTML=`<path d="M${x} ${y}H${end}" stroke="${ctx.color('#637d75')}" stroke-width="4" stroke-dasharray="8 6"/>
    <circle cx="${x}" cy="${y}" r="${r}" fill="${ctx.color('#BF633E')}"/>
    <rect x="${end-r}" y="${y-r}" width="${r*2}" height="${r*2}" rx="14" fill="${ctx.color('#456E61')}"/>
    <circle cx="${x+(end-x)*p}" cy="${y}" r="9" fill="${ctx.color('#ffffff')}" stroke="${ctx.color('#151515')}" stroke-width="2"/>
    <text x="${x}" y="${y+r+30}" text-anchor="middle" font-size="16" fill="${ctx.color('#283C36','text')}">输入</text>
    <text x="${end}" y="${y+r+30}" text-anchor="middle" font-size="16" fill="${ctx.color('#283C36','text')}">${step?'完成':'核验'}</text>`;
    report({time,step,colors:[ctx.color('#BF633E'),ctx.color('#456E61')]});
  }
  return {prepareFrame(t,i){time=t;step=i;render();},resize(w,h){width=w;height=h;render();},setTheme(){render();}};
}
