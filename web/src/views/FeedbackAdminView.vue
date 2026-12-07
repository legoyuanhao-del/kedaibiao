<script setup>
import CreatorBlocks from '@/components/admin/CreatorBlocks.vue'
import VoucherAdmin from '@/components/admin/VoucherAdmin.vue'
import OpsSettings from '@/components/admin/OpsSettings.vue'
import SafetyRefusalAdminPanel from '@/components/admin/SafetyRefusalAdminPanel.vue'
import {ref,onBeforeUnmount} from 'vue'
let epoch=0
const token=ref(''),items=ref([]),error=ref(''),connected=ref(false),busy=ref(false)
async function request(path,method='GET',body) {
 const response=await fetch(path,{method,credentials:'omit',cache:'no-store',headers:{Authorization:`Bearer ${token.value}`,...(body?{'Content-Type':'application/json'}:{})},...(body?{body:JSON.stringify(body)}:{})})
 const data=await response.json()
 if(!response.ok){if(response.status===401||response.status===403){connected.value=false;items.value=[]}throw Error(data.detail?.message||data.detail?.code||(typeof data.detail==='string'?data.detail:'管理入口不可用'))}
 return data
}
async function load(older=false){const generation=++epoch;busy.value=true;error.value='';try{const cursor=older&&items.value.length?`?before=${items.value.at(-1).id}`:'';const data=await request('/api/admin/feedback'+cursor);if(generation!==epoch)return;items.value=older?[...items.value,...data.items]:data.items;connected.value=true}catch(e){if(generation===epoch)error.value=e.message}finally{if(generation===epoch)busy.value=false}}
async function mark(item){error.value='';try{await request(`/api/admin/feedback/${item.id}/read`,'POST');item.status='read'}catch(e){error.value=e.message}}
function disconnect(){epoch++;busy.value=false;token.value='';items.value=[];connected.value=false}
onBeforeUnmount(disconnect)
</script>
<template>
 <section class="inbox"><h1>用户来信</h1>
 <form v-if="!connected" @submit.prevent="load()"><p>仅限独立管理员，经已登记的私有管理入口访问。普通网站账号不能读取来信。</p><label>短期管理员会话<input v-model="token" type="password" autocomplete="off" required maxlength="64" /></label><button :disabled="busy">查看收件箱</button><p class="hint">会话仅留在当前页面内存，关闭页面即清除。</p></form>
 <div v-else><SafetyRefusalAdminPanel :request="request" /><CreatorBlocks :request="request" /><OpsSettings :request="request" /><VoucherAdmin :request="request" /><button @click="load()" :disabled="busy">刷新</button> <button @click="disconnect">退出收件箱</button>
 <p v-if="!items.length">暂无来信。</p>
 <article v-for="item in items" :key="item.id"><header><strong>{{ item.status==='new'?'未读':'已读' }}</strong><time>{{ new Date(item.created_at*1000).toLocaleString() }}</time></header><p class="message">{{ item.message }}</p><p v-if="item.contact">联系方式：{{ item.contact }}</p><p v-if="item.video_key">视频：{{ item.video_key }}</p><small>来源：{{ item.source }}</small><button v-if="item.status==='new'" @click="mark(item)">标记已读</button></article>
 <button v-if="items.length" @click="load(true)" :disabled="busy">读取更早来信</button></div><p role="alert">{{ error }}</p></section>
</template>
<style scoped>
.inbox{max-width:850px;margin:32px auto;padding:0 20px;color:#334155}.inbox input{display:block;width:100%;padding:10px;margin:8px 0}.inbox button{padding:8px 14px;background:#eefaff;border:1px solid #cbdfe8;border-radius:6px;color:#007ca8;cursor:pointer}.inbox article{background:#fff;border:1px solid #e2e8f0;padding:20px;margin:16px 0;border-radius:10px;overflow-wrap:anywhere}.inbox header{display:flex;justify-content:space-between;font-size:13px}.message{white-space:pre-wrap;line-height:1.7}.hint,small{color:#64748b}.inbox small{margin-right:20px}
</style>
