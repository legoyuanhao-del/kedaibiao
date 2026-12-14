<script setup>
import { vReadingTab } from '@/directives/readingTab.js'
import { ref, nextTick } from 'vue'
import ReadingDirectoryRows from './ReadingDirectoryRows.vue'
import { RouterLink } from 'vue-router'
import ThemeToggle from '@/components/ThemeToggle.vue'
import UserMenu from '@/components/UserMenu.vue'
const props = defineProps({ navigation: { type: Object, required: true }, video: Object, isAdmin: Boolean, activeTab: String, directoryEntries: { type: Array, default: null }, currentHeading: String })
const emit = defineEmits(['back', 'compare', 'navigate-heading'])
const directoryTrigger = ref(null)
function navigateItem(item) {
  if (props.directoryEntries) emit('navigate-heading',item.id)
  else props.navigation.goHeading(item)
}
function closeDirectory() { props.navigation.directory = false; nextTick(() => directoryTrigger.value?.focus()) }
</script>

<template>
  <header class="mobile-detail-dock" :class="{ 'motion-active': activeTab === 'motion' }" data-mobile-detail-header>
    <div class="mobile-detail-topline">
      <button type="button" @click="emit('back')">返回</button>
      <span class="mobile-detail-short-title">{{ navigation.compact ? (video?.title || video?.bvid || '阅读详情') : '阅读详情' }}</span>
      <ThemeToggle />
      <button type="button" :aria-expanded="navigation.menu" @click="navigation.directory = false; navigation.menu = !navigation.menu">更多</button>
    </div>

    <div v-if="navigation.menu" class="mobile-detail-popover" data-mobile-menu>
      <div class="mobile-detail-menu-group">
        <RouterLink to="/library">视频分析区</RouterLink>
        <UserMenu />
      </div>
    </div>

  </header>
  <section v-if="video" class="mobile-detail-intro" :class="{ 'motion-active': activeTab === 'motion' }">
    <h1><button class="mobile-detail-title" :class="{ expanded: navigation.expanded }" :aria-expanded="navigation.expanded" @click="navigation.expanded = !navigation.expanded">{{ video.title || video.bvid }}</button></h1>
    <div class="mobile-detail-author"><RouterLink :to="`/creator/${video.creator_mid || video.creator_id}`">{{ video.creator_name || '未知 UP 主' }} ›</RouterLink><button :aria-expanded="navigation.expanded" @click="navigation.expanded = !navigation.expanded">{{ navigation.expanded ? '收起资料' : '展开资料' }}</button></div>
    <div v-if="navigation.expanded" class="mobile-detail-metadata"><slot name="metadata" /></div>
  </section>
    <nav v-if="video" class="mobile-detail-tabs" :class="{'motion-mode':activeTab==='motion'}" aria-label="阅读内容">
      <button v-for="tab in [{ key: 'materials', label: '资料' }, { key: 'formal', label: '全文梳理' }, { key: 'analysis', label: '专题解读' }, { key: 'motion', label: '重点逻辑动画' }]" :key="tab.key" v-reading-tab="navigation.primary === tab.key" :class="['kind-' + tab.key, { on: navigation.primary === tab.key }]" :aria-current="navigation.primary === tab.key ? 'page' : undefined" @click="navigation.selectTab(tab.key)">{{ tab.label }}</button>
      <slot v-if="activeTab==='motion'" name="motion-tools" />
      <template v-else><button ref="directoryTrigger" class="minor" :aria-expanded="navigation.directory" @click="navigation.menu = false; navigation.directory = !navigation.directory">目录</button>
      <button class="minor" aria-label="回到顶部" @click="navigation.top()">顶部</button></template>
    </nav>
    <div v-if="navigation.directory" class="mobile-detail-popover mobile-detail-directory" data-mobile-directory data-reading-directory @keydown.esc.stop="closeDirectory">
      <div class="mobile-directory-head"><strong>当前内容目录</strong><button type="button" @click="closeDirectory">收起目录</button></div>
      <p v-if="!(directoryEntries || navigation.headings).length">当前内容没有章节标题，可直接向下阅读。</p>
      <ReadingDirectoryRows :entries="directoryEntries || navigation.headings" :current-id="currentHeading" @navigate="navigateItem" />
    </div>
</template>

