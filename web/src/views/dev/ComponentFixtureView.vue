<script setup>
// 结构组件渲染预览页（仅 dev 环境注册路由，见 router/index.js）。
// 样本来源：docs/samples/analysis-components-fixture.json（任务书 docs/task-kimi-component-render.md 配套）。
import fixture from '@/dev/analysis-components-fixture.json'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'

const samples = fixture.samples
</script>

<template>
  <div class="fixture-page">
    <section v-for="(s, idx) in samples" :key="idx" class="fixture-sample" :data-sample-id="s.id">
      <h2 class="fixture-title">{{ s.id }} — {{ s.title }}</h2>
      <StructuredAnalysis :source="s" />
    </section>
  </div>
</template>

<style scoped>
.fixture-page {
  max-width: 860px;
  margin: 0 auto;
  padding: 20px 16px 60px;
  display: grid;
  grid-template-columns: minmax(0, 1fr); /* 防 grid min-content 撑破窄屏 */
  gap: 32px;
}
.fixture-title {
  font-size: 0.9375rem;
  color: #61666d;
  border-bottom: 1px dashed #e3e5e7;
  padding-bottom: 8px;
}
</style>
