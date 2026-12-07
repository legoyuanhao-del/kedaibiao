import {loadLab,selectSample,sourceLabel} from './lab-data.js'
import {renderCase,enhanceContent,timestamp} from './case-renderer.js'
const params=new URLSearchParams(location.search),lab=await loadLab()
let entry,sample,result
async function showCase(id,size='short',number=0,sampleKey=null){entry=lab.entries.find(x=>x.id===id)||lab.entries[0];sample=sampleKey?[...lab.catalog.samples,...lab.catalog.extras].find(s=>s.key===sampleKey):null;sample??=selectSample(lab,entry,size,number);result=await renderCase(entry,sample);document.querySelector('#sourceTag').textContent=sourceLabel(sample);content.innerHTML=result.html;enhanceContent(content);document.documentElement.dataset.ready='true';window.labCase={entry,sample,result,ready:true};return window.labCase}
const content=document.querySelector('#caseContent')
window.renderLabCase=showCase
await showCase(params.get('id'),params.get('size')||'short',Number(params.get('number'))||0,params.get('sampleKey'))
content.addEventListener('click',event=>{const button=event.target.closest('[data-seek]');if(button){const toast=document.querySelector('#caseToast');toast.textContent='时间定位：'+timestamp(button.dataset.seek);toast.hidden=false;setTimeout(()=>toast.hidden=true,1800)}})
parent.postMessage({type:'lab-case-ready',id:entry.id,size:sample.size},location.origin)
