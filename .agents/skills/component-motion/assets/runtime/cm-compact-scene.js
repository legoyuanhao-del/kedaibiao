/* Embedded compact chrome. Opt-in only; geometry, source text and timeline stay authored.
 * Host CSS slot is independent of the iframe's native metadata. Do not use innerWidth
 * to infer the slot. The trusted package bridge calls the returned resize method.
 */
(function(global){
'use strict';
function attach(options){
 const {host,data,scene:c}=options,T=global.THREE;
 const minimum=options.minimum||{width:627,height:132};
 const baseInset=Number.isFinite(options.controlInsetBottom)&&options.controlInsetBottom>=0?options.controlInsetBottom:0;
 const narrowInset=Number.isFinite(options.narrowControlInsetBottom)&&options.narrowControlInsetBottom>=0?options.narrowControlInsetBottom:baseInset;
 const responsive=options.responsive===true;
 const native={width:host.dataset.width,height:host.dataset.height,style:host.getAttribute('style'),zoom:c.camera.zoom,aspect:Number.isFinite(c.camera.aspect)?c.camera.aspect:(c.camera.right-c.camera.left)/(c.camera.top-c.camera.bottom),size:c.renderer.getSize(new T.Vector2()),canvasStyle:c.renderer.domElement.getAttribute('style')};
 let active=false,lastKey='',frame=null;
 const overlay=c.svg,overlayClass=overlay&&overlay.classList.contains('cm-compact-chrome');
 const zoom=Number.isFinite(options.zoom)&&options.zoom>0?options.zoom:1.6;
 const ns='http://www.w3.org/2000/svg',doc=host.ownerDocument;
 const style=doc.createElement('style');style.textContent=`
.cm-compact{background:var(--bg,var(--paper,#EFECE2))!important;box-sizing:border-box;display:grid;gap:8px;padding:4px}
.cm-compact>.chrome,.cm-compact>.cm-compact-chrome{display:none!important}.cm-compact>canvas{position:relative!important;left:0!important;top:0!important;align-self:center}
.cm-compact aside{align-self:start;font-family:'Noto Sans SC',sans-serif;color:var(--ink,#283C36);min-width:0;overflow-wrap:anywhere}
.cm-compact p{font-weight:500;margin:0 0 2px}
.cm-compact .cm-topic{font-size:15px;line-height:20px}.cm-compact .cm-step{font-size:13px;line-height:18px}
.cm-compact .cm-caption{font-size:12px;line-height:16px}.cm-compact .cm-quote{font-size:11px;line-height:14px;color:var(--muted,#536257);margin:0}
.cm-compact.cm-spacious .cm-topic{font-size:18px;line-height:24px}
.cm-compact.cm-spacious .cm-step{font-size:16px;line-height:22px}
.cm-compact.cm-spacious .cm-caption{font-size:14px;line-height:20px}
.cm-compact.cm-spacious .cm-quote{font-size:13px;line-height:19px}
.cm-compact.cm-spacious .cm-compact-labels>div{font-size:12px;line-height:16px}
.cm-compact-labels{position:absolute;pointer-events:none}.cm-compact-labels>svg{position:absolute;inset:0;width:100%;height:100%}
.cm-compact-labels>div{position:absolute;font:500 10px/14px 'Noto Sans SC',sans-serif;white-space:pre;color:var(--ink,#283C36);background:var(--bg,var(--paper,#EFECE2));padding:0 2px}
`;doc.head.append(style);
 const left=doc.createElement('aside'),right=doc.createElement('aside'),layer=doc.createElement('div');layer.className='cm-compact-labels';
 const lines=doc.createElementNS(ns,'svg');layer.append(lines);
 function paragraph(name,text){const p=doc.createElement('p');p.className='cm-'+name;p.textContent=text;left.append(p);return p;}
 paragraph('topic',data.title);const step=paragraph('step',''),caption=paragraph('caption',''),quote=paragraph('quote','');
 const labels=[];c.scene.traverse(o=>{if(o.isSprite&&typeof o.userData.cmLabel==='string'){const el=doc.createElement('div');el.textContent=o.userData.cmLabel;if(typeof o.userData.cmLabelColor==='string')el.style.color=o.userData.cmLabelColor;layer.append(el);labels.push({object:o,el});}});
 function fillStep(i){const s=data.steps[i];step.textContent=(i+1)+' / '+data.steps.length+' · '+s.title;caption.textContent=s.caption;quote.textContent=(s.speaker?s.speaker+'：':'')+'“'+s.source_quote+'”';}
 function info(){fillStep(Math.max(0,Math.min(data.steps.length-1,data.steps.findLastIndex(s=>c.timeline.time()>=s.start))));}
 function labelsAtCamera(){
  const canvas=c.renderer.domElement;Object.assign(layer.style,{left:canvas.offsetLeft+'px',top:canvas.offsetTop+'px',width:canvas.offsetWidth+'px',height:canvas.offsetHeight+'px'});
  const w=canvas.offsetWidth,h=canvas.offsetHeight,lanes=[[],[],[]];lines.replaceChildren();
  for(const q of labels){const o=q.object,s=o.getWorldScale(new T.Vector3()),p=o.getWorldPosition(new T.Vector3());let visible=q.opacity>.001&&Math.abs(s.x)>.001&&Math.abs(s.y)>.001;for(let node=o;node;node=node.parent)if(!node.visible)visible=false;
   q.el.hidden=!visible;if(!visible)continue;const lane=p.x<-.4?0:p.x>.4?2:1;p.project(c.camera);q.ax=(p.x+1)*w/2;q.ay=(1-p.y)*h/2;
   q.x=lane===0?2:lane===2?w-q.el.offsetWidth-2:(w-q.el.offsetWidth)/2;q.y=Math.max(2,Math.min(h-q.el.offsetHeight-2,q.ay-q.el.offsetHeight/2));lanes[lane].push(q);
  }
  for(const lane of lanes){lane.sort((a,b)=>a.y-b.y);let last=2;for(const q of lane){q.y=Math.max(q.y,last);last=q.y+q.el.offsetHeight+2;}let next=h-2;for(const q of [...lane].reverse()){q.y=Math.min(q.y,next-q.el.offsetHeight);next=q.y-2;}
   for(const q of lane){q.el.style.left=q.x+'px';q.el.style.top=q.y+'px';const line=doc.createElementNS(ns,'line');for(const [key,value] of Object.entries({x1:q.ax,y1:q.ay,x2:q.x+q.el.offsetWidth/2,y2:q.y+q.el.offsetHeight/2,stroke:'var(--muted,#89978c)','stroke-width':.6}))line.setAttribute(key,value);lines.append(line);}
  }
  if(frame)frame.labelsFit=labels.filter(q=>!q.el.hidden).every(q=>q.x>=0&&q.y>=0&&q.x+q.el.offsetWidth<=w&&q.y+q.el.offsetHeight<=h);
 }
 const originalRender=c.renderer.render;
 c.renderer.render=function(...args){if(!active||args[0]!==c.scene||args[1]!==c.camera)return originalRender.apply(this,args);for(const q of labels){q.opacity=q.object.material.opacity;q.object.material.opacity=0;}
  let result;try{result=originalRender.apply(this,args);}finally{for(const q of labels)q.object.material.opacity=q.opacity;}
  info();labelsAtCamera();return result;
 };
 function resize(width,height,controlInsetBottom){
  if(!Number.isFinite(width)||!Number.isFinite(height)||width<=0||height<=0||width>8192||height>8192)return false;
  width=Math.max(1,Math.floor(width));height=Math.max(1,Math.floor(height));
  if(controlInsetBottom!==undefined&&!(typeof controlInsetBottom==='number'&&Number.isFinite(controlInsetBottom)&&controlInsetBottom>=0&&controlInsetBottom<=512))return false;
  const narrow=responsive&&width<540,inset=controlInsetBottom===undefined?(narrow?narrowInset:baseInset):controlInsetBottom;
  const meetsMinimum=width>=minimum.width&&height>=minimum.height&&height>inset+8;
  const compact=meetsMinimum&&(responsive||(width<900&&width>height&&height<360));
  // The host sends the full slot; only this component reserves the agreed inset.
  const key=compact?width+'x'+height+':'+inset:'native';if(key===lastKey)return false;lastKey=key;
  frame={slot:{width,height},meetsCompactMinimum:meetsMinimum,minimum,controlInsetBottom:inset,contentHeight:height-inset,layout:narrow?'stack':'columns'};
  if(compact){
   active=true;host.classList.add('cm-compact');host.classList.toggle('cm-spacious',responsive&&height>=360);
   if(overlay)overlay.classList.add('cm-compact-chrome');host.prepend(left);host.append(right,layer);right.hidden=true;left.append(quote);
   const column=responsive&&height>=360&&!narrow?Math.min(320,Math.floor(width*.34)):270;
   host.dataset.width=String(width);host.dataset.height=String(height);host.style.width=width+'px';host.style.height=height+'px';
   host.style.gridTemplateColumns=narrow?'minmax(0,1fr)':column+'px minmax(0,1fr)';
   left.style.gridColumn='1';left.style.gridRow='1';
   const canvas=c.renderer.domElement;canvas.style.gridColumn=narrow?'1':'2';canvas.style.gridRow=narrow?'2':'1';
   // Measure every real step at its final width, once per resize. Reserve the maximum
   // so playing/stepping never moves the model or controls. Fonts are ready at seek.
   host.style.gridTemplateRows='auto';let textHeight=0;
   for(let i=0;i<data.steps.length;i++){fillStep(i);textHeight=Math.max(textHeight,left.scrollHeight);}info();
   const available=height-inset-8,stageW=narrow?width-8:width-column-16;
   const desiredH=narrow?available-textHeight-8:available,stageH=Math.max(1,desiredH);
   frame.textHeight=textHeight;frame.stage={width:stageW,height:stageH};
   frame.contentFits=desiredH>=(narrow?160:100)&&textHeight<=available;
   host.style.gridTemplateRows=narrow?textHeight+'px '+stageH+'px':stageH+'px';
   c.renderer.setSize(stageW,stageH);if(c.composer)c.composer.setSize(stageW,stageH);c.camera.aspect=stageW/stageH;
   // Orthographic scenes keep their authored field of view; perspective scenes
   // retain at least the authored horizontal field with a small margin.
   const framing=c.camera.isOrthographicCamera?1:Math.min(zoom,c.camera.aspect/native.aspect*.9);
   c.camera.zoom=native.zoom*(responsive&&height>=360?framing:zoom);c.camera.updateProjectionMatrix();
  }else{
   active=false;host.classList.remove('cm-compact','cm-spacious');if(overlay&&!overlayClass)overlay.classList.remove('cm-compact-chrome');left.remove();right.remove();layer.remove();host.dataset.width=native.width;host.dataset.height=native.height;
   if(native.style===null)host.removeAttribute('style');else host.setAttribute('style',native.style);c.renderer.setSize(native.size.x,native.size.y);if(c.composer)c.composer.setSize(native.size.x,native.size.y);
   if(native.canvasStyle===null)c.renderer.domElement.removeAttribute('style');else c.renderer.domElement.setAttribute('style',native.canvasStyle);
   c.camera.aspect=native.aspect;c.camera.zoom=native.zoom;c.camera.updateProjectionMatrix();
  }
  // Preserve the director/inspection camera and current time; changing layout is not a seek.
  if(c.composer)c.composer.render();else c.renderer.render(c.scene,c.camera);global.dispatchEvent(new Event('resize'));return true;
 }
 if(doc.fonts&&doc.fonts.ready)doc.fonts.ready.then(()=>{if(active&&frame){const slot=frame.slot;lastKey='';resize(slot.width,slot.height,frame.controlInsetBottom);}});
 return {resize,diagnostic(){return {active,frame,labels:labels.filter(q=>active&&!q.el.hidden).map(q=>({text:q.el.textContent,x:q.x,y:q.y,width:q.el.offsetWidth,height:q.el.offsetHeight}))};}};
}
global.CMCompactScene={attach};
})(window);
