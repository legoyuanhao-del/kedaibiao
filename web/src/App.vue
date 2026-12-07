<script setup>
import { RouterView } from 'vue-router'
</script>

<template>
  <RouterView />
</template>

<style>
@import './styles/themes.css';

html[data-theme="warm-paper"] body:has(.reader-shell) { margin: 0; background: var(--ui-canvas); color: var(--ui-text); }
html[data-theme="warm-paper"] .reader-shell :focus-visible { outline-color: var(--ui-focus); }
:root {
  font-size: 18px;      /* 桌面基准：相对旧硬编码 px 约 +12.5%，接近旧版组件字号 */
}
@media (max-width: 1024px) {
  :root { font-size: 16px; }
}
</style>
