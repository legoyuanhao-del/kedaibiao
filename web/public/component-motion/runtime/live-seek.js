/* Live WebGL preparation uses original engine waits, then verifies a real GPU draw. */
(function(root){
  'use strict';
  function frame(renderer){return renderer && renderer.info && renderer.info.render && renderer.info.render.frame;}
  function finite(value){return typeof value==='number' && Number.isFinite(value);}
  function inertAudio(w){
    var doc=w.document;
    if (!doc || typeof doc.querySelectorAll!=='function') return null;
    var media=Array.from(doc.querySelectorAll('audio,video'));
    return media.every(function(el){
      if (!el || el.tagName!=='AUDIO' || typeof el.getAttribute!=='function' || typeof el.querySelector!=='function') return false;
      var src=el.getAttribute('src');
      return (src===null || src==='') && el.currentSrc==='' && el.srcObject===null && el.querySelector('source')===null
        && el.readyState===0 && (el.networkState===0 || el.networkState===3);
    }) ? media : null;
  }
  function preparedMedia(w){
    var media=inertAudio(w);
    return media!==null && media.every(function(el){return el.paused===true && el.muted===true;});
  }
  function noWAAPI(doc){
    if (!doc || typeof doc.getAnimations!=='function') return false;
    var animations=doc.getAnimations();
    return Array.isArray(animations) && animations.length===0;
  }
  function knownComposition(doc){
    if (!doc || typeof doc.querySelectorAll!=='function') return false;
    var roots=doc.querySelectorAll('[data-composition-id]');
    return roots && roots.length===1 && roots[0].getAttribute('data-composition-id')==='article-69';
  }
  function eligible(w,engine,tl){
    try {
      var c=w.HUASHU_CURRENT,r=c&&c.renderer;
      return knownComposition(w.document) && noWAAPI(w.document)
        && w.__omConfig && w.__omConfig.video==='live' && c && c.timeline===tl && c.camera && c.scene && typeof c.draw==='function'
        && r && r.domElement && typeof r.getContext==='function' && finite(frame(r))
        && engine && w.__omEngine===engine && typeof engine.advance==='function' && typeof engine.settled==='function'
        && w.__timelines && w.__timelines['article-69']===tl && tl && typeof tl.time==='function' && inertAudio(w)!==null;
    } catch (_) { return false; } // unknown capability takes the original full seek contract
  }
  function gpu(renderer){
    var canvas=renderer.domElement,gl=renderer.getContext();
    if (!canvas || !(canvas.width>0 && canvas.height>0) || !gl || typeof gl.isContextLost!=='function'
      || gl.isContextLost() || !(gl.drawingBufferWidth>0 && gl.drawingBufferHeight>0) || typeof gl.finish!=='function') throw new Error('live WebGL drawing surface unavailable');
    return gl;
  }
  async function seek(w,engine,tl,t,current){
    if (typeof current!=='function') throw new Error('live preparation requires an epoch guard');
    function active(){if (!current()) { var error=new Error('live preparation cancelled');error.name='MotionPreparationCancelled';throw error; }}
    active();
    if (!eligible(w,engine,tl)) {
      if (engine && typeof engine.seek==='function') return engine.seek(t);
      tl.pause();tl.seek(t,false);return;
    }
    var doc=w.document,c=w.HUASHU_CURRENT,r=c.renderer,scene=c.scene,draw=c.draw;
    // Same mute/pause preparation as original seek, only after every audio is proven sourceless.
    var media=inertAudio(w);
    if (media===null) throw new Error('media changed before live preparation');
    media.forEach(function(el){el.muted=true;el.pause();});
    if (!preparedMedia(w)) throw new Error('inert audio preparation did not take effect');
    engine.advance([t]);
    await engine.settled(); // original font/build/image waits and their original deadlines
    active();
    if (w.document!==doc || w.HUASHU_CURRENT!==c || c.timeline!==tl || c.renderer!==r || c.scene!==scene || c.draw!==draw || w.__omEngine!==engine || !w.__timelines || w.__timelines['article-69']!==tl) throw new Error('live scene identity changed during preparation');
    if (!knownComposition(doc) || !noWAAPI(doc)) throw new Error('live scene gained unsupported animation');
    if (!preparedMedia(w)) throw new Error('media changed during live preparation');
    var gl=gpu(r),before=frame(r);
    if (!finite(before) || !finite(tl.time()) || Math.abs(tl.time()-t)>.0001) throw new Error('live timeline did not reach requested time');
    draw.call(c,t);
    gl.finish();
    gpu(r);
    if (!finite(frame(r)) || frame(r)<=before || !finite(tl.time()) || Math.abs(tl.time()-t)>.0001) throw new Error('live scene did not draw requested frame');
  }
  root.CMLiveSeek={seek:seek};
})(typeof window==='undefined'?globalThis:window);
