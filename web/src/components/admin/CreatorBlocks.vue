<script setup>
import {ref} from 'vue'
const props=defineProps({request:Function})
const mid=ref(''),result=ref(null),reason=ref(''),evidence=ref(''),busy=ref(false),error=ref('')
async function query(){busy.value=true;error.value='';result.value=null;try{result.value=await props.request(`/api/admin/creator-blocks/${encodeURIComponent(mid.value.trim())}`);reason.value=result.value.block?.reason||'';evidence.value=result.value.block?.evidence_note||''}catch(e){error.value=e.message}finally{busy.value=false}}
async function change(status){busy.value=true;error.value='';try{result.value=await props.request(`/api/admin/creator-blocks/${result.value.mid}`,'PUT',{status,reason:reason.value,evidence_note:evidence.value})}catch(e){error.value=e.message}finally{busy.value=false}}
</script>
<template><section><h2>UP 主申诉与拉黑</h2><p>按唯一数字 mid 核实。先临时隐藏，经 B 站私信或简介验证码核实后拉黑；撤回后原内容恢复。已结算站内积分不退。</p><form @submit.prevent="query"><input v-model="mid" inputmode="numeric" pattern="\s*[0-9]+\s*" aria-label="B站 mid" required placeholder="B站数字 mid"><button :disabled="busy">查询</button></form>
<div v-if="result"><p>{{ result.creator?.name || '尚未收录' }} · mid {{ result.mid }} · {{ result.video_count }} 篇 · {{ result.block?.status || '未屏蔽' }}</p><label>申诉备注<textarea v-model="reason" maxlength="500" /></label><label>核实方式与证据备注<textarea v-model="evidence" maxlength="1000" /></label><button @click="change('pending_hidden')" :disabled="busy">临时隐藏</button><button @click="change('blocked')" :disabled="busy">核实拉黑</button><button @click="change('withdrawn')" :disabled="busy">撤回恢复</button><p v-for="a in result.audit" :key="a.id">{{ a.created_at }} · 操作人 {{ a.actor_id }} · {{ JSON.parse(a.after_json).status }}</p></div><p role="status">{{ error }}</p></section></template>
<style scoped>section{padding:16px 0;border-bottom:1px solid #ddd}p{font-size:13px;line-height:1.7}label{display:block;margin:10px 0}textarea{display:block;width:100%;min-height:60px}</style>
