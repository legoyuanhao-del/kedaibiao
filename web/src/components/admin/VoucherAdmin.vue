<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'
const props=defineProps({request:Function})
const form=ref({name:'',note:'',credits_amount:100,quantity:1}),expiry=ref(''),batches=ref([]),codes=ref([]),batch=ref(''),plain=ref(null),error=ref(''),busy=ref(false)
async function load(){batches.value=(await props.request('/api/admin/redemption/batches')).items}
async function act(fn){busy.value=true;error.value='';try{await fn()}catch(e){error.value=e.message}finally{busy.value=false}}
async function create(){await act(async()=>{plain.value=null;plain.value=await props.request('/api/admin/redemption/batches','POST',{...form.value,expires_at:expiry.value?new Date(expiry.value).getTime()/1000:null});await load()})}
async function show(id){await act(async()=>{batch.value=id;codes.value=(await props.request(`/api/admin/redemption/batches/${id}`)).items})}
async function voidCodes(id,code){await act(async()=>{await props.request(`/api/admin/redemption/batches/${id}${code?`/codes/${code}`:''}/void`,'POST');await load();if(batch.value===id)codes.value=(await props.request(`/api/admin/redemption/batches/${id}`)).items})}
function download(kind){if(!plain.value)return;const text=kind==='csv'?plain.value.csv:plain.value.codes.join('\n');const url=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`vouchers-${plain.value.batch_id}.${kind}`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
onMounted(()=>act(load));onBeforeUnmount(()=>{plain.value=null})
</script>
<template><section><h2>站内积分卡密</h2><form @submit.prevent="create">
<label>批次名<input v-model="form.name" maxlength="100" required></label><label>备注<input v-model="form.note" maxlength="500"></label>
<label>单卡站内积分<input v-model.number="form.credits_amount" type="number" min="1" max="1000000" required></label><label>张数<input v-model.number="form.quantity" type="number" min="1" max="500" required></label><label>有效期（可不填）<input v-model="expiry" type="datetime-local"></label><button :disabled="busy">生成卡密</button></form>
<div v-if="plain"><p>仅本次可下载明文，离开页面不再显示。</p><button @click="download('txt')">下载纯文本</button><button @click="download('csv')">下载 CSV</button><button @click="plain=null">清除本次明文</button></div>
<ul><li v-for="b in batches" :key="b.id">{{ b.name }} · {{ b.quantity }} 张 · 已兑换 {{ b.redeemed }} · 已作废 {{ b.voided }} <button @click="show(b.id)" :disabled="busy">查看掩码与状态</button><button @click="voidCodes(b.id)" :disabled="busy">作废未兑换卡密</button></li></ul>
<ul><li v-for="c in codes" :key="c.id">{{ c.code_mask }} · {{ c.status }} <button v-if="c.status==='active'" @click="voidCodes(batch,c.id)" :disabled="busy">作废</button></li></ul><p role="status">{{ error }}</p></section></template>
<style scoped>section{border-bottom:1px solid #ddd;padding:16px 0}label{display:block;margin:8px 0}li{margin:8px 0;overflow-wrap:anywhere}</style>
