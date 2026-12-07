<script setup>
import { isNonKnowledge } from '@/utils/videoClassification.js'
import { ref, watch, onBeforeUnmount } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { videoPath } from '@/utils/videoLinks.js'
import LibraryFilters from './LibraryFilters.vue'
const props = defineProps({ lib: { type: Object, required: true }, nodes: { type: Array, default: () => [] }, types: { type: Array, default: () => [] } })
const router = useRouter(), filters = ref(null), filterOpen = ref(false)
const searchText = ref(props.lib.search)
let searchTimer
watch(() => props.lib.search, value => { searchText.value = value })
function cancelSearch() { clearTimeout(searchTimer) }
function filterClosed() { cancelSearch(); searchText.value = props.lib.search }
function submitSearch() {
  clearTimeout(searchTimer)
  props.lib.applyFilters({ ...props.lib.snapshotFilters(), search: searchText.value })
}
function search() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => props.lib.applyFilters({ ...props.lib.snapshotFilters(), search: searchText.value }), 220)
}
function goCreator(event, video) {
  if (!video.creator_id) return
  event.preventDefault(); event.stopPropagation()
  router.push(`/creator/${video.creator_mid || video.creator_id}`)
}

onBeforeUnmount(() => clearTimeout(searchTimer))
</script>

<template>
  <div class="mobile-library">
    <LibraryFilters ref="filters" v-model:open="filterOpen" :lib="lib" :nodes="nodes" :types="types" :search="searchText" @opened="cancelSearch" @closed="filterClosed" />
    <div class="mobile-results" :inert="filterOpen ? true : undefined">
      <form class="mobile-search" role="search" @submit.prevent="submitSearch"><input v-model="searchText" type="search" aria-label="搜索文章" placeholder="在当前范围内搜索文章" @input="search"/><button type="submit" aria-label="搜索">⌕</button></form>
      <div class="mobile-result-bar"><span role="status">{{ lib.loading ? '正在加载…' : `${lib.total.toLocaleString('zh-CN')}篇内容` }}</span><select :value="lib.sort" aria-label="文章排序" @change="lib.applyFilters({ ...lib.snapshotFilters(), sort: $event.target.value })"><option value="published">最新发布</option><option value="imported">最近导入</option></select></div>
      <p v-if="lib.error" class="mobile-empty" role="alert">加载失败：{{ lib.error }}<button @click="lib.refresh">重试</button></p>
      <div v-else-if="lib.loading && !lib.videos.length" class="mobile-articles" aria-label="正在加载文章"><div v-for="n in 12" :key="n" class="mobile-card-skeleton"/></div>
      <div v-else-if="!lib.videos.length" class="mobile-empty"><strong>没有符合条件的文章</strong><p>可从顶部任意一项筛选中放宽条件。</p><button @click="filters?.open('topic')">调整筛选</button></div>
      <div v-else class="mobile-articles">
        <RouterLink v-for="video in lib.videos" :key="video.id" :to="videoPath(video)" class="mobile-article" :class="{ 'non-knowledge': isNonKnowledge(video) }" :data-video-id="video.id"><h3>{{ video.title || video.bvid || '未命名视频' }}</h3><div class="mobile-article-meta"><span class="mobile-card-author" :class="{ link: video.creator_id }" :title="video.creator_name" @click="goCreator($event, video)">{{ video.creator_name || '未知UP主' }}</span><span class="mobile-content-state formal" :class="{ yes: video.has_formal_summary }" :aria-label="video.has_formal_summary ? '已有全文梳理' : '暂无全文梳理'">梳理{{ video.has_formal_summary ? '✓' : '−' }}</span><span class="mobile-content-state analysis" :class="{ yes: video.has_analysis }" :aria-label="video.has_analysis ? '已有专题解读' : '暂无专题解读'">解读{{ video.has_analysis ? '✓' : '−' }}</span></div></RouterLink>
      </div>
      <button v-if="lib.hasMore" class="mobile-more articles-more" :disabled="lib.loadingMore" @click="lib.loadMore">{{ lib.loadingMore ? '加载中…' : '加载更多文章' }}</button>
    </div>
  </div>

