<script setup>
// 概念集固定汇总在正文末尾。解释来自全局概念库；本轮只实现展示状态，
// 不在前端直接联网搜索。definition_* 是后续概念服务可直接提供的可选字段。
import { computed, inject, ref } from 'vue'

const props = defineProps({ component: { type: Object, required: true } })
const mobile = inject('mobileDetailReading', ref(false))
const selected = ref(null)
const activeIndex = computed(() => selected.value === null && mobile.value && props.component.items?.length ? 0 : selected.value)
const active = computed(() => Number.isInteger(activeIndex.value) ? props.component.items?.[activeIndex.value] : null)

function select(index) {
  selected.value = activeIndex.value === index ? (mobile.value ? -1 : null) : index
}

function definitionState(item) {
  if (item?.definition_status === 'loading') return 'loading'
  if (String(item?.definition_snapshot || '').trim()) return 'loaded'
  return 'missing'
}
</script>

<template>
  <div class="concept-collection">
    <div class="concept-tabs" role="list" aria-label="关键概念">
      <button
        v-for="(item, idx) in component.items"
        :key="item.concept_id || item.canonical_name || idx"
        type="button"
        class="concept-tab"
        :class="{ active: activeIndex === idx }"
        :aria-expanded="activeIndex === idx"
        @click="select(idx)"
      >
        {{ item.canonical_name }}
        <small v-if="(item.aliases || []).length">· {{ item.aliases.join(' / ') }}</small>
      </button>
    </div>

    <section v-if="active" class="concept-panel">
      <div v-if="mobile" class="concept-reading-context">
        <h4>{{ active.canonical_name }}</h4>
        <p><b>文中语境</b>{{ active.context }}</p>
        <p><b>重要性</b>{{ active.importance_reason }}</p>
      </div>
      <template v-if="definitionState(active) === 'loading'">
        <p class="concept-loading">正在加载资料</p>
        <i class="skeleton" /><i class="skeleton short" />
      </template>
      <template v-else-if="definitionState(active) === 'loaded'">
        <h4 v-if="!mobile">{{ active.canonical_name }}</h4>
        <p v-if="mobile" class="concept-source">资料已加载</p>
        <p>{{ active.definition_snapshot }}</p>
        <a v-if="active.definition_source" :href="active.definition_source" target="_blank" rel="noreferrer">资料来源</a>
        <span v-else class="concept-source">{{ mobile ? '资料来源：此概念已有快照（未附来源）' : '资料来源：全局概念库' }}</span>
      </template>
      <template v-else>
        <h4 v-if="!mobile">{{ active.canonical_name }}</h4>
        <p class="concept-empty">{{ mobile ? '暂无概念资料' : '暂未沉淀资料' }}</p>
        <span class="concept-source">{{ mobile ? '概念资料尚未接入，以上为本篇原有内容' : '来源将在资料入库后显示' }}</span>
      </template>
    </section>
  </div>
</template>

<style scoped>
.concept-collection { border:1px solid var(--line,#e3e5e7); border-radius:9px; overflow:hidden; }
.concept-tabs { display:flex; flex-wrap:wrap; gap:7px; padding:10px; border-bottom:1px solid var(--paper-line, #edf0f2); }
.concept-tab { cursor:pointer; border:1px solid var(--line,#e3e5e7); border-radius:999px; background:var(--surface,#fff); color:var(--t1,#18191c); padding:6px 11px; font:inherit; font-size: 0.8125rem; font-weight:700; }
.concept-tab small { color:var(--t3,#9499a0); font-size: 0.6875rem; font-weight:400; }
.concept-tab.active { border-color:var(--pink,#fb7299); background:var(--paper-accent-soft, #fff0f4); color:var(--pink-press,#e85d86); }
.concept-panel { background:var(--paper-method, #f8fbfc); padding:13px; min-height:96px; }
.concept-panel h4 { margin:0; color:var(--t1,#18191c); font-size: 0.875rem; }
.concept-panel p { margin:5px 0 0; color:var(--t2,#61666d); font-size: 0.8125rem; line-height:1.7; }
.concept-panel a,.concept-source { display:inline-block; margin-top:7px; color:var(--paper-link, #087ea4); font-size: 0.75rem; }
.concept-empty,.concept-loading { color:var(--t3,#9499a0)!important; }
.skeleton { display:block; height:10px; margin-top:8px; border-radius:4px; background:linear-gradient(90deg,var(--paper-soft, #edf0f2),var(--paper-soft, #f8f9fa),var(--paper-soft, #edf0f2)); }
.skeleton.short { width:62%; }
</style>
