# Huashu本地依赖来源与复制

固定官方源码 https://github.com/alchaincyf/huashu-motion/tree/5f2608c2e12abcf518f74dde86093b19f7f88603 ，自有代码MIT，不是旧Frametell改名。GSAP3.14.2保原Standard no-charge许可全文（不是MIT）：原网页可按上游提交及清单中的源 SHA 定位，GSAP-LICENSE.html是去除外链脚本/样式的同正文静态阅读版，源与输出SHA分别记录；字体OFL保版权清单。没有复制作者豆子花叔人物/toon、示范角色、音频、视频或AGPL旧代码。

浏览器需要本地vendor/gsap.min.js、runtime/om-engine.js、runtime/om.js与fonts/fonts.css。先在head声明composition vars/root合同，加载om-engine（原注入入口的本地classic等价）、gsap、om，再加载新场景；注册window.__timelines[id]的paused timeline；等load与window.__omReady，再等待document.fonts.ready/必要OM.ready，才能seek/preview。window.__omEngine.info()/seek(t)/preview(t,playing)可检查与驱动；原om-player为可选原源码，不强制实例化。网页运行无需Node/API/CDN/FFmpeg。

运行时文件均为原字节；只新增字体聚合CSS。源码/字节映射在SOURCE-MANIFEST.json；原JS即完整可读源码，GSAP为随上游同版本预构建bundle，许可与源获取路径保持，不冒称其为MIT。复制脚本完整随包SOURCE-package-huashu-runtime.py，已有固定源的制作机器运行 `python3 SOURCE-package-huashu-runtime.py --source /path/to/huashu-motion --out /path/to/output` 即可，无网络/安装；本次source参数指本轮完整vendor。

Noto Sans SC为上游GB2312子集500/700/800/900，不能保证生僻字/全汉字覆盖；当前实际组件另由成品验收核对。未下载或安装新字体。所有画面/外壳源码由本包其它同级文件提供，交付不依赖这些作者机器来源路径。
