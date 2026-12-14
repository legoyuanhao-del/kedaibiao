<script setup>
// 时间线 / 思想演进：纵向时间轴（time_or_stage 可为阶段名而非日期）
import { inject, ref } from 'vue'
const mobile = inject('mobileDetailReading', ref(false))
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})
</script>

<template>
  <div class="tl">
    <div v-for="(item, idx) in component.items" :key="idx" class="tl-item">
      <div class="tl-rail" aria-hidden="true"><span class="tl-dot" /></div>
      <div class="tl-content">
        <header class="tl-head">
          <span class="tl-stage">{{ item.time_or_stage }}</span>
          <span v-if="item.title !== item.time_or_stage" class="tl-title">{{ item.title }}</span>
        </header>
        <p class="tl-desc">{{ item.description }}</p>
        <p v-if="item.background" class="tl-meta">背景：{{ item.background }}</p>
        <p v-if="item.turning_point" class="tl-meta">转折：{{ item.turning_point }}</p>
        <p v-if="item.impact" class="tl-meta">影响：{{ item.impact }}</p>
        <NestedChildren v-if="!mobile" :children="item.children || []" />
      </div>
      <NestedChildren v-if="mobile" :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.tl { display: grid; }
.tl-item {
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr);
  gap: 0;
}
.tl-rail {
  position: relative;
  display: flex;
  justify-content: center;
}
.tl-rail::before {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--paper-soft, #dce5e8);
}
.tl-item:first-child .tl-rail::before { top: 6px; }
.tl-item:last-child .tl-rail::before { bottom: calc(100% - 9px); }
.tl-dot {
  position: relative;
  z-index: 1;
  margin-top: 5px;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--blue, #00aeec);
  box-shadow: none;
}
.tl-item:nth-child(even) .tl-dot { background: var(--pink, #fb7299); }
.tl-content { padding-bottom: 15px; min-width: 0; }
.tl-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 7px;
}
.tl-stage {
  flex: none;
  font-size: 0.8125rem;
  font-weight: 800;
  color: var(--t1, #18191c);
  padding: 0;
}
.tl-title { font-size: 0.8125rem; font-weight: 700; color: var(--t1, #18191c); }
.tl-desc {
  margin: 4px 0 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t1, #18191c);
}
.tl-meta {
  margin: 4px 0 0;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--t3, #9499a0);
}
</style>
