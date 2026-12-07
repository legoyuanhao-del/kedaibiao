/* SPDX-License-Identifier: MIT
 * cm-3d-fx.js — signature 3D motion components (SKILL §14 动效库) for biliup
 * component-motion three.js scenes.
 * Copyright (c) 2026 biliup contributors.
 *
 * Plain script, no imports, no dependencies of its own: it only operates on the
 * caller's THREE objects (window.THREE is read at call time) and registers
 * tweens onto the caller's paused GSAP timeline. Same runtime contract as
 * cm-components.js, adapted to WebGL scenes (SKILL §3/§7/§14):
 *   - every tween is fromTo with immediateRender:false; the component never
 *     self-drives (no rAF, no timers, no repeat) — rendering is the caller's
 *     OM.clock(tl, draw, dur) loop;
 *   - parked state is written into the scene at build time (sphere rests at
 *     the path start, trail collapsed, container faded out, matchCut target
 *     squashed + transparent), so cold load == engine seek 0 == backward
 *     seek 0 (WebGL frames are judged pixel-identical, §7);
 *   - hidden materials are forced depthWrite:false (36d3 lesson: opacity 0
 *     with depthWrite:true punches ghost holes into the floor).
 *
 * Usage (16 动效全库；每个组件标注适用维度)：
 *   编排级 (3D)：
 *     CM3.guide(tl, { path, parent, sphereOpts, trail, camera, lookTargets, at, duration });
 *     CM3.nestedPull(tl, { group, container, camera, camFrom, camTo, at });
 *     CM3.matchCut(tl, { fromObj, toObj, at });
 *   镜头级 (通用：3D = 相机参数模板；2D = 同 API 作用于 view2D 世界组 transform)：
 *     CM3.push(tl, { camera:{state}, from, to, at, duration, ease });      // 缓推
 *     CM3.pull(tl, { camera:{state}, from, to, at, duration, ease });      // 拉远（长尾）
 *     CM3.glide(tl, { camera:{state}, from, to, at, duration, ease });     // 横移
 *     CM3.punch(tl, { camera:{state}, from, to, at, duration, ease });     // 快推（重音）
 *     CM3.cut(tl, { camera:{state}, to, at });                             // 硬切
 *     CM3.orbit(tl, { camera:{state}, center, radius, height, fromAngle, toAngle, at }); // 环绕
 *     // 2D 形态：CM3.view2D(el) 取得世界组视图后 push/pull/punch 用 {view, zoom, focus}，
 *     // glide 用 {view, by:[dx,dy]}，cut 用 {view, to:{s,tx,ty}}，orbit 用 {view, by, bulge, dip}
 *   对象级：
 *     CM3.drawOn(tl, { path, parent, radius, at, duration });   // 通用（3D 管状曲线揭示；2D 委托 CM.fx.drawOn）
 *     CM3.grow(tl, { obj|view, axis, to, at, ease });           // 通用（从基线/原点长出）
 *     CM3.stagger(tl, { targets, metaphor:'seat|deal|sift', at, gap }); // 通用（物理隐喻必填）
 *     CM3.countUp(tl, { paint|target, from, to, format, at });  // 通用（canvas 贴图 / 元素文本）
 *     CM3.sweep(tl, { bar, axis, from, to, targets, at });      // 3D（扫光筛面 + 命中联动）
 *     CM3.dimOut(tl, { targets, to, color, at });               // 通用（非主角降暗）
 *     CM3.pulse(tl, { ring, target, at, scaleFrom, scaleTo });  // 通用（落定脉冲，全篇 ≤1–2）
 */
