// Shared by the isolated video panel, extension pages and background worker.
const KDB_SITE = "https://kedaibiao.legogogogo.cn";
const DEFAULT_TAB_PRIORITY = Object.freeze(["analysis", "model", "official", "transcript", "motion"]);
const LEGACY_HEIGHT_PRESETS = ["320", "460", "620"];
const PANEL_SETTINGS = Object.freeze({
  panelTheme: "warm-paper", panelBodyHeight: null, panelHeightMode: null, panelTabPriority: DEFAULT_TAB_PRIORITY,
});
function normalizeTabPriority(raw) {
  const valid = Array.isArray(raw) ? raw.filter(key => DEFAULT_TAB_PRIORITY.includes(key)) : [];
  return [...new Set([...valid, ...DEFAULT_TAB_PRIORITY])];
}
function panelPreferences(values = {}) {
  const preset = LEGACY_HEIGHT_PRESETS.includes(values.panelHeightMode) ? Number(values.panelHeightMode) : 460;
  const raw = values.panelBodyHeight ?? preset;
  const pixels = typeof raw === "string" && raw.trim() ? Number(raw) : raw;
  const height = Number.isFinite(pixels) ? Math.min(800, Math.max(240, pixels)) : 460;
  return { theme: values.panelTheme === "classic" ? "classic" : "warm-paper", height,
    priority: normalizeTabPriority(values.panelTabPriority) };
}
async function readPanelPreferences() {
  const values = await chrome.storage.local.get(PANEL_SETTINGS);
  const prefs = panelPreferences(values);
  if (values.panelBodyHeight == null && LEGACY_HEIGHT_PRESETS.includes(values.panelHeightMode)) {
    await chrome.storage.local.set({ panelBodyHeight: prefs.height });
  }
  return prefs;
}
function panelHeightLabel(height) {
  return height < 400 ? "紧凑" : height < 560 ? "标准" : "宽大";
}
function activeConnection(items) {
  const expiry = Number(items.serverTokenExpiresAt);
  return Boolean(items.serverToken && items.serverAuthorizationKind === "extension" &&
    (items.serverTokenNeverExpires === true || (Number.isFinite(expiry) && expiry > Date.now())));
}
function connectionLabel(items) {
  if (items.serverTokenNeverExpires) return "已连接 · 长期有效";
  return items.serverTokenTtlMode === "30d" ? "已连接 · 30 天内有效" : "已连接 · " + new Date(items.serverTokenExpiresAt).toLocaleString() + " 到期";
}
