<script setup>
import { readingCue } from '@/utils/readingCues.js'
import { ref } from 'vue'
import { formatTimestamp } from '@/utils/format.js'
import { transcriptTime } from '@/utils/transcriptReading.js'
defineProps({ sections: { type: Array, required: true }, source: String, hasTranscript: Boolean })
defineEmits(['transcript'])
const root = ref(null)
const all = ref(false)
function update(event) {
  const row = event?.target
  if (row?.tagName === 'DETAILS' && row.open) readingCue(row.querySelector(':scope > div'), 'reveal')
  const rows = root.value?.querySelectorAll('details')
  all.value = Boolean(rows?.length && [...rows].every(el => el.open))
}
function toggleAll() {
  const next = !all.value
  root.value.querySelectorAll('details').forEach(row => { row.open = next })
  update()
}
</script>
<template>
  <div ref="root" class="timeline" @toggle.capture="update">
    <header>时间章节 · {{ source }}<button type="button" @click="toggleAll">{{ all ? '全部收起' : '全部展开' }}</button></header>
    <template v-for="(chapter,i) in sections" :key="i">
      <details v-if="chapter.part_outline?.length || (hasTranscript && chapter.timestamp !== null)">
        <summary><button v-if="chapter.timestamp !== null" type="button" class="time-link" :data-seek="chapter.timestamp" @click.prevent>{{ formatTimestamp(chapter.timestamp) }}</button>
          <strong>{{ chapter.title || '未命名章节' }}</strong></summary>
        <div v-for="(part,j) in chapter.part_outline" :key="j">
          <button v-if="transcriptTime(part.timestamp) !== null" type="button" class="time-link" :data-seek="transcriptTime(part.timestamp)">{{ formatTimestamp(transcriptTime(part.timestamp)) }}</button>
          <span>{{ part.content }}</span>
        </div>
        <div v-if="hasTranscript && chapter.timestamp !== null">
          <button type="button" @click="$emit('transcript', chapter.timestamp)">查看本章字幕</button>
        </div>
      </details>
      <div v-else class="chapter-title">
        <button v-if="chapter.timestamp !== null" type="button" class="time-link" :data-seek="chapter.timestamp">{{ formatTimestamp(chapter.timestamp) }}</button>
        <strong>{{ chapter.title || '未命名章节' }}</strong>
      </div>
    </template>
  </div>
</template>
<style scoped>
.timeline{line-height:1.7;font-size:15px;overflow-wrap:anywhere}
header,summary,details>div,.chapter-title{display:flex;gap:12px;align-items:baseline}
header{justify-content:space-between;font-size:13px;color:var(--paper-muted,#707578);margin:15px 0 7px}
details,.chapter-title{border-top:1px solid var(--paper-line,#e4e6e8)}
summary,.chapter-title{list-style:none;padding:13px 0}
summary{cursor:pointer}
summary::-webkit-details-marker{display:none}
summary:after{content:'＋';margin-left:auto}
details[open]>summary:after{content:'−'}
details>div{padding:0 0 12px;font-size:.95em}
button{font:inherit;font-size:13px;font-variant-numeric:tabular-nums;color:var(--paper-link,#00778a);padding:0;cursor:pointer;background:none;border:0;flex-shrink:0}
button:hover{text-decoration:underline}
</style>
