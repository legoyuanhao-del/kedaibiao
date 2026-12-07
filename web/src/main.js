import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { createAppRouter } from './router/index.js'
import { useAuthStore } from './stores/auth.js'

const pinia = createPinia()

// 启动前先恢复登录态，再安装 router/挂载：Vue Router 在 app.use(router) 时就会触发
// 首屏导航，若 restore 未完成，受保护路由（如 /settings/...）的守卫会看到未登录而
// 弹回登录页→/me。把 router 安装推迟到 restore 之后，直接刷新受保护路由才能停在该页。
const auth = useAuthStore(pinia)
auth.restore().finally(() => {
  const router = createAppRouter(pinia)
  const app = createApp(App)
  app.use(pinia)
  app.use(router)
  app.mount('#app')
})
