<script setup>
import '@/styles/mobile-reading.css'
import { computed, inject } from 'vue'
import { parseSummaryJson } from '@/utils/overview.js'
import { fieldLines, legacyClaimTargets } from '@/utils/legacyReading.js'
import ReadingDirectoryRows from '@/components/reading/ReadingDirectoryRows.vue'

const props = defineProps({
  sections: { type: Array, default: () => [] },
  contentJson: { type: [String, Object], default: null },
})

const emit = defineEmits(['locate'])
const mobile = inject('mobileReadOnly', false)
const FIELDS = [
  { key: '主题', label: '主题' },
  { key: '背景', label: '背景', legacy: true },
  { key: '视频结构', label: '视频结构' },
  { key: '逻辑来源', label: '逻辑来源' },
  { key: '核心论点', label: '核心论点' },
  { key: '例子细节', label: '例子细节', legacy: true },
  { key: '视频关键论点', label: '视频关键论点', legacy: true },
]

const data = computed(() => {
  const parsed = parseSummaryJson(props.contentJson)
  return parsed?.['标准总结'] || parsed || {}
})
// 当前速览只生成四项。历史产物明确保存的额外字段仍按原样展示。
const visibleFields = computed(() =>
  FIELDS.filter((field) => !field.legacy || Object.hasOwn(data.value, field.key)),
)

const claimTargets = computed(() => legacyClaimTargets(data.value, props.sections))
function claimTarget(field, line) {
  return field.key === '核心论点' ? claimTargets.value.get(line) : null
}
</script>

<template>
  <details v-if="sections.length" class="legacy-contents" data-reading-directory>
    <summary>全文目录</summary>
    <ReadingDirectoryRows :entries="sections" current-id="" @navigate="emit('locate', $event)" />
  </details>
  <div v-if="!mobile" class="overview-editorial">
    <section v-for="(field, index) in visibleFields" :key="field.key" class="overview-section" >
      <header><span class="overview-number">{{ String(index + 1).padStart(2, '0') }}</span><h3>{{ field.label }}</h3></header>
      <div v-if="fieldLines(data[field.key]).length" class="overview-copy"><p v-for="(line, idx) in fieldLines(data[field.key])" :key="idx">
          {{ line }}<button v-if="claimTarget(field, line)" type="button" class="legacy-locate"
            title="在全文中定位" aria-label="在全文中定位" @click="emit('locate', claimTarget(field, line), line)">↗</button>
        </p></div>
      <p v-else class="overview-missing">暂无{{ field.label }}</p>
    </section>
  </div>
  <div v-else class="struct-v2">
    <details
      v-for="field in visibleFields"
      :key="field.key"
      class="struct-fold"
      :open="fieldLines(data[field.key]).length > 0"
    >
      <summary>{{ field.label }}</summary>
      <div v-if="fieldLines(data[field.key]).length" class="struct-body">
        <p v-for="(line, idx) in fieldLines(data[field.key])" :key="idx">
          {{ line }}<button v-if="claimTarget(field, line)" type="button" class="legacy-locate"
            title="在全文中定位" aria-label="在全文中定位" @click="emit('locate', claimTarget(field, line), line)">↗</button>
        </p>
      </div>
      <div v-else class="struct-empty">暂无{{ field.label }}</div>
    </details>
  </div>
</template>

<style scoped>
.legacy-contents{margin:0 0 12px;border:1px solid var(--ui-line);border-radius:8px}
.legacy-contents summary{padding:8px 12px;color:var(--ui-second);cursor:pointer;font-size:.875rem}
.legacy-contents :deep(.directory-rows){max-height:16rem;overflow:auto;padding:0 12px 8px}
.legacy-locate{color:var(--ui-second);background:var(--ui-soft);border:1px solid var(--ui-line);border-radius:6px;cursor:pointer;min-width:30px;min-height:28px;margin-inline-start:6px}
.legacy-locate:focus-visible{outline:2px solid var(--ui-focus);outline-offset:2px}
@media(max-width:767px){.legacy-locate{min-width:34px;min-height:34px}}

.struct-v2 {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.struct-fold {
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  overflow: hidden;
  background: var(--ui-card);
}
.struct-fold summary {
  padding: 10px 14px;
  font-size: 0.875rem;
  font-weight: 500;
  cursor: pointer;
  color: var(--ui-text);
  background: var(--ui-soft);
  list-style: none;
  display: flex;
  align-items: center;
  gap: 6px;
}
.struct-fold summary::-webkit-details-marker {
  display: none;
}
.struct-fold summary::before {
  content: '▸';
  font-size: 0.625rem;
  color: var(--ui-muted);
  transition: transform 0.15s;
}
.struct-fold[open] > summary::before {
  transform: rotate(90deg);
}
.struct-body {
  padding: 12px 14px;
  font-size: 0.8125rem;
  line-height: 1.7;
  color: var(--ui-text);
}
.struct-body p {
  margin: 0 0 6px;
}
.struct-body p:last-child {
  margin-bottom: 0;
}
.struct-empty {
  padding: 12px 14px;
  font-size: 0.8125rem;
  color: var(--ui-muted);
}
.overview-editorial{display:grid;gap:0;padding:4px 6px;color:var(--paper-text, #364759)}
.overview-section{padding:18px 6px;border-bottom:1px solid var(--paper-line, #e8edef)}.overview-section:last-child{border:0}
.overview-section header{display:flex;align-items:center;gap:12px;margin-bottom:8px}.overview-section h3{font-size:16px;color:var(--paper-text, #243b4b);margin:0;font-weight:650}
.overview-number{font-size:11px;letter-spacing:1px;color:var(--paper-link, #0088a8);border-left:3px solid var(--paper-secondary-line, #9cd9e0);padding-left:9px;font-variant-numeric:tabular-nums}
.overview-copy{padding-left:35px;font-size:14px;line-height:1.85;max-width:76ch}.overview-copy p{margin:0 0 6px}.overview-copy p:last-child{margin-bottom:0}
.overview-missing{color:var(--paper-muted, #8b99a4);font-size:13px;margin:0 0 0 35px}
</style>
