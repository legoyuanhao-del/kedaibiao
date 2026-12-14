<script setup>
import '@/styles/mobile-reading.css'
import { computed } from 'vue'
import { renderMarkdown } from '@/utils/renderMarkdown.js'

const props = defineProps({
  source: {
    type: String,
    default: '',
  },
})

const rendered = computed(() => renderMarkdown(props.source))
</script>

<template>
  <div class="markdown-body" v-html="rendered" />
</template>

<style scoped>
.markdown-body {
  font-size: 0.9375rem;
  line-height: 1.9;
  color: var(--ui-text);
}
.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  margin: 20px 0 10px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ui-text);
}
.markdown-body :deep(h4),
.markdown-body :deep(h5) {
  margin: 14px 0 8px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ui-text);
}
.markdown-body :deep(h1) { font-size: 1.625rem; }
.markdown-body :deep(h2) { font-size: 1.5rem; }
.markdown-body :deep(h3) { font-size: 1.0625rem; }
.markdown-body :deep(h4) { font-size: 0.9375rem; }
.markdown-body :deep(h5) { font-size: 0.875rem; }
.markdown-body :deep(p) {
  margin: 0 0 12px;
  font-size: 0.9375rem;
  line-height: 1.9;
}
.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  margin: 0 0 12px 18px;
  padding: 0;
}
.markdown-body :deep(li) {
  margin-bottom: 6px;
}
.markdown-body :deep(blockquote) {
  margin: 0 0 12px;
  padding: 10px 14px;
  border-left: 3px solid var(--ui-note-rule);
  background: var(--paper-note, #f6f7f8);
  border-radius: 0 8px 8px 0;
  color: var(--ui-secondary);
}
.markdown-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.75rem;
  padding: 2px 5px;
  background: var(--paper-soft, #f1f2f3);
  border-radius: 4px;
}
.markdown-body :deep(pre.code-block) {
  background: var(--ui-soft);
  padding: 14px;
  border-radius: 8px;
  overflow: auto;
  margin: 0 0 14px;
}
.markdown-body :deep(pre.code-block code) {
  background: transparent;
  padding: 0;
}
.markdown-body :deep(hr) {
  border: none;
  border-top: 1px solid var(--ui-line);
  margin: 16px 0;
}
.markdown-body :deep(table.md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8125rem;
  margin-bottom: 14px;
}
.markdown-body :deep(table.md-table th),
.markdown-body :deep(table.md-table td) {
  border: 1px solid var(--ui-line);
  padding: 8px 10px;
  text-align: left;
  vertical-align: top;
}
.markdown-body :deep(table.md-table th) {
  background: var(--ui-soft);
  font-weight: 600;
}
.markdown-body :deep(.time-link) {
  color: var(--ui-second);
  cursor: pointer;
  text-decoration: underline;
}
</style>
