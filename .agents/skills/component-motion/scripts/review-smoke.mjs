import { writeFileSync } from 'node:fs';
const cdpPath=process.env.OM_CDP;
if(!cdpPath)throw new Error('OM_CDP must point to the project vendor cdp.js');
const { launch, newPage } = await import(cdpPath);
const article=process.env.ARTICLE,base=process.env.BASE_URL,out=process.env.OUT;
if(!article||!base||!out)throw new Error('ARTICLE/BASE_URL/OUT required');
const report={article,checks:[],errors:[],requests:[]};
function ok(name,value,detail){report.checks.push({name,pass:!!value,detail});if(!value)throw new Error(name+': '+JSON.stringify(detail))}
const conn=await launch(process.env.OM_CHROME,{transport:'pipe',args:['--window-size=1280,800']});const page=await newPage(conn);
page.on('Runtime.exceptionThrown',p=>report.errors.push(p.exceptionDetails?.exception?.description||p.exceptionDetails?.text));page.on('Network.requestWillBeSent',p=>report.requests.push(p.request.url));
await Promise.all([page.send('Page.enable'),page.send('Runtime.enable'),page.send('Network.enable')]);
async function ready(){await page.evaluate(`new Promise((ok,fail)=>{const t0=Date.now();(function p(){const w=document.querySelector('#fr')?.contentWindow;if(w?.__omReady&&w.__timelines&&w.__timelines['article-${article}'])return ok(true);if(Date.now()-t0>15000)return fail(new Error('ready timeout'));setTimeout(p,70)})()})`,{ms:17000})}
await page.send('Emulation.setDeviceMetricsOverride',{width:1280,height:800,deviceScaleFactor:1,mobile:false});
await page.send('Page.navigate',{url:`${base}/player.html?article=${article}&embed=1`});await ready();ok('load',true);
await page.evaluate(`document.querySelector('#nextBtnL').click()`);await new Promise(r=>setTimeout(r,500));
const stepped=await page.evaluate(`document.querySelector('#fr').contentWindow.__timelines['article-${article}'].time()`);ok('next step',stepped>0,stepped);
const seeked=await page.evaluate(`(()=>{const w=document.querySelector('#fr').contentWindow;w.__timelines['article-${article}'].pause();w.__omEngine.seek(0);return w.__timelines['article-${article}'].time()})()`);ok('seek once',seeked===0,seeked);
await page.send('Emulation.setDeviceMetricsOverride',{width:500,height:900,deviceScaleFactor:1,mobile:false});await new Promise(r=>setTimeout(r,700));await ready();ok('layout switch',true);
report.externalRequests=report.requests.filter(x=>!x.startsWith(base)&&!x.startsWith('data:')&&!x.startsWith('blob:'));ok('zero external requests',report.externalRequests.length===0,report.externalRequests);ok('zero page errors',report.errors.length===0,report.errors);
writeFileSync(out,JSON.stringify(report,null,2));await conn.close();console.log(JSON.stringify(report,null,2));
