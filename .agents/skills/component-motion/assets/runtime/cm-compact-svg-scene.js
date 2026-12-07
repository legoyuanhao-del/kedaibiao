(function(global){
'use strict';
function attach(options){
 const {host,data,scene:c,worldViewBox}=options;
 const responsive=options.responsive===true;
 const minimum=options.minimum||{width:320,height:203};
 const baseInset=Number.isFinite(options.controlInsetBottom)?options.controlInsetBottom:52;
 const narrowInset=Number.isFinite(options.narrowControlInsetBottom)?options.narrowControlInsetBottom:64;
 const svg=host.querySelector('svg'),world=svg&&svg.querySelector('[data-om-id$=":world"]');
 if(!svg||!world||!c.timeline)return {resize(){return false},diagnostic(){return {active:false,reason:'unsupported-svg-scene'}}};
 const native={width:host.dataset.width,height:host.dataset.height,style:host.getAttribute('style'),viewBox:svg.getAttribute('viewBox'),width:svg.getAttribute('width'),height:svg.getAttribute('height'),preserve:svg.getAttribute('preserveAspectRatio'),children:[...svg.children].map(el=>[el,el.getAttribute('style')])};
 const landscape=Number(native.width)>Number(native.height),viewBox=landscape?worldViewBox.landscape:worldViewBox.portrait;
 const doc=host.ownerDocument,style=doc.createElement('style');style.textContent=`
.cm-compact-svg{background:var(--bg,var(--paper,#F3EDE2))!important;box-sizing:border-box;display:grid;gap:8px;padding:4px;overflow:hidden}
.cm-compact-svg>aside{align-self:start;font-family:'Noto Sans SC',sans-serif;color:var(--ink,#1B1A17);min-width:0;overflow-wrap:anywhere}
.cm-compact-svg p{font-weight:500;margin:0 0 2px}
.cm-compact-svg .cm-topic{font-size:15px;line-height:20px}.cm-compact-svg .cm-step{font-size:13px;line-height:18px}
.cm-compact-svg .cm-caption{font-size:12px;line-height:16px}.cm-compact-svg .cm-quote{font-size:11px;line-height:14px;color:var(--muted,#6B655B);margin:0}
.cm-compact-svg.cm-spacious .cm-topic{font-size:18px;line-height:24px}.cm-compact-svg.cm-spacious .cm-step{font-size:16px;line-height:22px}
.cm-compact-svg.cm-spacious .cm-caption{font-size:14px;line-height:20px}.cm-compact-svg.cm-spacious .cm-quote{font-size:13px;line-height:19px}
.cm-compact-svg>svg{display:block;position:relative;align-self:center;min-width:0;min-height:0}
`;doc.head.append(style);
 const left=doc.createElement('aside');
 function paragraph(name,text){const p=doc.createElement('p');p.className='cm-'+name;p.textContent=text;left.append(p);return p}
 paragraph('topic',data.title);const step=paragraph('step',''),caption=paragraph('caption',''),quote=paragraph('quote','');
 let active=false,lastKey='',frame=null;
 function fillStep(i){const s=data.steps[i];step.textContent=(i+1)+' / '+data.steps.length+' · '+s.title;caption.textContent=options.captions?.[i]??s.caption??'';quote.textContent='“'+s.source_quote+'”'}
 function info(){fillStep(Math.max(0,Math.min(data.steps.length-1,data.steps.findLastIndex(s=>c.timeline.time()>=s.start))))}
 const originalUpdate=c.timeline.eventCallback('onUpdate');
 c.timeline.eventCallback('onUpdate',function(){if(originalUpdate)originalUpdate.apply(this,arguments);if(active)info()});
 function resize(width,height,controlInsetBottom){
  if(!Number.isFinite(width)||!Number.isFinite(height)||width<=0||height<=0||width>8192||height>8192)return false;
  width=Math.max(1,Math.floor(width));height=Math.max(1,Math.floor(height));
  if(controlInsetBottom!==undefined&&!(typeof controlInsetBottom==='number'&&Number.isFinite(controlInsetBottom)&&controlInsetBottom>=0&&controlInsetBottom<=512))return false;
  const narrow=responsive&&width<540,inset=controlInsetBottom===undefined?(narrow?narrowInset:baseInset):controlInsetBottom;
  const meetsMinimum=width>=minimum.width&&height>=minimum.height&&height>inset+8;
  const compact=meetsMinimum&&(responsive||(width<900&&width>height&&height<360));
  const key=compact?width+'x'+height+':'+inset:'native';if(key===lastKey)return false;lastKey=key;
  frame={slot:{width,height},meetsCompactMinimum:meetsMinimum,minimum,controlInsetBottom:inset,contentHeight:height-inset,layout:narrow?'stack':'columns'};
  if(compact){
   active=true;host.classList.add('cm-compact-svg');host.classList.toggle('cm-spacious',responsive&&height>=360);host.prepend(left);
   for(const [el] of native.children)if(el!==world&&!['defs','rect'].includes(el.tagName.toLowerCase()))el.style.display='none';
   const column=responsive&&height>=360&&!narrow?Math.min(320,Math.floor(width*.34)):270;
   host.dataset.width=String(width);host.dataset.height=String(height);host.style.width=width+'px';host.style.height=height+'px';
   host.style.gridTemplateColumns=narrow?'minmax(0,1fr)':column+'px minmax(0,1fr)';
   left.style.gridColumn='1';left.style.gridRow='1';svg.style.gridColumn=narrow?'1':'2';svg.style.gridRow=narrow?'2':'1';
   host.style.gridTemplateRows='auto';let textHeight=0;
   for(let i=0;i<data.steps.length;i++){fillStep(i);textHeight=Math.max(textHeight,left.scrollHeight)}info();
   const available=height-inset-8,stageW=narrow?width-8:width-column-16,desiredH=narrow?available-textHeight-8:available,stageH=Math.max(1,desiredH);
   frame.textHeight=textHeight;frame.stage={width:stageW,height:stageH};frame.contentFits=desiredH>=(narrow?160:100)&&textHeight<=available;
   host.style.gridTemplateRows=narrow?textHeight+'px '+stageH+'px':stageH+'px';
   svg.setAttribute('viewBox',viewBox);svg.setAttribute('width',String(stageW));svg.setAttribute('height',String(stageH));svg.setAttribute('preserveAspectRatio','xMidYMid meet');
  }else{
   active=false;host.classList.remove('cm-compact-svg','cm-spacious');left.remove();
   host.dataset.width=native.width;host.dataset.height=native.height;if(native.style===null)host.removeAttribute('style');else host.setAttribute('style',native.style);
   for(const [el,old] of native.children){if(old===null)el.removeAttribute('style');else el.setAttribute('style',old)}
   for(const [name,value] of [['viewBox',native.viewBox],['width',native.width],['height',native.height],['preserveAspectRatio',native.preserve]]){if(value===null)svg.removeAttribute(name);else svg.setAttribute(name,value)}
  }
  info();global.dispatchEvent(new Event('resize'));return true;
 }
 if(doc.fonts&&doc.fonts.ready)doc.fonts.ready.then(()=>{if(active&&frame){const slot=frame.slot;lastKey='';resize(slot.width,slot.height,frame.controlInsetBottom)}});
 return {resize,diagnostic(){return {active,frame}}};
}
global.CMCompactSvgScene={attach};
})(window);
