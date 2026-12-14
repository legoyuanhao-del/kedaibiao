<script setup>
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import { formatTimestamp } from '@/utils/format.js'
defineProps({ guide: {type: Object, required: true}, overview: Boolean })
defineEmits(['jump','seek'])
</script>

<template>
  <div v-if="overview" class="guide overview">
    <section><h3>主题</h3>{{ guide.theme }}</section>
    <section><h3>视频结构</h3>
      <template v-for="(item,i) in guide.structure" :key="i">
        <span v-if="i" class="arrow" aria-hidden="true"> → </span>
        <button v-if="item.time !== null" type="button" :title="'回看原片 ' + formatTimestamp(item.time)" @click="$emit('seek',item.time)">{{ item.text }}</button>
        <span v-else>{{ item.text }}</span>
      </template>
    </section>
    <section><h3>逻辑来源</h3>{{ guide.logic }}</section>
    <section><h3>核心论点</h3>
      <ol><li v-for="(item,i) in guide.claims" :key="i">
        <button v-if="item.target !== null" type="button" title="查看对应梳理" @click="$emit('jump',item.target)">{{ item.text }} ↗</button>
        <span v-else>{{ item.text }}</span>
      </li></ol>
    </section>
  </div>
  <div v-else class="guide board">
    <section v-for="(item,i) in guide.sections" :key="i" :data-board="i" tabindex="-1">
      <h2>{{ item.title }}</h2>
      <MarkdownRenderer :source="item.body" />
      <footer v-if="item.times.length">回看原片
        <button v-for="time in item.times" :key="time" type="button" @click="$emit('seek',time)">{{ formatTimestamp(time) }}</button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.guide{font-size:15px;line-height:1.8;color:var(--paper-text,inherit);overflow-wrap:anywhere}
section{padding:16px 5px;border-bottom:1px solid var(--paper-line,#e4e6e8);scroll-margin-top:180px}
section:last-child{border:0}
h3,h2{margin:0 0 7px;font-size:16px;line-height:1.55}
h2{font-size:1.13em}
h3{border-left:3px solid var(--paper-link,#087996);padding-left:9px}
ol{margin:0;padding-left:1.6em}
li+li{margin-top:5px}
button{background:none;border:0;cursor:pointer;color:var(--paper-link,#00778a);font:inherit;text-align:left;padding:0;text-decoration:underline;text-underline-offset:4px;text-decoration-thickness:1px}
button:hover{text-decoration-thickness:2px}
footer,.arrow{color:var(--paper-muted,#747474)}
footer{font-size:13px;display:flex;gap:12px;flex-wrap:wrap;align-items:baseline}
.board section:focus{outline:2px solid var(--paper-link,#00778a);outline-offset:-1px;border-radius:6px}
</style>