</template>

<style scoped>.mobile-library{--pink:var(--ui-accent);--line:var(--paper-line, #e4eaf0);color:var(--paper-text, #25384f);min-width:0;padding-bottom:30px}.mobile-library button,.mobile-library select,.mobile-library input{font-family:inherit}.mobile-library button{cursor:pointer}.mobile-results{padding-top:10px}.mobile-search{display:flex;align-items:center;border:1px solid var(--paper-line, #dce5ef);border-radius:8px;background:var(--paper-soft, #f7f9fc);min-height:40px}.mobile-search input{flex:1;min-width:0;width:100%;border:0;background:none;padding:8px 10px;outline:none;font-size:16px;color:var(--paper-text, #30455d)}.mobile-search button{border:0;background:none;font-size:27px;line-height:1;color:var(--paper-secondary, #506d8d);padding:3px 12px}.mobile-result-bar{display:flex;justify-content:space-between;align-items:center;margin:10px 0;font-size:11px;color:var(--paper-muted, #7d8ca0)}.mobile-result-bar select{border:0;max-width:125px;background:var(--ui-card);color:var(--paper-secondary, #42566e);font-size:11px;padding:5px}.mobile-articles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 12px}.mobile-article{display:block;min-width:0;padding:11px 0 12px;border-bottom:1px solid var(--paper-line, #e7edf3);text-decoration:none;color:var(--paper-text, #24364b);transition:background .15s}.mobile-article:active{background:var(--paper-soft, #fff2f6)}.mobile-article h3{font-size:13px;line-height:1.6;height:3.2em;margin:0 0 8px;font-weight:600;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere}.mobile-article-meta{display:flex;align-items:center;gap:4px;min-width:0}.mobile-card-author{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px;color:var(--paper-muted, #8796a9);line-height:20px}.mobile-card-author.link:active{color:var(--paper-link, #009fd5)}.mobile-content-state{flex:none;white-space:nowrap;font-size:8px;line-height:17px;padding:0 3px;border:1px solid var(--paper-line, #e7ebef);border-radius:4px;color:var(--paper-muted, #a1adba);background:var(--paper-soft, #f7f9fb)}.mobile-content-state.formal.yes{color:var(--paper-link, #009bd3);border-color:var(--paper-secondary-line, #b7e6f8);background:var(--paper-secondary-soft, #eefaff)}.mobile-content-state.analysis.yes{color:var(--paper-accent-hover, #ef5b8d);border-color:var(--paper-accent-line, #ffd2e1);background:var(--paper-accent-soft, #fff1f6)}.non-knowledge h3{color:var(--paper-muted, #7a8795)}.mobile-more{display:block;width:100%;border:1px solid var(--paper-line, #e1e9f1);border-radius:7px;color:var(--paper-link, #009acb);background:var(--ui-card);min-height:40px;font-size:12px;margin:8px 0}.articles-more{margin-top:18px}.mobile-empty{padding:40px 8px;font-size:13px;text-align:center;color:var(--paper-muted, #8897a8);overflow-wrap:anywhere}.mobile-empty strong{color:var(--paper-secondary, #536980)}.mobile-empty button{display:block;margin:18px auto 0;border:1px solid var(--paper-line, #dce8f0);padding:10px 18px;border-radius:7px;color:var(--paper-link, #009bd0);background:var(--paper-soft, #f6fcff)}.mobile-card-skeleton{height:90px;margin-bottom:1px;background:linear-gradient(100deg,var(--paper-soft, #f3f6f8),var(--paper-soft, #fafcfd),var(--paper-soft, #f3f6f8));border-radius:6px}</style>