<style scoped>
.mobile-detail-dock{position:sticky;top:0;z-index:40;background:var(--ui-card);border-bottom:1px solid var(--paper-line, #e8ebef);color:var(--paper-text, #263345)}
.mobile-detail-topline{height:36px;display:flex;align-items:center;gap:12px;padding:0 12px}
button{font:inherit;color:inherit;background:none;border:0;cursor:pointer}
.mobile-detail-topline button{padding:6px 0;font-size:.8125rem;flex-shrink:0}
.mobile-detail-short-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.75rem;color:var(--paper-secondary, #536174)}
.mobile-detail-tabs{position:sticky;top:36px;z-index:39;background:var(--ui-card);border-bottom:1px solid var(--paper-line, #e8ebef);display:flex;height:39px;align-items:stretch;padding:0 8px;gap:2px;overflow-x:auto}
.mobile-detail-tabs button{flex:1 0 auto;min-width:0;font-size:.8125rem;white-space:nowrap;border-bottom:2px solid transparent;font-weight:600;padding:0 8px}
.mobile-detail-tabs button.on{color:var(--paper-accent-hover, #dc477c);border-color:var(--paper-accent-line, #ed6594)}
.mobile-detail-tabs button.minor{flex:0 0 auto;font-size:.75rem;font-weight:400;color:var(--paper-secondary, #536174);padding:0 9px}
.mobile-detail-tabs.motion-mode{overflow-x:auto;height:39px;position:relative;top:auto}
.mobile-detail-tabs.motion-mode>button{padding:0 8px;font-size:12px}
.mobile-detail-tabs.motion-mode :deep(.motion-page-menus){flex:0 0 auto;align-items:stretch}

.mobile-detail-popover{position:absolute;top:100%;right:8px;left:8px;max-height:min(65dvh,480px);overflow:auto;overscroll-behavior:contain;border:1px solid var(--paper-line, #dce3ea);box-shadow:0 8px 24px var(--paper-shadow, #24354820);background:var(--ui-card);border-radius:0 0 10px 10px;padding:10px;animation:detail-float .18s ease-out}
.mobile-detail-menu-group{display:flex;flex-wrap:wrap;gap:8px;padding:6px 0}
.mobile-detail-menu-group+.mobile-detail-menu-group{border-top:1px solid var(--paper-line, #e8ebef)}
.mobile-detail-menu-group>button,.mobile-detail-menu-group>a{display:block;padding:8px 10px;color:var(--paper-text, #34445a);font-size:.8125rem;text-decoration:none;background:var(--paper-soft, #f5f7fa);border-radius:5px}
.mobile-detail-popover.mobile-detail-directory{position:fixed;top:auto;bottom:12px;max-height:min(28dvh,230px);border-radius:10px;z-index:45;display:flex;flex-direction:column;gap:4px;font-size:.8125rem}
.mobile-detail-intro{padding:12px 12px 9px;background:var(--ui-card)}
.mobile-detail-intro h1{margin:0}
.mobile-detail-title{padding:0;text-align:left;font-size:1.125rem;font-weight:650;line-height:1.45;width:100%;overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow-wrap:anywhere}
.mobile-detail-title.expanded{display:block;overflow:visible}
.mobile-detail-author{display:flex;align-items:center;gap:12px;font-size:.75rem;margin-top:7px;line-height:1.5}
.mobile-detail-author a{color:var(--paper-secondary, #4b6076);text-decoration:none;overflow-wrap:anywhere;min-width:0}
.mobile-detail-author button{margin-left:auto;flex-shrink:0;font-size:.75rem;color:var(--paper-secondary, #657387)}
.mobile-detail-metadata{font-size:.75rem;line-height:1.7;color:var(--paper-secondary, #536174);margin-top:8px;overflow-wrap:anywhere}
@media (max-height:500px) and (orientation:landscape) {
  .mobile-detail-intro.motion-active{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:8px;padding:4px 12px}
  .mobile-detail-intro.motion-active h1{min-width:0}
  .mobile-detail-intro.motion-active .mobile-detail-title{font-size:.875rem;line-height:1.3}
  .mobile-detail-intro.motion-active .mobile-detail-author{margin-top:0;justify-content:flex-end;white-space:nowrap}
  .mobile-detail-intro.motion-active .mobile-detail-metadata{grid-column:1/-1;margin-top:0}
}
@keyframes detail-float{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
@media(prefers-reduced-motion:reduce){.mobile-detail-popover{animation:none}}

.mobile-detail-tabs .kind-materials{--reading-ink:var(--status-quick-ink, #64748b);--reading-bg:var(--status-quick-bg, #f1f5f9);--reading-icon:url('../../assets/reading/file.svg')}
.mobile-detail-tabs .kind-formal{--reading-ink:var(--status-transcript-ink, #009bd3);--reading-bg:var(--status-transcript-bg, #eefaff);--reading-icon:url('../../assets/reading/full.svg')}
.mobile-detail-tabs .kind-analysis{--reading-ink:var(--status-analysis-ink, #ef5b8d);--reading-bg:var(--status-analysis-bg, #fff1f6);--reading-icon:url('../../assets/reading/layers.svg')}
.mobile-detail-tabs .kind-motion{--reading-ink:var(--status-motion-ink, #b45309);--reading-bg:var(--status-motion-bg, #fff7ed);--reading-icon:url('../../assets/reading/play.svg')}
.mobile-detail-tabs button:not(.minor){color:var(--reading-ink);position:relative}.mobile-detail-tabs button:not(.minor)::before{content:"";position:absolute;inset:0 auto 0 0;width:8px;background:currentColor;mask:var(--reading-icon) center/contain no-repeat;pointer-events:none}
.mobile-detail-tabs button.on{color:var(--reading-ink);border-color:currentColor;background:var(--reading-bg)}
</style>


<style scoped>.mobile-directory-head{display:flex;align-items:center;justify-content:space-between;gap:10px;position:sticky;top:-10px;padding:4px 0;background:var(--ui-card);z-index:1}.mobile-directory-head button{font-size:.72rem;white-space:nowrap;color:var(--ui-accent-hover)}</style>
