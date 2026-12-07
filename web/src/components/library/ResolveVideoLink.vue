<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { post } from '@/api/client.js'
const props = defineProps({ compact: Boolean })
const router = useRouter()
const open = ref(false), text = ref(''), result = ref(null), busy = ref(false), error = ref('')
async function resolve() {
  if (busy.value || !text.value.trim()) return
  busy.value = true; error.value = ''; result.value = null
  try {
    result.value = await post('/videos/resolve-link', { text: text.value })
    if (result.value.status === 'found') router.push(result.value.path)
  } catch (e) { error.value = e.message } finally { busy.value = false }
}
</script>
<template>
  <section class="resolve-link">
    <button v-if="props.compact" class="link-entry" @click="open = !open" :aria-expanded="open">粘贴 B 站链接直达</button>
    <div v-if="!props.compact || open">
      <form @submit.prevent="resolve"><input v-model="text" maxlength="4096" placeholder="粘贴 B 站链接或 BV 号" aria-label="粘贴 B 站链接"><button :disabled="busy || !text.trim()">{{ busy ? '查询中…' : '直达' }}</button></form>
      <div aria-live="polite">
        <p v-if="error">{{ error }}</p>
        <div v-if="result?.status === 'choose_part'"><p>请选择已收录分 P</p><button v-for="part in result.parts" :key="part.video_key" @click="router.push(part.path)">P{{ part.page_number }} · {{ part.part_title || part.title }}</button></div>
        <p v-else-if="result?.status === 'not_found'">该视频尚未收录。</p>
        <p v-else-if="result?.message">{{ result.message }}</p>
        <div v-if="result?.status === 'not_found'"><p>请在电脑端下载并解压插件，在 Chrome / Edge 扩展管理页开启开发者模式，选择“加载已解压的扩展程序”，再打开原视频按收录说明操作。</p><a href="/api/extension/download" download>下载电脑端插件</a></div>
      </div>
    </div>
  </section>
</template>
<style scoped>
.resolve-link{font-size:13px;margin-bottom:12px}.resolve-link form{display:flex;gap:6px}.resolve-link input{min-width:0;flex:1;padding:8px;border:1px solid var(--paper-line, #cbd5e1);border-radius:6px}.resolve-link button{border:1px solid var(--paper-line, #cbd5e1);border-radius:6px;background:var(--paper-secondary-soft, #eef8fc);color:var(--ui-second-hover);padding:7px;cursor:pointer}.resolve-link p{line-height:1.7}.resolve-link [aria-live] button{display:block;margin:6px 0;text-align:left}.link-entry{width:100%}
</style>
