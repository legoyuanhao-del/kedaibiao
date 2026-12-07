/* SPDX-License-Identifier: MIT
 * cm-components.js — shared plug-in components for biliup component-motion scenes.
 * Copyright (c) 2026 biliup contributors.
 *
 * Plain script, no dependencies (effect helpers only talk to the caller's GSAP
 * timeline object; GSAP itself is never imported here). Everything follows the
 * scene runtime contract from .claude/skills/component-motion/SKILL.md §3:
 *   - initial (parked) state is written into the markup itself — cold load,
 *     engine seek 0 and backward seek 0 render byte-identical frames;
 *   - colors come from CSS variables only (--paper/--ink/--muted/--line/
 *     --accent/--surface, plus semantic chip vars with fallbacks);
 *   - dual-layout coordinates are passed in by the caller (presets for the
 *     standard landscape 1120×720 / portrait 720×1120 grids are provided);
 *   - every group carries a stable id and data-om-id;
 *   - effect helpers register tweens onto the caller's paused timeline and
 *     never self-drive (no rAF, no timers, no repeat:-1).
 *
 * Usage:
 *   CM.installStyle(svg);                       // once per scene, injects component classes
 *   CM.header(svg, {data, layout});             // two-line title block
 *   CM.stepHead(svg, {n:1, total:5, title, caption, layout, visible:true});
 *   CM.note(svg, {id:'note-1', lines, chips, layout, visible:true});
 *   CM.cornerMark(svg, {layout});
 *   CM.legend(svg, {id:'legend', items, coords, visible:false});
 *   CM.fx.drawOn(tl, '#x-path', {at:0.3});
 *   CM.fx.springIn(tl, '#x-box', {at:1.2});
 *   CM.fx.staggerIn(tl, ['#x-a','#x-b'], {at:1.6, gap:0.15});
 *   CM.fx.accentPulse(tl, '#x-dot', {at:2.4});
 *   CM.fx.headerSwap(tl, ['#p-hd-1','#p-note-1'], ['#p-hd-2','#p-note-2'], 5.05);
 */
