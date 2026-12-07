<script setup>
// P2 骨架打磨工作台：只读展示真实 composition 快照，不重新调用模型或拼 Prompt。
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, RouterLink } from 'vue-router'
import { getSkeletonWorkbenchVideo } from '@/api/knowledge.js'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'

const route = useRoute()

// 这三个是事件分析首轮的跨领域样本：国际时政 / 社会政策 / 金融资本。
const samples = [
  { id: '258', label: '258 · 国际事件分析' },
  { id: '64', label: '64 · 社会政策：社保、租房与税改' },
  { id: '148', label: '148 · 金融资本：SpaceX 上市' },
]

function initialSample(key, fallback) {
  const raw = Array.isArray(route.query[key]) ? route.query[key][0] : route.query[key]
  return samples.some((sample) => sample.id === String(raw)) ? String(raw) : fallback
}

const leftKey = ref(initialSample('left', '258'))
const rightKey = ref(initialSample('right', '64'))
const left = ref(null)
const right = ref(null)
const loading = ref(false)
const error = ref('')

function moduleOf(side, layer) {
  return (side?.prompt?.modules || []).find((module) => module.layer === layer) || null
}

function moduleText(side, layer, fallback) {
  return moduleOf(side, layer)?.content || fallback
}

const skeletonsMatch = computed(() => {
  const a = moduleOf(left.value, 'type_skeleton')
  const b = moduleOf(right.value, 'type_skeleton')
  return Boolean(a && b && a.content === b.content)
})

const commonSkeleton = computed(() => moduleOf(left.value, 'type_skeleton') || moduleOf(right.value, 'type_skeleton'))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [nextLeft, nextRight] = await Promise.all([
      getSkeletonWorkbenchVideo(leftKey.value),
      getSkeletonWorkbenchVideo(rightKey.value),
    ])
    left.value = nextLeft
    right.value = nextRight
  } catch (e) {
    left.value = null
    right.value = null
    error.value = e?.message || '工作台材料加载失败'
  } finally {
    loading.value = false
  }
}

watch([leftKey, rightKey], load)
onMounted(load)
</script>

