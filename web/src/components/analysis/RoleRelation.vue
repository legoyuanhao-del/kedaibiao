<script setup>
// 角色—作用卡：角色卡片组
import NestedChildren from './NestedChildren.vue'

defineProps({
  component: { type: Object, required: true },
})

// relations 可能是字符串（旧样本）或 [{target_role, relation}] 数组（协议定义），都接
function hasRelations(relations) {
  if (!relations) return false
  if (Array.isArray(relations)) return relations.length > 0
  return String(relations).trim().length > 0
}
</script>

<template>
  <div class="roles">
    <div v-for="(item, idx) in component.items" :key="idx" class="role-card">
      <header class="role-head">
        <span class="role-name">{{ item.role_name }}</span>
        <span v-if="item.identity" class="role-identity">{{ item.identity }}</span>
      </header>
      <p class="role-function">{{ item.function }}</p>
      <p v-if="item.inputs" class="role-meta">输入：{{ item.inputs }}</p>
      <p v-if="item.outputs" class="role-meta">输出：{{ item.outputs }}</p>
      <p v-if="hasRelations(item.relations)" class="role-relations">
        关系：<template v-if="Array.isArray(item.relations)"><span v-for="(r, ri) in item.relations" :key="ri">{{ r.target_role }}：{{ r.relation }}{{ ri < item.relations.length - 1 ? '；' : '' }}</span></template><template v-else>{{ item.relations }}</template>
      </p>
      <NestedChildren :children="item.children || []" />
    </div>
  </div>
</template>

<style scoped>
.roles {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.role-card {
  min-width: 0;
  border: 1px solid var(--paper-line, #cfe4ec);
  border-radius: 8px;
  background: linear-gradient(135deg, var(--paper-soft, #f5fcff), var(--ui-card) 68%);
  box-shadow: 0 5px 14px var(--paper-shadow, rgba(0, 174, 236, .06));
  padding: 13px 14px;
}
.role-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.role-name { font-size: 0.9375rem; font-weight: 700; color: var(--paper-link, #216b8d); }
.role-name::before {
  content: '角色';
  display: inline-block;
  margin-right: 7px;
  border-radius: 999px;
  padding: 1px 6px;
  background: var(--paper-soft, #e7f7fc);
  color: var(--paper-link, #1688ba);
  font-size: 0.625rem;
  vertical-align: 2px;
}
.role-identity {
  font-size: 0.6875rem;
  color: var(--indigo, #6366f1);
  background: var(--indigo-soft, #eef2ff);
  padding: 1px 7px;
  border-radius: 999px;
}
.role-function {
  margin: 6px 0 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t1, #18191c);
  overflow-wrap: anywhere;
}
.role-meta, .role-relations {
  margin: 4px 0 0;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--t3, #9499a0);
  overflow-wrap: anywhere;
}
.role-relations { color: var(--t2, #61666d); }

@container (max-width: 680px) {
  .roles { grid-template-columns: 1fr; }
}
</style>
