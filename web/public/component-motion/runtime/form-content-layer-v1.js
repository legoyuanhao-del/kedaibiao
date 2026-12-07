// Candidate display layer only. Uses compiled form values, never old text DOM.
export function mount(w, slots, {width,height,layout,host:givenHost}) {
  const data=w.HUASHU_DATA?.['69'];
  if(!['motion-content-slots/v1','motion-content-slots/candidate-1'].includes(slots.schema) || !Array.isArray(slots.steps) || !slots.steps.length
      || data && (slots.binding?.analysisId!==data.analysis_id || slots.binding?.articleSha256!==data.article_sha256
      || slots.steps.length!==data.steps.length || slots.video.title!==data.video_title
      || slots.video.creator_name!==data.creator_name)) throw Error('pilot content/source mismatch');
  const host=givenHost||w.document.querySelector('#composition'),original=host.querySelector('.chrome');
  const layer=w.document.createElement('div');layer.className='pilot-content-slots';
  layer.setAttribute('aria-label','画内文字');
  layer.style.cssText=`position:absolute;inset:0;pointer-events:none;color:var(--ink,#283C36);font-family:'Noto Sans SC',sans-serif;`;
  const land=layout==='landscape';
  function block(role,styles){const e=w.document.createElement('div');e.dataset.contentSlot=role;e.style.cssText='position:absolute;white-space:pre-wrap;overflow-wrap:anywhere;font-weight:400;line-height:1.5;'+styles;layer.append(e);return e;}
  const source=block('video',land?'left:22px;top:42px;width:205px;font-size:16px;color:var(--muted,#536257)':'left:38px;right:38px;top:28px;font-size:28px;color:var(--muted,#536257)');
  const topic=block('theme',land?'left:22px;top:238px;width:205px;font-size:24px;font-weight:600':'left:38px;right:38px;top:172px;font-size:40px;font-weight:600');
  const name=block('step',land?'left:22px;top:320px;width:205px;font-size:17px;font-weight:500':'left:38px;right:38px;top:252px;font-size:32px;font-weight:500');
  const summary=block('summary',land?'left:22px;top:410px;width:205px;font-size:14px':'left:38px;right:38px;top:922px;font-size:28px');
  const explanation=block('explanation',land?'left:905px;top:330px;width:193px;font-size:14px':'left:38px;right:38px;top:984px;font-size:28px');
  const quote=block('quote',land?'left:905px;top:84px;width:193px;font-size:12px;color:var(--muted,#536257)':'left:38px;right:38px;top:1000px;font-size:25px;color:var(--muted,#536257)');
  const note=block('note',land?'left:22px;bottom:25px;width:205px;font-size:12px;color:var(--muted,#536257)':'left:38px;right:38px;bottom:10px;font-size:22px;color:var(--muted,#536257)');
  // One text flow inside the existing lower picture margin; no overlapping copy.
  if(!land){
    const lower=w.document.createElement('div');
    lower.dataset.contentSlot='detail-flow';
    lower.style.cssText='position:absolute;left:38px;right:38px;top:914px;bottom:10px;display:flex;flex-direction:column;gap:8px;';
    for(const [element,size] of [[summary,24],[explanation,22],[quote,20],[note,18]]){
      element.style.cssText='position:static;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.35;flex:none;font-size:'+size+'px;';lower.append(element);
    }
    note.style.marginTop='auto';layer.append(lower);
  }
  source.textContent='《'+slots.video.title+'》· '+slots.video.creator_name;
  topic.textContent=slots.theme;
  if(original){original.style.display='none';original.setAttribute('aria-hidden','true');}host.append(layer);
  function update(index){
    const s=slots.steps[index];if(!s)return;
    name.textContent=`${index+1} / ${slots.steps.length} · ${s.name}`;
    summary.textContent=s.summary;explanation.textContent=s.explanation;
    quote.textContent=[s.speaker ? s.speaker+'的分析' : '',s.quote ? '“'+s.quote+'”' : ''].filter(Boolean).join('\n');
    note.textContent=s.note;
    layer.dataset.step=String(index);
    if(!land){
      // Keep the original 3D world (native y270..920) intact. Text uses its two
      // existing margin regions; empty optional fields consume no space.
      explanation.style.display=s.explanation?'block':'none';

    }
  }
  let currentTheme='light',currentAccent=0;
  function paintAccent(){topic.style.color=(currentTheme==='dark'?['#e8eef2','#90cdb7','#f3b089']:['#283C36','#456E61','#BF633E'])[currentAccent%3];}
  update(0);
  return {update,setTheme(value){
    const dark=value==='dark';currentTheme=dark?'dark':'light';paintAccent();
    host.style.setProperty('--ink',dark?'#e8eef2':'#283C36');
    host.style.setProperty('--muted',dark?'#a5b2a7':'#536257');
    host.style.background=dark?'#1c242c':'#EFECE2';
  },setAccent(index){
    currentAccent=index;paintAccent();
  },resize(slotWidth,slotHeight){
    if(!givenHost)return;
    const scale=Math.min(slotWidth/width,slotHeight/height);
    layer.style.width=width+'px';layer.style.height=height+'px';layer.style.inset='auto';
    layer.style.left=(slotWidth-width*scale)/2+'px';layer.style.top=(slotHeight-height*scale)/2+'px';
    layer.style.transformOrigin='0 0';layer.style.transform=`scale(${scale})`;
  },diagnostic(){return {schema:slots.schema,step:Number(layer.dataset.step),text:layer.textContent,width,height};}};
}
