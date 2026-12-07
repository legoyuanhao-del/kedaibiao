<script setup>
import { computed, onDeactivated, ref } from 'vue'
import { submitVideoFeedback } from '@/api/feedback.js'
import { parseVideoKey, videoKey } from '@/utils/videoLinks.js'

const props = defineProps({ video: { type: Object, required: true } })
const dialog = ref(null)
const message = ref('')
const contact = ref('')
const submitting = ref(false)
const sent = ref(false)
const error = ref('')
const video = computed(() => parseVideoKey(videoKey(props.video)))

function open() {
  if (dialog.value?.open) return
  if (sent.value) {
    message.value = ''
    contact.value = ''
    sent.value = false
  }
  dialog.value?.showModal()
}
async function submit() {
  if (submitting.value || sent.value || !message.value.trim()) return
  submitting.value = true
  error.value = ''
  try {
    await submitVideoFeedback(props.video, message.value, contact.value)
    sent.value = true
  } catch (e) {
    error.value = e instanceof TypeError || e.name === 'TimeoutError'
      ? '网络请求未确认送达，请稍后查看或重试。'
      : e.message
  } finally {
    submitting.value = false
  }
}

onDeactivated(() => dialog.value?.close())
defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="feedback-dialog" aria-labelledby="video-feedback-title">
    <header>
      <h2 id="video-feedback-title">向管理员留言</h2>
      <button type="button" class="close" aria-label="关闭留言" @click="dialog.close()">×</button>
    </header>
    <p v-if="video" class="video-key">随留言附上 {{ video.bvid }} · P{{ video.page }}</p>
    <p v-else role="alert">未能确认视频 BV 号和分 P，请刷新页面。</p>
    <p v-if="sent" class="success" role="status">留言已送达，谢谢你的反馈。</p>
    <form v-else @submit.prevent="submit">
      <label>留言内容
        <textarea v-model="message" rows="4" maxlength="500" required placeholder="可以简单说明视频涉及哪些知识内容。" />
      </label>
      <label>联系方式（选填）
        <input v-model="contact" type="text" maxlength="100" />
      </label>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <button class="send" type="submit" :disabled="submitting || !video || !message.trim()">{{ submitting ? '发送中…' : '发送留言' }}</button>
    </form>
  </dialog>
</template>

<style scoped>
.feedback-dialog{box-sizing:border-box;width:min(440px,calc(100% - 32px));max-height:calc(100dvh - 32px);border:1px solid #e3e7ed;border-radius:12px;padding:18px;color:#344354;box-shadow:0 16px 42px #24344826;overflow:auto}
.feedback-dialog::backdrop{background:#18263566}
header{display:flex;align-items:center;justify-content:space-between;gap:12px}
h2{font-size:1.0625rem;margin:0}
button{font:inherit;cursor:pointer}
.close{border:0;background:transparent;color:inherit;font-size:1.35rem;padding:2px 7px}
.video-key{font-size:.8125rem;color:#526174;overflow-wrap:anywhere}
form,label{display:grid;gap:6px}
form{gap:12px}
label{font-size:.875rem}
textarea,input{box-sizing:border-box;width:100%;border:1px solid #d7e0e7;border-radius:6px;padding:8px;color:inherit;font:inherit}
textarea{resize:vertical}
.send{justify-self:start;border:0;border-radius:6px;background:#086b91;color:#fff;padding:8px 13px}
.send:disabled{opacity:.6;cursor:default}
.error{color:#a72d46}
.success{color:#267751}
</style>
