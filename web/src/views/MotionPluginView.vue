<script setup>
import { computed } from 'vue'
import DynamicMotionFrame from '@/components/analysis/DynamicMotionFrame.vue'
import { dynamicMotionCandidates, verifiedContentForm } from '@/utils/componentMotionRegistry.js'
import { videoKey } from '@/utils/videoLinks.js'
const props = defineProps({ data: {type:Object, default:null} })
const entry = computed(() => {
  const item = props.data?.entry
  return props.data?.videoKey && videoKey(props.data.videoKey) === props.data.videoKey
    && item?.contentForm?.framework === 'motion-picture-form/v2' && verifiedContentForm(item)
    ? dynamicMotionCandidates([item], item.analysisId)[0] : null
})
</script>
<template>
  <main class="plugin-motion-page">
    <DynamicMotionFrame v-if="entry" :entry="entry" :source-key="data.videoKey" :plugin-video-key="data.videoKey" mode="plugin" />
    <p v-else role="status">当前分 P 暂无可播放的重点动画，或作品来源已更新。</p>
  </main>
</template>
<style>
html,body,#app { margin:0; width:100%; height:100%; overflow:hidden; background:transparent; }
.plugin-motion-page { height:100%; width:100%; font-family:system-ui,sans-serif; }
.plugin-motion-page .dynamic-motion { height:100%; border:0; border-radius:0; }
</style>
