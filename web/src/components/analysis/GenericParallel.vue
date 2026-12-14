<script setup>
import { computed } from 'vue'

const props = defineProps({ component: { type: Object, required: true } })

function fieldText(field) {
  const value = field?.content
  // 缺字段按产品规则留空：不能用提示语替模型补写，也不把“空”误读为加载失败。
  return value === null || value === undefined ? '' : value
}

// 短的同级条目（如四次会面的路径）不必占成一长列；在桌面宽度下以
// 小卡片横向铺开，更能表达并列关系。字段多、文字长的仍沿用纵向展开。
const isCompact = computed(() => {
  const items = props.component?.items || []
  return items.length >= 2
    && items.length <= 5
    && items.every((item) => {
      const fields = item?.fields || []
      return String(item?.object_name || '').length <= 20
        && fields.length === 1
        && String(fields[0]?.content || '').length <= 68
    })
})
</script>

<template>
  <div class="generic-parallel" :class="{ 'gpa-compact': isCompact }">
    <article v-for="(item, idx) in component.items" :key="idx" class="gpa-object">
      <h4>{{ item.object_name }}</h4>
      <dl>
        <div v-for="(field, fi) in item.fields" :key="fi" class="gpa-field" :class="{ empty: !String(field.content || '').trim() }">
          <dt v-if="field.label !== '说明' || item.fields.length > 1">{{ field.label }}</dt>
          <dd>{{ fieldText(field) }}</dd>
        </div>
      </dl>
    </article>
  </div>
</template>

<style scoped>
.generic-parallel { display:grid; gap:8px; }
/* U2：标签列宽随内容自适应——短标签只占自然宽度，长标签在 26ch 封顶内换行，
   不再被 120px 固定列压成七八行；内容列吃掉剩余宽度，两栏高度自然接近。 */
.gpa-object { display:grid; grid-template-columns:minmax(min-content,max-content) minmax(0,1fr); column-gap:10px; border-top:1px solid var(--line,#e3e5e7); padding-top:9px; }
.gpa-object:first-child { border-top:0; padding-top:0; }
.gpa-object h4 { margin:0; padding:2px 0; max-width:26ch; overflow-wrap:anywhere; color:var(--paper-link, #216b8d); font-size: 0.875rem; line-height:1.5; }
.gpa-object dl { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:6px 12px; margin:0; }
.gpa-field { min-width:0; }
.gpa-field dt { color:var(--t3,#9499a0); font-size: 0.6875rem; font-weight:700; }
.gpa-field dd { margin:2px 0 0; color:var(--t2,#61666d); font-size: 0.8125rem; line-height:1.6; overflow-wrap:anywhere; }
.gpa-field.empty dd { min-height:1.6em; }
.generic-parallel.gpa-compact { grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:10px; }
.gpa-compact .gpa-object,
.gpa-compact .gpa-object:first-child { display:block; border:1px solid var(--line,#e3e5e7); border-radius:8px; padding:10px; background:var(--surface,#fff); }
.gpa-compact .gpa-object h4 { padding:0 0 5px; font-size: 0.8125rem; }
.gpa-compact .gpa-object dl { grid-template-columns:1fr; gap:0; }
.gpa-compact .gpa-field dt { display:none; }
.gpa-compact .gpa-field dd { margin:0; }
@container (max-width:680px) { .gpa-object { grid-template-columns:1fr; gap:5px; } }
@container (max-width:440px) { .generic-parallel.gpa-compact { grid-template-columns:1fr; } }
</style>
