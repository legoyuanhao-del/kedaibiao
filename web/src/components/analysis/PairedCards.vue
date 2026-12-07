<script setup>
// 成对卡：左右对照布局
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})
</script>

<template>
  <div class="pairs">
    <div v-for="(item, idx) in component.items" :key="idx" class="pair-item">
      <div class="pair-grid">
        <div class="pair-cell pair-left">
          <div class="pair-label">{{ item.left_label }}</div>
          <p class="pair-content">{{ item.left_content }}</p>
        </div>
        <div class="pair-relation" aria-hidden="true"><span>{{ item.relation }}</span></div>
        <div class="pair-cell pair-right">
          <div class="pair-label">{{ item.right_label }}</div>
          <p class="pair-content">{{ item.right_content }}</p>
        </div>
      </div>
      <NestedChildren :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.pairs { display: grid; gap: 12px; }
/* U2：中间关系列宽度随内容自适应——短关系只占自然宽度（不再是 72px 起跳），
   长关系在 24ch 封顶内换行（不再被 110px 挤成竖条）；左右列 1fr 吃剩余宽度。 */
.pair-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(min-content, max-content) minmax(0, 1fr);
  gap: 10px;
  align-items: stretch;
}
.pair-cell {
  min-width: 0;
  border: 0;
  border-top: 4px solid var(--pink, #fb7299);
  border-radius: 0;
  background: var(--paper-accent-soft, #fff6f8);
  padding: 10px 12px;
}
.pair-left { border-color: var(--pink, #fb7299); }
.pair-right { border-color: var(--blue, #00aeec); background: var(--paper-soft, #f2fbfe); }
.pair-label {
  font-size: 0.8125rem;
  font-weight: 700;
  color: var(--t1, #18191c);
  margin-bottom: 4px;
}
.pair-content {
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t2, #61666d);
  word-break: break-word;
  overflow-wrap: anywhere;
}
.pair-relation {
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  max-width: 24ch;
}
.pair-relation span {
  font-size: 0.6875rem;
  font-weight: 700;
  color: var(--t2, #61666d);
  background: var(--surface-2, #f6f7f8);
  border: 1px solid var(--line, #e3e5e7);
  padding: 3px 8px;
  border-radius: 999px;
  text-align: center;
  line-height: 1.4;
  overflow-wrap: anywhere; /* 真实数据的 relation 可能是长句，不能 nowrap 撑破布局 */
}

@container (max-width: 700px) {
  .pair-grid { grid-template-columns: 1fr; }
  .pair-relation { justify-content: flex-start; max-width: none; }
}
</style>
