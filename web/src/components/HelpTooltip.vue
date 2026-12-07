<script setup>
import { ref, nextTick, onUnmounted, onDeactivated, useId } from 'vue'
import { tooltipPosition } from '@/utils/helpTooltip.js'
defineProps({ text: { type: String, default: '' }, label: { type: String, default: '说明' } })
const id = `help-${useId()}`
const trigger = ref(null), panel = ref(null), open = ref(false), position = ref({ visibility: 'hidden' })
let closeTimer, revision = 0
function locate() {
  if (!open.value || !trigger.value || !panel.value) return
  const a = trigger.value.getBoundingClientRect()
  if (a.bottom < 0 || a.top > innerHeight) { close(); return }
  const rect = tooltipPosition(a, panel.value.getBoundingClientRect(), { width: innerWidth, height: innerHeight })
  position.value = Object.fromEntries(Object.entries(rect).map(([k,v]) => [k, `${v}px`]))
}
async function show() {
  clearTimeout(closeTimer)
  const visit = ++revision
  open.value = true
  position.value = { visibility: 'hidden' }
  await nextTick()
  if (visit !== revision || !open.value) return
  locate()
  window.addEventListener('resize', locate)
  window.addEventListener('scroll', locate, true)
  document.addEventListener('pointerdown', outside)
  document.addEventListener('keydown', keydown)
}
function close() {
  ++revision; clearTimeout(closeTimer); open.value = false
  window.removeEventListener('resize', locate)
  window.removeEventListener('scroll', locate, true)
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('keydown', keydown)
}
function keepOpen() { clearTimeout(closeTimer) }
function leave() { clearTimeout(closeTimer); closeTimer = setTimeout(close, 120) }
function outside(e) { if (!trigger.value?.contains(e.target) && !panel.value?.contains(e.target)) close() }
function keydown(e) { if (e.key === 'Escape') close() }
function activate(e) {
  // 鼠标/键盘的 focus 已显示说明；触屏点击则可再次点按收起。
  if (e.pointerType === 'touch') { open.value ? close() : show() }
  else show()
}
onUnmounted(close); onDeactivated(close)
</script>
<template>
  <span class="help-anchor" @mouseenter="show" @mouseleave="leave">
    <button ref="trigger" type="button" class="help-trigger" :aria-label="label" :aria-describedby="open ? id : undefined" :aria-expanded="open" @pointerdown="e => { if (e.pointerType === 'touch') e.preventDefault() }" @focus="show" @blur="leave" @click.stop="activate">?</button>
    <Teleport to="body">
      <div v-if="open" :id="id" ref="panel" role="tooltip" class="light-help-tooltip" :style="position" @mouseenter="keepOpen" @mouseleave="leave"><slot>{{ text }}</slot></div>
    </Teleport>
  </span>
</template>
<style scoped>
.help-anchor{display:inline-flex;vertical-align:middle;flex:none;line-height:1;margin-left:5px}
.help-anchor .help-trigger{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;min-height:0;padding:0;margin:0;border:1px solid #b9c7d1;border-radius:50%;background:#f8fafb;color:#657785;font:500 11px/1 sans-serif;cursor:help}
.help-anchor .help-trigger:focus-visible{outline:2px solid #009bd3;outline-offset:2px}
.light-help-tooltip{position:fixed;z-index:10000;width:268px;box-sizing:border-box;padding:12px 14px;border:1px solid #dce4e9;border-radius:8px;background:#fcfdfe;color:#40515f;box-shadow:0 5px 20px #243b531c;font:400 13px/1.8 system-ui,sans-serif;overflow:auto;overflow-wrap:anywhere;white-space:normal;text-align:left}
.light-help-tooltip :deep(p){margin:0 0 9px}.light-help-tooltip :deep(p:last-child){margin-bottom:0}.light-help-tooltip :deep(strong){font-weight:650;color:#2f4657}
</style>
