<script setup>
import { SAFETY_STAGE_LABELS, SAFETY_REFUSAL_TITLE, SAFETY_REFUSAL_NOTE } from '@/utils/safetyRefusals.js'

defineProps({
  stages: { type: Array, required: true },
  showStages: Boolean,
})
const emit = defineEmits(['feedback'])
</script>

<template>
  <section class="safety-refusal" aria-label="模型安全限制">
    <h2 v-if="showStages" class="status-heading">分析状态</h2>
    <p v-if="showStages" class="stages">{{ stages.map(stage => SAFETY_STAGE_LABELS[stage]).join('、') }}</p>
    <h3>{{ SAFETY_REFUSAL_TITLE }}</h3>
    <p>{{ SAFETY_REFUSAL_NOTE }}</p>
    <button type="button" @click="emit('feedback')">向管理员留言</button>
  </section>
</template>

<style scoped>
.safety-refusal{box-sizing:border-box;min-width:0;max-width:100%;overflow-wrap:anywhere;padding:14px 16px;border:1px solid var(--paper-secondary-line, #efdcad);border-radius:10px;background:var(--paper-soft, #fff9ed);color:var(--paper-link, #654815)}
.status-heading,h3{margin:0 0 7px;font-size:.925rem;line-height:1.45}
p{margin:0 0 9px;font-size:.875rem;line-height:1.55}
.stages{font-weight:600}
button{border:1px solid var(--paper-link, #086b91);border-radius:7px;padding:6px 11px;min-height:36px;background:var(--paper-link, #086b91);color:#fff;font:inherit;font-size:.875rem;cursor:pointer}
button:hover{background:var(--paper-link, #075b7b)}
@media(max-width:767px){button{min-height:40px}}
</style>
