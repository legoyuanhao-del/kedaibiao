<script setup>
// 核心洞见卡：强调框 / 大字引言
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
.insight-list { display: grid; gap: 10px; }
.insight-item {
  width: fit-content;
  max-width: min(680px, 100%);
  justify-self: center;
  padding: 14px 20px;
  border-top: 2px solid var(--pink, #fb7299);
  border-bottom: 2px solid var(--ui-accent-line);
  outline: 1px solid var(--paper-accent-line, #ffd4df);
  outline-offset: 3px;
  background: var(--ui-conclusion);
  text-align: center;
}
.insight-statement {
  margin: 0;
  font-size: 0.9375rem;
  font-weight: 700;
  line-height: 1.7;
  color: var(--ui-conclusion-ink);
}
.insight-explanation {
  margin: 6px 0 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--paper-conclusion-ink, #61666d);
}
.insight-conditions {
  margin: 6px 0 0;
  font-size: 0.75rem;
  color: var(--paper-conclusion-ink, #9499a0);
}

:global(html[data-theme="warm-paper"] .reader-shell .cc-type-insight_card > .insight-list > .insight-item) {
  width: auto;
  max-width: none;
  justify-self: stretch;
  padding: 0;
  border: 0;
  outline: 0;
  text-align: start;
}
</style>
