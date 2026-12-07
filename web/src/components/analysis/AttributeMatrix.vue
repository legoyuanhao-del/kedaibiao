<script setup>
// 对象—属性矩阵：表格（列头取组件级 columns.label），横向可滚动
import { computed, inject, ref } from 'vue'
import NestedChildren from './NestedChildren.vue'

const props = defineProps({
  component: { type: Object, required: true },
})

const mobile = inject('mobileDetailReading', ref(false))
// 手机完整对照：列声明之外若有真实属性，也保留为同名字段，不吞值。
const displayColumns = computed(() => {
  if (!mobile.value) return props.component.columns || []
  const columns = [...(props.component.columns || [])]
  const keys = new Set(columns.map((column) => column.key))
  for (const item of props.component.items || []) {
    const attrs = item.attributes
    const present = Array.isArray(attrs) ? attrs.filter(Boolean).map((entry) => entry.key) : Object.keys(attrs || {})
    for (const key of present) if (key && !keys.has(key)) {
      keys.add(key)
      columns.push({ key, label: key })
    }
  }
  return columns
})
function displayCell(attributes, key) {
  const value = cellValue(attributes, key)
  return value === null || value === undefined || value === '' ? '—' : value
}

// 新协议的 attributes 是 { column_key: value }。这层兼容保留给已经落库的
// 历史测试版：部分早期模型输出了 [{ key, value/content }]，否则整张表会读成空格。
function cellValue(attributes, key) {
  if (Array.isArray(attributes)) {
    const cell = attributes.find((entry) => entry && entry.key === key)
    return cell?.value ?? cell?.content ?? cell?.text ?? ''
  }
  if (attributes && typeof attributes === 'object') return attributes[key] ?? ''
  return ''
}
</script>

<template>
  <div class="matrix-reading">
    <div class="matrix-scroll" tabindex="0" role="region" aria-label="要点对比表">
      <table class="matrix">
        <thead><tr><th scope="col">对象</th><th v-for="col in displayColumns" :key="col.key" scope="col">{{ col.label }}</th></tr></thead>
        <tbody>
          <template v-for="(item, idx) in component.items" :key="idx">
            <tr>
              <th class="matrix-object" scope="row">{{ item.object_name }}</th>
              <td v-for="col in displayColumns" :key="col.key">{{ displayCell(item.attributes, col.key) }}</td>
            </tr>
            <tr v-if="!mobile && (item.children || []).length" class="matrix-children-row">
              <td :colspan="displayColumns.length + 1"><NestedChildren :children="item.children" /></td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <template v-if="mobile">
      <section v-for="(item, idx) in component.items" :key="idx" class="mobile-matrix-children">
        <p v-if="item.children?.length" class="mobile-child-path">对象：{{ item.object_name }}</p>
        <NestedChildren :children="item.children || []" />
      </section>
    </template>
  </div>
</template>

<style scoped>
.matrix-reading, .matrix-scroll { min-width: 0; max-width: 100%; }
.matrix-scroll { overflow-x: auto; overscroll-behavior-inline: contain; }
.matrix {
  border-collapse: separate;
  border-spacing: 0;
  width: 100%;
  min-width: 320px;
  font-size: 0.8125rem;
  border: 1px solid var(--paper-method-line, #b8d9e7);
  border-radius: 10px;
  overflow: hidden;
}
.matrix th, .matrix td {
  border-right: 1px solid var(--paper-line, #e7eff2);
  border-bottom: 1px solid var(--paper-line, #e7eff2);
  padding: 10px 12px;
  text-align: left;
  line-height: 1.6;
  color: var(--t1, #18191c);
}
.matrix tr > *:last-child { border-right: 0; }
.matrix tbody tr:last-child > * { border-bottom: 0; }
.matrix thead th {
  background: var(--paper-method, #eaf6fb);
  font-size: 0.75rem;
  color: var(--paper-secondary, #397895);
  white-space: nowrap;
}
.matrix-object {
  background: var(--paper-method, #f3fbfe);
  color: var(--ui-method-ink);
  font-weight: 700;
  white-space: nowrap;
}
.matrix-children-row td { padding: 6px 10px; background: var(--surface, #fff); }
</style>
