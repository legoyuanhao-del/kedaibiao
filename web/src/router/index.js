import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth.js'
import { getVideo, getVideoByBvid } from '@/api/videos.js'
import { canonicalVideoRoute } from '@/utils/videoLinks.js'
import MainLayout from '@/layouts/MainLayout.vue'
import LibraryView from '@/views/LibraryView.vue'
import AccountView from '@/views/AccountView.vue'
import AuthView from '@/views/AuthView.vue'
import EmailChangeView from '@/views/EmailChangeView.vue'
import NotFoundView from '@/views/NotFoundView.vue'

const base = import.meta.env.BASE_URL || '/'

// 一期对外（产品方 2026-11-17）：只开放「插件导入 → 全文梳理 / 专题解读 → 重点逻辑动画」。
// 观点碰撞区（KnowledgeView）、动态首页（FeedView）与宣传落地页（LandingView）从对外路由整块摘除；
// 专用源码已移至独立休眠档案；旧 /knowledge、/feed 地址由末行通配路由落到 404 页。
const routes = [
  {
    path: '/',
    component: MainLayout,
    redirect: '/library',
    children: [
      { path: 'admin', name: 'FeedbackAdmin', component: () => import('@/views/FeedbackAdminView.vue') },
      { path: 'library', name: 'Library', component: LibraryView },
      // C6 账户安全（邮箱、积分、插件授权）已经在 AccountView；此前误接 HomeView，
      // 导致登录用户无法领取/撤销插件有限授权。保留同一登录门禁和 /account 兼容入口。
      { path: 'me', name: 'Me', component: AccountView, meta: { requiresAuth: true } },
      { path: 'account', redirect: '/me' },
      { path: 'login', redirect: to => ({ path: '/auth', query: to.query }) },
      { path: 'auth', name: 'Login', component: AuthView, meta: { guest: true } },
      { path: 'auth/change-email', name: 'EmailChange', component: EmailChangeView },
      // 邮件链接会落在 /auth/verify-email；该页只把 URL 中的一次性 token 交给 Core 校验。
      { path: 'auth/verify-email', name: 'EmailVerification', component: AuthView },
      { path: 'auth/reset-password', name: 'PasswordReset', component: AuthView },
      // dev-only：结构组件渲染预览（/dev/components），生产构建不注册
      ...(import.meta.env.DEV
        ? [
            {
              path: 'dev/components',
              name: 'DevComponents',
              component: () => import('@/views/dev/ComponentFixtureView.vue'),
            },
          ]
        : []),
      {
        path: 'settings',
        name: 'Settings',
        component: () => import('@/views/SettingsView.vue'),
        meta: { requiresAuth: true, requiresAdmin: true },
      },
      {
        path: 'settings/:section',
        name: 'SettingsSection',
        component: () => import('@/views/SettingsView.vue'),
        meta: { requiresAuth: true, requiresAdmin: true },
      },
      { path: 'prompts', redirect: '/settings/system' },
      { path: 'jobs', redirect: '/settings/content' },
      { path: 'admin/creators', redirect: '/settings/users' },
      { path: 'admin/videos', redirect: '/settings/content' },
      {
        path: 'admin/skeleton-workbench',
        name: 'SkeletonWorkbench',
        component: () => import('@/views/SkeletonWorkbenchView.vue'),
        meta: { requiresAuth: true, requiresAdmin: true },
      },
      {
        path: 'video/:key',
        name: 'VideoDetail',
        component: () => import('@/views/VideoDetailView.vue'),
      },
      {
        path: 'video/:key/compare',
        name: 'VideoCompare',
        component: () => import('@/views/CompareAnalysisView.vue'),
        meta: { requiresAuth: true, requiresAdmin: true },
      },
      {
        path: 'video/:key/chain',
        name: 'OfficialVersionChain',
        component: () => import('@/views/OfficialVersionChainView.vue'),
        meta: { requiresAuth: true, requiresAdmin: true },
      },
      {
        path: 'creator/:key',
        name: 'CreatorHome',
        component: () => import('@/views/CreatorHomeView.vue'),
      },
      { path: ':pathMatch(.*)*', name: 'NotFound', component: NotFoundView },
    ],
  },
]

export function createAppRouter(pinia) {
  const router = createRouter({
    history: createWebHistory(base),
    routes,
  })

  router.beforeEach(async (to, from, next) => {
    // R3 cutover 兼容：旧 /v2/ 书签自动跳转到根路径
    if (to.path.startsWith('/v2/')) {
      return next({ path: to.path.replace(/^\/v2/, '') || '/', query: to.query, hash: to.hash, replace: true })
    }

    const auth = useAuthStore(pinia)

    if (to.meta.requiresAuth && !auth.isLoggedIn) {
      const query = to.name === 'Me' && to.query.plugin_connect === '1'
        ? { returnTo: to.fullPath } : { redirect: to.fullPath }
      return next({ name: 'Login', query })
    }

    if (to.meta.requiresAdmin && !auth.isAdmin) {
      return next({ name: 'Library' })
    }

    if (to.meta.guest && auth.isLoggedIn) {
      return next({ name: 'Library' })
    }

    const canonical = ['VideoDetail', 'VideoCompare', 'OfficialVersionChain'].includes(to.name)
      ? await canonicalVideoRoute(to, getVideo, getVideoByBvid)
      : null
    next(canonical || undefined)
  })

  return router
}
