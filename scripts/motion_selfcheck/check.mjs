// Official ego-lite runner. The only controls are the local host and its read-only server.
const config=__CONFIG_JSON__;
const fs=await import('node:fs/promises');
const task=await taskSpace(config.spaceId ?? ('动画轻量自检 '+config.output.split('/').pop()+' '+Date.now()));
const page=task.page('p1'), rows=[];
let failure=null;
const probe=action=>page.evaluate(value=>window.measureScene(value),action);
try {
  for(const [name,mode,theme] of [['desktop-light','full','light'],['desktop-dark','full','dark'],['plugin-dark','plugin','dark']]){
    await page.goto(config.origin+'/?mode='+mode+'&theme='+theme);
    for(let i=0;i<config.steps.length;i++){
      if(i)await page.click('#next');
      const maxWait=15000+(config.steps[i].motionEnd-config.steps[i].start)*1000;
      await page.waitForFunction(({i,theme})=>window.selfcheck?.errors.length||window.selfcheck?.ready&&window.selfcheck.theme===theme&&window.selfcheck.step===i&&window.selfcheck.held&&window.selfcheck.holdReason==='natural',{i,theme},{timeout:maxWait});
      const state=await page.evaluate(()=>({...window.selfcheck}));
      if(state.errors.length)throw Error(name+' step '+(i+1)+': '+state.errors.join(';'));
      const step=i+1, stem=name+'-'+step;
      const geometry=await probe('inspect');
      if(geometry.sceneStep!==step || geometry.sceneTheme!==theme)throw Error(name+' step '+step+': 舞台与停驻回执不一致');
      const clip=await page.evaluate(()=>{const r=document.getElementById('player').getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height};});
      const shot=async path=>{await page.screenshot({path,clip});};
      const bigShot=config.output+'/'+name+'.png', gridShot=config.frames+'/'+stem+'.png';
      if(step===config.shotStep)await shot(bigShot);
      // A gradient/pattern text needs the composited glyph pixels as well as its backdrop.
      if(name===config.gridMode || geometry.colors.some(run=>!run.rgb)){
        if(step===config.shotStep)await fs.copyFile(bigShot,gridShot);
        else await shot(gridShot);
      }
      if(geometry.colors.length){
        await probe('hide');
        try {await shot(config.frames+'/'+stem+'-background.png');}
        finally {await probe('restore');}
      }
      const errors=await page.evaluate(()=>window.selfcheck.errors);
      if(errors.length)throw Error(name+' step '+step+': '+errors.join(';'));
      rows.push({mode,view:name,theme,step,naturalHeld:true,time:state.t,...geometry});
    }
  }
} catch(e) { failure=String(e); }
await fs.writeFile(config.output+'/browser-result.json',JSON.stringify({passed:false,rows,error:failure,spaceId:task.spaceId,screenshotsExpected:3},null,2));
console.log({completed:!failure,stepsChecked:rows.length,error:failure});
if(!config.spaceId)await task.finish({keep:[]});
if(failure)throw Error(failure);