(function (w) {
  const CM = (w.CM = w.CM || {});
  const NS = 'http://www.w3.org/2000/svg';

  /* ---------- tiny DOM helpers ---------- */
  function el(name, attrs, text) {
    const e = document.createElementNS(NS, name);
    if (attrs) for (const k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (text != null) e.textContent = text;
    return e;
  }
  function group(container, prefix, key, visible) {
    const g = el('g', { id: prefix + '-' + key, 'data-om-id': prefix + ':' + key, class: 'cmc' });
    if (visible === false) g.setAttribute('opacity', '0'); // parked state in markup
    container.appendChild(g);
    return g;
  }
  function text(parent, s, x, y, size, attrs) {
    const t = el('text', Object.assign({ x, y, 'text-anchor': 'middle', 'font-size': size }, attrs || {}), s);
    parent.appendChild(t);
    return t;
  }
  function resolve(target) {
    return typeof target === 'string' ? document.querySelector(target) : target;
  }

  /* ---------- text utilities ---------- */
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // width estimate: ASCII ~0.56em, everything else (CJK) 1em — same heuristic the scenes use
  const estW = (str, size) => { let wd = 0; for (const ch of String(str)) wd += /[\x20-\x7e]/.test(ch) ? size * 0.56 : size; return wd; };
  // shrink through `sizes`; if still too wide, ellipsize but always keep `suffix` (《…》· 作者名 contract)
  function fit(str, maxW, sizes, suffix) {
    suffix = suffix || '';
    for (const z of sizes) if (estW(str, z) <= maxW) return { t: str, size: z };
    const z = sizes[sizes.length - 1];
    let t = String(str);
    while (t.length > 1 && estW(t + '…' + suffix, z) > maxW) t = t.slice(0, -1);
    return { t: t + '…' + suffix, size: z };
  }
  // display-time strip of the internal "NNN · " numbering prefix (never shown on screen)
  const stripNum = (title) => String(title || '').replace(/^\s*\d+\s*·\s*/, '');
  CM.text = { esc, estW, fit, stripNum };

  /* ---------- component classes (CSS variables only, with fallbacks) ---------- */
  CM.installStyle = function (svgRoot) {
    const doc = svgRoot.ownerDocument;
    if (doc.getElementById('cm-components-style')) return;
    const st = el('style', { id: 'cm-components-style' });
    st.textContent =
      '.cmc text{font-family:"Noto Sans SC",sans-serif}' +
      '.cmc-num{font-family:"Inter","Noto Sans SC",sans-serif}' +
      '.cmc-ink{fill:var(--ink,#EEF2F9)}' +
      '.cmc-muted{fill:var(--muted,#93A1B8)}' +
      '.cmc-paper-f{fill:var(--paper,#0F1724)}' +
      '.cmc-accent-f{fill:var(--accent,#DE5F2A)}' +
      '.cmc-accent-fill{fill:var(--accent,#DE5F2A)}' +
      '.cmc-surface{fill:var(--surface,#1B2637)}' +
      '.cmc-line{stroke:var(--line,#35435C)}';
    svgRoot.appendChild(st);
  };

  /* semantic chip colors: caller-themeable via --cm-chip-* (fall back to scene vars) */
  const CHIP_KINDS = {
    adjacent: { label: '相邻原文', color: 'var(--cm-chip-adjacent,var(--blue,#7FB3E8))' },
    quote: { label: '视频引述', color: 'var(--cm-chip-quote,var(--gold,#F0C26B))' },
    opinion: { label: '作者观点', color: 'var(--cm-chip-opinion,var(--pink,#EDA9BD))' },
  };
  CM.chipKinds = CHIP_KINDS;

  /* ---------- layout coordinate presets (contract §3 grids; callers may override) ---------- */
  CM.presets = {
    header: {
      landscape: { x: 16, anchor: 'start', maxW: 220, l1Y: 36, l1Sizes: [12, 11, 10], l2Y: 88, l2Sizes: [24, 22, 20] },
      portrait: { x: 360, anchor: 'middle', maxW: 680, l1Y: 40, l1Sizes: [18, 17, 16, 15, 14], l2Y: 78, l2Sizes: [27, 26, 24, 22] },
    },
    stepHead: {
      landscape: { badgeX: 42, badgeY: 150, r: 21, ofDx: 34, numDy: 7, anchor: 'start', titleX: 16, titleY: [196, 226], titleSize: 19, capY: [268, 292], capSize: 13 },
      portrait: { badgeX: 86, badgeY: 138, r: 20, ofDx: 36, numDy: 7, anchor: 'middle', titleX: 360, titleY: [184], titleSize: 26, capY: [212], capSize: 16 },
    },
    note: {
      landscape: { x: 894, y: 64, anchor: 'start', size: 14, lh: 22 },
      portrait: { x: 360, y: 1046, anchor: 'middle', size: 15, lh: 22 },
    },
    cornerMark: {
      landscape: { x: 1104, y: 700, anchor: 'end', size: 11 },
      portrait: { x: 360, y: 1104, anchor: 'middle', size: 11 },
    },
    legend: {
      landscape: { x: 300, y: 690, anchor: 'start', size: 12, sampleW: 36, gap: 18 },
      portrait: { x: 60, y: 1010, anchor: 'start', size: 13, sampleW: 40, gap: 20 },
    },
  };
  function coordsFor(component, opts) {
    const lay = opts.layout || (opts.land ? 'landscape' : 'portrait');
    return Object.assign({}, CM.presets[component][lay] || CM.presets[component].portrait, opts.coords || {});
  }

  /* ---------- 1. two-line header: L1 《video_title》· creator, L2 segment title ---------- */
  CM.header = function (container, opts) {
    const c = coordsFor('header', opts), prefix = opts.prefix || 'cm', data = opts.data || {};
    const g = group(container, prefix, opts.id || 'header');
    const vtitle = String(data.video_title || ''), creator = String(data.creator_name || '');
    const l1 = fit('《' + vtitle + '》· ' + creator, c.maxW, c.l1Sizes, '》· ' + creator);
    text(g, l1.t, c.x, c.l1Y, l1.size, { class: 'cmc-muted', 'text-anchor': c.anchor });
    const l2 = fit(stripNum(data.title), c.maxW, c.l2Sizes);
    text(g, l2.t, c.x, c.l2Y, l2.size, { class: 'cmc-ink', 'font-weight': '800', 'text-anchor': c.anchor });
    return g;
  };

  /* ---------- 2. step badge + step title block (n/N badge, title lines, caption lines) ---------- */
  CM.stepHead = function (container, opts) {
    const c = coordsFor('stepHead', opts), prefix = opts.prefix || 'cm';
    const n = opts.n, total = opts.total;
    const visible = opts.visible != null ? opts.visible : n === 1;
    const g = group(container, prefix, opts.id || 'hd-' + n, visible);
    g.appendChild(el('circle', { cx: c.badgeX, cy: c.badgeY, r: c.r, class: opts.badgeClass || 'cmc-accent-fill' }));
    text(g, String(n), c.badgeX, c.badgeY + c.numDy, c.r, { class: 'cmc-paper-f', 'font-weight': '800' });
    text(g, '/ ' + total, c.badgeX + c.ofDx, c.badgeY + 6, Math.round(c.r * 0.75), { class: 'cmc-muted', 'text-anchor': 'start' });
    const titles = [].concat(opts.title || []), caps = [].concat(opts.caption || []);
    titles.forEach((ln, k) => text(g, ln, c.titleX, c.titleY[Math.min(k, c.titleY.length - 1)], c.titleSize, { class: 'cmc-ink', 'font-weight': '800', 'text-anchor': c.anchor }));
    caps.forEach((ln, k) => text(g, ln, c.titleX, c.capY[Math.min(k, c.capY.length - 1)], c.capSize, { class: 'cmc-muted', 'text-anchor': c.anchor }));
    return g;
  };

  /* ---------- 3. source note block with 相邻原文/视频引述/作者观点 chips ---------- */
  CM.note = function (container, opts) {
    const c = coordsFor('note', opts), prefix = opts.prefix || 'cm';
    const chipH = c.chipH || 20, chipGap = c.chipGap || 8, chipSize = c.chipSize || 11;
    const g = group(container, prefix, opts.id || 'note', opts.visible);
    const chips = (opts.chips || []).map((ch) => ({ kind: CHIP_KINDS[ch.kind] || CHIP_KINDS.adjacent, text: ch.text || (CHIP_KINDS[ch.kind] || CHIP_KINDS.adjacent).label }));
    let lineY = c.y;
    if (chips.length) {
      const widths = chips.map((ch) => estW(ch.text, chipSize) + 18);
      const rowW = widths.reduce((a, b) => a + b, 0) + chipGap * (chips.length - 1);
      let cx = c.anchor === 'middle' ? c.x - rowW / 2 : c.anchor === 'end' ? c.x - rowW : c.x;
      chips.forEach((ch, i) => {
        g.appendChild(el('rect', { x: cx, y: c.y, width: widths[i], height: chipH, rx: chipH / 2, fill: 'none', style: 'stroke:' + ch.kind.color, 'stroke-width': 1.4 }));
        text(g, ch.text, cx + widths[i] / 2, c.y + chipH / 2 + chipSize * 0.36, chipSize, { style: 'fill:' + ch.kind.color, 'font-weight': '700' });
        cx += widths[i] + chipGap;
      });
      lineY = c.y + chipH + 18;
    }
    [].concat(opts.lines || []).forEach((ln, k) => {
      text(g, ln, c.x, lineY + k * (c.lh || 0), c.size, { class: 'cmc-muted', 'text-anchor': c.anchor });
    });
    return g;
  };

  /* ---------- 4. corner attribution ---------- */
  CM.cornerMark = function (container, opts) {
    const c = coordsFor('cornerMark', opts), prefix = opts.prefix || 'cm';
    const g = group(container, prefix, opts.id || 'cornermark');
    text(g, opts.text || '由 huashu-motion 技能协助生成动画', c.x, c.y, c.size, { class: 'cmc-muted', 'text-anchor': c.anchor });
    return g;
  };

  /* ---------- 5. legend bar: evidence layers (solid / dash / dot line samples + labels) ---------- */
  const LEGEND_DASH = { solid: null, dash: '7 6', dot: '1.5 6' };
  CM.legend = function (container, opts) {
    const c = coordsFor('legend', opts), prefix = opts.prefix || 'cm';
    const g = group(container, prefix, opts.id || 'legend', opts.visible);
    const items = opts.items || [];
    const widths = items.map((it) => c.sampleW + 6 + estW(it.label, c.size));
    const rowW = widths.reduce((a, b) => a + b, 0) + c.gap * Math.max(0, items.length - 1);
    let cx = c.anchor === 'middle' ? c.x - rowW / 2 : c.anchor === 'end' ? c.x - rowW : c.x;
    items.forEach((it, i) => {
      const color = /^--/.test(it.color || '') ? 'var(' + it.color + ')' : it.color || 'var(--accent,#DE5F2A)';
      const p = el('path', {
        d: 'M' + cx + ' ' + c.y + ' H' + (cx + c.sampleW),
        fill: 'none', style: 'stroke:' + color, 'stroke-width': it.width || 2.4, 'stroke-linecap': 'round',
      });
      if (LEGEND_DASH[it.style]) p.setAttribute('stroke-dasharray', LEGEND_DASH[it.style]);
      g.appendChild(p);
      text(g, it.label, cx + c.sampleW + 6, c.y + c.size * 0.36, c.size, { class: 'cmc-muted', 'text-anchor': 'start' });
      cx += widths[i] + c.gap;
    });
    return g;
  };

  /* ---------- 6. effect helpers: register onto the caller's paused timeline only ---------- */
  CM.fx = {
    // path draws itself on; parked state (pathLength/dasharray/dashoffset) is set on the element here
    // so cold load == seek 0 == backward seek 0 without any tl.set at time 0.
    drawOn(tl, path, o) {
      o = o || {};
      const e = resolve(path);
      if (e) { e.setAttribute('pathLength', '1'); e.setAttribute('stroke-dasharray', '1'); e.setAttribute('stroke-dashoffset', '1'); }
      return tl.to(path, { strokeDashoffset: 0, duration: o.duration != null ? o.duration : 0.8, ease: o.ease || 'none' }, o.at || 0);
    },
    // element springs into its (already correct) markup slot; parked opacity 0 set on the element
    springIn(tl, target, o) {
      o = o || {};
      const e = resolve(target);
      if (e && o.parked !== false) e.setAttribute('opacity', '0');
      return tl.fromTo(target, { opacity: 0, y: o.dy != null ? o.dy : 10 },
        { opacity: 1, y: 0, duration: o.duration != null ? o.duration : 0.6, ease: o.ease || 'back.out(1.7)', immediateRender: false }, o.at || 0);
    },
    staggerIn(tl, targets, o) {
      o = o || {};
      const gap = o.gap != null ? o.gap : 0.12, at = o.at || 0;
      targets.forEach((t, i) => CM.fx.springIn(tl, t, Object.assign({}, o, { at: at + i * gap })));
      return tl;
    },
    // one-shot attention pulse (opacity dip and recover); resting opacity stays in markup
    accentPulse(tl, target, o) {
      o = o || {};
      const at = o.at || 0, low = o.low != null ? o.low : 0.35, rest = o.rest != null ? o.rest : 1;
      tl.to(target, { opacity: low, duration: o.up != null ? o.up : 0.28, ease: 'power1.in' }, at);
      return tl.to(target, { opacity: rest, duration: o.down != null ? o.down : 0.32, ease: 'power1.out' });
    },
    // step header/note swap: previous fades out, next enters with expo.out (contract motion for step blocks)
    headerSwap(tl, prev, next, at, o) {
      o = o || {};
      tl.to(prev, { opacity: 0, duration: o.out != null ? o.out : 0.25 }, at);
      return tl.fromTo(next, { opacity: 0, y: o.dy != null ? o.dy : 7 },
        { opacity: 1, y: 0, duration: o.duration != null ? o.duration : 0.45, ease: o.ease || 'expo.out', immediateRender: false }, at + (o.delay != null ? o.delay : 0.08));
    },
  };
})(window);
