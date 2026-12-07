<script setup>
import { ref, onMounted } from 'vue'
const props = defineProps({ request: Function })
const settings = ref(null), error = ref(''), saving = ref(false)
async function load() { try { settings.value = await props.request('/api/admin/ops-settings') } catch(e) { error.value=e.message } }
async function save(restart=false) { saving.value=true; error.value='';try{settings.value=await props.request('/api/admin/ops-settings','PUT',{...Object.fromEntries(Object.entries(settings.value).filter(([key])=>key!=='cycle_usage')),restart_cycle:restart});error.value='已保存，即时生效。'}catch(e){error.value=e.message}finally{saving.value=false} }
async function refreshUsage(){try{const latest=await props.request('/api/admin/ops-settings');settings.value.cycle_usage=latest.cycle_usage}catch(e){error.value=e.message}}
onMounted(load)
</script>
<template>
 <section><h2>运营开关</h2><form v-if="settings" @submit.prevent="save(false)">
 <label><input v-model="settings.motion_requests_enabled" type="checkbox">允许新动画申请（已有动画播放不受影响）</label>
 <label>暂停公告<input v-model="settings.motion_pause_notice" maxlength="200"></label>
 <label><input v-model="settings.daily_limits_enabled" type="checkbox">启用每日名额</label>
 <label v-for="[key,name] in [['register','注册'],['analysis','分析'],['motion','动画']]" :key="key">{{ name }}每日上限（0 不限）<input v-model.number="settings[`daily_${key}_limit`]" type="number" min="0" max="1000000" required></label>
 <p>每日名额按北京时间 03:20 刷新。</p>
 <h3>本周期预算提醒（不限制申请）</h3>
 <label>预算篇数（0 不启用）<input v-model.number="settings.cycle_budget_articles" type="number" min="0" max="10000000" required></label>
 <label>提醒比例<input v-model.number="settings.cycle_alert_ratio" type="number" min="0.01" max="1" step="0.01" required></label>
 <p>本周期已完成 {{ settings.cycle_usage?.completed_articles || 0 }} 篇 · 消耗 {{ settings.cycle_usage?.percent || 0 }}%</p>
 <p v-if="settings.cycle_usage?.alert" class="budget-alert" role="alert">{{ settings.cycle_usage.message }}</p>
 <small>按完成分析的文章去重统计；失败、处理中不计。起点：{{ settings.cycle_started_at ? settings.cycle_started_at+' UTC' : '尚未开启' }}</small>
 <button type="button" :disabled="saving" @click="refreshUsage">刷新统计</button>
 <button type="button" :disabled="saving" @click="save(true)">开启新周期 / 清零计数</button>
 <button :disabled="saving">保存运营配置</button></form><p role="status">{{ error }}</p></section>
</template>
<style scoped>.budget-alert{color:#b91c1c;font-weight:700;background:#fef2f2;padding:10px;border-radius:6px}small{display:block;margin:8px 0}section{border-bottom:1px solid #e2e8f0;padding:16px 0}label{display:block;margin:10px 0}input[type=number]{width:110px}input[type=checkbox]{width:auto}</style>
