# biliup Vue 前端（分步迁移中）

这是 biliup 新前端脚手架，目标是在不影响现有 `server/app/static/` 旧站的前提下，逐步重做成 Vue 3 + Vite SPA。

## 目录约定

- `web/`：新 Vue 应用根目录
- `web/src/`：源码
- `web/dist/`：构建产物（已加入 `.gitignore`，CI/本地 build 生成）
- 旧站继续挂在 `/`，新站挂在 `/v2`，两套并存便于回退。

## 常用命令

```bash
cd web
npm install
npm run dev      # 开发服务器，默认 http://localhost:5173/v2/，/api 代理到后端 8000
npm run build    # 构建到 web/dist，FastAPI /v2 mount 会托管它
npm run preview  # 预览生产构建
```

开发时如果后端不在 8000，可临时改代理：

```bash
API_TARGET=http://127.0.0.1:9876 npm run dev
```

## 后端 /v2 mount

`server/app/main.py` 已新增：

```python
app.mount("/v2", StaticFiles(directory=SERVER_DIR.parent / "web" / "dist", html=True), name="vue")
```

旧站 `/` mount 保持不动，回退 = 移除这一行或不再访问 `/v2`。

## 开发代理

`vite.config.js` 已配置：

```js
server: {
  proxy: {
    '/api': 'http://127.0.0.1:8000',
  },
}
```

启动后端（如 `uvicorn app.main:app --port 8000`）后，前端 dev server 可直接调用 `/api/*`。

## 当前进度

- [x] Step 0：Vue + Vite 脚手架，`/v2` mount
- [x] Step 1：API 客户端层（按域拆分，复刻旧站 `api()`）
- [x] Step 2：应用骨架（Vue Router、顶部三入口、用户头像下拉、登录守卫）
- [x] Step 3：视频库域（列表 / 搜索 / 分类 / UP主 / 状态筛选 / 封面卡）
- [x] Step 4：分析工作台（视频详情容器 + tab）
- [x] Step 5：知识卡片库 / 碰撞检索台
- [x] Step 6：我的主页 / Prompt 创作
- [x] Step 7：设置与管理（admin 后台）

架构方案见 `docs/vue-migration-plan.md`。
