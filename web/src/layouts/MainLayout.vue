<script setup>
import { ref, onMounted, onUnmounted, computed, provide, watch, nextTick } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { useJobStore } from '@/stores/jobs.js'
import JobStatusBar from '@/components/JobStatusBar.vue'
import ThemeToggle from '@/components/ThemeToggle.vue'
import UserMenu from '@/components/UserMenu.vue'
import { readingCue, stopReadingCue } from '@/utils/readingCues.js'
import { SITE_NAME } from '@/config/brand.js'

const auth = useAuthStore()
const jobStore = useJobStore()
const route = useRoute()
const mainRef = ref(null)
watch(() => route.path, async (_path, _old, onCleanup) => {
  let active = true
  onCleanup(() => { active = false; stopReadingCue(mainRef.value) })
  await nextTick()
  if (active) readingCue(mainRef.value, 'page')
}, { flush: 'post' })
onUnmounted(() => stopReadingCue(mainRef.value))
const readerRoute = computed(() => !route.meta.requiresAdmin && route.name !== 'FeedbackAdmin')
const authorHomepage = import.meta.env.VITE_AUTHOR_HOMEPAGE?.trim()
const jobBarHeight = ref(0)
let jobBarObserver
async function measureJobBar() {
  await nextTick(); jobBarObserver?.disconnect()
  const bar = document.querySelector('.job-bar')
  const measure = () => { jobBarHeight.value = bar?.getBoundingClientRect().height || 0 }
  measure(); if (bar) { jobBarObserver = new ResizeObserver(measure); jobBarObserver.observe(bar) }
}
onMounted(measureJobBar)
onUnmounted(() => jobBarObserver?.disconnect())

const phoneMedia = window.matchMedia('(max-width: 767px)')
const isMobile = ref(phoneMedia.matches)
watch([() => jobStore.jobs.length, isMobile], measureJobBar)
function updateMobile(event) { isMobile.value = event.matches }
provide('mobileReadOnly', isMobile)
// 一期对外（2026-11-17）：宣传落地页 Landing 已随观点碰撞区一并摘除，手机白名单同步收窄。
const mobileRoutes = new Set(['Library', 'CreatorHome', 'VideoDetail', 'Login', 'EmailVerification', 'PasswordReset', 'EmailChange', 'NotFound', 'Me'])
const mobileRouteBlocked = computed(() => isMobile.value && !mobileRoutes.has(route.name))
onMounted(() => phoneMedia.addEventListener('change', updateMobile))
onUnmounted(() => phoneMedia.removeEventListener('change', updateMobile))

const isDetailRoute = computed(() => route.name === 'VideoDetail')
const mainClass = computed(() => route.name === 'Library' ? 'wrap library-wrap' : isDetailRoute.value ? 'wrap detail-reader-wrap' : route.name === 'CreatorHome' ? 'wrap creator-wrap' : route.name === 'Me' ? 'wrap account-wrap' : 'wrap')

onMounted(() => {
  jobStore.restore()
})
</script>

<template>
  <div :class="{ 'reader-shell': readerRoute }" :data-theme="readerRoute ? undefined : 'classic'">
  <header :class="['nav', { 'detail-reader-nav': isDetailRoute, 'creator-nav': route.name === 'CreatorHome' }]">
    <RouterLink class="brand" to="/library" :aria-label="`${SITE_NAME}，返回视频库`">
      <!-- 需求-001 定稿 E4：整机 + 屏幕里的对话（分析阅读），2026-08-17 产品方拍板 -->
      <span class="mark">
        <svg viewBox="0 0 120 120" aria-label="站标">
          <rect x="18" y="26" width="84" height="64" rx="16" fill="var(--ui-card)" stroke="var(--ui-text)" stroke-width="6" />
          <line x1="42" y1="90" x2="36" y2="104" stroke="var(--ui-text)" stroke-width="7" stroke-linecap="round" />
          <line x1="78" y1="90" x2="84" y2="104" stroke="var(--ui-text)" stroke-width="7" stroke-linecap="round" />
          <line x1="32" y1="50" x2="58" y2="50" stroke="var(--ui-accent)" stroke-width="7" stroke-linecap="round" />
          <line x1="88" y1="70" x2="62" y2="70" stroke="var(--ui-second)" stroke-width="7" stroke-linecap="round" />
        </svg>
      </span>
      <span>{{ SITE_NAME }}</span>
    </RouterLink>

    <span v-if="!isMobile" class="brand-tagline">整理和解读 B 站知识视频</span>
    <div class="spacer" />

    <div class="right">
      <ThemeToggle v-if="readerRoute" />
      <RouterLink
        v-if="auth.isAdmin && !isMobile"
        to="/settings/system"
        class="ntab admin"
        active-class="on"
      >
        管理
      </RouterLink>
      <a v-if="!isMobile" class="ntab ext" href="/api/extension/download" download>⬇ 插件下载</a>
      <UserMenu />
    </div>
  </header>

  <main ref="mainRef" :class="mainClass">
    <section v-if="mobileRouteBlocked" class="mobile-scope-notice" role="status">
      <h1>此功能请在电脑端使用</h1>
      <p>手机可浏览视频、UP 主，阅读资料、全文梳理和专题解读。</p>
      <RouterLink to="/library">返回视频分析区</RouterLink>
    </section>
    <RouterView v-else v-slot="{ Component }">
      <keep-alive include="LibraryView,VideoDetailView">
        <component :is="Component" />
      </keep-alive>
    </RouterView>
  </main>
  <a class="author-badge" :href="authorHomepage || '/support.html'" :target="authorHomepage ? '_blank' : undefined" rel="noopener noreferrer" :style="{ bottom: `${jobBarHeight + 12}px` }">
    <span class="mark" aria-hidden="true">
        <svg viewBox="0 0 120 120" aria-label="站标">
          <rect x="18" y="26" width="84" height="64" rx="16" fill="var(--ui-card)" stroke="var(--ui-text)" stroke-width="6" />
          <line x1="42" y1="90" x2="36" y2="104" stroke="var(--ui-text)" stroke-width="7" stroke-linecap="round" />
          <line x1="78" y1="90" x2="84" y2="104" stroke="var(--ui-text)" stroke-width="7" stroke-linecap="round" />
          <line x1="32" y1="50" x2="58" y2="50" stroke="var(--ui-accent)" stroke-width="7" stroke-linecap="round" />
          <line x1="88" y1="70" x2="62" y2="70" stroke="var(--ui-second)" stroke-width="7" stroke-linecap="round" />
        </svg>
    </span><span>{{ SITE_NAME }}{{ authorHomepage ? '作者主页' : '帮助与支持' }}</span>
  </a>
  <JobStatusBar v-if="!isMobile" />
  </div>
