/* MIT — 2026 biliup contributors. postMessage bridge between portable/player.html and a
 * scene page, for contexts where the parent cannot touch the iframe Window at all
 * (file:// pages are opaque origins, so cross-frame named access throws SecurityError).
 * No dependencies; loaded by articles/<id>/index.html after om-engine.js.
 * All messages carry a `cm` namespace field so unrelated postMessage traffic is ignored.
 * Commands (from parent): {cm:'info'} | {cm:'seek',t,seq?} | {cm:'playRange',a,b} | {cm:'stop'} | {cm:'time'}
 * Replies (to parent):    {cm:'ready'|'info',…} | {cm:'seeked',t,seq?} | {cm:'playing',a,b} | {cm:'stopped'} | {cm:'time',t,playing}
 */
(function () {
  'use strict';
  if (window.parent === window) return; // 直开场景页：没有父页，无需桥
  var compId = null, playing = null;

  function comp() {
    if (!compId) {
      var el = document.getElementById('composition');
      compId = el && el.getAttribute('data-composition-id');
    }
    return compId;
  }
  function tl() {
    var id = comp();
    return (id && window.__timelines && window.__timelines[id]) || null;
  }
  function info(kind) {
    var t = tl(), labels = [], duration = t ? t.duration() : 0;
    if (t) {
      var raw = Object.keys(t.labels).filter(function (k) { return k.indexOf('scene:step-') === 0; });
      raw.sort(function (a, b) { return t.labels[a] - t.labels[b]; });
      labels = raw.map(function (k) { return t.labels[k]; });
    }
    var width = 0, height = 0;
    try {
      var eng = window.__omEngine, i = eng && eng.info && eng.info();
      if (i && i.width && i.height) { width = i.width; height = i.height; }
    } catch (e) {}
    if (!width || !height) {
      var el = document.getElementById('composition');
      if (el) { width = +el.getAttribute('data-width') || 0; height = +el.getAttribute('data-height') || 0; }
    }
    var artId = String(comp() || '').replace(/^article-/, '');
    var data = window.HUASHU_DATA && window.HUASHU_DATA[artId];
    return {
      cm: kind, id: comp(), width: width, height: height,
      labels: labels, duration: duration, steps: labels.length,
      title: (data && data.title) || '', question: (data && data.question) || ''
    };
  }
  function post(msg) { try { window.parent.postMessage(msg, '*'); } catch (e) {} }
  function whenReady(fn) {
    if (window.__omReady) return fn();
    var n = 0;
    (function poll() {
      if (window.__omReady) return fn();
      if (window.__omBootFailed || ++n > 300) return; // 启动失败或 30s 超时：不应答，让父页走自己的超时
      setTimeout(poll, 100);
    })();
  }

  window.addEventListener('message', function (e) {
    if (e.source !== window.parent) return;
    var d = e.data;
    if (!d || typeof d.cm !== 'string') return;
    if (d.cm === 'info') {
      whenReady(function () { post(info('info')); });
    } else if (d.cm === 'seek') {
      whenReady(function () {
        var t = tl(); if (!t) return;
        var done = function () {
          var m = { cm: 'seeked', t: d.t };
          if (d.seq != null) m.seq = d.seq;
          post(m);
        };
        var eng = window.__omEngine;
        if (eng && eng.seek) Promise.resolve(eng.seek(d.t)).then(done, done);
        else { t.pause(); t.seek(d.t, false); done(); }
      });
    } else if (d.cm === 'playRange') {
      whenReady(function () {
        var t = tl(); if (!t) return;
        if (playing) { playing.kill(); playing = null; }
        playing = t.tweenFromTo(d.a, d.b, { ease: 'none', repeat: -1 });
        post({ cm: 'playing', a: d.a, b: d.b });
      });
    } else if (d.cm === 'stop') {
      if (playing) { playing.kill(); playing = null; }
      post({ cm: 'stopped' });
    } else if (d.cm === 'time') { // 只读观测：QA 验证自动循环/翻页用
      var t = tl();
      post({ cm: 'time', t: t ? t.time() : null, playing: !!(playing && !playing.paused()) });
    }
  });

  // 就绪后主动上报，父页无需先开口
  whenReady(function () { post(info('ready')); });
})();
