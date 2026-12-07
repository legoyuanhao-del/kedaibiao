<script setup>
import { isNonKnowledge, NON_KNOWLEDGE_HINT } from '@/utils/videoClassification.js'
import { videoPath } from '@/utils/videoLinks.js'
import { ref, watch, computed } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { STATUS_LABELS, statusStyle } from '@/config/library.js'
import { formatDateShort, formatDuration } from '@/utils/format.js'

const props = defineProps({
  video: { type: Object, required: true },
  showCover: { type: Boolean, default: true },
})

const router = useRouter()

const coverFailed = ref(false)

watch(
  () => props.video.cover_url,
  () => {
    coverFailed.value = false
  },
)

function publishedDate(video) {
  return formatDateShort(video.published_at) || formatDateShort(video.saved_at)
}

function goCreator(e) {
  if (!props.video.creator_id) return
  e.preventDefault()
  e.stopPropagation()
  router.push(`/creator/${props.video.creator_mid || props.video.creator_id}`)
}

function badgeCount(label) {
  const n = label.badge ? label.badge(props.video) : 0
  return n > 1 ? n : 0
}

// 5A：非知识类 = 新分类结论（权威）或旧字段（兼容期兜底）。置灰弱化 + 标签显示「非知识类」。
const isNotRecommended = computed(() => isNonKnowledge(props.video))

// 新分类标签（prd-v7 §3.1）：知识类=分析类型+领域路径(前两层)，非知识标签统一由 isNotRecommended 渲染。
// 未分类 → 返回明确的 {kind:'unclassified'}，两侧状态一致表达「尚未分类」，
// 绝不回退旧兜底（旧兜底会拿 UP 主默认大类冒充本视频分类）；
// 仅「字段完全缺失/接口未带」才返回 null，走 v-else 兼容兜底（已做对称修正、不取 UP 主默认值）
const newCats = computed(() => {
  const c = props.video?.classification
  if (!c || typeof c !== 'object') return null
  if (c.knowledge_status === 'knowledge') {
    const segs = Array.isArray(c.path_segments) ? c.path_segments : []
    const names = segs.map((s) => s?.name).filter(Boolean)
    // R2：只判到一级（depth==1）→ 二级位置显示"待细分"（depth 取自 taxonomy_nodes，无冗余字段）
    const lastDepth = segs.length ? Number(segs[segs.length - 1]?.depth) : 2
    const pending = lastDepth <= 1
    const domain = pending
      ? (names[0] ? names[0] + ' > 待细分' : '待细分')
      : names.slice(0, 2).join(' > ')
    const typeName = c.analysis_type_name || ''
    if (!domain && !typeName) return null
    return { kind: 'knowledge', typeName, domain, fullPath: names.join(' > '), pending }
  }
  // 其余状态（unclassified / 未知）＝「未判定」：明确返回未判定态，
  // 不再 return null 落入旧兜底 → 杜绝「左侧 UP 主大类 + 右侧尚未分类」的矛盾卡
  return { kind: 'unclassified' }
})
</script>

<template>
  <RouterLink :to="videoPath(video)" class="card">
    <div v-if="showCover" class="cover">
      <img
        v-if="video.cover_url && !coverFailed"
        :src="video.cover_url"
        alt=""
        loading="lazy"
        referrerpolicy="no-referrer"
        @error="coverFailed = true"
      />
      <div v-else class="cover-placeholder">▶</div>
    </div>
    <div :class="['meta', isNotRecommended ? 'not-recommended' : '']">
      <!-- 需求-004：标题只有一行时也要在预留的两行高度里上下居中，与两行标题的卡片对齐 -->
      <h3 class="title"><span class="title-text">{{ video.title || video.bvid || '未命名视频' }}</span></h3>
      <div class="row">
        <span :class="['creator', video.creator_id ? 'link' : '']" @click="goCreator">{{ video.creator_name || '未知 UP 主' }}</span>
        <span v-if="publishedDate(video)" class="when">{{ publishedDate(video) }}</span>
        <span v-if="video.duration" class="duration">{{ formatDuration(video.duration) }}</span>
      </div>
      <div class="cats">
        <span v-if="isNotRecommended" class="pill subcat non-knowledge" :title="NON_KNOWLEDGE_HINT">非知识类</span>
        <template v-else-if="newCats">
          <template v-if="newCats.kind === 'knowledge'">
            <span v-if="newCats.typeName" class="pill type" :title="`解读类型：${newCats.typeName}`">{{ newCats.typeName }}</span>
            <span v-if="newCats.domain" class="pill subcat" :title="`内容领域：${newCats.fullPath || newCats.domain}`">{{ newCats.domain }}</span>
          </template>
          <span v-else class="pill subcat unclassified" title="尚未分类">尚未分类</span>
        </template>
        <template v-else>
          <!-- 兼容兜底：调用方不带 classification 字段时走这里。
               已做对称修正——未判定时只显示一个「尚未分类」，不显示 video.video_type（可能来自 UP 主默认大类）
               也不引用 creator_default_video_type（北极星 §2.4b：UP 主统计倾向不是本视频事实）。 -->
          <template v-if="video.sub_category">
            <span class="pill type">{{ video.video_type || '通用类型' }}</span>
            <span class="pill subcat">{{ video.sub_category }}</span>
          </template>
          <span v-else class="pill subcat unclassified" title="尚未分类">尚未分类</span>
        </template>
      </div>
      <div class="labels">
        <span
          v-for="(label, idx) in STATUS_LABELS"
          :key="label.key"
          :style="statusStyle(label)"
          :class="[
            'label',
            label.has(video) ? `on kind-${label.key}` : 'off',
            isNotRecommended && idx >= 2 ? 'muted' : '',
          ]"
        >
          {{ label.label }}
          <sup v-if="label.has(video) && badgeCount(label)">{{ badgeCount(label) }}</sup>
        </span>
      </div>
    </div>
  </RouterLink>
