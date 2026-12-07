<script setup>
import {ref,onMounted} from 'vue'
import {post,get} from '@/api/client.js'
import {useAuthStore} from '@/stores/auth.js'
const emit=defineEmits(['redeemed']);const auth=useAuthStore()
const code=ref(''),message=ref(''),busy=ref(false),purchase=ref('')
onMounted(async()=>{try{purchase.value=(await get('/ops-status')).voucher_purchase_url||''}catch{}})
async function redeem(){busy.value=true;message.value='';try{const r=await post('/me/redemption',{code:code.value});code.value='';await auth.restore();emit('redeemed');message.value=`兑换成功，当前可用 ${r.available_credits} 站内积分。`}catch(e){message.value=e.message}finally{busy.value=false}}
</script>
<template><section class="voucher"><h3>卡密兑换充值</h3><p>兑换站内积分，用于缺失内容成功生成后的 AI 处理费。</p><form @submit.prevent="redeem"><input v-model="code" placeholder="XXXX-XXXX-XXXX-XXXX" aria-label="卡密" autocomplete="off" maxlength="100" required :disabled="auth.accountsClosed"><button :disabled="busy||auth.accountsClosed||!code.trim()">兑换站内积分</button></form><a v-if="purchase" :href="purchase" target="_blank" rel="noopener noreferrer">购买站内积分卡密</a><p role="status">{{ message }}</p></section></template>
<style scoped>.voucher{padding:18px 0;border-bottom:1px solid var(--paper-line, #e2e8f0);font-size:14px}.voucher input{padding:8px;max-width:100%;box-sizing:border-box}.voucher button{padding:8px;margin-left:6px}</style>
