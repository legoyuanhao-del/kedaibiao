<script setup>
defineProps({ progress: { type: Object, required: true } })
</script>

<template>
  <section class="progress" aria-label="分析处理进度">
    <div class="progress-heading" role="status">
      <span>{{ progress.isMine ? (progress.active ? '我的申请' : '我的上次申请') : '此视频的任务' }}</span>
      <strong :class="{ incomplete: progress.incomplete }">{{ progress.title }}</strong>
    </div>
    <ol class="steps" aria-label="处理步骤">
      <li v-for="node in progress.nodes" :key="node.key" :class="node.status"
        :aria-current="node.status === 'running' ? 'step' : undefined">
        <span class="node" aria-hidden="true">{{ node.status === 'completed' ? '✓' : node.status === 'failed' ? '!' : '' }}</span>
        <span class="label">{{ node.label }}</span>
        <small class="status">{{ node.statusLabel }}</small>
      </li>
    </ol>
    <p v-if="progress.message || progress.released" class="progress-note" role="status">
      <span v-if="progress.message">{{ progress.message }}</span>
      <span v-if="progress.released">已退回 {{ progress.released }} 积分。</span>
    </p>
  </section>
</template>

<style scoped>
.progress { margin: 9px 0; padding: 8px 0; border-block: 1px solid var(--ui-line, #e3e7ed); }
.progress-heading { display: flex; justify-content: space-between; align-items: baseline; gap: 4px; color: var(--ui-secondary); }
.progress-heading strong { color: var(--ui-text); font-size: .7rem; }
.progress-heading .incomplete { color: var(--ui-error); }
.steps { display: flex; margin: 8px 0 0; padding: 0; list-style: none; }
.steps li { position: relative; display: grid; justify-items: center; flex: 1 1 0; min-width: 0; row-gap: 2px; text-align: center; }
.steps li:not(:last-child)::after {
  content: '';
  position: absolute;
  inset: 7px auto auto calc(50% + 8px);
  width: calc(100% - 16px);
  border-top: 1px solid var(--ui-line, #e3e7ed);
}
.steps li.completed::after { border-color: var(--ui-success, #486750); }
.node {
  display: grid;
  place-items: center;
  width: 15px;
  height: 15px;
  box-sizing: border-box;
  border: 1px solid var(--ui-line, #e3e7ed);
  border-radius: 50%;
  color: var(--ui-secondary);
  background: var(--ui-soft);
  font: 700 .65rem/1 system-ui, sans-serif;
}
.label { font-size: .67rem; font-weight: 600; line-height: 1.2; }
.status { color: var(--ui-secondary); font-size: .625rem; line-height: 1.15; }
.completed .node { color: var(--ui-success); border-color: currentColor; background: var(--ui-success-soft); }
.completed .status { color: var(--ui-success); }
.running .node { color: var(--ui-accent); border-color: currentColor; background: var(--ui-accent-soft); }
.running .node::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  animation: node-pulse 1.7s ease-in-out infinite;
}
.running .status { color: var(--ui-accent); font-weight: 600; }
.failed .node, .invalid .node { color: var(--ui-error); border-color: currentColor; }
.failed .status, .invalid .status { color: var(--ui-error); }
.progress-note { margin: 7px 0 0; color: var(--ui-secondary); }
@keyframes node-pulse { 50% { transform: scale(1.45); opacity: .55; } }
@media (prefers-reduced-motion: reduce) {
  .running .node::before { animation: none; }
}
</style>
