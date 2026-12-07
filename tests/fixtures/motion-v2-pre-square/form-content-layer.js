// Public v2 overlay: a full transparent drawing plane, never a clipped safeRect.
import {skin} from './palette-rules.js';

// Largest clear square. The rectangle guides the default camera; it never clips pixels.
export function safeStage(width,height,obstacles,{margin=12,gap=12}={}) {
  const left=margin,top=margin,right=Math.max(left,width-margin),bottom=Math.max(top,height-margin);
  const blocks=obstacles.filter(r=>r.width>0&&r.height>0).map(r=>({x:r.x-gap,y:r.y-gap,right:r.x+r.width+gap,bottom:r.y+r.height+gap}));
  function place(side){
    const xs=[left,right-side,(width-side)/2,...blocks.flatMap(r=>[r.right,r.x-side])];
    const ys=[top,bottom-side,height*.58-side/2,...blocks.flatMap(r=>[r.bottom,r.y-side])];
    let best=null,score=Infinity;
    for(const x of xs)for(const y of ys){
      if(x<left-.01||y<top-.01||x+side>right+.01||y+side>bottom+.01)continue;
      if(blocks.some(r=>x<r.right&&x+side>r.x&&y<r.bottom&&y+side>r.y))continue;
      const distance=(x+side/2-width/2)**2+(y+side/2-height*.58)**2;
      if(distance<score){best={x,y,width:side,height:side};score=distance;}
    }
    return best;
  }
  let lo=0,hi=Math.min(right-left,bottom-top),best=place(0);
  for(let i=0;i<22;i++){const mid=(lo+hi)/2,found=place(mid);if(found){lo=mid;best=found;}else hi=mid;}
  return Object.freeze(best||{x:left,y:top,width:0,height:0});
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
.picture-note{z-index:auto;left:24px;bottom:20px;width:min(28%,300px)}
.picture-form [data-content-slot=video]{font-size:12px;color:var(--muted)}
.picture-form [data-content-slot=theme]{font-size:24px;font-weight:650;color:var(--title);line-height:1.3}
.picture-form [data-content-slot=step]{font-size:18px;font-weight:600;color:var(--step)}
.picture-form [data-content-slot=summary]{font-size:16px;color:var(--body)}
.picture-form [data-content-slot=explanation]{font-size:14px;color:var(--body)}
.picture-form [data-content-slot=quote],.picture-form [data-content-slot=note]{font-size:12px;color:var(--muted)}
.picture-scene{position:absolute;inset:0;z-index:3;touch-action:none;background:transparent}
.picture-scene canvas,.picture-scene svg{display:block;width:100%;height:100%;background:transparent}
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
  groups.note.prepend(sectionLink);
  const sceneHost=doc.createElement('div');sceneHost.className='picture-scene';sceneHost.setAttribute('aria-label','全屏透明动画画布');root.append(sceneHost);
  blocks.theme.textContent=slots.video.title;blocks.video.textContent=slots.video.creator_name;
  let index=-1,geometry;
  function measure(){
    const portrait=root.dataset.layout==='portrait',r=root.getBoundingClientRect();
    root.style.setProperty('--step-top',`${mode==='plugin'?10:(portrait?12:24)+groups.title.offsetHeight+(portrait?10:18)}px`);
    root.style.setProperty('--explanation-bottom',`${groups.note.hidden?12:groups.note.offsetHeight+20}px`);
    const obstacles=Object.values(groups).filter(e=>!e.hidden).map(e=>{const b=e.getBoundingClientRect();return {x:b.x-r.x,y:b.y-r.y,width:b.width,height:b.height};});
    geometry=Object.freeze({width:r.width,height:r.height,safeRect:safeStage(r.width,r.height,obstacles,{margin:portrait?10:20,gap:12})});
    return geometry;
  }
  function update(next){if(next===index)return;const row=slots.steps[next];if(!row)throw Error('invalid step');index=next;
    for(const [role,value] of Object.entries({step:row.name,summary:row.summary,explanation:row.explanation,quote:[row.quote?`“${row.quote}”`:'',row.speaker].filter(Boolean).join(' · '),note:row.note}))blocks[role].textContent=value;
    for(const [role,el] of Object.entries(blocks))el.hidden=!el.textContent || mode==='plugin'&&!['step','summary'].includes(role);
    sectionLink.textContent=row.sourceSection?`出处：${row.sourceSection}${typeof onJumpSection==='function'?' ↗':''}`:'';sectionLink.hidden=mode==='plugin'||!row.sourceSection;
    for(const group of Object.values(groups))group.hidden=[...group.children].every(e=>e.hidden);
    root.dataset.step=String(index);measure();
  }
  function setTheme(value){const cfg=skin(value);for(const key of ['bg','title','step','body','muted'])root.style.setProperty('--'+key,cfg[key]);root.dataset.theme=value;}
  update(0);setTheme('light');
  return {root,sceneHost,groups,update,setTheme,measure,get geometry(){return geometry;}};
}
