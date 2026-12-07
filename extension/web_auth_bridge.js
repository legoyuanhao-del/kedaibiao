window.addEventListener("message", async event => {
  if (event.source !== window || event.origin !== KDB_SITE ||
      event.data?.source !== "KEDAIBIAO_WEB_AUTH" || event.data?.type !== "PLUGIN_AUTH_RESULT") return;
  const { state, token, expires_at, ttl_mode, never_expires } = event.data;
  try {
    const result = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_CALLBACK", state, token, expires_at, ttl_mode, never_expires });
    if (result?.ok) window.postMessage({ source: "KEDAIBIAO_EXTENSION", type: "PLUGIN_AUTH_CONNECTED", state }, KDB_SITE);
  } catch { /* Reloaded extension or closed tab. Manual code remains available. */ }
});
