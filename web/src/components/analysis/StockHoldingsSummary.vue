<script setup>
// 持仓复盘专属：股票/资产汇总卡片
// 字段完全来自文章/视频；未明确项已由后端填充为"未提供"
// 样式复用 StructuredAnalysis.vue 的 asset-card-grid / asset-analysis-card / asset-card-field，
// 本组件只在 StructuredAnalysis 子树内渲染（:deep 样式可穿透），不要在本文件另写一份相同 CSS。
import { computed, inject, ref } from 'vue'

const props = defineProps({
  component: { type: Object, required: true },
})

const FIELDS = [
  { key: 'sector', label: '板块' },
  { key: 'investment_logic', label: '逻辑与估值' },
  { key: 'period_change', label: '本期操作' },
  { key: 'outlook_risk', label: '预期与风险' },
]

const mobile = inject('mobileDetailReading', ref(false))
const desktopItems = props.component?.items || []
const items = computed(() => mobile.value ? (props.component?.items || []) : desktopItems)

function hasCode(item) {
  const code = (item.stock_code || '').trim()
  return code !== '' && code !== '未提供'
}

function statusMeta(item) {
  const status = item.position_status || '未说明'
  if (status === '持仓/已操作') return { label: '持仓/操作', kind: 'holding' }
  if (status === '非持仓建议') return { label: '非持仓建议', kind: 'recommendation' }
  return { label: '状态未说明', kind: 'unknown' }
}
</script>

<template>
  <div class="asset-card-grid">
    <article v-for="(item, idx) in items" :key="idx" class="asset-analysis-card">
      <header>
        <strong>{{ item.stock_name || '未提供' }}</strong>
        <div class="asset-card-meta">
          <span class="asset-position-badge" :class="`is-${statusMeta(item).kind}`">{{ statusMeta(item).label }}</span>
          <code v-if="mobile || hasCode(item)">{{ mobile ? '代码：' : '' }}{{ item.stock_code || '未提供' }}</code>
        </div>
      </header>
      <div v-for="f in FIELDS" :key="f.key" class="asset-card-field">
        <span>{{ f.label }}</span>
        <div>{{ item[f.key] || '未提供' }}</div>
      </div>
    </article>
  </div>
</template>

<style scoped>
.asset-card-meta { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
.asset-position-badge { border-radius: 999px; padding: 3px 7px; font-size: 0.6875rem; font-weight: 700; line-height: 1; white-space: nowrap; }
.asset-position-badge.is-holding { background: var(--paper-success-soft, #e7f8ef); color: var(--paper-success, #14804a); }
.asset-position-badge.is-recommendation { background: var(--paper-soft, #fff1e8); color: var(--paper-link, #bd5d19); }
.asset-position-badge.is-unknown { background: var(--paper-soft, #f1f2f3); color: var(--paper-secondary, #6b7280); }
</style>
