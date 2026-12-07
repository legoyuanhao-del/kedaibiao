"""Reproducible observation-only derivative. Never edits the pinned mother engine."""
import argparse
import hashlib
from pathlib import Path

SOURCE_SHA = '9141fecc75dead2c4f6a1cefd8282144eaaecc5d3418ce6f567dbddb573693ab'


def derive(raw):
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError('engine mother SHA mismatch')
    text = raw.decode()
    def replace(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError('unexpected engine source structure')
        text = text.replace(old, new)
    replace('  const num =', '''  // Observation-only v1. All original waits, return values and timeouts remain.
  let observationSeekId = 0, observationCount = 0;
  const observation = (ctx, phase, outcome) => {
    try {
      if (!ctx || observationCount >= 2000) return;
      const at = performance.now(), elapsed = at - ctx.start;
      if (!(at >= 0 && at <= 86400000 && elapsed >= 0 && elapsed <= 86400000 && Number.isFinite(ctx.t) && ctx.t >= 0 && ctx.t <= 86400)) return;
      observationCount++;
      window.dispatchEvent(new CustomEvent('cm:engine-observation', {detail: {
        seekId: ctx.seekId, phase, at, elapsed, t: ctx.t, outcome
      }}));
    } catch (_) { /* observation cannot change the engine result */ }
  };
  const observationProfile = (ctx) => {
    try {
      if (observationCount >= 2000) return;
      observationCount++;
      window.dispatchEvent(new CustomEvent('cm:engine-profile', {detail: {
        seekId: ctx.seekId, startedAt: performance.timeOrigin + ctx.start,
        settleMs: SETTLE_MS, paintMs: 5000,
        sourceSha256: '9141fecc75dead2c4f6a1cefd8282144eaaecc5d3418ce6f567dbddb573693ab'
      }}));
    } catch (_) { /* profile observation cannot change the engine result */ }
  };
  const observationContext = (seekId, t) => ({seekId, t, start: performance.now()});

  const num =''')
    replace('  async function settled() {', '  async function settled(ctx = observationContext(0, 0)) {')
    replace("      await within(document.fonts.ready, SETTLE_MS, 'loading fonts');", "      observation(ctx, 'fonts-wait', 'wait');\n      await within(document.fonts.ready, SETTLE_MS, 'loading fonts');\n      observation(ctx, 'fonts-done', 'ok');")
    replace('      const waiting = Object.values(window.__hf.buildReady).filter(Boolean);', "      observation(ctx, 'buildReady-wait', 'wait');\n      const waiting = Object.values(window.__hf.buildReady).filter(Boolean);")
    replace("      await within(Promise.all(waiting), SETTLE_MS, 'the composition\\'s ready promises (window.__hf.buildReady)');", "      await within(Promise.all(waiting), SETTLE_MS, 'the composition\\'s ready promises (window.__hf.buildReady)');\n      observation(ctx, 'buildReady-done', 'ok');\n      observation(ctx, 'images-wait', 'wait');")
    replace("      if (document.fonts.status !== 'loading') break;", "      observation(ctx, 'images-done', 'ok');\n      if (document.fonts.status !== 'loading') break;")
    replace('  async function seek(t) {\n    state.t = t;', "  async function seek(t) {\n    const ctx = observationContext(++observationSeekId, t);\n    observationProfile(ctx);\n    observation(ctx, 'seek-start', 'wait');\n    try {\n    observation(ctx, 'timeline-wait', 'wait');\n    state.t = t;")
    replace('    for (const el of videos()) await syncVideo(el, t);', "    observation(ctx, 'timeline-done', 'ok');\n    observation(ctx, 'media-wait', 'wait');\n    for (const el of videos()) await syncVideo(el, t);")
    replace('    await settled();\n    await raf2();', "    observation(ctx, 'media-done', 'ok');\n    await settled(ctx);\n    observation(ctx, 'raf-wait', 'wait');\n    await raf2();\n    observation(ctx, 'raf-done', 'ok');\n    observation(ctx, 'seek-resolve', 'ok');\n    } catch (error) { observation(ctx, 'seek-reject', 'error'); throw error; }")
    return text.encode()

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('target', type=Path)
    args = p.parse_args()
    result = derive(args.source.read_bytes())
    args.target.parent.mkdir(parents=True, exist_ok=True)
    args.target.write_bytes(result)
    print(hashlib.sha256(result).hexdigest())
