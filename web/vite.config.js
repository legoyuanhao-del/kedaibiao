import { defineConfig, loadEnv } from 'vite'
import { readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

// Vite copies public/ verbatim. Set both the visible address and mailto in the
// finished static pages, which are also served directly to extension stores.
function contactPages(email = 'support@example.com') {
  if (!/^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(email)) {
    throw new Error('VITE_CONTACT_EMAIL 必须是可公开的有效邮箱')
  }
  return {
    name: 'public-contact-pages',
    apply: 'build',
    async writeBundle({ dir }) {
      for (const name of ['privacy.html', 'support.html']) {
        const file = resolve(dir, name)
        const html = await readFile(file, 'utf8')
        await writeFile(file, html.replaceAll('support@example.com', () => email))
      }
    },
  }
}

export default defineConfig(({ mode }) => {
  // 本地开发可用 .env.development.local（已 gitignore）覆盖 API_TARGET，无需改代码
  const env = loadEnv(mode, __dirname, '')
  const API_TARGET = process.env.API_TARGET || env.API_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [vue(), contactPages(process.env.VITE_CONTACT_EMAIL || env.VITE_CONTACT_EMAIL || undefined)],
    resolve: {
      dedupe: ['react', 'react-dom', 'supertokens-web-js', 'supertokens-website'],
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    // 构建产物通过 FastAPI / mount 提供服务，资源路径用根路径
    base: '/',
    server: {
      port: 5173,
      // 开发时把 /api 代理到后端 FastAPI，避免 CORS 和启两套服务
      proxy: {
        '/api': {
          target: API_TARGET,
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: 'dist',
      rollupOptions: { input: { app: fileURLToPath(new URL('./index.html', import.meta.url)), motionEmbed: fileURLToPath(new URL('./motion-embed.html', import.meta.url)) } },
      emptyOutDir: true,
    },
  }
})
