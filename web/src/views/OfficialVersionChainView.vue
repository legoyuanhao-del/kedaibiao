<script setup>
import { videoPath, isVideoBvid } from '@/utils/videoLinks.js'
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import StructuredAnalysis from '@/components/StructuredAnalysis.vue'
import { getOfficialVersionChain, getVideoByBvid } from '@/api/videos.js'

const route = useRoute()
const loading = ref(true)
const error = ref('')
const data = ref(null)

const STATUS_CLASS = {
  current: 'cur',
  superseded: 'his',
  user: 'usr',
}

function modelLabel(a) {
  if (!a) return ''
  return [a.model_provider, a.model_name].filter(Boolean).join(' · ')
}

function createdLabel(a) {
  if (!a?.created_at) return ''
  return String(a.created_at || '').slice(0, 16)
}

watch(() => route.fullPath, async (_path, _old, onCleanup) => {
  let cancelled = false
  onCleanup(() => { cancelled = true })
  loading.value = true
  error.value = ''
  try {
    const key = isVideoBvid(route.params.key) && route.query.p !== undefined ? (await getVideoByBvid(route.params.key, route.query.p)).video.id : route.params.key
    const result = await getOfficialVersionChain(key)
    if (cancelled) return
    data.value = result
  } catch (e) {
    if (cancelled) return
    error.value = e?.message || '加载失败（本页仅管理员可访问）'
  } finally {
    if (!cancelled) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <div class="chain-page">
    <header class="chain-header">
      <RouterLink class="back" :to="videoPath(route.params.key, { query: { p: route.query.p } })">← 返回视频页</RouterLink>
      <h1 class="title">官方版本链（18B/E5-3 管理员只读）</h1>
      <p v-if="data?.video" class="subtitle">
        {{ data.video.title }} · {{ data.video.bvid }}
      </p>
      <p class="subtitle">
        每视频官方线恰好一个当前正式版；旧版/旧卡/历史碰撞保留真实出处，仅管理员可追溯。
      </p>
    </header>

    <p v-if="loading" class="hint">加载中…</p>
    <p v-else-if="error" class="hint err">{{ error }}</p>
    <template v-else-if="data">
      <!-- 当前正式版 -->
      <section class="block">
        <h2 class="block-title">
          当前正式版
          <span class="badge cur">当前版</span>
        </h2>
        <div v-if="data.current" class="version-card cur">
          <div class="vc-head">
            <span class="vc-id">#{{ data.current.id }}</span>
            <span class="vc-meta">{{ createdLabel(data.current) }} · {{ modelLabel(data.current) }}</span>
            <span class="vc-meta">{{ data.current.prompt_template_id || '—' }}</span>
          </div>
          <p class="vc-cards">
            当前版关联卡：<b>{{ data.current.card_count }}</b> 张
            <span v-if="data.visibility?.current_version_cards === 0" class="no-cards">
              （当前版尚无卡 —— 普通用户不回退展示旧版卡）
            </span>
          </p>
          <StructuredAnalysis :source="data.current" />
        </div>
        <div v-else class="hint">该视频暂无当前正式版（见异常清单，待人工处理）。</div>
      </section>

      <!-- 系统历史版本 -->
      <section class="block">
        <h2 class="block-title">
          系统历史版本
          <span class="count">{{ data.historical?.length || 0 }}</span>
        </h2>
        <p v-if="!data.historical?.length" class="hint">无。</p>
        <div v-for="a in data.historical" :key="a.id" class="version-card his">
          <div class="superseded-banner">⚠️ 已被当前版（#{{ a.superseded_by || data.current?.id }}）替代</div>
          <div class="vc-head">
            <span class="vc-id">#{{ a.id }}</span>
            <span class="vc-meta">{{ createdLabel(a) }} · {{ modelLabel(a) }}</span>
            <span class="vc-meta">{{ a.prompt_template_id || '—' }}</span>
          </div>
          <p class="vc-cards">
            历史卡：<b>{{ a.card_count }}</b> 张 · 历史碰撞/引用：<b>{{ a.comparison_count }}</b> 条
            <span class="src-note">（卡仍指向原 #{{ a.id }}，未迁改）</span>
          </p>
          <details class="old-body">
            <summary>查看历史正文（只读）</summary>
            <StructuredAnalysis :source="a" />
          </details>
          <RouterLink class="back-to-current" :to="videoPath(route.params.key, { query: { p: route.query.p } })">→ 跳回当前版</RouterLink>
        </div>
      </section>

      <!-- 用户自制 / 其它非官方 -->
      <section class="block">
        <h2 class="block-title">
          用户自制 / 其它非官方
          <span class="count">{{ data.user_analyses?.length || 0 }}</span>
        </h2>
        <p v-if="!data.user_analyses?.length" class="hint">无。</p>
        <div v-for="a in data.user_analyses" :key="a.id" class="version-card usr">
          <div class="vc-head">
            <span class="vc-id">#{{ a.id }}</span>
            <span class="vc-meta">{{ createdLabel(a) }} · {{ modelLabel(a) }}</span>
            <span class="vc-meta">{{ a.prompt_template_id || '—' }}</span>
          </div>
          <p class="vc-cards">关联卡：<b>{{ a.card_count }}</b> 张（独立创作，不并入官方历史）</p>
          <details class="old-body">
            <summary>查看正文（只读）</summary>
            <StructuredAnalysis :source="a" />
          </details>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.chain-page { max-width: 980px; margin: 0 auto; padding: 16px 20px 60px; }
.chain-header { margin-bottom: 16px; }
.back { font-size: 0.8125rem; color: #00aeec; text-decoration: none; }
.title { margin: 6px 0 4px; font-size: 1.125rem; color: #18191c; }
.subtitle { margin: 2px 0; font-size: 0.8125rem; color: #9499a0; }
.hint { font-size: 0.8125rem; color: #9499a0; }
.hint.err { color: #e85d86; }
.block { margin-bottom: 22px; }
.block-title { font-size: 1rem; margin: 0 0 8px; color: #18191c; }
.block-title .count { color: #9499a0; font-weight: 400; margin-left: 6px; }
.badge { display: inline-block; font-size: 0.6875rem; font-weight: 800; padding: 2px 8px; border-radius: 999px; margin-left: 8px; vertical-align: middle; }
.badge.cur { color: #0a8f3c; background: #e5f7ec; }
.version-card { border: 1px solid #e3e5e7; border-radius: 12px; background: #fff; padding: 12px 14px; margin-bottom: 10px; }
.version-card.cur { border-color: #c9e8d2; }
.version-card.his { border-color: #f0d9c4; }
.version-card.usr { border-color: #e3e5e7; }
.vc-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 6px; }
.vc-id { font-weight: 800; font-size: 0.875rem; color: #18191c; }
.vc-meta { font-size: 0.75rem; color: #61666d; }
.vc-cards { margin: 4px 0; font-size: 0.75rem; color: #61666d; }
.no-cards { color: #e85d86; }
.src-note { color: #9499a0; }
.superseded-banner { font-size: 0.75rem; color: #b5560a; background: #fff3e6; border-radius: 8px; padding: 6px 10px; margin-bottom: 8px; }
.back-to-current { display: inline-block; margin-top: 8px; font-size: 0.75rem; color: #00aeec; text-decoration: none; }
.old-body summary { cursor: pointer; font-size: 0.75rem; color: #61666d; margin: 6px 0; }
.old-body { border-top: 1px dashed #e3e5e7; padding-top: 6px; }
</style>
