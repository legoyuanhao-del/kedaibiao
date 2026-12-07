<script setup>
import { computed, inject, ref } from 'vue'

const mobile = inject('mobileDetailReading', ref(false))

const props = defineProps({ component: { type: Object, required: true } })

// 短的递进节点在桌面双栏里横排更容易一眼看出“前后关系”。
// 内容一旦较长，仍按容器宽度改为纵向，避免挤成窄列。
const isCompact = computed(() => {
  const items = props.component?.items || []
  return items.length >= 2
    && items.length <= 5
    && items.every((item) => String(item?.title || '').length <= 18 && String(item?.content || '').length <= 42)
})
</script>

<template>
  <div class="generic-progression" :class="{ 'gp-compact': isCompact }">
    <template v-for="(item, idx) in component.items" :key="idx">
      <div class="gp-node">
        <small v-if="mobile" class="gp-order">{{ idx + 1 }}</small>
        <b>{{ item.title }}</b>
        <span>{{ item.content }}</span>
      </div>
      <span v-if="idx < component.items.length - 1" class="gp-arrow" aria-hidden="true">→</span>
    </template>
  </div>
</template>

<style scoped>
.generic-progression { display:flex; align-items:stretch; gap:10px; padding:9px 2px; border-bottom:1px solid var(--paper-line, #dce5e8); }
.gp-node { flex:1 1 0; min-width:0; font-size: 0.8125rem; line-height:1.65; }
.gp-node b { display:block; color:var(--t1,#18191c); font-size: 0.8125rem; }
.gp-node span { color:var(--t2,#61666d); }
.gp-arrow { align-self:center; color:var(--blue,#00aeec); font-size: 1.1875rem; }
@container (max-width:680px) {
  .generic-progression { flex-direction:column; gap:6px; border-left:2px solid var(--paper-line, #dce5e8); border-bottom:0; padding-left:10px; }
  .gp-arrow { align-self:flex-start; transform:rotate(90deg); }
  .generic-progression.gp-compact { flex-direction:row; gap:10px; border-left:0; border-bottom:1px solid var(--paper-line, #dce5e8); padding-left:2px; }
  .generic-progression.gp-compact .gp-arrow { align-self:center; transform:none; }
}
@container (max-width:440px) {
  .generic-progression.gp-compact { flex-direction:column; gap:6px; border-left:2px solid var(--paper-line, #dce5e8); border-bottom:0; padding-left:10px; }
  .generic-progression.gp-compact .gp-arrow { align-self:flex-start; transform:rotate(90deg); }
}
</style>
