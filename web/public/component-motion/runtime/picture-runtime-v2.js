/* j28-standard-v1: commands-only scene adapter; no product controls or text. */
(function () {
  'use strict';
  const nonce = new URLSearchParams(location.hash.slice(1)).get('cmNonce');
  if (parent === window || !/^[a-f0-9]{32}$/.test(nonce || '')) return;
  const scene = window.cmJ28Scene, config = window.cmJ28Config;
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const bounded = value => finite(value) && value >= 0 && value <= 86400;
  const post = (cm, fields = {}) => parent.postMessage({ cm, nonce, ...fields }, '*');
  let steps, caps, duration;
  try {
    if (!scene || !['prepareFrame', 'resize'].every(key => typeof scene[key] === 'function')) throw Error('scene');
    if (!config || !Array.isArray(config.steps) || !config.steps.length || config.steps.length > 256) throw Error('steps');
    steps = config.steps;
    steps.forEach((step, index) => {
      if (!step || !bounded(step.start) || !bounded(step.boundaryEnd) || step.start >= step.boundaryEnd ||
          (index === 0 ? step.start !== 0 : step.start !== steps[index - 1].boundaryEnd) ||
          !['authored', 'timeline', 'unknown'].includes(step.timeSource) ||
          (step.timeSource === 'unknown' ? step.motionEnd !== null : !bounded(step.motionEnd) || step.motionEnd < step.start || step.motionEnd > step.boundaryEnd)) throw Error('range');
    });
    duration = steps[steps.length - 1].boundaryEnd;
    caps = Object.fromEntries(['inspect', 'theme', 'accent'].map(key => [key, config.capabilities?.[key] === true]));
    if (caps.inspect && !['rotate', 'zoom', 'reset'].every(key => typeof scene[key] === 'function')) throw Error('inspect');
    if (caps.theme && typeof scene.setTheme !== 'function') throw Error('theme');
    if (caps.accent && typeof scene.setAccent !== 'function') throw Error('accent');
  } catch (_) { post('failure'); return; }
  let stepIndex = 0, time = 0, playing = false, held = 'none', inspection = false;
  let frame = null, epoch = 0, theme = 'light', accent = 0, width = config.width || 1120, height = config.height || 720;
  let rateStart = 0, rateCount = 0, drag = null;
  const current = () => steps[stepIndex];
  const endpoint = () => current().motionEnd === null ? current().boundaryEnd : current().motionEnd;
  function state() {
    scene.setPlaybackState?.({held:held !== 'none', playing, step:stepIndex});
    const step = current();
    post('stepState', { version: 1, step: stepIndex, start: step.start, boundaryEnd: step.boundaryEnd,
      motionEnd: step.motionEnd, timeSource: step.timeSource, held: held !== 'none', holdReason: held });
  }
  function metadata() {
    post('metadata', { version: 1, duration, width, height, steps: steps.length, step: stepIndex,
      stepStart: current().start, stepEnd: current().boundaryEnd, canTheme: caps.theme, canAccent: caps.accent, theme, accent });
    state();
  }
  const reportTime = () => post('time', { t: time, playing });
  function inspect(enabled) {
    inspection = caps.inspect && enabled;
    post('inspect', { available: caps.inspect, enabled: inspection });
  }
  function stop() { ++epoch; playing = false; if (frame !== null) cancelAnimationFrame(frame); frame = null; }
  function prepare(value) {
    time = value;
    // 同步精确帧接口；异步资源必须在挂载runtime前准备好。
    const result = scene.prepareFrame(value - current().start, stepIndex);
    if (result && typeof result.then === 'function') throw Error('async-frame');
  }
  function restore() { if (caps.inspect) scene.reset(); inspect(false); held = 'none'; scene.setPlaybackState?.({held:false, playing:false, step:stepIndex}); }
  function complete(reason) {
    playing = false; frame = null;
    // unknown只展示边界，不能冒称可靠末态/百分百。
    held = current().motionEnd === null || Math.abs(time - current().motionEnd) > .0001 ? 'none' : reason;
    reportTime(); inspect(held !== 'none'); state();
  }
  function play(from, to) {
    stop(); restore();
    const start = current().start, end = Math.min(to, endpoint());
    const begin = from >= end ? start : Math.max(start, from);
    prepare(begin);
    post('playing', { a: begin, b: end });
    if (end === start) { complete('natural'); return; }
    playing = true; state();
    const command = epoch, began = performance.now(); let lastReport = began;
    function tick(now) {
      if (command !== epoch) return;
      try {
        prepare(Math.min(end, begin + Math.max(0, now - began) / 1000));
        if (time >= end) { complete('natural'); return; }
        if (now - lastReport >= 100) { reportTime(); lastReport = now; }
        frame = requestAnimationFrame(tick);
      } catch (_) { stop(); post('failure'); }
    }
    frame = requestAnimationFrame(tick);
  }
  const fields = { info: [], time: [], stop: [], suspend: [], finishStep: [], seek: ['t'], playRange: ['a', 'b'],
    step: ['index'], theme: ['theme'], accent: ['accent'], inspectRotate: ['dx', 'dy'], inspectZoom: ['factor'], inspectReset: [], viewport: ['width', 'height'] };
  function valid(data) {
    if (!data || typeof data !== 'object' || Array.isArray(data) || data.nonce !== nonce || !Object.hasOwn(fields, data.cm)) return false;
    const allowed = ['cm', 'nonce', ...fields[data.cm]];
    if (data.cm === 'viewport' && Object.hasOwn(data, 'controlInsetBottom')) allowed.push('controlInsetBottom');
    if (Object.keys(data).length !== allowed.length || !Object.keys(data).every(key => allowed.includes(key))) return false;
    if (data.cm === 'step') return Number.isInteger(data.index) && data.index >= 0 && data.index < steps.length;
    if (data.cm === 'theme') return ['light', 'dark'].includes(data.theme);
    if (data.cm === 'accent') return Number.isInteger(data.accent) && data.accent >= 0 && data.accent <= 2;
    if (data.cm === 'inspectRotate') return finite(data.dx) && Math.abs(data.dx) <= .5 && finite(data.dy) && Math.abs(data.dy) <= .5;
    if (data.cm === 'inspectZoom') return finite(data.factor) && data.factor >= .5 && data.factor <= 2;
    if (data.cm === 'viewport') return ['width', 'height'].every(key => finite(data[key]) && data[key] > 0 && data[key] <= 8192) &&
      (!Object.hasOwn(data, 'controlInsetBottom') || finite(data.controlInsetBottom) && data.controlInsetBottom >= 0 && data.controlInsetBottom <= 512);
    return fields[data.cm].every(key => bounded(data[key]));
  }
  addEventListener('message', event => {
    if (event.source !== parent || !valid(event.data)) return;
    const now = performance.now();
    if (now - rateStart >= 1000) { rateStart = now; rateCount = 0; }
    if (++rateCount > 60) return;
    const data = event.data;
    try {
      if (data.cm === 'info') { post('info', { duration }); metadata(); inspect(inspection); }
      else if (data.cm === 'time') reportTime();
      else if (data.cm === 'stop' || data.cm === 'suspend') { stop(); post('stopped'); reportTime(); state(); }
      else if (data.cm === 'step') { stop(); restore(); stepIndex = data.index; prepare(current().start); metadata(); post('seeked', { t: time }); play(time, endpoint()); }
      else if (data.cm === 'seek' && data.t <= duration) {
        stop(); restore();
        if (!(data.t >= current().start && data.t <= current().boundaryEnd)) {
          stepIndex = Math.max(0, steps.findIndex((step, index) => data.t >= step.start && (data.t < step.boundaryEnd || index === steps.length - 1)));
        }
        prepare(data.t); post('seeked', { t: time }); metadata();
      } else if (data.cm === 'playRange' && data.a >= current().start && data.a < data.b && data.b <= current().boundaryEnd) play(data.a, data.b);
      else if (data.cm === 'finishStep' && current().motionEnd !== null) {
        stop(); restore(); prepare(current().motionEnd); complete('finish'); post('seeked', { t: time });
      } else if (data.cm === 'viewport') {
        width = Math.round(data.width); height = Math.round(data.height);
        scene.resize(data.width, data.height); metadata();
      } else if (data.cm === 'inspectRotate' && inspection) { scene.rotate(data.dx, data.dy); prepare(time); }
      else if (data.cm === 'inspectZoom' && inspection) { scene.zoom(data.factor); prepare(time); }
      else if (data.cm === 'inspectReset' && inspection) { scene.reset(); prepare(time); }
      else if (data.cm === 'theme' && caps.theme) { scene.setTheme(data.theme); theme = data.theme; metadata(); }
      else if (data.cm === 'accent' && caps.accent) { scene.setAccent(data.accent); accent = data.accent; metadata(); }
    } catch (_) { stop(); post('failure'); }
  });
  // 手势仅末态可用，不驱动时间或自动旋转。
  addEventListener('pointerdown', event => {
    if (!inspection || event.isPrimary === false || event.button !== 0) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
    event.target?.setPointerCapture?.(event.pointerId);
  });
  addEventListener('pointermove', event => {
    if (!inspection || !drag || drag.id !== event.pointerId) return;
    scene.rotate(Math.max(-.5, Math.min(.5, (event.clientX - drag.x) * .008)), Math.max(-.5, Math.min(.5, (event.clientY - drag.y) * .006)));
    prepare(time); drag.x = event.clientX; drag.y = event.clientY; event.preventDefault();
  });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(name => addEventListener(name, () => { drag = null; }));
  addEventListener('wheel', event => { if (inspection) { scene.zoom(event.deltaY > 0 ? 1.1 : .9); prepare(time); event.preventDefault(); } }, { passive: false });
  addEventListener('pagehide', stop);
  try {
    if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1 || width > 8192 || height > 8192) throw Error('size');
    scene.resize(width, height); prepare(0); post('ready', { duration }); metadata(); inspect(false);
  } catch (_) { stop(); post('failure'); }
})();
