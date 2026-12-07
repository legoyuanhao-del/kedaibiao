<script setup>
import { computed, ref } from 'vue'
const props = defineProps({ entries: { type: Array, default: () => [] }, currentId: String, desktop: Boolean })
const emit = defineEmits(['navigate'])
const expanded = ref(false)
const focused = ref(false)
const pinned = ref(false)
function enter() { if (window.matchMedia('(hover: hover)').matches) expanded.value = true }
function leave() { if (props.desktop) { close(); return }; if (!focused.value && !pinned.value) expanded.value = false }
function focus(event) {
  focused.value = true
  if (!event.currentTarget.contains(event.relatedTarget)) expanded.value = true
}
function toggle() { pinned.value = !pinned.value; expanded.value = pinned.value }
const current = computed(() => props.entries.find(item => item.id === props.currentId))
function blur(event) { if (!event.currentTarget.contains(event.relatedTarget)) { focused.value = false; if (!pinned.value) expanded.value = false } }
function close() { expanded.value = false; pinned.value = false }
function navigate(id) { close(); emit('navigate', id) }
</script>
<template>
  <section class="reading-directory" :class="{ 'desktop-directory': desktop }" aria-label="正文目录" @mouseenter="enter" @mouseleave="leave" @focusin="focus" @focusout="blur" @keydown.esc.stop="close">
    <button type="button" class="directory-trigger" :aria-expanded="expanded" @click="toggle">
      <strong>{{ desktop ? '专题目录' : '目录' }}</strong><span v-if="!desktop" aria-hidden="true">{{ expanded ? '▴' : '▾' }}</span>
    </button>
    <p v-if="!desktop" class="directory-current" role="status">{{ current ? `当前：${current.title}` : entries.length ? `共 ${entries.length} 节` : '这篇正文暂无标题' }}</p>
    <nav v-show="expanded" aria-label="当前正文目录" class="directory-list">
      <button v-for="item in entries" :key="item.id" type="button" :style="{ paddingInlineStart: `${8 + Math.min(item.depth, 5) * 12}px` }" :aria-current="currentId === item.id ? 'location' : undefined" @click="navigate(item.id)">{{ item.title }}</button>
      <p v-if="!entries.length" class="directory-empty">暂无可跳转的章节。</p>
    </nav>
  </section>
</template>
<style scoped>
.reading-directory{min-width:0;padding:12px;background:var(--ui-card);border:1px solid var(--paper-line, #e3e7ed);border-radius:10px}
.directory-trigger{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;border:0;background:transparent;color:var(--paper-text, #34445a);padding:0;text-align:left;cursor:pointer;font:inherit;font-size:.875rem}
.directory-current{font-size:.75rem;line-height:1.5;color:var(--paper-secondary, #64748b);margin:6px 0 0;overflow-wrap:anywhere}
.directory-list{display:flex;flex-direction:column;max-height: min(40dvh,320px);overflow-y:auto;overscroll-behavior:contain;margin-top:8px;border-top:1px solid var(--paper-line, #edf0f3);padding-top:4px}
.directory-list button{flex-shrink:0;text-align:left;line-height:1.5;padding:6px 8px;border:0;background:transparent;font:inherit;font-size:.75rem;color:var(--paper-secondary, #526174);overflow-wrap:anywhere;cursor:pointer;border-radius:4px}
.directory-list button:hover,.directory-list button[aria-current]{background:var(--paper-secondary-soft, #eefaff);color:var(--paper-link, #007ca8)}
.directory-trigger:focus-visible,.directory-list button:focus-visible{outline:2px solid var(--paper-link, #009bd3);outline-offset:2px}
.directory-empty{font-size:.75rem;color:var(--paper-secondary, #64748b);margin:8px}
.desktop-directory{position:relative;z-index:45;padding:11px 12px}
.desktop-directory .directory-list{position:absolute;top:100%;left:-1px;right:-1px;margin:0;padding:8px;box-sizing:border-box;background:var(--ui-card);border:1px solid var(--paper-line, #dce5eb);border-radius:0 0 10px 10px;box-shadow:0 12px 28px var(--paper-shadow, #23334b20);max-height:min(50dvh,380px)}
</style>
