<script setup>
// 证据分级：status 五色徽章
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})

const STATUS_META = {
  verified: { label: '已确证', cls: 'ev-verified' },
  supported: { label: '有支撑', cls: 'ev-supported' },
  uncertain: { label: '待核验', cls: 'ev-uncertain' },
  disputed: { label: '有争议', cls: 'ev-disputed' },
  opinion: { label: '作者观点', cls: 'ev-opinion' },
}

function statusMeta(status) {
  return STATUS_META[String(status || '').trim()] || { label: status || '未知', cls: 'ev-unknown' }
}
</script>

<template>
  <div class="ev-list">
    <div v-for="(item, idx) in component.items" :key="idx" class="ev-item" :class="statusMeta(item.status).cls">
      <div class="ev-main">
        <span class="ev-badge">{{ statusMeta(item.status).label }}</span>
        <div class="ev-body">
          <p class="ev-claim">{{ item.claim }}</p>
          <p class="ev-explanation">{{ item.explanation }}</p>
          <p v-if="item.evidence" class="ev-meta">证据：{{ item.evidence }}</p>
          <p v-if="item.source" class="ev-meta">来源：{{ item.source }}</p>
          <p v-if="item.limitations" class="ev-meta">局限：{{ item.limitations }}</p>
        </div>
      </div>
      <NestedChildren :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.ev-list { display: grid; gap: 8px; }
.ev-item {
  --ev-state: var(--ui-success);
  border: 0;
  border-left: 7px solid var(--ev-state);
  border-radius: 0;
  background: linear-gradient(90deg, color-mix(in srgb, var(--ev-state) 6%, var(--ui-card)), var(--ui-card) 45%);
  padding: 12px 14px;
}
.ev-main {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}
.ev-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  height: auto;
  padding: 0;
  border-radius: 0;
  font-size: 0.75rem;
  font-weight: 800;
  white-space: nowrap;
}
.ev-body { min-width: 0; }
.ev-claim {
  margin: 2px 0 0;
  font-size: 0.8125rem;
  font-weight: 700;
  line-height: 1.6;
  color: var(--t1, #18191c);
}
.ev-explanation {
  margin: 4px 0 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t2, #61666d);
}
.ev-meta {
  margin: 3px 0 0;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--t3, #9499a0);
}
.ev-verified { --ev-state: var(--green, #2f9e44); }
.ev-verified .ev-badge { color: var(--green, #2f9e44); }
.ev-supported { --ev-state: var(--blue, #00aeec); }
.ev-supported .ev-badge { color: var(--paper-link, #087ea4); }
.ev-uncertain { --ev-state: var(--amber, #f59f00); }
.ev-uncertain .ev-badge { color: var(--paper-link, #a05a00); }
.ev-disputed { --ev-state: var(--red, #f85f4e); }
.ev-disputed .ev-badge { color: var(--paper-accent-hover, #b91c1c); }
.ev-opinion { --ev-state: var(--purple, #8b5cf6); }
.ev-opinion .ev-badge { color: var(--paper-contrast-ink, #6d28d9); }
.ev-unknown { --ev-state: var(--line, #e3e5e7); }
.ev-unknown .ev-badge { color: var(--t2, #61666d); }

@container (max-width: 680px) {
  .ev-main { grid-template-columns: 1fr; gap: 6px; }
  .ev-badge { justify-self: start; }
}
</style>
