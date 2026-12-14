<script setup>
// 核心洞见：用小标题与细线区分组件，正文沿用笔记阅读层级。
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})
</script>

<template>
  <div class="insight-list">
    <div v-for="(item, idx) in component.items" :key="idx" class="insight-item">
      <p class="insight-statement">{{ item.statement }}</p>
      <p v-if="item.explanation" class="insight-explanation">{{ item.explanation }}</p>
      <p v-if="item.conditions" class="insight-conditions">适用条件：{{ item.conditions }}</p>
      <NestedChildren :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.insight-list { display:grid; gap:12px; }
.insight-item { min-width:0; padding:12px 16px; border-inline-start:2px solid var(--paper-contrast-ink,#745376); background:color-mix(in srgb,var(--ui-card,#fff) 94%,var(--paper-contrast-ink,#745376)); text-align:start; color:var(--ui-prose,var(--ui-text,#2e2924)); }
.insight-statement { margin:0; font-size:.9375rem; font-weight:400; line-height:1.85; color:inherit; overflow-wrap:anywhere; white-space:pre-line; }
.insight-explanation { margin:8px 0 0; font-size:.875rem; line-height:1.8; color:inherit; }
.insight-conditions { margin:8px 0 0; font-size:.8125rem; line-height:1.75; color:var(--paper-contrast-ink,#745376); }
</style>
