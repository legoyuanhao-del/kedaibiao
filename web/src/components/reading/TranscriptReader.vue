<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { formatTimestamp } from '@/utils/format.js'
import { groupTranscript, searchTranscript, transcriptOriginal } from '@/utils/transcriptReading.js'

const props = defineProps({
  segments: { type: Array, required: true },
  text: String,
  chapters: Array,
  parts: Array,
  videoAt: { type: Function, required: true },
})

const query = ref('')
const list = ref(null)
const groups = computed(() => groupTranscript(props.segments, props.chapters, props.parts))
const original = computed(() => transcriptOriginal(groups.value, props.text))
const result = computed(() => searchTranscript(groups.value, original.value, query.value))
const searching = computed(() => Boolean(query.value.trim()))
const groupOpen = ref(new Set())
const searchOpen = ref(new Map())
watch(query, () => searchOpen.value.clear(), { flush: 'sync' })

function isOpen(id) {
  return searching.value ? (searchOpen.value.get(id) ?? result.value.expand) : groupOpen.value.has(id)
}

function saveOpen(event, id) {
  const open = event.target.open
  if (open === isOpen(id)) return
  if (searching.value) searchOpen.value.set(id, open)
  else if (open) groupOpen.value.add(id)
  else groupOpen.value.delete(id)
}

async function seekTo(seconds, isCurrent, fromChapter) {
  let target = null
  let first = null
  for (const group of groups.value) {
    for (const row of group.rows) {
      if (row.time === null) continue
      if (!first || row.time < first.row.time) first = { row, group }
      const matches = fromChapter ? row.time >= seconds && (!target || row.time < target.row.time)
        : row.time <= seconds && (!target || row.time >= target.row.time)
      if (matches) target = { row, group }
    }
  }
  if (!fromChapter) target ??= first
  if (!target || !isCurrent()) return
  query.value = ''
  groupOpen.value.add(target.group.id)
  await nextTick()
  if (!isCurrent() || !list.value) return
  const row = list.value.querySelector(`[data-transcript-index="${target.row.index}"]`)
  if (!row) return
  row.classList.add('highlight')
  setTimeout(() => row.classList.remove('highlight'), 2000)
  const rect = list.value.getBoundingClientRect()
  const rowRect = row.getBoundingClientRect()
  const top = rowRect.top - rect.top + list.value.scrollTop - rect.height / 2 + rowRect.height / 2
  list.value.scrollTo({ top: Math.max(0, top), behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}

defineExpose({ seekTo })
</script>

<template>
  <div v-if="groups.length || original" class="transcript-reader">
    <div class="transcript-search">
      <input v-model="query" type="search" aria-label="搜索字幕原话" placeholder="搜索字幕原话" />
      <small role="status" aria-live="polite">
        <template v-if="searching && result.original && groups.length">{{ result.count }} 条字幕 · 完整原文有匹配</template>
        <template v-else-if="result.count">{{ result.count }} 条{{ searching ? '匹配' : '原话' }}</template>
        <template v-else-if="searching && result.original">完整原文有匹配</template>
        <template v-else-if="searching">没有匹配的原话</template>
      </small>
    </div>
    <div ref="list" class="transcript-list">
      <details v-for="group in result.groups" :key="group.id" class="transcript-group"
        :open="isOpen(group.id)" @toggle="saveOpen($event, group.id)">
        <summary>
          <a v-if="videoAt(group.start)" :href="videoAt(group.start)" class="transcript-time"
            target="_blank" rel="noreferrer" @click.stop>{{ formatTimestamp(group.sourceStart) }}</a>
          <span v-else-if="group.sourceStart !== null" class="transcript-time">{{ formatTimestamp(group.sourceStart) }}</span>
          <span class="transcript-title">{{ group.title }} <small v-if="group.partLabel">{{ group.partLabel }}</small></span>
          <small class="transcript-count">{{ group.rows.length }} 条</small>
        </summary>
        <template v-if="isOpen(group.id)">
          <div v-for="row in group.rows" :key="row.index" class="transcript-row"
            :data-start="row.time" :data-transcript-index="row.index">
            <a v-if="videoAt(row.time)" :href="videoAt(row.time)" class="transcript-time"
              target="_blank" rel="noreferrer">{{ formatTimestamp(row.sourceTime) }}</a>
            <span v-else class="transcript-time">{{ row.sourceTime === null ? '' : formatTimestamp(row.sourceTime) }}</span>
            <span class="transcript-text">{{ row.text }}</span>
          </div>
        </template>
      </details>
      <details v-if="result.original && groups.length" :open="searching" class="transcript-group transcript-original">
        <summary>查看完整字幕原文</summary>
        <pre>{{ result.original }}</pre>
      </details>
      <pre v-else-if="result.original">{{ result.original }}</pre>
    </div>
  </div>
  <p v-else class="transcript-empty">暂无字幕原文。</p>
</template>

<style scoped>
.transcript-reader{min-width:0;overflow-wrap:anywhere}
.transcript-search{display:flex;align-items:center;flex-wrap:wrap;gap:4px 9px;margin:0 0 8px}
.transcript-search input{flex:1 1 10rem;min-width:0;max-width:28rem;color:var(--ui-text);background:var(--ui-surface,#fff);border:1px solid var(--paper-line,#dce3e9);border-radius:5px;padding:7px 9px;font:inherit}
.transcript-search small,.transcript-count,.transcript-title small,.transcript-empty{color:var(--paper-muted,#626e76)}
.transcript-search small:empty{display:none}
.transcript-list{max-height:60vh;overflow:auto;overscroll-behavior:contain;padding-right:5px}
.transcript-group{border-top:1px solid var(--paper-line,#e4e6e8)}
.transcript-group>summary{list-style:none;display:flex;align-items:baseline;gap:7px;padding:10px 2px;cursor:pointer}
.transcript-group>summary::-webkit-details-marker{display:none}
.transcript-group>summary:after{content:'＋';flex:none;margin-left:auto;color:var(--paper-muted,#626e76)}
.transcript-group[open]>summary:after{content:'−'}
.transcript-title{flex:1;min-width:0;font-weight:600}
.transcript-title small{white-space:nowrap;font-weight:400}
.transcript-count{flex:none;white-space:nowrap}
.transcript-row{display:grid;grid-template-columns:7ch minmax(0,1fr);gap:6px;font-size:.875rem;line-height:1.65;padding:4px 2px;border-top:1px solid var(--paper-line,#edf0f4)}
.transcript-row.highlight{background:var(--paper-secondary-soft,#eaf6fc)}
.transcript-time{flex:none;color:var(--paper-link,#00778a);font-size:.8125rem;font-variant-numeric:tabular-nums;white-space:nowrap}
a.transcript-time{text-decoration:underline;text-underline-offset:2px}
.transcript-text,pre{white-space:pre-wrap;overflow-wrap:anywhere}
pre{font:inherit;font-size:.875rem;margin:0;padding:3px 2px}
@media(max-width:767px){.transcript-list{max-height:65dvh}.transcript-group>summary{min-height:42px}}
</style>
