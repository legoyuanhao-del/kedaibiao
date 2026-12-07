<script setup>
import { ref,onMounted,onBeforeUnmount } from 'vue'
defineProps({display:Object,canExport:Boolean,shareMessage:String})
const emit=defineEmits(['theme','accent','preview','download','share'])
const root=ref(null),panel=ref(null),open=ref(''),position=ref({})
function close(){open.value=''}
function toggle(name){const rect=root.value.getBoundingClientRect();position.value={top:rect.bottom+'px',right:Math.max(8,window.innerWidth-rect.right)+'px'};open.value=open.value===name?'':name}
function outside(e){if(!root.value?.contains(e.target)&&!panel.value?.contains(e.target))close()}
function frameFocus(){queueMicrotask(()=>{if(document.activeElement?.tagName==='IFRAME')close()})}
function scrolled(e){if(!panel.value?.contains(e.target))close()}
function key(e){if(e.key==='Escape'&&open.value){const name=open.value;close();root.value?.querySelector(`[data-opener="${name}"]`)?.focus()}}
function action(name){emit(name);if(name!=='theme'&&name!=='accent')close()}
onMounted(()=>{document.addEventListener('pointerdown',outside);document.addEventListener('keydown',key);document.addEventListener('scroll',scrolled,true);window.addEventListener('resize',close);window.addEventListener('blur',frameFocus)})
onBeforeUnmount(()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',key);document.removeEventListener('scroll',scrolled,true);window.removeEventListener('resize',close);window.removeEventListener('blur',frameFocus)})
defineExpose({close})
</script>
<template>
  <span ref="root" class="motion-page-menus">
    <button type="button" class="motion-menu-opener" data-opener="display" :aria-expanded="open==='display'" @click="toggle('display')">显示 ▾</button>
    <button type="button" class="motion-menu-opener" data-opener="more" :aria-expanded="open==='more'" @click="toggle('more')">更多 ▾</button>
    <Teleport to="body"><section v-if="open" ref="panel" :style="position" class="motion-menu-panel" :aria-label="open==='display'?'动画显示菜单':'更多功能菜单'">
      <template v-if="open==='display'">
        <p v-if="!display?.canAccent && !display?.canTheme">当前动画没有可调整的显示项。</p>
        <button v-if="display?.canAccent" @click="action('accent')">配色</button>
        <button v-if="display?.canTheme" :aria-pressed="display?.theme==='dark'" @click="action('theme')">明暗</button>
      </template>
      <template v-else>
        <div class="motion-menu-actions"><button :disabled="!canExport" @click="action('preview')">预览导出内容</button><button :disabled="!canExport" @click="action('download')">下载网页文件（HTML）</button><button @click="action('share')">复制站内页面链接</button></div>
        <p>动画离线导出暂未提供；可复制站内页面链接。</p>
        <p v-if="shareMessage" role="status">{{shareMessage}}</p>
        <slot name="request" />
      </template>
    </section></Teleport>
  </span>
</template>
<style scoped>
.motion-page-menus{display:flex;justify-content:flex-end;position:relative;gap:4px;min-width:0}
.motion-menu-opener{border:0;background:var(--ui-card, #fff);font:12px/1.4 sans-serif;color:var(--paper-secondary, #536174);padding:7px 5px;min-width:42px;min-height:39px;white-space:nowrap;cursor:pointer}
.motion-menu-panel{position:fixed;z-index:80;width:280px;max-width:calc(100vw - 24px);max-height:55dvh;overflow:auto;overscroll-behavior:contain;box-sizing:border-box;border:1px solid var(--paper-line, #dce3ea);border-radius:8px;background:var(--ui-card, #fff);box-shadow:0 8px 24px var(--paper-shadow, #24354820);padding:10px;font:13px/1.6 sans-serif;white-space:normal}
.motion-menu-panel button{display:block;width:100%;text-align:left;font:inherit;border:1px solid var(--paper-line, #e3e7ed);background:var(--ui-card, #fff);border-radius:5px;padding:7px 9px;min-width:42px;min-height:39px;color:var(--paper-text, #34445a);cursor:pointer;margin:0 0 5px}.motion-menu-panel button:disabled{opacity:.5;cursor:default}.motion-menu-panel p{margin:4px 0}
</style>
