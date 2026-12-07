<script setup>
// 步骤流程：编号步骤列表
import { inject, ref } from 'vue'
const mobile = inject('mobileDetailReading', ref(false))
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})
</script>

<template>
  <div class="steps">
    <div v-for="(item, idx) in component.items" :key="idx" class="step">
      <div class="step-num">{{ item.step_no }}</div>
      <div class="step-main">
        <h4 class="step-title">{{ item.title }}</h4>
        <p class="step-action">{{ item.action }}</p>
        <p v-if="item.goal" class="step-meta">目标：{{ item.goal }}</p>
        <p v-if="item.result" class="step-meta">产出：{{ item.result }}</p>
        <p v-if="item.cautions" class="step-cautions">注意：{{ item.cautions }}</p>
        <NestedChildren v-if="!mobile" :children="item.children || []" />
      </div>
      <NestedChildren v-if="mobile" :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.steps {
  position: relative;
  display: grid;
  gap: 4px;
  margin-left: 3px;
}
.steps::before {
  content: '';
  position: absolute;
  left: 10px;
  top: 16px;
  bottom: 16px;
  border-left: 2px solid var(--ui-accent-line);
}
.step {
  position: relative;
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  padding: 4px 0 12px;
}
.step-num {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--pink-soft, #ffeef3);
  color: var(--pink-press, #e85d86);
  font-size: 0.75rem;
  font-weight: 900;
}
.step-main { min-width: 0; }
.step-title { margin: 2px 0 4px; font-size: 0.875rem; color: var(--t1, #18191c); }
.step-action {
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t1, #18191c);
}
.step-meta {
  margin: 3px 0 0;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--t3, #9499a0);
}
.step-cautions {
  margin: 3px 0 0;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--paper-link, #a05a00);
}
</style>
