/* Dynamic motion package bridge J28 (stepState v1; single pass). Copy into the immutable package and load locally.
 * Trusted wrapper -> scene: {cm:'info'|'time'|'stop',nonce}; {cm:'seek',nonce,t};
 *                 {cm:'playRange',nonce,a,b}. All seconds are finite, 0..duration.
 * Scene -> parent: ready/info(duration), bounded flat metadata v1, time(t,playing), seeked(t),
 *                  playing(a,b), stopped(), failure(), always with cm + nonce.
 * Sandbox is opaque: only the trusted wrapper parent window + this mount's hash nonce is trusted.
 * Custom runtimes may set window.cmMotionAdapter with duration/seek/playRange/stop/time.
 * The fallback accesses __timelines/__omEngine ONLY inside this sandbox, never from host.
 */
(function () {
  'use strict';
  var nonce = new URLSearchParams(location.hash.slice(1)).get('cmNonce');
  if (parent === window || !/^[a-f0-9]{32}$/.test(nonce || '')) return;
  var range = null, ready = false, rateStart = 0, rateCount = 0, selectedStep = 0, commandEpoch = 0, resizeTimer, pendingViewport = null;
  var theme = 'light', accent = 0;
  var inspect = null, heldReason = 'none';
  var diagnosticSeq = 0, diagnosticSent = 0, diagnosticQueue = [], diagnosticTimer = null, diagnosticStart = 0, diagnosticRate = 0;
  var dispatchContext = null, seekContexts = new Map();
  var seekEngine = null, seekTimeline = null, seekSettled = false;
  var accents = [['#346f97', '#dcebf4'], ['#2a7a6b', '#d4ece6'], ['#7a4a8c', '#eadcf2']];
  function composition() { var nodes = document.querySelectorAll('[data-composition-id]'); return nodes.length === 1 ? nodes[0] : null; }
  function timeline() {
    var el = composition();
    return el && window.__timelines && window.__timelines[el.getAttribute('data-composition-id')];
  }
  // Empty extension placeholders are not authored media. Recheck every command;
  // unknown/unreadable state is conservative and retains exact-frame seeking.
  function hasRealMedia() {
    try {
      var media = document.querySelectorAll('video,audio');
      for (var el of media) {
        var src = el.getAttribute('src'), current = el.currentSrc, resolved = el.src;
        if ((src !== null && typeof src !== 'string') || typeof current !== 'string' || typeof resolved !== 'string' || typeof el.readyState !== 'number' || !Number.isFinite(el.readyState) || typeof el.networkState !== 'number' || !Number.isFinite(el.networkState)) return true;
        // An explicitly empty src can resolve to the document URL despite having
        // no media resource (NETWORK_EMPTY/NETWORK_NO_SOURCE). Other state below
        // still vetoes preview, including a source added after this command.
        var emptyDocumentSrc = src === '' && (el.networkState === 0 || el.networkState === 3) && typeof document.URL === 'string' && resolved === new URL('', document.URL).href;
        if ((src || '').trim() || current.trim() || (resolved.trim() && !emptyDocumentSrc) || el.srcObject != null || el.readyState > 0 || el.networkState === 2) return true;
        if (typeof el.duration !== 'number' || !el.buffered || typeof el.buffered.length !== 'number') return true;
        if (!Number.isNaN(el.duration) || el.buffered.length > 0) return true;
        for (var source of el.querySelectorAll('source')) {
          var childSrc = source.getAttribute('src');
          if (childSrc !== null && (typeof childSrc !== 'string' || childSrc.trim())) return true;
        }
      }
      return false;
    } catch (_) { return true; }
  }
  function adapter() {
    if (window.cmMotionAdapter) return window.cmMotionAdapter;
    var tl = timeline();
    if (!tl) return null;
    return {
      duration: function () { return tl.duration(); },
      stop: function () { if (range) { range.kill(); range = null; } tl.pause(); },
      seek: function (t) {
        this.stop();
        var engine = window.__omEngine, epoch = commandEpoch;
        if (seekEngine !== engine || seekTimeline !== tl) { seekEngine = engine; seekTimeline = tl; seekSettled = false; }
        // Live, media-free interaction uses the engine's non-extraction path.
        // Media keeps exact-frame/muting semantics of the original seek path.
        if (engine && seekSettled && window.__omReady === true && typeof engine.preview === 'function' && !hasRealMedia()) return engine.preview(t, false);
        if (!engine || typeof engine.seek !== 'function') return tl.seek(t, false);
        return Promise.resolve(engine.seek(t)).then(function (value) {
          if (window.__omEngine === engine && timeline() === tl && seekEngine === engine && seekTimeline === tl && commandEpoch === epoch) seekSettled = true;
          return value;
        });
      },
      playRange: function (a, b) { this.stop(); range = tl.tweenFromTo(a, b, { ease: 'none' }); },
      time: function () { return { t: tl.time(), playing: !!(range && !range.paused() && range.progress() < 1) }; }
    };
  }
  function bounded(n) { return typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 86400; }
  function post(cm, fields) { parent.postMessage(Object.assign({ cm: cm, nonce: nonce }, fields || {}), '*'); }
  function length(a) { var n = a.duration(); return bounded(n) && n > 0 ? n : 0; }
  function stepTimes(a) {
    if (window.cmMotionAdapter) return []; // 未声明步骤的旧自定义adapter不猜造步骤。
    var tl = timeline(), total = length(a);
    if (!tl || !tl.labels) return [];
    var marks = Object.keys(tl.labels).filter(function (key) { return key.indexOf('scene:step-') === 0; })
      .map(function (key) { return tl.labels[key]; })
      .filter(function (value) { return bounded(value) && value < total; }).sort(function (x, y) { return x - y; });
    marks = marks.filter(function (value, index) { return !index || marks[index - 1] !== value; });
    if (!marks.length || marks.length > 256) return [];
    marks.push(total); return marks;
  }
  // Camera changes stay inside the opaque scene frame and never change the timeline.
  function createInspect() {
    var c=window.HUASHU_CURRENT,T=window.THREE;
    if (!c || !T || !c.renderer || !c.renderer.domElement || !c.camera || !c.scene || !T.Vector3 || !T.Spherical) return null;
    var canvas=c.renderer.domElement,active=false,base=null,yaw=0,pitch=0,zoom=1,drag=null,originalTouch=canvas.style.touchAction;
    function notify(){post('inspect',{available:true,enabled:active});}
    function target(){var s=c.state||{};return new T.Vector3(+s.lx||0,+s.ly||0,+s.lz||0);}
    function render(){if(c.composer && typeof c.composer.render==='function')c.composer.render();else c.renderer.render(c.scene,c.camera);}
    function apply(){if(!active||!base)return;var sphere=new T.Spherical().setFromVector3(base.position.clone().sub(base.target));sphere.theta+=yaw;sphere.phi=Math.max(.12,Math.min(Math.PI-.12,sphere.phi+pitch));sphere.radius=Math.max(.01,sphere.radius*zoom);c.camera.position.copy(base.target).add(new T.Vector3().setFromSpherical(sphere));c.camera.lookAt(base.target);if(c.camera.isOrthographicCamera){c.camera.zoom=Math.max(.35,Math.min(3.5,base.zoom/zoom));c.camera.updateProjectionMatrix();}render();}
    function disable(){active=false;drag=null;canvas.style.touchAction=originalTouch;if(base){c.camera.position.copy(base.position);c.camera.quaternion.copy(base.quaternion);if(c.camera.isOrthographicCamera){c.camera.zoom=base.zoom;c.camera.updateProjectionMatrix();}render();}base=null;yaw=0;pitch=0;zoom=1;notify();}
    function enable(){if(!base)base={position:c.camera.position.clone(),quaternion:c.camera.quaternion.clone(),zoom:c.camera.zoom||1,target:target()};active=true;canvas.style.touchAction='none';notify();}
    function rotate(dx,dy){if(!active||!Number.isFinite(dx)||!Number.isFinite(dy))return;yaw=(yaw+Math.max(-.5,Math.min(.5,dx)))%(Math.PI*2);pitch=Math.max(-1.2,Math.min(1.2,pitch+Math.max(-.5,Math.min(.5,dy))));apply();}
    function zoomBy(f){if(!active)return;zoom=Math.max(.35,Math.min(3.5,zoom*f));apply();}
    function reset(){if(!active)return;yaw=0;pitch=0;zoom=1;apply();}
    canvas.addEventListener('pointerdown',function(e){if(!active)return;drag={x:e.clientX,y:e.clientY};canvas.setPointerCapture(e.pointerId);e.preventDefault();});
    canvas.addEventListener('pointermove',function(e){if(!active||!drag)return;var dx=e.clientX-drag.x,dy=e.clientY-drag.y;drag={x:e.clientX,y:e.clientY};rotate(dx*.008,dy*.006);e.preventDefault();});
    ['pointerup','pointercancel','lostpointercapture'].forEach(function(n){canvas.addEventListener(n,function(){drag=null;});});
    canvas.addEventListener('wheel',function(e){if(!active)return;zoomBy(e.deltaY>0?1.1:.9);e.preventDefault();},{passive:false});
    return {enable:enable,disable:disable,rotate:rotate,zoomBy:zoomBy,reset:reset,isActive:function(){return active;}};
  }
  // Only real property tweens count. OM.clock's accessor-only time proxy is
  // a redraw trigger, not visual movement; empty holds/callbacks never qualify.
  function motionRange(a) {
    var marks = stepTimes(a), start = marks.length ? marks[selectedStep] : 0;
    var end = marks.length ? marks[selectedStep + 1] : length(a), el = composition();
    var unknown = {start:start,boundaryEnd:end,motionEnd:null,timeSource:'unknown'};
    if (window.cmMotionAdapter || !el) return unknown;
    var id=el.getAttribute('data-composition-id').replace(/^article-/, '');
    var data=window.HUASHU_DATA&&window.HUASHU_DATA[id], step=data&&data.steps&&data.steps[selectedStep], authored=step&&step.motion_end;
    if (bounded(authored)&&authored>=start&&authored<=end) return {start:start,boundaryEnd:end,motionEnd:authored,timeSource:'authored'};
    var tl=timeline(), found=null, uncertain=false, unprovenEnd=null;
    var config = /^(duration|delay|ease|repeat|repeatDelay|yoyo|yoyoEase|paused|reversed|immediateRender|lazy|overwrite|id|data|callbackScope|startAt|runBackwards|stagger|keyframes|inherit|defaults|on[A-Z].*)$/;
    function visit(parentTl, offset, speed) {
      if (typeof parentTl.getChildren!=='function') {uncertain=true;return;}
      parentTl.getChildren(false,true,true).forEach(function(child) {
        var x=offset+child.startTime()/speed, scale=typeof child.timeScale==='function'?child.timeScale():1;
        var dur=typeof child.totalDuration==='function'?child.totalDuration():child.duration();
        if (!(scale>0&&Number.isFinite(dur))) {uncertain=true;return;}
        var last=x+dur/(speed*scale);
        if (last<start || x>=end) return;
        if (typeof child.getChildren==='function') {
          if (child.repeat&&child.repeat()!==0) {uncertain=true;return;}
          visit(child,x,speed*scale);return;
        }
        var vars=child.vars||{}, keys=Object.keys(vars).filter(function(k){return !config.test(k);});
        if (!keys.length) return;
        var targets=typeof child.targets==='function'?child.targets():[];
        if (!targets.length) {uncertain=true;return;}
        // Fixed OM.clock source: non-enumerable getter/setter t, no other user
        // fields. Ordinary CM3 progress/p/v tweens remain actual movement.
        if(keys.length===1&&keys[0]==='t'&&targets.every(function(o){var d=Object.getOwnPropertyDescriptor(o,'t');return d&&typeof d.get==='function'&&typeof d.set==='function'&&!d.enumerable&&Object.keys(o).every(function(k){return k==='_gsap';});}))return;
        // With explicit fromTo endpoints, a no-op camera/property tween is not
        // a reason to stretch progress. Unknown callback-driven timers stay unknown.
        var from=vars.startAt;
        if (from && keys.every(function(k){return Object.prototype.hasOwnProperty.call(from,k)&&from[k]===vars[k];})) return;
        // A plain .to does not reveal its initial value. Property presence is
        // not proof of change. Its maximum possible end can only be ignored
        // when a later, proven change already determines the same true end.
        var proven=from&&keys.every(function(k){return Object.prototype.hasOwnProperty.call(from,k)&&((typeof from[k]==='number'&&Number.isFinite(from[k])&&typeof vars[k]==='number'&&Number.isFinite(vars[k]))||(typeof from[k]==='string'&&typeof vars[k]==='string'));});
        if(!proven){unprovenEnd=Math.max(unprovenEnd===null?start:unprovenEnd,last);return;}
        if (keys.every(function(k){return /^(t|time|elapsed|tick|frame|count)$/.test(k);})) {uncertain=true;return;}
        if (last>end+0.0001) {uncertain=true;return;}
        if (last>=start) found=Math.max(found===null?start:found,Math.min(last,end));
      });
    }
    try {visit(tl,0,1);} catch (_) {return unknown;}
    return found===null||uncertain||(unprovenEnd!==null&&unprovenEnd>found+0.0001) ? unknown : {start:start,boundaryEnd:end,motionEnd:found,timeSource:'timeline'};
  }
  function stepState(a) {
    var r=motionRange(a), state=a.time();
    if (heldReason!=='none' && (r.motionEnd===null||!state||Math.abs(state.t-r.motionEnd)>0.0001)) heldReason='none';
    post('stepState',Object.assign({version:1,step:selectedStep},r,{held:heldReason!=='none',holdReason:heldReason}));
  }
  var enginePhases=['seek-start','timeline-wait','timeline-done','media-wait','media-done','fonts-wait','fonts-done','buildReady-wait','buildReady-done','images-wait','images-done','raf-wait','raf-done','seek-resolve','seek-reject'];
  function flushDiagnostics() {
    diagnosticTimer=null;
    var now=performance.now();if(now-diagnosticStart>=1000){diagnosticStart=now;diagnosticRate=0;}
    while(diagnosticQueue.length&&diagnosticRate<40){diagnosticRate++;parent.postMessage(diagnosticQueue.shift(),'*');}
    if(diagnosticQueue.length)diagnosticTimer=setTimeout(flushDiagnostics,Math.max(1,1001-(now-diagnosticStart)));
  }
  function diagnostic(ctx, phase, outcome, event) {
    try {
      if(diagnosticSent>=2000||!ctx)return;
      var at=event?event.at:performance.now(),elapsed=event?event.elapsed:at-ctx.start;
      var t=event?event.t:ctx.t;
      if(!bounded(t)||!Number.isFinite(at)||at<0||at>86400000||!Number.isFinite(elapsed)||elapsed<0||elapsed>86400000)return;
      diagnosticSent++;
      diagnosticQueue.push({cm:'diagnostic',nonce:nonce,version:1,seq:++diagnosticSeq,commandEpoch:ctx.epoch,seekId:event?event.seekId:ctx.seekId,phase:phase,at:at,elapsed:elapsed,step:ctx.step,t:t,outcome:outcome});
      if(!diagnosticTimer)flushDiagnostics();
    } catch(_) { /* never change playback for diagnostics */ }
  }
  addEventListener('cm:engine-profile',function(event){
    try{
      if(event.target!==window||!dispatchContext||dispatchContext.profiled||diagnosticSent>=2000)return;
      var d=event.detail,keys=d&&Object.keys(d);
      if(!d||!keys||keys.length!==5||!keys.every(function(k){return ['seekId','startedAt','settleMs','paintMs','sourceSha256'].indexOf(k)>=0;})||!Number.isInteger(d.seekId)||d.seekId<1||d.seekId>1000000000||!Number.isFinite(d.startedAt)||d.startedAt<0||d.startedAt>1e15||!Number.isFinite(d.settleMs)||d.settleMs<=0||d.settleMs>60000||d.paintMs!==5000||d.sourceSha256!=='9141fecc75dead2c4f6a1cefd8282144eaaecc5d3418ce6f567dbddb573693ab')return;
      var ctx=dispatchContext;ctx.profiled=true;ctx.seekId=d.seekId;
      diagnosticSent++;
      diagnosticQueue.push({cm:'runtimeProfile',nonce:nonce,version:1,commandEpoch:ctx.epoch,seekId:d.seekId,profile:'om-9141-observer-v1',sourceSha256:d.sourceSha256,startedAt:d.startedAt,settleMs:d.settleMs,paintMs:d.paintMs,mediaFree:!hasRealMedia()});
      if(!diagnosticTimer)flushDiagnostics();
    }catch(_){}
  });
  addEventListener('cm:engine-observation',function(event){
    try {
      if(event.target!==window)return;
      var d=event.detail,keys=d&&Object.keys(d);
      if(!d||!keys||keys.length!==6||!keys.every(function(k){return ['seekId','phase','at','elapsed','t','outcome'].indexOf(k)>=0;})||!Number.isInteger(d.seekId)||d.seekId<0||d.seekId>1000000000||enginePhases.indexOf(d.phase)<0||['wait','ok','error'].indexOf(d.outcome)<0)return;
      if(d.phase==='seek-start'&&dispatchContext&&seekContexts.size<2000){dispatchContext.seekId=d.seekId;seekContexts.set(d.seekId,dispatchContext);}
      var ctx=d.seekId===0?{epoch:0,step:0,seekId:0,start:d.at-d.elapsed,t:d.t}:seekContexts.get(d.seekId);
      diagnostic(ctx,d.phase,d.outcome,d);
      if(d.phase==='seek-resolve'||d.phase==='seek-reject')seekContexts.delete(d.seekId);
    }catch(_){}
  });
  function seekCommand(a,t,epoch,onSuccess) {
    var ctx={epoch:epoch,step:selectedStep,seekId:0,start:performance.now(),t:t};
    diagnostic(ctx,'command-dispatch','wait');
    var value;
    try{dispatchContext=ctx;value=a.seek(t);}catch(error){dispatchContext=null;diagnostic(ctx,'command-reject','error');if(epoch===commandEpoch)post('failure');return;}
    finally{dispatchContext=null;}
    Promise.resolve(value).then(function(){
      if(epoch!==commandEpoch){diagnostic(ctx,'command-stale','ok');return;}
      diagnostic(ctx,'command-resolve','ok');
      try{onSuccess();}catch(_){post('failure');}
    },function(){diagnostic(ctx,epoch===commandEpoch?'command-reject':'command-stale','error');if(epoch===commandEpoch)post('failure');});
  }
  function postTime(a) {
    var state=a.time();
    if(state&&bounded(state.t)&&state.t<=length(a)&&typeof state.playing==='boolean')post('time',state);
  }
  function playback(a,from,to,epoch,stepMode) {
    heldReason='none';var r=motionRange(a),tl=timeline();
    if(r.motionEnd===null||!tl||window.cmMotionAdapter){
      a.stop();
      if(tl&&!window.cmMotionAdapter)range=tl.tweenFromTo(from,to,{ease:'none',repeat:0,onComplete:function(){if(epoch===commandEpoch){postTime(a);if(inspect)inspect.enable();stepState(a);}}});
      else a.playRange(from,to);
      post('playing',{a:from,b:to});stepState(a);return;
    }
    var end=Math.min(r.motionEnd,to),begin=from>=end?r.start:from;
    a.stop();
    if(end===r.start){postTime(a);heldReason='natural';if(inspect)inspect.enable();stepState(a);return;}
    function complete(){
      if(epoch!==commandEpoch)return;
      postTime(a); // Actual rendered timeline endpoint, before inspection or a new loop.
      heldReason='natural';if(inspect)inspect.enable();stepState(a);
    }
    range=tl.tweenFromTo(begin,end,{ease:'none',repeat:0,onComplete:complete});
    post('playing',{a:begin,b:end});stepState(a);
  }
  function finishStep(a) {
    var r=motionRange(a);if(r.motionEnd===null)return;
    var epoch=++commandEpoch;heldReason='none';if(inspect)inspect.disable();a.stop();
    seekCommand(a,r.motionEnd,epoch,function(){
      a.stop();postTime(a);heldReason='finish';if(inspect)inspect.enable();post('seeked',{t:r.motionEnd});metadata(a);
    });
  }
  // A timeline is not permission to recolor an authored work. Only the work
  // declares these independent capabilities; host messages cannot enable them.
  function supportsAppearance(kind) {
    var declared = window.cmMotionCapabilities;
    return !window.cmMotionAdapter && !!timeline() && !!composition()
      && !!declared && typeof declared === 'object' && !Array.isArray(declared)
      && Object.prototype.hasOwnProperty.call(declared, kind) && declared[kind] === true;
  }
  function appearance(kind) {
    if (!supportsAppearance(kind)) return;
    var dark = theme === 'dark';
    var palette = dark ? ['#1c242c', '#232e37', '#e8eef2', '#8fa1ad', '#33414c']
      : ['#f7f5f0', '#fffdf8', '#2e2a26', '#6e655c', '#c9bfaf'];
    if (kind === 'theme') {
      document.documentElement.setAttribute('data-theme', theme);
      if (document.body) document.body.classList.toggle('light', !dark);
    }
    [document.documentElement, document.body].filter(Boolean).forEach(function (target) {
      if (kind === 'theme') {
        ['--paper', '--surface', '--ink', '--muted', '--line'].forEach(function (name, index) { target.style.setProperty(name, palette[index]); });
        target.style.setProperty('--board', palette[0]); target.style.setProperty('--panel', palette[1]);
      } else {
        target.style.setProperty('--accent', accents[accent][0]); target.style.setProperty('--accent-soft', accents[accent][1]);
      }
    });
  }
  function metadata(a) {
    var el = composition(), width = Number(el && el.getAttribute('data-width')), height = Number(el && el.getAttribute('data-height'));
    if (!(Number.isInteger(width) && Number.isInteger(height) && width > 0 && width <= 8192 && height > 0 && height <= 8192)) width = height = 0;
    var times = stepTimes(a), count = Math.max(0, times.length - 1);
    selectedStep = count ? Math.min(selectedStep, count - 1) : 0;
    post('metadata', { version: 1, duration: length(a), width: width, height: height, steps: count, step: selectedStep,
      stepStart: count ? times[selectedStep] : 0, stepEnd: count ? times[selectedStep + 1] : 0,
      canTheme: supportsAppearance('theme'), canAccent: supportsAppearance('accent'), theme: theme, accent: accent });
    stepState(a);
  }
  function valid(d) {
    if (!d || typeof d !== 'object' || Array.isArray(d) || d.nonce !== nonce) return false;
    var fields = { info: [], time: [], stop: [], suspend: [], finishStep: [], seek: ['t'], playRange: ['a', 'b'], step: ['index'], theme: ['theme'], accent: ['accent'], inspectRotate:['dx','dy'], inspectZoom:['factor'], inspectReset:[], viewport:['width','height'] };
    if (!Object.prototype.hasOwnProperty.call(fields, d.cm)) return false;
    var allowed = ['cm', 'nonce'].concat(fields[d.cm]), keys = Object.keys(d);
    if(d.cm==='viewport'&&Object.prototype.hasOwnProperty.call(d,'controlInsetBottom'))allowed.push('controlInsetBottom');
    if (!(keys.length === allowed.length && keys.every(function (k) { return allowed.indexOf(k) >= 0; }))) return false;
    if (d.cm === 'viewport') return ['width','height'].every(function(k){return typeof d[k]==='number'&&Number.isFinite(d[k])&&d[k]>0&&d[k]<=8192;})&&(!Object.prototype.hasOwnProperty.call(d,'controlInsetBottom')||(typeof d.controlInsetBottom==='number'&&Number.isFinite(d.controlInsetBottom)&&d.controlInsetBottom>=0&&d.controlInsetBottom<=512));
    if (d.cm === 'theme') return d.theme === 'light' || d.theme === 'dark';
    if (d.cm === 'accent') return Number.isInteger(d.accent) && d.accent >= 0 && d.accent <= 2;
    if (d.cm === 'step') return Number.isInteger(d.index) && d.index >= 0 && d.index < 256;
    if (d.cm === 'inspectRotate') return Number.isFinite(d.dx)&&Math.abs(d.dx)<=.5&&Number.isFinite(d.dy)&&Math.abs(d.dy)<=.5;
    if (d.cm === 'inspectZoom') return Number.isFinite(d.factor)&&d.factor>=.5&&d.factor<=2;
    return fields[d.cm].every(function (k) { return bounded(d[k]); });
  }
  addEventListener('message', function (event) {
    if (event.source !== parent || !valid(event.data)) return;
    var now = performance.now();
    if (now - rateStart >= 1000) { rateStart = now; rateCount = 0; }
    if (++rateCount > 60) return;
    var d = event.data, a = adapter();
    if (!ready || !a) { if(d.cm==='viewport')pendingViewport=d; return; }
    try {
      var total = length(a);
      if (!total) throw new Error('duration');
      var epoch = commandEpoch;
      if (['stop', 'suspend', 'seek', 'playRange', 'step'].indexOf(d.cm) >= 0) epoch = ++commandEpoch;
      if(d.cm==='viewport'){ if(window.cmViewportAdapter&&typeof window.cmViewportAdapter.resize==='function'&&window.cmViewportAdapter.resize(d.width,d.height,d.controlInsetBottom))metadata(a); }
      else if (d.cm === 'info') { post('info', { duration: total }); metadata(a); post('inspect',{available:!!inspect,enabled:!!inspect&&inspect.isActive()}); }
      else if (d.cm === 'inspectRotate') { if(inspect)inspect.rotate(d.dx,d.dy); }
      else if (d.cm === 'inspectZoom') { if(inspect)inspect.zoomBy(d.factor); }
      else if (d.cm === 'inspectReset') { if(inspect)inspect.reset(); }
      else if (d.cm === 'finishStep') { finishStep(a); }
      else if (d.cm === 'stop' || d.cm === 'suspend') { a.stop();post('stopped');var paused=a.time();if(paused&&bounded(paused.t))post('time',paused);metadata(a); }
      else if (d.cm === 'time') {
        var state = a.time();
        if (state && bounded(state.t) && state.t <= total && typeof state.playing === 'boolean') post('time', state);
      } else if (d.cm === 'seek' && d.t <= total) {
        heldReason='none';if(inspect)inspect.disable();a.stop();
        seekCommand(a,d.t,epoch,function(){
          var times=stepTimes(a);
          if(times.length&&!(selectedStep<times.length-1&&d.t>=times[selectedStep]&&d.t<=times[selectedStep+1])){
            selectedStep=0;for(var i=0;i<times.length-1;i++)if(d.t>=times[i])selectedStep=i;
          }
          post('seeked',{t:d.t});metadata(a);
        });
      } else if (d.cm === 'playRange' && d.a < d.b && d.b <= total) {
        if(inspect)inspect.disable();playback(a,d.a,d.b,epoch);
      } else if (d.cm === 'step') {
        var marks=stepTimes(a);if(d.index>=marks.length-1)return;
        selectedStep=d.index;heldReason='none';if(inspect)inspect.disable();a.stop();
        metadata(a); // Selection is immediate; this is not a seek success receipt.
        seekCommand(a,marks[d.index],epoch,function(){
          post('seeked',{t:marks[d.index]});metadata(a);playback(a,marks[d.index],marks[d.index+1],epoch,true);
        });
      } else if (d.cm === 'theme' || d.cm === 'accent') {
        if (!supportsAppearance(d.cm)) return;
        if (d.cm === 'theme') theme = d.theme; else accent = d.accent;
        appearance(d.cm); metadata(a);
      }
    } catch (_) { post('failure'); }
  });
  var tap=null;
  function interactive(target){return !target||!target.closest||!!target.closest('button,a,input,select,textarea,label,summary,[role="button"],[role="slider"],[contenteditable],[data-cm-control]');}
  addEventListener('pointerdown',function(e){
    if(!e.isPrimary||e.button!==0||interactive(e.target)){tap=null;return;}
    var a=adapter(),state=a&&a.time();
    tap=state&&state.playing?{id:e.pointerId,x:e.clientX,y:e.clientY,at:performance.now(),epoch:commandEpoch}:null;
  },true);
  addEventListener('pointermove',function(e){if(tap&&(e.pointerId!==tap.id||Math.hypot(e.clientX-tap.x,e.clientY-tap.y)>6))tap=null;},true);
  addEventListener('pointercancel',function(){tap=null;},true);
  addEventListener('pointerup',function(e){
    var saved=tap;tap=null;
    var selection=typeof window.getSelection==='function'?window.getSelection():null;
    if(selection&&!selection.isCollapsed&&String(selection).length)return;if(!saved||saved.id!==e.pointerId||saved.epoch!==commandEpoch||!e.isPrimary||interactive(e.target)||performance.now()-saved.at>500||Math.hypot(e.clientX-saved.x,e.clientY-saved.y)>6)return;
    try{var a=adapter(),state=a&&a.time();if(state&&state.playing)finishStep(a);}catch(_){post('failure');}
  },true);
  var started = performance.now();
  (function waitForRuntime() {
    try {
      var a = adapter(), total = a && length(a);
      if (total) { ready = true; a.stop(); inspect=createInspect(); if(pendingViewport&&window.cmViewportAdapter&&typeof window.cmViewportAdapter.resize==='function'){window.cmViewportAdapter.resize(pendingViewport.width,pendingViewport.height,pendingViewport.controlInsetBottom);pendingViewport=null;} post('ready', { duration: total }); metadata(a); post('inspect',{available:!!inspect,enabled:false}); return; }
    } catch (_) { post('failure'); return; }
    if (performance.now() - started > 10000) { post('failure'); return; }
    setTimeout(waitForRuntime, 100);
  })();
  addEventListener('resize', function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () { try { var a = adapter(); if (ready && a) metadata(a); } catch (_) { post('failure'); } }, 80);
  });
  addEventListener('pagehide', function () { ++commandEpoch; clearTimeout(resizeTimer); try { if(inspect)inspect.disable();var a = adapter(); if (a) a.stop(); } catch (_) {} });
})();
