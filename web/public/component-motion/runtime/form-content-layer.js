// Public v2 overlay: a full transparent drawing plane, never a clipped safeRect.
import {skin} from './palette-rules.js';

// Fixed component-relative square. Text measurements never enter this calculation.
export function safeStage(width,height,{mode='full',layout=width<height?'portrait':'landscape'}={}) {
  const portrait=mode==='plugin'||layout==='portrait',margin=portrait?10:20;
  const side=Math.max(0,Math.min(width-2*margin,height-2*margin,portrait?width-2*margin:height*.87));
  const x=portrait?(width-side)/2:Math.max(margin,Math.min(width-margin-side,width*.56-side/2));
  const y=Math.max(margin,Math.min(height-margin-side,(height-side)*(portrait?.52:.62)));
  return Object.freeze({x,y,width:side,height:side});
}

export function mount(w,slots,{host,mode='full',layout='landscape',onJumpSection=null}) {
  if(slots.schema!=='motion-content-slots/v1'||!slots.steps?.length)throw Error('content slots invalid');
  const doc=w.document,root=doc.createElement('section');root.className='picture-form';
  root.dataset.mode=mode;root.dataset.layout=mode==='plugin'?'portrait':layout;root.setAttribute('aria-label','动画画内内容');
  const style=doc.createElement('style');style.textContent=`
.picture-form{position:absolute;inset:0;isolation:isolate;overflow:hidden;color:var(--body);background:var(--bg);font-family:"PingFang SC","Noto Sans SC",system-ui,sans-serif}
.picture-form *{box-sizing:border-box}.picture-form [data-content-slot]{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;line-height:1.45}
.picture-title,.picture-step,.picture-explanation,.picture-note{position:absolute;pointer-events:none}
.picture-title{z-index:4;left:24px;top:24px;width:min(46%,520px);display:flex;flex-direction:column;gap:6px}
.picture-step{z-index:2;left:24px;top:var(--step-top);width:min(25%,260px);display:flex;flex-direction:column;gap:8px}
.picture-explanation{z-index:2;right:24px;top:24px;width:min(22%,240px);display:flex;flex-direction:column;gap:12px}
.picture-label{display:block;font-size:12px;font-weight:600;line-height:1.5;color:var(--muted);margin-bottom:4px}.picture-note .picture-source,.picture-note .picture-source-text{display:block;margin-bottom:4px}
.picture-note{z-index:auto;left:24px;bottom:20px;width:min(28%,300px)}
.picture-form [data-content-slot=video]{font-size:12px;color:var(--muted)}
.picture-form [data-content-slot=theme]{font-size:24px;font-weight:650;color:var(--title);line-height:1.3}
.picture-form [data-content-slot=step]{font-size:18px;font-weight:600;color:var(--step)}
.picture-form [data-content-slot=summary]{font-size:16px;color:var(--body)}
.picture-form [data-content-slot=explanation]{font-size:14px;color:var(--body)}
.picture-form [data-content-slot=quote],.picture-form [data-content-slot=note]{font-size:12px;color:var(--muted)}
.picture-scene{position:absolute;z-index:3;overflow:visible;touch-action:none;background:transparent}
.picture-scene canvas,.picture-scene svg{touch-action:inherit;display:block;width:100%;height:100%;background:transparent}.picture-scene svg{overflow:visible}
.picture-form[data-layout=portrait] .picture-title{left:12px;top:12px;width:calc(100% - 24px)}
.picture-form[data-layout=portrait] .picture-step{left:12px;width:80%;gap:5px}
.picture-form[data-layout=portrait] .picture-explanation{left:12px;right:auto;top:auto;bottom:var(--explanation-bottom);width:calc(100% - 24px);gap:5px}
.picture-form[data-layout=portrait] .picture-note{left:12px;bottom:10px;width:calc(100% - 24px)}
.picture-form[data-layout=portrait] [data-content-slot=theme]{font-size:20px}
.picture-form[data-layout=portrait] [data-content-slot=step]{font-size:16px}
.picture-form[data-layout=portrait] [data-content-slot=summary]{font-size:14px}
.picture-form[data-layout=portrait] [data-content-slot=explanation]{font-size:13px}
.picture-form[data-layout=portrait] [data-content-slot=quote],.picture-form[data-layout=portrait] [data-content-slot=note]{font-size:11px}
.picture-form[data-mode=plugin] .picture-step{left:10px;top:10px;width:calc(100% - 20px)}
.picture-source{position:relative;z-index:4;pointer-events:auto;border:1px solid currentColor;border-radius:5px;background:transparent;color:var(--muted);font:inherit;font-size:12px;padding:3px 6px;cursor:pointer;max-width:100%;text-align:left}.picture-source-text{font-size:12px;color:var(--muted)}
.picture-form [hidden]{display:none!important}
`;
  doc.head.append(style);host.append(root);
  const groups={};for(const name of ['title','step','explanation','note']){const el=doc.createElement('div');el.className='picture-'+name;root.append(el);groups[name]=el;}
  const blocks={},parents={video:'title',theme:'title',step:'step',summary:'step',explanation:'explanation',quote:'explanation',note:'note'};
  for(const role of ['theme','video','step','summary','explanation','quote','note']){const el=doc.createElement(role==='theme'?'h2':role==='step'?'h3':'p');el.dataset.contentSlot=role;groups[parents[role]].append(el);blocks[role]=el;}
  const sectionLink=doc.createElement(typeof onJumpSection==='function'?'button':'span');
  sectionLink.className=typeof onJumpSection==='function'?'picture-source':'picture-source-text';
  if(typeof onJumpSection==='function'){sectionLink.type='button';sectionLink.addEventListener('click',()=>{const section=slots.steps[index]?.sourceSection;if(section)onJumpSection(section);});}
  const sectionLabel=doc.createElement('span');sectionLabel.className='picture-label';sectionLabel.textContent='出处';
  groups.note.prepend(sectionLabel,sectionLink);
  const explanationLabel=doc.createElement('span');explanationLabel.className='picture-label';explanationLabel.textContent='说明';groups.explanation.prepend(explanationLabel);
  const sceneHost=doc.createElement('div');sceneHost.className='picture-scene';sceneHost.setAttribute('aria-label','正方形透明动画舞台');root.append(sceneHost);
  blocks.theme.textContent=slots.video.title; // Keep creator metadata in slots, not in the picture.
  blocks.video.textContent='';
  let index=-1,geometry;
  function measure(){
    const portrait=root.dataset.layout==='portrait',r=root.getBoundingClientRect();
    root.style.setProperty('--step-top',`${mode==='plugin'?10:(portrait?12:24)+groups.title.offsetHeight+(portrait?10:18)}px`);
    root.style.setProperty('--explanation-bottom',`${groups.note.hidden?12:groups.note.offsetHeight+20}px`);
    const stageRect=safeStage(r.width,r.height,{mode,layout:root.dataset.layout});
    Object.assign(sceneHost.style,{left:stageRect.x+'px',top:stageRect.y+'px',width:stageRect.width+'px',height:stageRect.height+'px'});
    geometry=Object.freeze({width:stageRect.width,height:stageRect.height,
      safeRect:Object.freeze({x:0,y:0,width:stageRect.width,height:stageRect.height}),stageRect});
    return geometry;
  }
  function update(next){if(next===index)return;const row=slots.steps[next];if(!row)throw Error('invalid step');index=next;
    for(const [role,value] of Object.entries({step:`${next+1}/${slots.steps.length} ${row.name}`,summary:row.summary,explanation:row.explanation,quote:[row.quote?`“${row.quote}”`:'',row.speaker].filter(Boolean).join(' · '),note:row.note}))blocks[role].textContent=value;
    for(const [role,el] of Object.entries(blocks))el.hidden=!el.textContent || mode==='plugin'&&!['step','summary'].includes(role);
    sectionLink.textContent=row.sourceSection?`${row.sourceSection}${typeof onJumpSection==='function'?' ↗':''}`:'';sectionLink.hidden=mode==='plugin'||!row.sourceSection;sectionLabel.hidden=sectionLink.hidden;
    explanationLabel.hidden=mode==='plugin'||!(row.explanation||row.quote||row.speaker);
    for(const group of Object.values(groups))group.hidden=[...group.children].every(e=>e.hidden);
    root.dataset.step=String(index);measure();
  }
  function setTheme(value){const cfg=skin(value);for(const key of ['bg','title','step','body','muted'])root.style.setProperty('--'+key,cfg[key]);root.dataset.theme=value;}
  update(0);setTheme('light');
  return {root,sceneHost,stageHost:sceneHost,groups,update,setTheme,measure,get geometry(){return geometry;}};
}
