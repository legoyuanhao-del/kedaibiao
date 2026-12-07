<script setup>
// 因果链：有序链条，环间箭头
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})
</script>

<template>
  <div class="chain">
    <template v-for="(item, idx) in component.items" :key="idx">
      <div class="chain-link">
        <div class="chain-label">{{ item.label }}</div>
        <div class="chain-fields">
          <div class="chain-field">
            <span class="chain-tag tag-cause">起因</span>
            <span class="chain-text">{{ item.input_or_cause }}</span>
          </div>
          <div class="chain-field">
            <span class="chain-tag tag-mech">机制</span>
            <span class="chain-text">{{ item.mechanism }}</span>
          </div>
          <div class="chain-field">
            <span class="chain-tag tag-result">结果</span>
            <span class="chain-text">{{ item.result }}</span>
          </div>
          <p v-if="item.conditions" class="chain-conditions">条件：{{ item.conditions }}</p>
        </div>
        <NestedChildren :children="item.children || []" />
      </div>
      <div v-if="idx < component.items.length - 1" class="chain-arrow" aria-hidden="true">↓</div>
    </template>
  </div>
</template>

<style scoped>
.chain { display: flex; flex-direction: column; }
.chain-link {
  border: 1px solid var(--line, #e3e5e7);
  border-left: 4px solid var(--pink, #fb7299);
  border-radius: 10px;
  background: var(--surface, #fff);
  overflow: hidden;
}
.chain-label {
  padding: 8px 12px;
  background: var(--pink-soft, #ffeef3);
  border-bottom: 1px solid var(--line, #e3e5e7);
  font-size: 0.8125rem;
  font-weight: 700;
  color: var(--t1, #18191c);
}
.chain-fields { padding: 4px 12px 10px; }
.chain-field {
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
  padding-top: 8px;
}
.chain-tag {
  font-size: 0.6875rem;
  font-weight: 700;
  text-align: center;
  padding: 2px 0;
  border-radius: 6px;
  color: #fff;
}
.tag-cause { background: var(--pink, #fb7299); }
.tag-mech { background: var(--paper-link, #3b82f6); }
.tag-result { background: var(--paper-success, #10b981); }
.chain-text {
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t1, #18191c);
  min-width: 0;
}
.chain-conditions {
  margin: 8px 0 0;
  font-size: 0.75rem;
  color: var(--t3, #9499a0);
}
.chain-link .cc-nested, .chain-link :deep(.cc-nested) { margin: 0 12px 10px; }
.chain-arrow {
  align-self: center;
  color: var(--pink, #fb7299);
  font-size: 1.125rem;
  line-height: 1;
  padding: 4px 0;
}

@container (max-width: 680px) {
  .chain-field { grid-template-columns: 1fr; gap: 4px; }
  .chain-tag { justify-self: start; padding: 2px 8px; }
}
</style>