(function (w) {
  const CM3 = (w.CM3 = w.CM3 || {});

  /* ---------- tiny helpers ---------- */
  const T3 = () => {
    const T = w.THREE;
    if (!T) throw new Error('CM3: window.THREE is not loaded (include vendor/three.min.js first)');
    return T;
  };
  function v3(T, p) { return p && p.isVector3 ? p.clone() : new T.Vector3(p[0], p[1], p[2]); }
  function toCurve(T, path) {
    // r128 has no Curve#isCurve flag — duck-type on getPointAt instead
    if (path && typeof path.getPointAt === 'function') return path;
    const pts = (path || []).map((p) => v3(T, p));
    if (pts.length < 2) throw new Error('CM3.guide: path needs a THREE.Curve or >=2 points');
    return new T.CatmullRomCurve3(pts);
  }
  // unique material list of an object subtree (handles multi-material meshes)
  function matsOf(obj) {
    const out = [];
    obj.traverse((n) => {
      if (!n.material) return;
      (Array.isArray(n.material) ? n.material : [n.material]).forEach((m) => { if (out.indexOf(m) < 0) out.push(m); });
    });
    return out;
  }
  // park a subtree invisible: remember each material's resting opacity, then fade to 0.
  // Parked-hidden materials never write depth (36d3 ghost-hole lesson).
  function parkHidden(obj) {
    matsOf(obj).forEach((m) => {
      if (m.userData.cm3RestOpacity == null) m.userData.cm3RestOpacity = m.opacity;
      m.transparent = true;
      m.opacity = 0;
      m.depthWrite = false;
    });
    return obj;
  }
  // register a fromTo opacity fade for every material of obj (tween purity: explicit from/to)
  function fadeMats(tl, obj, from, to, dur, at, ease) {
    matsOf(obj).forEach((m) => {
      const f = from === 'rest' ? (m.userData.cm3RestOpacity != null ? m.userData.cm3RestOpacity : 1) : from;
      const t = to === 'rest' ? (m.userData.cm3RestOpacity != null ? m.userData.cm3RestOpacity : 1) : to;
      tl.fromTo(m, { opacity: f }, { opacity: t, duration: dur, ease: ease || 'power1.out', immediateRender: false }, at);
    });
  }
  // camera-state tween: camState is the plain object the caller's draw() applies to the real
  // camera each frame (cx/cy/cz + lx/ly/lz, the 36d3 pattern). fromTo on the six channels.
  function camTween(tl, state, from6, to6, dur, at, ease) {
    const F = { cx: from6[0], cy: from6[1], cz: from6[2], lx: from6[3], ly: from6[4], lz: from6[5] };
    const T = { cx: to6[0], cy: to6[1], cz: to6[2], lx: to6[3], ly: to6[4], lz: to6[5] };
    tl.fromTo(state, F, Object.assign(T, { duration: dur, ease: ease || 'power3.inOut', immediateRender: false }), at);
  }
  CM3._ = { matsOf, parkHidden, fadeMats, camTween }; // exposed for scenes that compose their own variants

  /* ---------- 1. guide 引导物 ----------------------------------------------
   * A glowing sphere (+ fading point trail) travels a curve and pulls the eye —
   * and optionally the camera — to the next scene area. 引导物到了，镜头才到。
   *
   * opts:
   *   path        THREE.Curve | [[x,y,z],…]        route (CatmullRom built from arrays)
   *   parent      THREE.Object3D                    where sphere/trail are added (required)
   *   sphereOpts  { radius=.14, color='#F2B84B', boost=1.8, opacity=1 }
   *   trail       { count=26, spacing=.014, size=.22, color=sphere color }
   *               points-串 implementation: positions are a pure function of progress p
   *               (r128-safe; additive blend, per-vertex color fades to black = invisible);
   *               set trail.persist={radius=.03, opacity=.5, segments=160} to also grow a
   *               permanent light track (tube setDrawRange follows p, 36d3 draw-on pattern)
   *   camera      null | { state, offset=[x,y,z], lookAhead=.06 }
   *               state = caller's camera-state object (cx..lz); during the move it is
   *               rewritten as sphere position + offset, looking at the path point
   *               lookAhead ahead of the sphere
   *   lookTargets null | [[x,y,z],…]                if given, the camera look point blends
   *               through these world points over p (overrides lookAhead mode)
   *   at=0, duration=3, ease='power1.inOut'
   *
   * Parked state (written here at build): sphere at path start, trail collapsed onto the
   * start point, persist tube drawRange(0,0). Returns { sphere, trailPts, tube, curve, progress }.
   */
  CM3.guide = function (tl, o) {
    o = o || {};
    const T = T3();
    const curve = toCurve(T, o.path);
    const parent = o.parent || (o.sphereOpts && o.sphereOpts.parent);
    if (!parent || !parent.add) throw new Error('CM3.guide: parent (THREE.Object3D) is required');
    const so = o.sphereOpts || {};
    const color = new T.Color(so.color || '#F2B84B');
    const boost = so.boost != null ? so.boost : 1.8;

    // glowing sphere: MeshBasic with boosted color — bloom pass eats it (材质从简，发光给主角)
    const sphere = new T.Mesh(
      new T.SphereGeometry(so.radius != null ? so.radius : 0.14, 20, 14),
      new T.MeshBasicMaterial({ color: color.clone().multiplyScalar(boost), transparent: true, opacity: so.opacity != null ? so.opacity : 1, depthWrite: false, fog: false })
    );
    sphere.position.copy(curve.getPointAt(0)); // parked at path start, in the scene from birth
    parent.add(sphere);

    // trail: N points sampled behind the sphere; vertex colors fade toward black.
    // Soft round dots: radial-gradient sprite map (r128 square points read as cheap confetti).
    const tro = o.trail || {};
    const N = tro.count != null ? tro.count : 26;
    const spacing = tro.spacing != null ? tro.spacing : 0.014;
    const dotCv = document.createElement('canvas'); dotCv.width = dotCv.height = 64;
    const dcx = dotCv.getContext('2d');
    const grad = dcx.createRadialGradient(32, 32, 0, 32, 32, 32);
    grad.addColorStop(0, 'rgba(255,255,255,1)'); grad.addColorStop(0.35, 'rgba(255,255,255,.55)'); grad.addColorStop(1, 'rgba(255,255,255,0)');
    dcx.fillStyle = grad; dcx.fillRect(0, 0, 64, 64);
    const dotTex = new T.CanvasTexture(dotCv);
    const tGeo = new T.BufferGeometry();
    const tPos = new Float32Array(N * 3), tCol = new Float32Array(N * 3);
    const p0 = curve.getPointAt(0);
    for (let k = 0; k < N; k++) {
      tPos[k * 3] = p0.x; tPos[k * 3 + 1] = p0.y; tPos[k * 3 + 2] = p0.z;
      const f = Math.pow(1 - k / N, 1.6) * boost;
      const c = color.clone().multiplyScalar(f);
      tCol[k * 3] = c.r; tCol[k * 3 + 1] = c.g; tCol[k * 3 + 2] = c.b;
    }
    tGeo.setAttribute('position', new T.BufferAttribute(tPos, 3));
    tGeo.setAttribute('color', new T.BufferAttribute(tCol, 3));
    const trailPts = new T.Points(tGeo, new T.PointsMaterial({
      size: tro.size != null ? tro.size : 0.22, map: dotTex, vertexColors: true, transparent: true,
      blending: T.AdditiveBlending, depthWrite: false, sizeAttenuation: true, fog: false,
    }));
    trailPts.frustumCulled = false; // positions move every frame; stale bounds would cull it
    parent.add(trailPts);

    // optional permanent light track behind the sphere (tube draw-on, same geometry trick as 36d3)
    let tube = null;
    if (tro.persist) {
      const po = tro.persist;
      tube = new T.Mesh(
        new T.TubeGeometry(curve, po.segments || 160, po.radius != null ? po.radius : 0.03, 8, false),
        new T.MeshBasicMaterial({ color: color.clone().multiplyScalar(1.1), transparent: true, opacity: po.opacity != null ? po.opacity : 0.5, depthWrite: false, fog: false })
      );
      tube.userData.count = tube.geometry.index.count;
      tube.geometry.setDrawRange(0, 0); // parked: nothing drawn yet
      parent.add(tube);
    }

    // camera follow state (lookTargets: piecewise blend through world points over p)
    const cam = o.camera || null;
    const lookPts = (o.lookTargets || []).map((p) => v3(T, p));
    function lookAt(p, out) {
      if (lookPts.length === 0) return out.copy(curve.getPointAt(Math.min(1, p + (cam && cam.lookAhead != null ? cam.lookAhead : 0.06))));
      if (lookPts.length === 1) return out.copy(lookPts[0]);
      const seg = Math.min(lookPts.length - 2, Math.floor(p * (lookPts.length - 1)));
      const f = Math.min(1, Math.max(0, p * (lookPts.length - 1) - seg));
      return out.copy(lookPts[seg]).lerp(lookPts[seg + 1], f);
    }

    const progress = { p: 0 };
    const tmpA = new T.Vector3(), tmpB = new T.Vector3();
    function apply() {
      const p = Math.min(1, Math.max(0, progress.p));
      const pos = curve.getPointAt(p);
      sphere.position.copy(pos);
      for (let k = 0; k < N; k++) {
        const q = tmpB.copy(curve.getPointAt(Math.max(0, p - k * spacing)));
        tPos[k * 3] = q.x; tPos[k * 3 + 1] = q.y; tPos[k * 3 + 2] = q.z;
      }
      tGeo.attributes.position.needsUpdate = true;
      if (tube) tube.geometry.setDrawRange(0, Math.floor(tube.userData.count * p));
      if (cam && cam.state) {
        const off = cam.offset || [0, 1.6, 4.5];
        cam.state.cx = pos.x + off[0]; cam.state.cy = pos.y + off[1]; cam.state.cz = pos.z + off[2];
        lookAt(p, tmpA);
        cam.state.lx = tmpA.x; cam.state.ly = tmpA.y; cam.state.lz = tmpA.z;
      }
    }
    tl.fromTo(progress, { p: 0 }, {
      p: 1, duration: o.duration != null ? o.duration : 3, ease: o.ease || 'power1.inOut',
      immediateRender: false, onUpdate: apply,
    }, o.at || 0);
    return { sphere, trailPts, tube, curve, progress };
  };

  /* ---------- 2. nestedPull 嵌套拉远 ----------------------------------------
   * The current scene group shrinks into a wireframe container; the container
   * settles and becomes one part of the next act while the camera pulls back
   * to reveal the bigger whole. 层级关系讲解 / 从细节回全貌。
   *
   * opts:
   *   group      THREE.Object3D   the scene-so-far, scaled + moved into the container
   *   container  THREE.Object3D   wireframe slot (e.g. EdgesGeometry LineSegments box);
   *                               parked faded-out here, revealed at `at`
   *   fit=.8                      fraction of the container the shrunk group occupies
   *   camera     null | { state } caller's camera-state object (see camTween)
   *   camFrom/camTo               [cx,cy,cz,lx,ly,lz] pull-back endpoints (need camera.state)
   *   at=0, duration=1.2 (shrink), camDuration=1.8 (pull, starts with the shrink, sine.out 长尾)
   *
   * Both boxes are measured once at build time (deterministic: no tween has run yet).
   * Returns { scale, to } — the shrink factor and the group's landing position.
   */
  CM3.nestedPull = function (tl, o) {
    o = o || {};
    const T = T3();
    if (!o.group || !o.container) throw new Error('CM3.nestedPull: group and container are required');
    const group = o.group, container = o.container;
    parkHidden(container); // parked: wireframe slot invisible (opacity 0, depthWrite off)

    const gb = new T.Box3().setFromObject(group), cb = new T.Box3().setFromObject(container);
    const gs = gb.getSize(new T.Vector3()), cs = cb.getSize(new T.Vector3());
    const gc = gb.getCenter(new T.Vector3()), cc = cb.getCenter(new T.Vector3());
    const fit = o.fit != null ? o.fit : 0.8;
    const s = fit * Math.min(
      gs.x > 1e-6 ? cs.x / gs.x : 1,
      gs.y > 1e-6 ? cs.y / gs.y : 1,
      gs.z > 1e-6 ? cs.z / gs.z : 1
    );
    // scale about the group origin, then land the scaled center on the container center
    const to = {
      x: cc.x - (gc.x - group.position.x) * s,
      y: cc.y - (gc.y - group.position.y) * s,
      z: cc.z - (gc.z - group.position.z) * s,
    };
    const at = o.at || 0, dur = o.duration != null ? o.duration : 1.2;

    fadeMats(tl, container, 0, 'rest', o.reveal != null ? o.reveal : 0.4, at);
    tl.fromTo(group.scale, { x: group.scale.x, y: group.scale.y, z: group.scale.z },
      { x: s, y: s, z: s, duration: dur, ease: o.ease || 'expo.inOut', immediateRender: false }, at + (o.shrinkDelay != null ? o.shrinkDelay : 0.15));
    tl.fromTo(group.position, { x: group.position.x, y: group.position.y, z: group.position.z },
      { x: to.x, y: to.y, z: to.z, duration: dur, ease: o.ease || 'expo.inOut', immediateRender: false }, at + (o.shrinkDelay != null ? o.shrinkDelay : 0.15));
    if (o.camera && o.camera.state && o.camFrom && o.camTo) {
      camTween(tl, o.camera.state, o.camFrom, o.camTo, o.camDuration != null ? o.camDuration : 1.8, at, 'sine.out');
    }
    return { scale: s, to };
  };

  /* ---------- 3. matchCut 对位转场 ------------------------------------------
   * A 3D object lands, squashes flat and hands over to a 2D element occupying
   * the same screen position (or the reverse). 3D 讲空间、2D 讲数据的衔接。
   *
   * opts:
   *   fromObj   THREE.Object3D   the 3D form (caller places it; visible at build)
   *   toObj     THREE.Object3D   the 2D form (e.g. textured plane); parked here:
   *                              squashed on `axis` + fully transparent
   *   axis='y'                  squash axis ('x'|'y'|'z')
   *   squash=.04                squashed scale on the axis
   *   at=0, outDur=.28 (压扁 power2.in), inDur=.45 (展开 back.out(1.6), 交叠 overlap=.08)
   *   anticipate=true           tiny 1→1.06 anticipation before the squash
   *   fromOpacity=1             opacity the 3D form holds at hand-over time (it is usually
   *                             still parked at opacity 0 when the timeline is built)
   *
   * Caller must give both objects the same world slot (position/rotation) beforehand.
   * Returns { axis, squash }.
   */
  CM3.matchCut = function (tl, o) {
    o = o || {};
    if (!o.fromObj || !o.toObj) throw new Error('CM3.matchCut: fromObj and toObj are required');
    const axis = o.axis || 'y', sq = o.squash != null ? o.squash : 0.04;
    const at = o.at || 0, outDur = o.outDur != null ? o.outDur : 0.28;
    const inDur = o.inDur != null ? o.inDur : 0.4, overlap = o.overlap != null ? o.overlap : 0.08;
    const from = o.fromObj, to = o.toObj;

    // NB: the departing form's opacity is taken from o.fromOpacity (default 1), not measured
    // at build time — at build time the form is typically still parked invisible (opacity 0)
    // and only fades in later on the same timeline.
    parkHidden(to); // parked: 2D form transparent…
    const rest = { x: to.scale.x, y: to.scale.y, z: to.scale.z };
    to.scale[axis] = sq; // …and pre-squashed (initial state in the scene, not in a tween)

    let t0 = at;
    if (o.anticipate !== false) {
      const sc = { x: from.scale.x, y: from.scale.y, z: from.scale.z };
      const up = { x: sc.x, y: sc.y, z: sc.z }; up[axis] = sc[axis] * 1.06;
      tl.fromTo(from.scale, sc, Object.assign(up, { duration: 0.15, ease: 'power2.out', immediateRender: false }), at);
      t0 = at + 0.15;
    }
    const sc1 = { x: from.scale.x, y: from.scale.y, z: from.scale.z };
    const dn = { x: sc1.x, y: sc1.y, z: sc1.z }; dn[axis] = sq;
    tl.fromTo(from.scale, sc1, Object.assign(dn, { duration: outDur, ease: 'power2.in', immediateRender: false }), t0);
    fadeMats(tl, from, o.fromOpacity != null ? o.fromOpacity : 1, 0, outDur * 0.8, t0 + outDur * 0.2, 'power1.in');
    const su = { x: rest.x, y: rest.y, z: rest.z }; const s0 = { x: rest.x, y: rest.y, z: rest.z }; s0[axis] = sq;
    tl.fromTo(to.scale, s0, Object.assign(su, { duration: inDur, ease: o.ease || 'back.out(1.6)', immediateRender: false }), t0 + outDur - overlap);
    fadeMats(tl, to, 0, 'rest', inDur * 0.7, t0 + outDur - overlap);
    return { axis, squash: sq };
  };

  /* ========== 镜头级（通用）：3D = 相机六通道参数模板；2D = 同 API 作用于世界组 ==========
   * 2D 形态先把世界组包成视图：var world = CM3.view2D('#worldG')（初始 transform 立刻写进
   * 标记 = 停放态）。之后 push/pull/punch 传 {view, zoom, focus}，glide 传 {view, by}，
   * cut 传 {view, to}，orbit 传 {view, by, bulge, dip}。同一套名字，两个维度。
   * 2D 实现纪律：不写 gsap 的 scale/transformOrigin（260 seek 历史依赖教训），一律补间
   * 纯状态对象 {sx,sy,tx,ty} + onUpdate 重写 transform 属性，前/后退逐字节一致。
   */

  /* CM3.view2D / wrap2D（通用·2D 基座）-------------------------------------------
   * 把一个 SVG/DOM 世界组包成「 transform 由组件全权管理」的视图。
   * el      选择器或元素（应是专用包装组，自身不再手写 transform；108 教训：平移外包组）
   * center  [cx,cy] 可选：缩放锚点（世界坐标）。给了 center 后缩放绕该点，屏上不动。
   * state   {sx,sy,tx,ty}；apply() 把 state 写进 transform 属性。返回 view 供镜头级组件使用。
   */
  CM3.wrap2D = function (el, o) {
    o = o || {};
    const node = typeof el === 'string' ? document.querySelector(el) : el;
    if (!node || !node.setAttribute) throw new Error('CM3.wrap2D: element (or selector) required');
    const view = {
      kind: '2d', el: node, center: o.center ? [o.center[0], o.center[1]] : null,
      state: { sx: o.sx != null ? o.sx : 1, sy: o.sy != null ? o.sy : (o.sx != null ? o.sx : 1), tx: o.tx || 0, ty: o.ty || 0 },
    };
    view.apply = function () {
      const st = view.state;
      let t = 'translate(' + st.tx + ',' + st.ty + ')';
      if (view.center) t += ' translate(' + view.center[0] + ',' + view.center[1] + ') scale(' + st.sx + ',' + st.sy + ') translate(' + (-view.center[0]) + ',' + (-view.center[1]) + ')';
      else t += ' scale(' + st.sx + ',' + st.sy + ')';
      node.setAttribute('transform', t);
    };
    view.apply(); // 停放态写进标记（冷加载 = seek 0 = 后退 seek 0）
    return view;
  };
  CM3.view2D = CM3.wrap2D; // 语义别名：镜头级动效里的 2D 世界组

  const isView = (x) => !!(x && x.kind === '2d' && x.state && x.el);
  // 2D 视图补间：显式 from（构建时读取的当前值）+ 显式 to + onUpdate 重写 transform。
  function viewTween(tl, view, to, dur, at, ease) {
    const st = view.state;
    const F = { sx: st.sx, sy: st.sy, tx: st.tx, ty: st.ty };
    const T = {
      sx: to.s != null ? to.s : (to.sx != null ? to.sx : st.sx),
      sy: to.s != null ? to.s : (to.sy != null ? to.sy : st.sy),
      tx: to.tx != null ? to.tx : st.tx,
      ty: to.ty != null ? to.ty : st.ty,
      duration: dur, ease: ease || 'power2.inOut', immediateRender: false, onUpdate: view.apply,
    };
    tl.fromTo(st, F, T, at);
    return T;
  }
  const cur6 = (st) => [st.cx, st.cy, st.cz, st.lx, st.ly, st.lz];
  // 3D from/to = [cx,cy,cz,lx,ly,lz]；2D push/pull/punch = zoom×scale（focus 锚点屏上不动）。
  function camOrView(tl, o, dur, ease, kind) {
    const at = o.at || 0;
    if (o.camera && o.camera.state) {
      if (!o.from || !o.to) throw new Error('CM3.' + kind + ': 3D camera needs explicit from/to [cx,cy,cz,lx,ly,lz]');
      camTween(tl, o.camera.state, o.from, o.to, dur, at, ease);
      return { duration: dur, at };
    }
    const v = o.view || o.world;
    if (!isView(v)) throw new Error('CM3.' + kind + ': pass camera:{state} (3D) or view=CM3.view2D(el) (2D)');
    if (o.focus) { v.center = [o.focus[0], o.focus[1]]; v.apply(); } // 焦点锚点：改变 scale 时它在屏上不动（设置即重写标记，保持停放态字符串一致）
    if (kind === 'glide') {
      const by = o.by || [60, 0];
      return viewTween(tl, v, { tx: v.state.tx + by[0], ty: v.state.ty + by[1] }, dur, at, ease);
    }
    const z = o.zoom != null ? o.zoom : (kind === 'pull' ? 0.85 : kind === 'punch' ? 1.12 : 1.2);
    return viewTween(tl, v, { s: v.state.sx * z }, dur, at, ease);
  }

  /* 4. push 缓推（通用）。3D：sine.inOut 缓推 0.6–1.5s（镜头语言：缓推带视线）。
   *    2D：CM3.push(tl,{view, zoom=1.2, focus, at, duration=.9}) 世界组绕焦点放大。 */
  CM3.push = function (tl, o) {
    o = o || {};
    return camOrView(tl, o, o.duration != null ? o.duration : 0.9, o.ease || 'sine.inOut', 'push');
  };
  /* 5. pull 拉远（通用）。长尾 0.8–2s（收束/揭示全貌）。2D 默认 zoom .85。 */
  CM3.pull = function (tl, o) {
    o = o || {};
    return camOrView(tl, o, o.duration != null ? o.duration : 1.4, o.ease || 'sine.out', 'pull');
  };
  /* 6. glide 横移（通用）。0.5–0.9s（横移走细节）。2D：{view, by:[dx,dy]} 世界组平移。 */
  CM3.glide = function (tl, o) {
    o = o || {};
    return camOrView(tl, o, o.duration != null ? o.duration : 0.7, o.ease || 'power2.inOut', 'glide');
  };
  /* 7. punch 快推（通用）。0.25–0.35s 重音专用（R4：与全画面冲击合并计算，全篇 ≤1–2 处）。 */
  CM3.punch = function (tl, o) {
    o = o || {};
    return camOrView(tl, o, o.duration != null ? o.duration : 0.3, o.ease || 'power3.in', 'punch');
  };
  /* 8. cut 硬切（通用）。零时长换景别；fromTo 纪律用 0.0001s 落值。3D from 省略时取构建时现状。 */
  CM3.cut = function (tl, o) {
    o = o || {};
    const at = o.at || 0;
    if (o.camera && o.camera.state) {
      if (!o.to) throw new Error('CM3.cut: to [cx,cy,cz,lx,ly,lz] is required');
      camTween(tl, o.camera.state, o.from || cur6(o.camera.state), o.to, 0.0001, at, 'none');
      return { at };
    }
    const v = o.view || o.world;
    if (!isView(v)) throw new Error('CM3.cut: pass camera:{state} (3D) or view=CM3.view2D(el) (2D)');
    if (!o.to) throw new Error('CM3.cut: 2D to {s|sx|sy,tx,ty} is required');
    viewTween(tl, v, o.to, 0.0001, at, 'none');
    return { at };
  };
  /* 9. orbit 环绕（通用）。
   * 3D：{camera:{state}, center:[x,y,z], radius, height=center.y+偏移(默认 radius*.35),
   *      fromAngle, toAngle（度，0=+x 方向，90=+z 即正前方）, look=[x,y,z](默认 center),
   *      at, duration=2.4, ease='power1.inOut'}。用于立体结构展示。
   *      相机位置是 p 的纯函数（不写增量），连续性靠调用方把上一步机位终点对准 p=0；
   *      返回 {posAt(p)} 便于排镜。
   * 2D：{view, by:[dx,dy], bulge:[bx,by], dip=.05} —— 弧线横移 + 中点呼吸缩放
   *      （二维没有景深，用贝塞尔弧 + 缩放逐帧近似"环绕"视差）。 */
  CM3.orbit = function (tl, o) {
    o = o || {};
    const at = o.at || 0, dur = o.duration != null ? o.duration : 2.4, ease = o.ease || 'power1.inOut';
    if (o.camera && o.camera.state) {
      const T = T3(), st = o.camera.state;
      const c = v3(T, o.center || [0, 0, 0]);
      const r = o.radius != null ? o.radius : 8;
      const h = o.height != null ? o.height : r * 0.35;
      const a0 = (o.fromAngle || 0) * Math.PI / 180, a1 = (o.toAngle != null ? o.toAngle : 120) * Math.PI / 180;
      const look = o.look ? v3(T, o.look) : c;
      const prog = { p: 0 };
      tl.fromTo(prog, { p: 0 }, {
        p: 1, duration: dur, ease, immediateRender: false,
        onUpdate: () => {
          const a = a0 + (a1 - a0) * prog.p;
          st.cx = c.x + r * Math.cos(a); st.cy = c.y + h; st.cz = c.z + r * Math.sin(a);
          st.lx = look.x; st.ly = look.y; st.lz = look.z;
        },
      }, at);
      return { posAt: (p) => { const a = a0 + (a1 - a0) * p; return [c.x + r * Math.cos(a), c.y + h, c.z + r * Math.sin(a), look.x, look.y, look.z]; } };
    }
    const v = o.view || o.world;
    if (!isView(v)) throw new Error('CM3.orbit: pass camera:{state} (3D) or view=CM3.view2D(el) (2D)');
    const st = v.state, by = o.by || [120, 0], bulge = o.bulge || [0, -40], dip = o.dip != null ? o.dip : 0.05;
    const x0 = st.tx, y0 = st.ty, s0 = st.sx, x1 = x0 + by[0], y1 = y0 + by[1];
    const cx = (x0 + x1) / 2 + bulge[0], cy = (y0 + y1) / 2 + bulge[1];
    const prog = { p: 0 };
    tl.fromTo(prog, { p: 0 }, {
      p: 1, duration: dur, ease, immediateRender: false,
      onUpdate: () => {
        const p = prog.p, q = 1 - p;
        st.tx = q * q * x0 + 2 * q * p * cx + p * p * x1;
        st.ty = q * q * y0 + 2 * q * p * cy + p * p * y1;
        st.sx = st.sy = s0 * (1 + dip * Math.sin(Math.PI * p));
        v.apply();
      },
    }, at);
    return { duration: dur, at };
  };

  /* ========== 对象级 ========== */

  /* 10. drawOn 描线（通用；3D 主力，2D 委托 CM.fx.drawOn 语义对齐）。
   * 3D：管状曲线揭示——{path: Curve|[[x,y,z],…], parent, radius=.05, segments=160, radial=8,
   *      color='#F2B84B', boost=1.2, opacity=1, at, duration=1.2, ease='none'} 组件建 TubeGeometry
   *      （TubeGeometry 自带 bevel 段数 = radial），或传 {mesh} 复用已有 tube/line。
   *      停放态 = geometry.setDrawRange(0,0) 写进构建（36d3 draw-on 模式；一笔未画即隐藏，
   *      材质不需要 opacity 0，但 depthWrite 一律 false）。
   * 2D：path 为选择器/DOM 元素时直接委托 CM.fx.drawOn（stroke-dashoffset 描线）；
   *      也接受 CM.fx.drawOn 同款调用形 CM3.drawOn(tl, path, o)。 */
  CM3.drawOn = function (tl, o, o2) {
    if (typeof o === 'string' || (o && o.nodeType)) o = Object.assign({}, o2, { path: o });
    o = o || {};
    if (typeof o.path === 'string' || (o.path && o.path.nodeType)) {
      if (!w.CM || !w.CM.fx) throw new Error('CM3.drawOn: 2D path needs cm-components.js loaded');
      return w.CM.fx.drawOn(tl, o.path, o);
    }
    const T = T3();
    let mesh = o.mesh, geo;
    if (mesh) { geo = mesh.geometry; }
    else {
      const curve = toCurve(T, o.path);
      geo = new T.TubeGeometry(curve, o.segments || 160, o.radius != null ? o.radius : 0.05, o.radial || 8, false);
      const mat = o.material || new T.MeshBasicMaterial({
        color: new T.Color(o.color || '#F2B84B').multiplyScalar(o.boost != null ? o.boost : 1.2),
        transparent: true, opacity: o.opacity != null ? o.opacity : 1, depthWrite: false, fog: false,
      });
      if (!o.parent || !o.parent.add) throw new Error('CM3.drawOn: parent (THREE.Object3D) is required when building the tube');
      mesh = new T.Mesh(geo, mat);
      mesh.frustumCulled = false; // drawRange 揭示期间包围球不变但可见部分变；防误剔除
      o.parent.add(mesh);
    }
    const count = geo.index ? geo.index.count : (geo.attributes.position ? geo.attributes.position.count : 0);
    if (!count) throw new Error('CM3.drawOn: geometry has no index/position to draw-range');
    mesh.userData.cm3DrawCount = count;
    geo.setDrawRange(0, 0); // 停放：一笔未画
    const prog = { p: 0 };
    tl.fromTo(prog, { p: 0 }, {
      p: 1, duration: o.duration != null ? o.duration : 1.2, ease: o.ease || 'none', immediateRender: false,
      onUpdate: () => { geo.setDrawRange(0, Math.max(0, Math.floor(count * prog.p))); },
    }, o.at || 0);
    return { mesh, progress: prog, count };
  };

  /* 11. grow 生长（通用；从基线长出，spring/expo 手感）。
   * 3D：{obj, axis='y', to=构建时实测, from=.01, at, duration=.9, ease='back.out(1.7)', fade=true}
   *     几何须把生长基线放在局部原点（如 BoxGeometry.translate(0,.5,0)，36d3 柱体写法）。
   *     停放态 = 构建时把 obj.scale[axis] 压到 from；fade=true 时同组材质 0→rest。
   * 2D：{view: CM3.wrap2D(el,{center:[基线原点]}), axis, ...} 包装组绕基线缩放 +
   *     opacity 0→1。等价语义已有 CM.fx.springIn（上浮 + 回弹），需要轴向生长时才用本件。 */
  CM3.grow = function (tl, o) {
    o = o || {};
    const at = o.at || 0, dur = o.duration != null ? o.duration : 0.9, ease = o.ease || 'back.out(1.7)';
    const axis = o.axis || 'y', from = o.from != null ? o.from : 0.01;
    const fade = o.fade !== false;
    if (o.view || (o.obj && o.obj.kind === '2d')) {
      const v = o.view || o.obj;
      if (!isView(v)) throw new Error('CM3.grow: 2D needs view=CM3.wrap2D(el,{center})');
      const st = v.state, to = o.to != null ? o.to : 1;
      st[axis === 'x' ? 'sx' : 'sy'] = from; v.apply(); // 停放：压到 from
      const T = { duration: dur, ease, immediateRender: false, onUpdate: v.apply };
      T[axis === 'x' ? 'sx' : 'sy'] = to;
      const F = { sx: st.sx, sy: st.sy, tx: st.tx, ty: st.ty };
      tl.fromTo(st, F, T, at);
      if (fade) tl.fromTo(v.el, { opacity: 0 }, { opacity: 1, duration: dur * 0.6, immediateRender: false }, at);
      return { axis, to };
    }
    const obj = o.obj;
    if (!obj || !obj.scale) throw new Error('CM3.grow: obj (THREE.Object3D) or view (2D) is required');
    const final = o.to != null ? o.to : obj.scale[axis];
    obj.scale[axis] = from; // 停放：从基线未长出
    const F = { x: obj.scale.x, y: obj.scale.y, z: obj.scale.z };
    const T = { x: obj.scale.x, y: obj.scale.y, z: obj.scale.z, duration: dur, ease, immediateRender: false };
    T[axis] = final;
    tl.fromTo(obj.scale, F, T, at);
    if (fade) { parkHidden(obj); fadeMats(tl, obj, 0, 'rest', dur * 0.6, at); }
    return { axis, to: final };
  };

  /* 12. stagger 群入（通用；物理隐喻必填——R2：群体动画必须挂具体物理隐喻）。
   * metaphor 预设：seat 落座（从上方落进槽位 back.out）/ deal 发牌（侧向滑入带翻转 power2.out）/
   *                sift 筛选（原地弹出 expo.out）。
   * 3D：{targets:[Object3D…], metaphor, at, gap, duration, ease, drop?|dx?|spin?}。
   *     停放态 = 构建时把每个目标移到入口位 + parkHidden（opacity 0 / depthWrite off），
   *     补间全部显式 fromTo 回终值。
   * 2D：targets 为选择器/元素时委托 CM.fx.springIn 逐个排期（对齐 CM.fx.staggerIn 语义，
   *     隐喻参数映射为 gap/ease）。 */
  const STAGGER_METAPHORS = {
    seat: { gap: 0.13, dur: 0.7, ease: 'back.out(1.7)', dy: 1.2 },   // 落座：物件从上方落进真实槽位
    deal: { gap: 0.09, dur: 0.55, ease: 'power2.out', dx: 2.2, spin: 0.5 }, // 发牌：侧向滑入 + 翻正
    sift: { gap: 0.07, dur: 0.4, ease: 'expo.out', pop: true },      // 筛选：原地快速弹出
  };
  CM3.stagger = function (tl, o) {
    o = o || {};
    const P = STAGGER_METAPHORS[o.metaphor];
    if (!P) throw new Error("CM3.stagger: metaphor is required ('seat'|'deal'|'sift')——群体动画必须挂物理隐喻");
    const targets = o.targets || [];
    const at = o.at || 0, gap = o.gap != null ? o.gap : P.gap;
    const dur = o.duration != null ? o.duration : P.dur, ease = o.ease || P.ease;
    if (!targets.length) throw new Error('CM3.stagger: targets[] is empty');
    if (typeof targets[0] === 'string' || targets[0].nodeType) { // 2D 委托
      if (!w.CM || !w.CM.fx) throw new Error('CM3.stagger: 2D targets need cm-components.js loaded');
      targets.forEach((t, i) => w.CM.fx.springIn(tl, t, { at: at + i * gap, duration: dur, ease, dy: o.dy != null ? o.dy : 10 }));
      return { metaphor: o.metaphor, gap, duration: dur, ease };
    }
    targets.forEach((obj, i) => {
      const a = at + i * gap;
      parkHidden(obj); // 停放：未入场 = 不可见
      fadeMats(tl, obj, 0, 'rest', dur * 0.6, a);
      if (P.dy != null) { // seat 落座
        const fy = obj.position.y, dy = o.drop != null ? o.drop : P.dy;
        obj.position.y = fy + dy; // 停放：悬在槽位上方
        tl.fromTo(obj.position, { x: obj.position.x, y: fy + dy, z: obj.position.z },
          { x: obj.position.x, y: fy, z: obj.position.z, duration: dur, ease, immediateRender: false }, a);
      } else if (P.dx != null) { // deal 发牌
        const fx = obj.position.x, fry = obj.rotation.y, dx = o.dx != null ? o.dx : P.dx, spin = o.spin != null ? o.spin : P.spin;
        obj.position.x = fx + dx; obj.rotation.y = fry + spin; // 停放：侧外待发
        tl.fromTo(obj.position, { x: fx + dx, y: obj.position.y, z: obj.position.z },
          { x: fx, y: obj.position.y, z: obj.position.z, duration: dur, ease, immediateRender: false }, a);
        tl.fromTo(obj.rotation, { x: obj.rotation.x, y: fry + spin, z: obj.rotation.z },
          { x: obj.rotation.x, y: fry, z: obj.rotation.z, duration: dur, ease, immediateRender: false }, a);
      } else { // sift 筛选：原地弹出
        const sc = { x: obj.scale.x, y: obj.scale.y, z: obj.scale.z };
        obj.scale.set(0.01, 0.01, 0.01); // 停放：未弹出
        tl.fromTo(obj.scale, { x: 0.01, y: 0.01, z: 0.01 },
          { x: sc.x, y: sc.y, z: sc.z, duration: dur, ease, immediateRender: false }, a);
      }
    });
    return { metaphor: o.metaphor, gap, duration: dur, ease };
  };

  /* 13. countUp 数字滚动落定（通用）。
   * {paint: fn(string)|target: DOM/SVG 元素, from=0, to, format=(v)=>String(Math.round(v)),
   *  at, duration=1.2, ease='expo.out'}。
   * 3D：paint 是 canvas 贴图重绘闭包（必须是 v 的纯函数；内部可做"值没变就跳过"缓存，
   *     见 36d3 tokPaint），组件在构建时先 paint(format(from)) = 停放态。
   * 2D：target 元素则写 textContent。落定后的回弹/脉冲请组合 CM3.pulse。 */
  CM3.countUp = function (tl, o) {
    o = o || {};
    const from = o.from != null ? o.from : 0, to = o.to != null ? o.to : 100;
    const fmt = o.format || ((v) => String(Math.round(v)));
    let paint;
    if (typeof o.paint === 'function') paint = o.paint;
    else if (o.target && o.target.nodeType) paint = (s) => { o.target.textContent = s; };
    else throw new Error('CM3.countUp: paint(string) or target element is required');
    paint(fmt(from)); // 停放：起始值写进贴图/文本
    const st = { v: from };
    tl.fromTo(st, { v: from }, {
      v: to, duration: o.duration != null ? o.duration : 1.2, ease: o.ease || 'expo.out', immediateRender: false,
      onUpdate: () => { paint(fmt(st.v)); },
    }, o.at || 0);
    return { state: st };
  };

  /* 14. sweep 扫光筛面（3D）。
   * 一条发光光条沿轴扫过一组目标面：{bar: Mesh, axis='x', from, to（世界坐标）, at,
   * duration=1.2, ease='none', glow=.95（光条峰值透明度）, fadeIn=.15, fadeOut=.2,
   * targets:[{obj, pos（轴向坐标）, dim:{opacity=.18, color='#252A33', from?}}]}。
   * 停放态 = 光条停在起点 + opacity 0（组件在构建时写入）。
   * 每个 target 在光条经过 pos 的时刻降暗/变色（命中联动）；hitAt(pos) 返回命中时间便于排镜。
   * 2D 语义对齐：用 CM.fx.drawOn 画扫线 + 目标 opacity 淡出，本件不重复造。 */
  CM3.sweep = function (tl, o) {
    o = o || {};
    const T = T3();
    const bar = o.bar;
    if (!bar || !bar.position) throw new Error('CM3.sweep: bar (THREE.Object3D) is required');
    const axis = o.axis || 'x', from = o.from, to = o.to;
    if (from == null || to == null) throw new Error('CM3.sweep: from/to (world coords on axis) are required');
    const at = o.at || 0, dur = o.duration != null ? o.duration : 1.2;
    const fin = o.fadeIn != null ? o.fadeIn : 0.15, fout = o.fadeOut != null ? o.fadeOut : 0.2;
    bar.position[axis] = from; // 停放：光条在起点
    const bm = matsOf(bar);
    bm.forEach((m) => {
      m.userData.cm3RestOpacity = o.glow != null ? o.glow : 0.95;
      m.transparent = true; m.opacity = 0; m.depthWrite = false; // 停放：不可见
    });
    bm.forEach((m) => tl.fromTo(m, { opacity: 0 }, { opacity: m.userData.cm3RestOpacity, duration: fin, immediateRender: false }, at));
    const fp = {}, tp = { duration: dur, ease: o.ease || 'none', immediateRender: false };
    fp[axis] = from; tp[axis] = to;
    tl.fromTo(bar.position, fp, tp, at + fin * 0.5);
    bm.forEach((m) => tl.fromTo(m, { opacity: m.userData.cm3RestOpacity }, { opacity: 0, duration: fout, immediateRender: false }, at + fin * 0.5 + dur));
    const hitAt = (pos) => at + fin * 0.5 + dur * Math.min(1, Math.max(0, (pos - from) / (to - from)));
    (o.targets || []).forEach((t) => {
      const hit = hitAt(t.pos), dim = t.dim || {}, dd = t.duration != null ? t.duration : 0.3;
      matsOf(t.obj).forEach((m) => {
        const f = dim.from != null ? dim.from : (m.userData.cm3RestOpacity != null ? m.userData.cm3RestOpacity : 1);
        tl.fromTo(m, { opacity: f }, { opacity: dim.opacity != null ? dim.opacity : 0.18, duration: dd, immediateRender: false }, hit);
        if (dim.color) {
          const c = new T.Color(dim.color);
          tl.fromTo(m.color, { r: m.color.r, g: m.color.g, b: m.color.b },
            { r: c.r, g: c.g, b: c.b, duration: dd, immediateRender: false }, hit);
        }
      });
    });
    return { hitAt, at };
  };

  /* 15. dimOut 非主角降暗（通用）。
   * {targets:[Object3D|selector|element…], to=.18, at, duration=.4, ease='power1.inOut',
   *  color（3D 可选：同步降饱和到该色）, from（省略时 3D 取材质 rest 值 / 2D 取元素当前值）}。
   * 纯 fromTo，不写停放（dimOut 是运行中的注意力调度，不创造初态）。 */
  CM3.dimOut = function (tl, o) {
    o = o || {};
    const at = o.at || 0, dur = o.duration != null ? o.duration : 0.4;
    const to = o.to != null ? o.to : 0.18, ease = o.ease || 'power1.inOut';
    (o.targets || []).forEach((t) => {
      if (typeof t === 'string' || (t && t.nodeType)) { // 2D 元素
        let cur = o.from != null ? o.from : 1;
        if (t.nodeType) { const a = parseFloat(t.getAttribute('opacity')); if (!isNaN(a)) cur = a; }
        tl.fromTo(t, { opacity: cur }, { opacity: to, duration: dur, ease, immediateRender: false }, at);
        return;
      }
      const T = T3();
      matsOf(t).forEach((m) => {
        const f = o.from != null ? o.from : (m.userData.cm3RestOpacity != null ? m.userData.cm3RestOpacity : 1);
        tl.fromTo(m, { opacity: f }, { opacity: to, duration: dur, ease, immediateRender: false }, at);
        if (o.color) {
          const c = new T.Color(o.color);
          tl.fromTo(m.color, { r: m.color.r, g: m.color.g, b: m.color.b },
            { r: c.r, g: c.g, b: c.b, duration: dur, ease, immediateRender: false }, at);
        }
      });
    });
    return tl;
  };

  /* 16. pulse 落定脉冲（通用；R4：全画面级冲击全篇 ≤1–2 处，与 punch 合并计算）。
   * {ring: 3D 环（Torus 等，组件停放为 scale=scaleFrom + opacity 0）,
   *  target: 可选，落定回弹对象（3D Object3D / 2D wrap2D 视图 / 2D 元素）,
   *  at, scaleFrom=.6, scaleTo=1.4, up=.55, down=.45, peak=.9, pop=1.12}。
   * 3D 环：opacity 0→peak（up*0.45 内）+ scale 扩散（up）+ 淡出（down）。
   * target 回弹：基准 scale 在 tween 初始化时懒捕获（目标可能先经 grow 等动效才到达基准，
   *   构建时捕获会抓到停放值）；sin 包络 1→pop→1，双方向 seek 一致。
   * 2D 元素（非 wrap）无安全缩放原语，委托 CM.fx.accentPulse 透明度脉冲（不重复造）。 */
  CM3.pulse = function (tl, o) {
    o = o || {};
    const at = o.at || 0;
    const up = o.up != null ? o.up : 0.55, down = o.down != null ? o.down : 0.45;
    const peak = o.peak != null ? o.peak : 0.9;
    const s0 = o.scaleFrom != null ? o.scaleFrom : 0.6, s1 = o.scaleTo != null ? o.scaleTo : 1.4;
    const pop = o.pop != null ? o.pop : 1.12;
    if (o.ring) {
      const ring = o.ring;
      ring.scale.set(s0, s0, s0); // 停放：环收在起点
      matsOf(ring).forEach((m) => { m.transparent = true; m.opacity = 0; m.depthWrite = false; });
      matsOf(ring).forEach((m) => tl.fromTo(m, { opacity: 0 }, { opacity: peak, duration: up * 0.45, ease: 'power1.in', immediateRender: false }, at));
      tl.fromTo(ring.scale, { x: s0, y: s0, z: s0 },
        { x: s1, y: s1, z: s1, duration: up, ease: 'power1.out', immediateRender: false }, at);
      matsOf(ring).forEach((m) => tl.fromTo(m, { opacity: peak }, { opacity: 0, duration: down, ease: 'power1.out', immediateRender: false }, at + up * 0.55));
    }
    const tg = o.target;
    if (tg) {
      if (isView(tg) || (tg && tg.scale)) { // wrap2D / 3D 对象：懒捕获基准 + sin 回弹
        const st = isView(tg) ? tg.state : null;
        let base = null;
        const prog = { p: 0 };
        tl.fromTo(prog, { p: 0 }, {
          p: 1, duration: up * 0.5 + down, ease: 'none', immediateRender: false,
          onUpdate: () => {
            if (st) {
              if (!base) base = { sx: st.sx, sy: st.sy };
              const f = 1 + (pop - 1) * Math.sin(Math.PI * prog.p);
              st.sx = base.sx * f; st.sy = base.sy * f;
              tg.apply();
            } else {
              if (!base) base = { x: tg.scale.x, y: tg.scale.y, z: tg.scale.z };
              const f = 1 + (pop - 1) * Math.sin(Math.PI * prog.p);
              tg.scale.set(base.x * f, base.y * f, base.z * f);
            }
          },
        }, at);
      } else if (typeof tg === 'string' || tg.nodeType) { // 2D 元素：透明度脉冲（委托）
        if (!w.CM || !w.CM.fx) throw new Error('CM3.pulse: 2D element target needs cm-components.js loaded');
        w.CM.fx.accentPulse(tl, tg, { at, low: o.low != null ? o.low : 0.55, rest: 1, up: up * 0.5, down });
      }
    }
    return { at, up, down };
  };
})(window);
