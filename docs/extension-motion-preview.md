# 插件 0.1.53 本机合成预览与专用嵌播链

在主仓已构建前端、已有 Python 依赖的情况下，一条命令启动：

```sh
.venv/bin/python -B scripts/preview_extension_motion.py
```

Chrome 打开终端显示的 `http://localhost:8842/video/BV1MKbY6JECF?p=1`。
切换上方 2D / 3D，再点插件第五页签。可以翻页、重播、旋转、缩放；切其它页签或收起会移除 iframe。
另有旧 v1 和无动画样本，均应不亮动画勾且不嵌播。身份变化按钮只发送本地合成事件，没有真实登录或令牌。

只绑定 127.0.0.1；端口占用就拒绝启动，不杀别的服务。`--port` 可明确指定另一个已登记空闲端口。没有前端构建会提示先运行 `npm --prefix web run build`，不会自动安装依赖或联网。

这是模拟 B 站侧栏，不是已经安装到 Chrome 的扩展。加载的是仓库真实 content.js、reading-renderer.js、CSS、Vue 公共播放器和实际应用的三层读路由；Chrome 后台消息桥由测试页替代，只把 GET 导向本机实际 API。localhost 宿主与 127.0.0.1 嵌播页为不同 origin，实际浏览器检查跨源祖先策略。

## 零生产副作用边界

- 不打开真实 `data/app.db`，不读生产身份，不连接 VPS、不启动 worker、不调用模型。
- 每次只在 `data/reports/.readonly-preview-*` 建合成库及两篇 v2、一篇 v1，退出自动清理。
- Python 文件/SQLite 写入限当次临时目录，主动联网被审计钩子拒绝；HTTP 写请求全部 405、管理读请求 403。
- 无常驻调度、无 launchd。按 Ctrl+C 正常退出；不会自动打开、修改老板 Chrome 配置或安装扩展。
- 预览只模拟只读阅读和嵌播，不能用于真实收录、登录、上传；实际 B 站安装体验仍由老板终验。

## 专用三层链

1. `/embed/motion/{BV_pN}?mode=plugin&artifact=UUID`：重新核当前公开来源、最新成品、有效 v2 声明；把已核条目嵌入独立构建页，无网站账号初始化或额外 API 写入。
2. `/embed/motion-player/{BV_pN}/{UUID}`：复用原可信播放器模板、nonce 和消息校验，指向本专用资源前缀。
3. `/embed/motion-assets/{BV_pN}/{UUID}/{path}`：每次重核公开来源与 v2，再用原 M4 路径/清单/字节校验读取；直接 document 导航拒绝。

三层仅放行 `frame-ancestors 'self' https://www.bilibili.com`；测试时 `BLIH_PLUGIN_EMBED_LOOPBACK_ORIGINS` 仅接受显式端口的 http(s) localhost / 127.0.0.1 / [::1] origin。未知主机、路径、通配符、凭据等拒绝，错误配置报 503。

原 `/api/motion-player/*`、`/api/motion-assets/*` 的模板与安全头构造器保持原样。专用链只改祖先名单及当前作品资源前缀，保留原 sandbox、nonce、connect-src none、frame-src/资源白名单与来源判据。普通网站和后台不放宽。

插件状态升级为 `extension-motion-status/v2`：只返回通过原 M4 校验的 v2，fixed 永远空；插件再核正文、分析 ID、组件指纹及 v2 声明。旧服务器或坏状态不挂播放器。v1 在原网站入口继续兼容可播。
