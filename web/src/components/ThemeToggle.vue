<script setup>
import { useTheme } from '@/composables/useTheme.js'
const { theme, setTheme } = useTheme()
</script>

<template>
  <button class="theme-switch" type="button"
    :aria-label="theme === 'classic' ? '切换为暖纸阅读配色' : '切换为经典粉蓝配色'"
    @click="setTheme(theme === 'classic' ? 'warm-paper' : 'classic')">
    <span aria-hidden="true">◐</span> {{ theme === 'classic' ? '经典' : '暖纸' }}
  </button>
</template>

<style scoped>
.theme-switch {
  flex:none;display:inline-flex;align-items:center;gap:5px;min-height:34px;padding:4px 10px;
  background:var(--ui-card);color:var(--ui-secondary);border:1px solid var(--ui-line);
  border-radius:20px;font:inherit;font-size:.76rem;cursor:pointer;white-space:nowrap;
}
.theme-switch:hover { background:var(--ui-soft);color:var(--ui-text); }
</style>