</template>

<style scoped>
.card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: var(--ui-card);
  border: 1px solid var(--ui-line);
  border-radius: 10px;
  overflow: hidden;
  text-decoration: none;
  color: inherit;
  transition: box-shadow 0.15s;
}
.card:hover {
  box-shadow: 0 4px 14px var(--paper-shadow, rgba(0, 0, 0, 0.08));
}
.cover {
  aspect-ratio: 16 / 10;
  background: var(--paper-soft, #f1f2f3);
  display: flex;
  align-items: center;
  justify-content: center;
}
.cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.cover-placeholder {
  font-size: 2.0rem;
  color: var(--ui-accent);
}
.meta {
  padding: 10px 12px 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  flex: 1;
  min-width: 0;
}
.title {
  margin: 0;
  font-size: 0.875rem;
  line-height: 1.4;
  color: var(--ui-text);
  align-self: flex-start;
  width: 100%;
  min-height: 2.8em;
  /* 需求-004：外层 flex 垂直居中，单行标题不顶格 */
  display: flex;
  align-items: center;
  justify-content: center;
}
.title-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  text-wrap: balance;
  text-align: center;
  width: 100%;
}
.row {
  display: flex;
  justify-content: center;
  align-items: center;
  text-align: center;
  gap: 8px;
  font-size: 0.75rem;
  color: var(--ui-secondary);
  white-space: nowrap;
  overflow: hidden;
  width: 100%;
}
.creator {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.creator.link {
  color: var(--ui-second);
  cursor: pointer;
}
.creator.link:hover {
  text-decoration: underline;
}
.when,
.duration {
  flex: none;
  color: var(--ui-muted);
}
.cats {
  display: flex;
  justify-content: center;
  align-items: center;
  text-align: center;
  gap: 6px;
  flex-wrap: nowrap;
  overflow: hidden;
  width: 100%;
}
.pill {
  font-size: 0.6875rem;
  padding: 2px 6px;
  border-radius: 4px;
  border: 1px solid var(--ui-line);
  background: var(--ui-soft);
  color: var(--ui-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.pill.type,.pill.subcat{background:var(--ui-contrast);color:var(--ui-contrast-ink);border-color:var(--ui-contrast-line)}
.pill.type{flex:none}
.pill.unclassified {
  background: var(--paper-soft, #f1f3f5);
  color: var(--ui-muted);
  border-color: var(--ui-line);
}
.pill.non-knowledge {
  background: var(--paper-soft, #f1f3f5);
  color: var(--ui-muted);
  border-color: var(--ui-line);
}
.labels {
  display: flex;
  justify-content: center;
  align-items: center;
  text-align: center;
  gap: 5px;
  flex-wrap: nowrap;
  margin-top: auto;
  padding-top: 6px;
  border-top: 1px solid var(--paper-soft, #f1f2f3);
  width: 100%;
}
.label {
  font-size: 0.6875rem;
  font-weight: 600;
  padding: 2px 5px;
  border-radius: 4px;
  white-space: nowrap;
  position: relative;
}
.label.off {
  color: var(--ui-muted);
  background: var(--paper-soft, #e8e8e8);
}
.label.on{color:var(--status-color);background:var(--status-background)}
.meta.not-recommended .label.on.muted {
  background: var(--ui-soft);
  color: var(--ui-muted);
}
.meta.not-recommended .pill.subcat.not-recommended {
  background: var(--paper-soft, #f1f3f5);
  color: var(--ui-muted);
  border-color: var(--ui-line);
}
.label sup {
  font-size: 0.5rem;
  font-weight: 700;
  position: absolute;
  right: -2px;
  bottom: -7px;
  color: var(--paper-accent-hover, #f44);
}

</style>
