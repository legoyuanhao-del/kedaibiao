// Executed only inside the offline, sandboxed scene response. Coordinates are CSS viewport pixels.
(() => {
  const token = '__CHECK_TOKEN__';
  const rect = r => ({x: r.x, y: r.y, width: r.width, height: r.height});
  function intersection(a, b) {
    const w = Math.min(a.x+a.width, b.x+b.width) - Math.max(a.x, b.x);
    const h = Math.min(a.y+a.height, b.y+b.height) - Math.max(a.y, b.y);
    return w > 0 && h > 0 ? {w, h} : null;
  }
  const colorReader = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
  const colorsByPaint = new Map();
  function rgba(paint) {
    if (paint === 'none') return [0,0,0,0];
    if (!CSS.supports('color', paint)) return null;
    if (colorsByPaint.has(paint)) return colorsByPaint.get(paint);
    colorReader.clearRect(0,0,1,1);
    colorReader.fillStyle = paint;
    colorReader.fillRect(0,0,1,1);
    const value=Array.from(colorReader.getImageData(0,0,1,1).data);
    colorsByPaint.set(paint,value);
    return value;
  }
  function implicitConnector(path, length, strokeWidth) {
    // SVG defaults fill to black. An open, nearly straight trace can have all
    // of that implicit fill inside its own stroke. Verify its shape first.
    if (path.localName!=='path' || path.closest('[fill]')) return false;
    const d = path.getAttribute('d') || '';
    if (/[zZ]/.test(d) || (d.match(/[mM]/g)||[]).length!==1) return false;
    const a=path.getPointAtLength(0), b=path.getPointAtLength(length);
    const dx=b.x-a.x, dy=b.y-a.y, chord=Math.hypot(dx,dy);
    if (!chord || length>chord*1.01) return false;
    const samples=Math.max(2,Math.ceil(length/Math.max(.5,strokeWidth/2)));
    for (let j=1;j<samples;j++) {
      const p=path.getPointAtLength(length*j/samples);
      const distance=Math.abs(dx*(p.y-a.y)-dy*(p.x-a.x))/chord;
      if (distance>strokeWidth/4) return false;
    }
    return true;
  }
  function inspect(stage) {
    const findings = [], labels = [], colors = [], stageBox = rect(stage.getBoundingClientRect());
    const fail = (code, detail) => findings.push({severity:'FAIL', code, ...detail});
    const opacity = new Map();
    function effective(node) {
      if (!node) return 1;
      if (!opacity.has(node)) {
        const css = getComputedStyle(node);
        opacity.set(node, css.display === 'none' ? 0 : Number(css.opacity)*effective(node.parentElement));
      }
      return opacity.get(node);
    }
    function paintAlpha(node, kind) {
      const css = getComputedStyle(node);
      if (css.visibility !== 'visible') return 0;
      return effective(node)*Number(css[kind+'Opacity'])*(rgba(css[kind])?.[3] ?? 255)/255;
    }
    // Read actual HUD lines. Empty space to the right of a short line is available to the stage.
    const hud = [];
    for (const el of stage.parentElement.querySelectorAll('[data-content-slot],.picture-label,.picture-source,.picture-source-text')) {
      if (!effective(el) || getComputedStyle(el).visibility !== 'visible') continue;
      const range = document.createRange();
      range.selectNodeContents(el);
      const bounds = el.matches('button') ? el.getClientRects() : range.getClientRects();
      for (const box of bounds) hud.push({box, name:el.dataset.contentSlot || el.textContent});
    }
    for (const el of stage.querySelectorAll('text')) {
      if (el.closest('defs,clipPath,mask,marker,pattern,symbol')) continue;
      const box = rect(el.getBoundingClientRect()), text = el.textContent.trim();
      if (!text || !box.width || !box.height) continue;
      const runs = [], walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode, parent = node.parentElement;
        const css = getComputedStyle(parent);
        const kind = paintAlpha(parent,'fill') > .05 ? 'fill' : 'stroke';
        const alpha = paintAlpha(parent,kind);
        if (alpha <= .05 || !node.textContent.trim()) continue;
        const rgb = rgba(css[kind]);
        const points = [], glyphBoxes = [], range = document.createRange();
        let index = 0;
        for (const ch of node.data) {
          range.setStart(node,index);
          index += ch.length;
          range.setEnd(node,index);
          if (!ch.trim()) continue;
          const r = range.getBoundingClientRect();
          if (r.width && r.height) {
            points.push([r.x+r.width/2,r.y+r.height/2]);
            if (!rgb) glyphBoxes.push(rect(r));
          }
        }
        runs.push({text, rgb:rgb ? rgb.slice(0,3) : null, alpha, points, glyphBoxes});
      }
      if (!runs.length) continue;
      colors.push(...runs);
      const core = {x:box.x+.15*box.width, y:box.y+.15*box.height, width:.7*box.width, height:.7*box.height};
      labels.push({text, box, core});
      if (box.x < stageBox.x-1 || box.y < stageBox.y-1 ||
          box.x+box.width > stageBox.x+stageBox.width+1 || box.y+box.height > stageBox.y+stageBox.height+1)
        fail('stage-overflow',{text,box,stageBox});
      for (const item of hud) {
        const hit = intersection(box,item.box);
        if (hit && hit.w>1 && hit.h>1) fail('hud-overlap',{text,hud:item.name,box,hudBox:rect(item.box)});
      }
    }
    for (let i=0; i<labels.length; i++) for (const b of labels.slice(i+1)) {
      const a=labels[i], hit=intersection(a.box,b.box);
      if (!hit || Math.min(hit.w,hit.h)<=1) continue;
      const ratio=hit.w*hit.h/Math.min(a.box.width*a.box.height,b.box.width*b.box.height);
      // Font line boxes include leading above and below the ink. Adjacent baselines
      // can share just those margins (especially CJK) without overwriting a character.
      const inkBand=box=>({...box,y:box.y+.15*box.height,height:.7*box.height});
      if (ratio>.10 && intersection(inkBand(a.box),inkBand(b.box))) fail('text-overlap',{textA:a.text,textB:b.text,overlapRatio:+ratio.toFixed(4),boxA:a.box,boxB:b.box});
    }

    // Hit-test painted shapes even in scenes which disable pointer events for interaction.
    const hitStyle = document.createElement('style');
    hitStyle.textContent = '.picture-scene svg * {pointer-events:visiblePainted!important}';
    document.head.append(hitStyle);
    let pathCount = 0;
    try {
      for (const path of stage.querySelectorAll('path,line,polyline,polygon,rect,circle,ellipse')) {
        if (path.closest('defs,clipPath,mask,marker,pattern,symbol') || paintAlpha(path,'stroke')<=.05) continue;
        const matrix=path.getScreenCTM(), length=path.getTotalLength();
        const strokeWidth=parseFloat(getComputedStyle(path).strokeWidth);
        if (!matrix || !length || !strokeWidth) continue;
        const implicit=path.localName!=='line' && paintAlpha(path,'fill')>.05;
        if (implicit && !implicitConnector(path,length,strokeWidth)) continue;
        pathCount++;
        const bounds=path.getBoundingClientRect();
        const candidates=labels.filter(({core:c}) => bounds.right>=c.x && bounds.left<=c.x+c.width &&
          bounds.bottom>=c.y && bounds.top<=c.y+c.height);
        if (!candidates.length) continue;
        const scale=Math.hypot(matrix.a,matrix.b,matrix.c,matrix.d);
        const samples=Math.max(1,Math.ceil(length*scale/2));
        const hitLabels=new Set();
        for (let j=0; j<=samples && hitLabels.size<candidates.length; j++) {
          const p=path.getPointAtLength(length*j/samples).matrixTransform(matrix);
          for (const label of candidates) {
            const c=label.core;
            if (hitLabels.has(label) || p.x<c.x || p.x>c.x+c.width || p.y<c.y || p.y>c.y+c.height) continue;
            const stack=document.elementsFromPoint(p.x,p.y);
            const pos=stack.indexOf(path);
            if (pos<0) continue; // clipped or in a dash gap
            const covered=stack.slice(0,pos).some(n=>{
              if (n.closest('text') || !(n instanceof SVGGraphicsElement)) return false;
              if (n.localName==='image') return effective(n)>=.99;
              if (!(n instanceof SVGGeometryElement) || paintAlpha(n,'fill')<.99) return false;
              const local=p.matrixTransform(n.getScreenCTM().inverse());
              return n.isPointInFill(local);
            });
            if (covered) continue;
            const pathDesc = [path.closest('[id]')?.id, path.localName+'['+pathCount+']',
              getComputedStyle(path).stroke, (path.getAttribute('d')||'').slice(0,90)].filter(Boolean).join(' ');
            fail('path-through-text',{text:label.text,pathDesc,implicitConnector:implicit,point:[p.x,p.y],core:c});
            hitLabels.add(label);
          }
        }
      }
    } finally {hitStyle.remove();}
    return {findings,colors,sceneStep:Number(stage.parentElement.dataset.step)+1,
      sceneTheme:stage.parentElement.dataset.theme,canvasCount:stage.querySelectorAll('canvas').length,
      texts:labels.map(l=>l.text),pathCount,viewport:[innerWidth,innerHeight]};
  }
  let hide;
  addEventListener('message', async event => {
    const d=event.data;
    if (event.source!==top || d?.selfcheckProbe!==token) return;
    const reply = payload => top.postMessage({selfcheckReply:token,id:d.id,...payload},'*');
    try {
      const stage=document.querySelector('.picture-scene');
      if (!stage) throw Error('没有找到 v2 舞台');
      if (d.action==='inspect') {
        await document.fonts.ready;
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        reply({value:inspect(stage)});
      } else {
        if (d.action==='hide') {
          hide=document.createElement('style');
          hide.textContent='.picture-scene text {opacity:0!important}';
          document.head.append(hide);
        } else if (d.action==='restore') {hide?.remove(); hide=null;}
        else throw Error('未知探针命令');
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        reply({value:true});
      }
    } catch(e) {reply({error:String(e)});}
  });
})();
