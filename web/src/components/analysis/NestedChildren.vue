<script setup>
// item.children（第二层子组件）渲染。用异步组件打断与 ComponentCard 的循环引用。
import { computed, defineAsyncComponent, inject, ref } from 'vue'

const mobile = inject('mobileDetailReading', ref(false))
const path = inject('mobileReadingPath', computed(() => []))

const ComponentCard = defineAsyncComponent(() => import('./ComponentCard.vue'))

defineProps({
  children: { type: Array, default: () => [] },
})
</script>

<template>
  <div v-if="children.length" class="cc-nested">
    <p v-if="mobile" class="mobile-child-path">属于：{{ path.join(' › ') }}</p>
    <ComponentCard
      v-for="(child, idx) in children"
      :key="child.component_id || idx"
      :component="child"
      nested
    />
  </div>
</template>

<style scoped>
/* 子卡片从属视觉：缩进 + 左侧竖线 + 内嵌底色（任务书 §4b） */
.cc-nested {
  margin-top: 10px;
  padding: 10px 12px;
  border-left: 3px solid var(--ui-accent-soft);
  border-radius: 8px;
  background: var(--ui-soft);
  display: grid;
  gap: 10px;
  overflow-x: auto;
}
.cc-nested :deep(.component-card) {
  box-shadow: none;
  font-size: 0.8125rem;
}
</style>
