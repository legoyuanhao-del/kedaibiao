import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as palette from '../../web/public/component-motion/runtime/palette-rules.js';
import {auditLiterals} from '../../scripts/motion_color_audit.mjs';
import frameworks from '../../web/src/utils/motionContentFrameworks.js';

test('v2 fixed skins keep every public text role above 4.5',()=>{
  assert.equal(palette.THEMES.light.bg,'#EFECE2');assert.equal(palette.THEMES.dark.bg,'#1c242c');
  for(const cfg of Object.values(palette.THEMES))for(const role of ['title','step','body','muted'])assert.ok(palette.contrast(cfg.bg,cfg[role])>=4.5);
});
test('strict exclusion preserves ALL safe seeds and only changes HSL lightness on collision',()=>{
  for(const theme of ['light','dark'])for(let n=0;n<0xffffff;n+=65537){
    const hex='#'+n.toString(16).padStart(6,'0'),report=palette.audit(hex,theme),result=palette.adapt(hex,theme);
    const forbidden=theme==='dark'?palette.luminance(hex)<.08:palette.luminance(hex)>.78;
    assert.equal(report.ok,palette.contrast(hex,palette.THEMES[theme].bg)>=2.2&&!forbidden);
    if(report.ok)assert.equal(result,hex);
    else {assert.ok(palette.audit(result,theme).ok);const before=palette.rgb2hsl(palette.hex2rgb(hex)),after=palette.rgb2hsl(palette.hex2rgb(result));assert.ok(Math.abs(before.s-after.s)<.025);}
  }
  for(const hex of ['#be5327','#1a324e','#00aa88'])for(const theme of ['light','dark']){
    const out=palette.adapt(hex,theme),a=palette.rgb2hsl(palette.hex2rgb(hex)),b=palette.rgb2hsl(palette.hex2rgb(out));
    assert.ok(Math.abs(a.h-b.h)<.01);assert.ok(Math.abs(a.s-b.s)<.025);
    assert.ok(Math.abs(palette.contrast(palette.adapt(hex,theme,'fill'),palette.THEMES[theme].bg)-1.45)<.03);
  }
});
test('literal audit is advisory, skips comments and direct ctx.color calls, reports exact positions',()=>{
  const source=`// '#fff'\nconst a='#ffffff',b=ctx.color('#fff'),c=0x000000; /* '#000' */`;
  const rows=auditLiterals(source,palette);assert.deepEqual(rows.map(r=>r.color),['#ffffff','#000000']);
  assert.ok(rows.every(r=>r.line===2&&r.column>0&&r.themes.every(t=>t.suggested)));
  assert.equal(auditLiterals("const html=`fill=\"${ctx.color('#fff')}\"`;",palette).length,0);
  assert.equal(auditLiterals('const color=0XFFFFFF;',palette).length,1);
});
test('v1 pin remains accepted alongside v2; shared host has single seven-button dock and plugin wiring',()=>{
  assert.equal(frameworks['motion-picture-form/v1'],'930925fe3138f1df7837a5d0f1e75508f8d8e6c693e1ef7bf9d91a62f1641d4a');
  assert.match(frameworks['motion-picture-form/v2'],/^[0-9a-f]{64}$/);
  const host=readFileSync('web/src/components/analysis/DynamicMotionFrame.vue','utf8');
  for(const symbol of ['↶','↷','↑','↓','＋','−','⟲'])assert.ok(host.includes('>'+symbol+'</button>'));
  assert.match(host,/v-if="inspectAvailable"/);assert.match(host,/cmMode=plugin/);
  const layer=readFileSync('web/public/component-motion/runtime/form-content-layer.js','utf8');assert.doesNotMatch(layer,/HUASHU_DATA|\['69'\]/);
  assert.match(layer,/mode==='plugin'&&!\['step','summary'\]\.includes\(role\)/);
  const player=readFileSync('server/app/services/motion_player.html','utf8');assert.match(player,/viewMode==='plugin'/);assert.match(player,/sandbox','allow-scripts'/);
});


import {safeStage} from '../../web/public/component-motion/runtime/form-content-layer.js';
test('fixed square stage ignores text, preserves local axes and component clipping',()=>{
  for(const [width,height,mode] of [[1120,720,'full'],[375,622,'full'],[350,622,'plugin']]){
    const r=safeStage(width,height,{mode});assert.equal(r.width,r.height);
    assert.ok(r.x>=0&&r.y>=0&&r.x+r.width<=width&&r.y+r.height<=height);
    assert.equal(r.width,mode==='plugin'||width<height?width-20:height*.87);
    assert.deepEqual(r,safeStage(width,height,{mode,text:'a'.repeat(10000)}));
  }
  const layer=readFileSync('web/public/component-motion/runtime/form-content-layer.js','utf8');
  assert.match(layer,/blocks.theme.textContent=slots.video.title/);assert.match(layer,/overflow:visible/);
  assert.match(layer,/\.picture-form\{[^}]*overflow:hidden/);
  assert.match(layer,/\.picture-scene canvas,\.picture-scene svg\{touch-action:inherit/);
  assert.match(layer,/safeRect:Object.freeze\(\{x:0,y:0/);
  assert.match(layer,/\.picture-title\{z-index:4/);assert.match(layer,/\.picture-step\{z-index:2/);
  assert.match(layer,/\.picture-source\{[^}]*z-index:4;pointer-events:auto/);
  const wrapper=readFileSync('web/public/component-motion/runtime/picture-form-v2.js','utf8');
  assert.match(wrapper,/stageHost:layer.stageHost,host:layer.stageHost/);
});
test('dark paper fill becomes cool slate, safe vivid colors stay exact, dark green lifts for shading',()=>{
  const bg=palette.THEMES.dark.bg;
  for(const seed of ['#F8F5ED','#F4F5F2','#FFF8DD','#F4E4C2','#eee','#fff']){
    const out=palette.adapt(seed,'dark','fill'),c=palette.hex2rgb(out);
    assert.ok(c.b>c.r&&c.g>c.r);assert.ok(Math.abs(palette.contrast(out,bg)-1.45)<.03);
  }
  for(const seed of ['#ff8c42','#00bbcc','#CC55EE'])assert.equal(palette.adapt(seed,'dark'),seed);
  assert.ok(palette.contrast(palette.adapt('#283C36','dark'),bg)>=3.2);
});