<template>
  <div class="workbench-page">
    <header class="page-head">
      <RouterLink class="back" to="/library">← 返回视频库</RouterLink>
      <h1>骨架打磨工作台</h1>
      <p>
        这是两条不同视频的横向对照，不是同一视频的新旧版本对比。按“共同骨架 → 各自领域填充 → 实际最终 Prompt → 分析成品”拆开看。
        这里展示的是当次保存下来的 Prompt 快照，不会重新调用模型。
      </p>
    </header>

    <div class="sample-selectors">
      <label>左侧样本
        <select v-model="leftKey">
          <option v-for="sample in samples" :key="sample.id" :value="sample.id">{{ sample.label }}</option>
        </select>
      </label>
      <span class="vs">对照</span>
      <label>右侧样本
        <select v-model="rightKey">
          <option v-for="sample in samples" :key="sample.id" :value="sample.id">{{ sample.label }}</option>
        </select>
      </label>
    </div>

    <p v-if="loading" class="hint">正在读取两篇已保存的分析与 Prompt 快照…</p>
    <p v-else-if="error" class="hint error">{{ error }}</p>

    <template v-else-if="left && right">
      <section class="common-card">
        <div class="card-title-row">
          <div>
            <span class="eyebrow">第一层</span>
            <h2>两边共用的骨架</h2>
          </div>
          <span :class="['match-badge', { bad: !skeletonsMatch }]">
            {{ skeletonsMatch ? '两篇使用同一份骨架' : '两篇骨架版本不同，需先核对' }}
          </span>
        </div>
        <p class="meta">
          {{ left.video.analysis_type_name }} · {{ left.video.analysis_type_id }}
          <template v-if="commonSkeleton"> · {{ commonSkeleton.module_key }} v{{ commonSkeleton.version }}</template>
        </p>
        <pre>{{ commonSkeleton?.content || '未找到骨架快照。' }}</pre>
      </section>

      <div class="comparison-grid">
        <section class="side-card">
          <header class="side-header">
            <span class="side-tag">左侧视频 · {{ left.video.path_text || '未标注领域' }}</span>
            <h2>{{ left.video.title }}</h2>
            <p>本次成品分析 #{{ left.analysis.id }} · {{ left.analysis.created_at }}</p>
          </header>
          <section class="prompt-block">
            <h3>第二层：领域填充知识</h3>
            <pre>{{ moduleText(left, 'domain_lens', '本次没有已发布的领域镜头；骨架按通用规则运行。') }}</pre>
          </section>
          <section class="prompt-block">
            <h3>第三层：最终合并 Prompt</h3>
            <pre>{{ left.prompt.final_prompt }}</pre>
          </section>
          <section class="article-block">
            <h3>第四层：分析文章成品</h3>
            <StructuredAnalysis :source="left.analysis" />
          </section>
        </section>

        <section class="side-card">
          <header class="side-header">
            <span class="side-tag">右侧视频 · {{ right.video.path_text || '未标注领域' }}</span>
            <h2>{{ right.video.title }}</h2>
            <p>本次成品分析 #{{ right.analysis.id }} · {{ right.analysis.created_at }}</p>
          </header>
          <section class="prompt-block">
            <h3>第二层：领域填充知识</h3>
            <pre>{{ moduleText(right, 'domain_lens', '本次没有已发布的领域镜头；骨架按通用规则运行。') }}</pre>
          </section>
          <section class="prompt-block">
            <h3>第三层：最终合并 Prompt</h3>
            <pre>{{ right.prompt.final_prompt }}</pre>
          </section>
          <section class="article-block">
            <h3>第四层：分析文章成品</h3>
            <StructuredAnalysis :source="right.analysis" />
          </section>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.workbench-page { max-width: 1680px; margin: 0 auto; padding: 20px 24px 72px; color: #18191c; }
.page-head { margin-bottom: 18px; }
.back { font-size: 0.8125rem; color: #00aeec; text-decoration: none; }
.page-head h1 { margin: 7px 0 5px; font-size: 1.5rem; }
.page-head p { margin: 0; color: #61666d; font-size: 0.8125rem; line-height: 1.7; }
.sample-selectors { display: flex; align-items: end; gap: 12px; margin-bottom: 16px; padding: 14px 16px; border: 1px solid #e3e5e7; border-radius: 12px; background: #fff; }
.sample-selectors label { display: grid; gap: 5px; flex: 1; color: #61666d; font-size: 0.75rem; font-weight: 700; }
.sample-selectors select { width: 100%; padding: 8px 10px; border: 1px solid #d9dce1; border-radius: 8px; background: #fff; color: #18191c; }
.vs { padding-bottom: 8px; color: #9499a0; font-size: 0.75rem; }
.hint { color: #9499a0; font-size: 0.8125rem; }.hint.error { color: #e65c7b; }
.common-card, .side-card { border: 1px solid #e3e5e7; border-radius: 14px; background: #fff; }
.common-card { margin-bottom: 16px; padding: 18px; }
.card-title-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.eyebrow { color: #fb7299; font-size: 0.75rem; font-weight: 800; }.card-title-row h2 { margin: 3px 0 0; font-size: 1.125rem; }
.match-badge { padding: 5px 9px; border-radius: 999px; background: #ecf9f2; color: #168552; font-size: 0.75rem; font-weight: 700; }.match-badge.bad { background: #fff1f3; color: #d6426a; }
.meta { margin: 8px 0 10px; color: #61666d; font-size: 0.75rem; }
pre { max-height: 420px; margin: 0; overflow: auto; padding: 12px; border: 1px solid #edf0f2; border-radius: 9px; background: #f7f8fa; color: #3b3e44; font: 12px/1.7 ui-monospace, SFMono-Regular, Menlo, monospace; white-space: pre-wrap; word-break: break-word; }
.comparison-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.side-card { min-width: 0; overflow: hidden; }
.side-header { padding: 16px 16px 13px; border-bottom: 1px solid #edf0f2; }.side-tag { color: #00aeec; font-size: 0.75rem; font-weight: 700; }.side-header h2 { margin: 6px 0; font-size: 1.0rem; line-height: 1.45; }.side-header p { margin: 0; color: #9499a0; font-size: 0.75rem; }.side-header a { color: #00aeec; text-decoration: none; }
.prompt-block, .article-block { padding: 16px; border-bottom: 1px solid #edf0f2; }.article-block { border-bottom: 0; }.prompt-block h3, .article-block h3 { margin: 0 0 9px; color: #303236; font-size: 0.875rem; }
@media (max-width: 960px) { .comparison-grid { grid-template-columns: 1fr; }.sample-selectors { align-items: stretch; flex-direction: column; }.vs { align-self: center; padding: 0; } }
</style>