</template>

<style scoped>
.mobile-scope-notice{padding:32px 4px;line-height:1.8}.mobile-scope-notice h1{font-size:1.15rem}.mobile-scope-notice a{color:var(--paper-accent-hover, #d83e74)}
.mobile-library-title { display: none; }
.nav {
  position: sticky;
  top: 0;
  z-index: 40;
  height: 60px;
  background: var(--ui-nav);
  backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--ui-line);
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 0 28px;
}
.brand {
  color: inherit;
  text-decoration: none;
  display: flex;
  align-items: center;
  gap: 9px;
  font-weight: 700;
  font-size: 1.0625rem;
  flex-shrink: 0;
  cursor: pointer;
}
.brand-tagline {
  color: var(--ui-secondary);
  font-size: 0.8125rem;
  white-space: nowrap;
}
.mark {
  width: 28px;
  height: 28px;
  display: flex;
  align-items: center;
  justify-content: center;
}
.mark svg {
  width: 100%;
  height: 100%;
  display: block;
}
.navtabs {
  display: flex;
  gap: 14px;
  align-items: center;
}
.ntab {
  padding: 7px 15px;
  border-radius: 8px;
  font-size: 0.875rem;
  color: var(--ui-secondary);
  font-weight: 500;
  text-decoration: none;
  transition: 0.12s;
  border: none;
  background: none;
  cursor: pointer;
  white-space: nowrap;
}
.ntab:hover {
  background: var(--ui-soft);
  color: var(--ui-text);
}
.ntab.on {
  background: var(--ui-accent-soft);
  color: var(--ui-accent-hover);
  font-weight: 600;
}
.ntab.ext {
  color: var(--ui-second);
}
.ntab.ext:hover {
  background: var(--ui-secondary-soft);
}
.ntab.byok {
  color: var(--paper-link, #a05a00);
  background: var(--ui-note);
}
.ntab.byok:hover {
  background: var(--paper-secondary-soft, #ffecce);
}
.ntab.admin {
  color: var(--ui-accent-hover);
  background: var(--ui-accent-soft);
}
.ntab.admin:hover {
  background: var(--paper-accent-soft, #ffd4e2);
}
.spacer {
  flex: 1;
}
.right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.wrap {
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 24px 96px;
}
.wrap-full {
  max-width: none;
  margin: 0;
  padding: 0 0 36px;
  min-height: calc(100vh - 60px);
}
.author-badge{position:fixed;right:12px;z-index:39;display:flex;align-items:center;gap:5px;padding:4px 8px;border-radius:999px;background:var(--paper-nav, #ffffffcc);border:1px solid var(--paper-line, #e2e9ed);color:var(--paper-secondary, #64748b);font-size:10px;text-decoration:none;opacity:.58;transition:opacity .16s;box-shadow:0 1px 6px var(--paper-shadow, #20304008)}
.author-badge .mark{width:20px;height:20px}.author-badge:hover,.author-badge:focus-visible{opacity:1;color:var(--ui-second-hover)}
.job-bar {
  position: fixed;
  bottom: 0;
  left: 0;
  right: 0;
  z-index: 50;
}
@media (max-width: 767px) {
  /* 仅详情手机页由自己的文章栏承接返回/账号等入口，其他路由原栏不变。 */
  .detail-reader-nav { display: none; }
  .detail-reader-wrap { padding: 0 0 96px; }
  .library-wrap, .account-wrap { padding: 0 12px 96px; }
  .mobile-library-title { display: block; font-size: 15px; font-weight: 700; white-space: nowrap; }
  .nav {
    gap: 8px;
    padding: 0 12px;
  }
  .navtabs {
    display: none;
  }
  .right {
    min-width: 0;
    flex: 0 1 auto;
    gap: 4px;
  }
  .ntab.byok,
  .ntab.ext {
    width: 36px;
    height: 36px;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0;
    font-size: 0;
  }
  .ntab.byok::after {
    content: '🔑';
    font-size: 0.9375rem;
  }
  .ntab.ext::after {
    content: '⬇';
    font-size: 1rem;
  }
  .right :deep(.avatar) {
    width: 36px;
    min-width: 36px;
    height: 36px;
    box-sizing: border-box;
    justify-content: center;
    padding: 0;
    font-size: 0;
  }
  .right :deep(.avatar)::after {
    content: '我';
    font-size: 0.8125rem;
  }

}
@media(min-width:768px){:global(body:has(.creator-wrap)){margin:0}.creator-nav{box-sizing:border-box}.wrap.creator-wrap{padding-top:0;padding-bottom:0;height:calc(100dvh - 60px);box-sizing:border-box;overflow:hidden}}
</style>
