window.addEventListener("message", async event => {
  // 网站由首页、登录页切入个人中心时不重载文档，每次消息都须核验当前页面。
  if (window.top !== window || window.location.pathname !== "/me" || event.source !== window || event.origin !== KDB_SITE ||
      event.data?.source !== "KEDAIBIAO_WEB_AUTH") return;
  try {
    if (event.data.type === "PLUGIN_AUTH_REQUEST") {
      const { requestId } = event.data;
      if (typeof requestId !== "string" || !/^[a-zA-Z0-9_-]{16,80}$/.test(requestId)) return;
      const reply = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_SITE_CONNECT" });
      if (reply?.ok) window.postMessage({ source: "KEDAIBIAO_EXTENSION", type: "PLUGIN_AUTH_READY", panelAnalysis: true, requestId, state: reply.data.state }, KDB_SITE);
      return;
    }
    if (event.data.type !== "PLUGIN_AUTH_RESULT") return;
    const { state, token } = event.data;
    const result = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_CALLBACK", state, token });
    if (result?.ok) window.postMessage({ source: "KEDAIBIAO_EXTENSION", type: "PLUGIN_AUTH_CONNECTED", state }, KDB_SITE);
  } catch { /* The extension was reloaded or the page was closed. */ }
});
