<script setup>
import { computed } from 'vue'

const props = defineProps({ pricing: Object })
const number = new Intl.NumberFormat('zh-CN')
const bands = computed(() => {
  const low = props.pricing?.standard_max_chars
  const high = props.pricing?.long_max_chars
  if (!Number.isSafeInteger(low) || !Number.isSafeInteger(high) || low < 0 || high <= low) return []
  return [`≤ ${number.format(low)} 字`, `${number.format(low + 1)} 至 ${number.format(high)} 字`, `＞ ${number.format(high)} 字`]
})
const tableReady = computed(() => props.pricing?.configured === true && bands.value.length === 3 && props.pricing?.rows?.length)
</script>

<template>
  <section class="pricing" aria-labelledby="account-price-title">
    <h2 id="account-price-title">AI 处理费</h2>
    <p>阅读已有内容免费。申请生成时按实际字幕字数与本次缺项报价，成功项才结算，失败项退回预占积分。</p>
    <template v-if="tableReady">
      <div class="price-scroll" tabindex="0" role="region" aria-label="AI 处理费价目表">
        <table aria-describedby="account-price-caption">
          <caption id="account-price-caption">按字幕字数分档，单位为积分</caption>
          <thead><tr><th scope="col">项目</th><th v-for="band in bands" :key="band" scope="col">{{ band }}</th></tr></thead>
          <tbody>
            <tr><th scope="row">阅读已有内容（含字幕和动画）</th><td colspan="3">免费</td></tr>
            <tr v-for="row in pricing.rows" :key="row.key">
              <th scope="row">{{ row.label }}</th>
              <template v-if="row.amounts?.length === bands.length"><td v-for="(amount, index) in row.amounts" :key="index">{{ number.format(amount) }}</td></template>
              <td v-else colspan="3" class="unavailable">暂未开放</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="Number.isSafeInteger(pricing.non_knowledge_amount)">非知识类全文梳理按 {{ number.format(pricing.non_knowledge_amount) }} 积分结算，未执行的专题退回预占积分。</p>
    </template>
    <p v-else role="status">当前暂无可显示的价格，具体以视频页申请前的报价为准。</p>
  </section>
</template>

<style scoped>
h2 { font-size:1.13rem; margin:0 0 6px; }
p { margin:7px 0 12px; color:var(--ui-secondary); font-size:.875rem; }
.price-scroll { overflow-x:auto; }
table { width:100%; min-width:295px; border-collapse:collapse; text-align:center; font-size:.875rem; font-variant-numeric:tabular-nums; }
caption { color:var(--ui-secondary); text-align:left; font-size:.8125rem; padding-bottom:7px; }
th, td { border-bottom:1px solid var(--ui-line); padding:10px 7px; }
thead th { background:var(--ui-soft); color:var(--ui-secondary); font-weight:650; }
th:first-child { text-align:left; }
tbody th { font-weight:500; }
.unavailable { color:var(--ui-secondary); }
@media (max-width:540px) { th, td { padding:8px 5px; font-size:.75rem; } }
</style>
