<script setup>
// 首次打开才挂载；健康切签暂停并保留实例，失败切回才重载。
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import DynamicMotionFrame from './DynamicMotionFrame.vue'
import { staticMotionArticle } from '@/utils/motionPresentation.js'
import { dynamicMotionCandidates, verifiedContentForm } from '@/utils/componentMotionRegistry.js'
const emit = defineEmits(['display-state','jump-section'])
const props = defineProps({ entries: { type: Array, required: true }, sourceKey: { type: String, required: true }, active: { type: Boolean, default: true }, mode:{type:String,default:'full'}, allowSectionJump:{type:Boolean,default:false} })
const validEntries = computed(() => props.entries.filter(e => e?.transport === 'isolated'
  ? dynamicMotionCandidates([e], e.analysisId).length === 1
  : !!staticMotionArticle(e)))
const activeIdx = ref(0)
const activeEntry = computed(() => validEntries.value[activeIdx.value] || null)
const dynamicRef = ref(null)
const boxRef = ref(null)
const height = ref(400)

let observer, measureFrame
function measure() {
  if (!props.active) return
  cancelAnimationFrame(measureFrame)
  measureFrame = requestAnimationFrame(() => {
    if (!boxRef.value) return
    const viewport = window.visualViewport
    const bottom = (viewport?.offsetTop || 0) + (viewport?.height || window.innerHeight) - (parseFloat(getComputedStyle(document.body).marginBottom) || 0) - 2
    const available = Math.max(0, Math.floor(bottom - boxRef.value.getBoundingClientRect().top))
    if (verifiedContentForm(activeEntry.value) && activeEntry.value.contentForm.framework === 'motion-picture-form/v1') {
      // Picture-form works share the accepted native frame; preserve the
      // original 720x1120 / 1120x720 scene and camera without cropping it.
      const width = Math.max(0, boxRef.value.clientWidth - 2)
      const chrome = 40 // one 38px toolbar + border
      const ratio = width > available - chrome ? 720 / 1120 : 1120 / 720
      height.value = Math.min(available, Math.ceil(width * ratio + chrome))
    } else height.value = available
  })
}
function arm() {
  emit('display-state', {canTheme:false,canAccent:false,theme:'light',accent:0})

  nextTick(measure)
}
function toggleTheme() { dynamicRef.value?.toggleTheme() }
function cycleAccent() { dynamicRef.value?.cycleAccent() }
defineExpose({ toggleTheme, cycleAccent })
watch(() => props.active, active => {
  if (active) nextTick(measure)
}, { flush: 'post' })
watch(() => props.sourceKey, () => { activeIdx.value = 0 })
watch([() => props.sourceKey, () => activeEntry.value?.playerPath], arm)
onMounted(() => { observer = new ResizeObserver(measure); for (const el of [boxRef.value, boxRef.value?.closest('.detail')?.querySelector('.sticky-head'), document.querySelector('[data-mobile-detail-header]')]) if (el) observer.observe(el); window.visualViewport?.addEventListener('resize', measure); window.addEventListener('resize', measure); window.addEventListener('orientationchange', measure); arm() })
onBeforeUnmount(() => { observer?.disconnect(); cancelAnimationFrame(measureFrame); window.visualViewport?.removeEventListener('resize', measure); window.removeEventListener('resize', measure); window.removeEventListener('orientationchange', measure) })
</script>

<template>
  <section class="motion-reader">
    <div v-if="validEntries.length > 1" class="motion-switch" aria-label="选择动画">
      <button v-for="(entry,index) in validEntries" :key="entry.playerPath + entry.title" :class="{on:index === activeIdx}" @click="activeIdx = index">{{ entry.title }}</button>
    </div>
    <div v-if="activeEntry" ref="boxRef" class="motion-frame-box" :style="{height:height+'px'}">
      <DynamicMotionFrame ref="dynamicRef" :allow-section-jump="allowSectionJump" @jump-section="emit('jump-section', $event)" @display-state="emit('display-state', $event)" :key="(activeEntry.artifactId || activeEntry.playerPath) + ':' + sourceKey" :entry="activeEntry" :mode="mode" :source-key="sourceKey" :active="active" />
    </div>
    <div v-else class="motion-error" role="status">动画暂时无法播放；官方解读仍可完整阅读。</div>
  </section>
</template>

<style scoped>
.motion-reader{min-width:0;margin-bottom:0}
.motion-frame-box{box-sizing:border-box;min-width:0;border:1px solid var(--ui-line);border-radius:10px;overflow:hidden;background:var(--ui-card)}
.motion-switch{display:flex;flex-wrap:wrap;gap:6px;padding:6px 0}
.motion-switch button{padding:5px 10px;font-size:.75rem;border:1px solid var(--ui-line);border-radius:12px;background:var(--ui-card);color:var(--ui-secondary);cursor:pointer}
.motion-switch button.on{color:var(--ui-second);border-color:currentColor}
.motion-error{padding:12px;border:1px dashed var(--ui-line);font-size:.8125rem;border-radius:8px}
.motion-error button{margin-right:8px}
</style>
