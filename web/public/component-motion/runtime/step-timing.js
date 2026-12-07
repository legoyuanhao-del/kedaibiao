/* Playback metadata only: never seek, render, or change an authored timeline. */
(function (root) {
  'use strict';
  var config = /^(duration|delay|ease|repeat|repeatDelay|yoyo|yoyoEase|paused|reversed|immediateRender|lazy|overwrite|id|data|callbackScope|startAt|runBackwards|stagger|keyframes|inherit|defaults|parent|on[A-Z].*)$/;
  var visual = /^(opacity|autoAlpha|x|y|z|xPercent|yPercent|rotation|rotationX|rotationY|rotationZ|scale|scaleX|scaleY|scaleZ|strokeDashoffset|strokeWidth|fill|stroke|color|backgroundColor|attr|css|transformOrigin|svgOrigin)$/;
  function range(timeline, start, boundaryEnd) {
    var found = start, unproven = start, uncertain = false;
    function visit(parent, offset, speed) {
      if (typeof parent.getChildren !== 'function') { uncertain = true; return; }
      parent.getChildren(false, true, true).forEach(function (child) {
        var scale = child.timeScale(), duration = child.totalDuration();
        if (!(scale > 0 && Number.isFinite(duration))) { uncertain = true; return; }
        var at = offset + child.startTime() / speed, end = at + duration / (speed * scale);
        if (end < start || at >= boundaryEnd) return;
        if (typeof child.getChildren === 'function') {
          if (child.repeat()) { uncertain = true; return; }
          visit(child, at, speed * scale); return;
        }
        var vars = child.vars || {}, keys = Object.keys(vars).filter(function (key) { return !config.test(key); });
        if (!keys.length) {
          if (typeof vars.onComplete === 'function' || typeof vars.onUpdate === 'function' || typeof vars.onStart === 'function') unproven = Math.max(unproven, end);
          return; // empty reading hold is safe; callback-driven changes need evidence
        }
        var targets = child.targets();
        if (keys.length === 1 && keys[0] === 't' && targets.every(function (target) {
          var d = Object.getOwnPropertyDescriptor(target, 't');
          return d && d.get && d.set && !d.enumerable && Object.keys(target).every(function (key) { return key === '_gsap'; });
        })) return; // OM.clock redraw is not presentation
        var from = vars.startAt;
        if (from && keys.every(function (key) { return Object.prototype.hasOwnProperty.call(from, key) && from[key] === vars[key]; })) return;
        // Native DOM visual tweens include captions/labels as well as the diagram.
        // Arbitrary onUpdate proxies cannot prove a visual end by their name alone.
        var dom = targets.length && targets.every(function (target) { return target && target.nodeType === 1; }) && keys.every(function (key) { return visual.test(key); });
        var explicit = from && keys.every(function (key) { return Object.prototype.hasOwnProperty.call(from, key) && typeof from[key] === 'number' && Number.isFinite(from[key]) && typeof vars[key] === 'number' && Number.isFinite(vars[key]); });
        if (keys.every(function (key) { return /^(t|time|elapsed|tick|frame|count)$/.test(key); })) explicit = false;
        if (!dom && !explicit) { unproven = Math.max(unproven, end); return; }
        if (end > boundaryEnd + .0001) { uncertain = true; return; }
        found = Math.max(found, end);
      });
    }
    try { visit(timeline, 0, 1); } catch (_) { uncertain = true; }
    return { start: start, boundaryEnd: boundaryEnd, motionEnd: uncertain || unproven > found + .0001 ? null : found };
  }
  root.CMStepTiming = { range: range };
})(typeof window === 'undefined' ? globalThis : window);
