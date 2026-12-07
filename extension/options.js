const FIXED_SERVER_URL = KDB_SITE;
const PANEL_DEFAULT_MODE_KEY = "panelDefaultMode";
const DEFAULT_PANEL_MODE = "expanded";
const authorizationCodeInput = document.querySelector("#serverAuthorizationCode");
const loginStateEl = document.querySelector("#loginState");
const loggedInView = document.querySelector("#loggedInView");
const loginFormView = document.querySelector("#loginFormView");
const loginAccountText = document.querySelector("#loginAccountText");
const accountStatusEl = document.querySelector("#accountStatus");
const apiStatusEl = document.querySelector("#apiStatus");
const defaultModeStatusEl = document.querySelector("#defaultModeStatus");
let publicAccountsEnabled = null;
let publicStatusSequence = 0;
const defaultModeInputs = [...document.querySelectorAll('input[name="panelDefaultMode"]')];

document.querySelector("#serverUrlText").textContent = FIXED_SERVER_URL;
document.querySelector("#versionText").textContent = chrome.runtime.getManifest().version;

let connectionActionSequence = 0;

function hasCurrentConnection(items) {
  return activeConnection(items);
}

function readCurrentConnection() {
  return chrome.storage.local.get({ serverToken: "", serverTokenExpiresAt: 0, serverReconnectRequired: false, serverTokenNeverExpires: false, serverTokenTtlMode: "", serverAuthorizationKind: "" });
}

function showLoginState(items) {
  const isLoggedIn = hasCurrentConnection(items);
  loggedInView.classList.toggle("hidden", !isLoggedIn);
  loginFormView.classList.toggle("hidden", isLoggedIn);
  if (isLoggedIn) loginAccountText.textContent = connectionLabel(items);
  else loginStateEl.textContent = items.serverReconnectRequired ? "连接已失效，请重新连接。" : publicAccountsEnabled === false ? "账号暂未开放" : "未连接";
}

function normalizePanelDefaultMode(value) {
  return value === "collapsed" ? "collapsed" : DEFAULT_PANEL_MODE;
}

function showPanelDefaultMode(value) {
  const mode = normalizePanelDefaultMode(value);
  defaultModeInputs.forEach((input) => { input.checked = input.value === mode; });
}

chrome.storage.local.get({ [PANEL_DEFAULT_MODE_KEY]: DEFAULT_PANEL_MODE }, (items) => {
  if (chrome.runtime.lastError) {
    showPanelDefaultMode(DEFAULT_PANEL_MODE);
    return;
  }
  showPanelDefaultMode(items[PANEL_DEFAULT_MODE_KEY]);
});

chrome.storage.local.get({ serverToken: "", serverTokenExpiresAt: 0, serverReconnectRequired: false, serverTokenNeverExpires: false, serverTokenTtlMode: "", serverAuthorizationKind: "" }, (items) => {
  if (items.serverToken && !activeConnection(items)) {
    chrome.runtime.sendMessage({ type: "SERVER_AUTH_STATE" }).catch(() => {});
    items.serverToken = "";
  }
  // 授权码只存在本次粘贴，重新打开设置页必须为空。
  authorizationCodeInput.value = "";
  showLoginState(items);
});

document.querySelector("#loginSave").textContent = "连接并保存";
document.querySelector("#logout").textContent = "断开连接";
authorizationCodeInput.placeholder = "粘贴网站领取的连接码";
const beginConnect = document.querySelector("#beginConnect");
beginConnect.addEventListener("click", async () => {
  try {
    const reply = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_BEGIN_WEB_CONNECT" });
    if (!reply?.ok) throw new Error(reply?.error || "无法打开网站");
  } catch (error) { accountStatusEl.textContent = error.message; }
});

const heightSlider = document.querySelector("#panelBodyHeight");
const themeInputs = [...document.querySelectorAll('input[name="panelTheme"]')];
const priorityList = document.querySelector("#tabPriority");
const priorityRows = [...document.querySelectorAll("#tabPriority [data-key]")];
let priority = normalizeTabPriority();
let draggedKey = null;

function showHeight(height) {
  heightSlider.value = String(height);
  document.querySelector("#panelBodyHeightValue").textContent = `${height} px · ${panelHeightLabel(height)}`;
}
function showPriority(order) {
  priority = order;
  for (const row of priorityRows) {
    const index = order.indexOf(row.dataset.key);
    row.querySelector('[data-move="-1"]').disabled = index === 0;
    row.querySelector('[data-move="1"]').disabled = index === order.length - 1;
  }
  order.forEach((key, index) => {
    const row = priorityRows.find(item => item.dataset.key === key);
    if (row && priorityList.children[index] !== row) priorityList.insertBefore(row, priorityList.children[index]);
  });
}
async function refreshPreferences() {
  const prefs = await readPanelPreferences();
  showHeight(prefs.height);
  showPriority(prefs.priority);
  themeInputs.forEach(input => { input.checked = input.value === prefs.theme; });
  document.documentElement.dataset.theme = prefs.theme;
}
async function savePreference(values) {
  try {
    await chrome.storage.local.set(values);
    defaultModeStatusEl.textContent = "已保存";
  } catch (error) {
    await refreshPreferences();
    defaultModeStatusEl.textContent = `保存失败：${error.message || "请重试"}`;
  }
}
function saveHeight(height) {
  showHeight(height);
  return savePreference({ panelBodyHeight: height });
}
heightSlider.addEventListener("input", () => saveHeight(Number(heightSlider.value)));
document.querySelector("#resetHeight").addEventListener("click", () => saveHeight(460));
themeInputs.forEach(input => input.addEventListener("change", () => savePreference({ panelTheme: input.value })));

function movePriority(key, to) {
  const from = priority.indexOf(key);
  if (from < 0 || to < 0 || to >= priority.length || from === to) return;
  const order = [...priority];
  order.splice(from, 1);
  order.splice(to, 0, key);
  showPriority(order);
  return savePreference({ panelTabPriority: order });
}
document.querySelector("#resetPriority").addEventListener("click", () => {
  showPriority(normalizeTabPriority());
  return savePreference({ panelTabPriority: priority });
});
for (const row of priorityRows) {
  for (const button of row.querySelectorAll("[data-move]")) {
    button.addEventListener("click", () => {
      movePriority(row.dataset.key, priority.indexOf(row.dataset.key) + Number(button.dataset.move));
      (button.disabled ? row.querySelector("[data-move]:enabled") : button).focus();
    });
  }
  row.addEventListener("dragstart", event => {
    draggedKey = row.dataset.key;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", draggedKey);
    row.classList.add("dragging");
  });
  row.addEventListener("dragover", event => {
    if (!draggedKey || draggedKey === row.dataset.key) return;
    event.preventDefault();
    row.classList.add("drop-target");
  });
  row.addEventListener("dragleave", event => {
    if (!row.contains(event.relatedTarget)) row.classList.remove("drop-target");
  });
  row.addEventListener("drop", event => {
    event.preventDefault();
    movePriority(draggedKey, priority.indexOf(row.dataset.key));
    clearDrag();
  });
  row.addEventListener("dragend", clearDrag);
}
function clearDrag() {
  draggedKey = null;
  priorityRows.forEach(row => row.classList.remove("dragging", "drop-target"));
}
refreshPreferences();
chrome.storage.onChanged?.addListener(async (changes, area) => {
  if (area !== "local") return;
  if (Object.keys(PANEL_SETTINGS).some(key => changes[key])) await refreshPreferences();
  if (changes.panelDefaultMode) showPanelDefaultMode(changes.panelDefaultMode.newValue);
  if (Object.keys(changes).some(key => key.startsWith("serverToken") || key === "serverReconnectRequired")) showLoginState(await readCurrentConnection());
});

document.querySelector("#loginSave").addEventListener("click", async () => {
  if (publicAccountsEnabled !== true) { accountStatusEl.textContent = "请先确认账号功能已开放。"; return; }
  const authorizationCode = authorizationCodeInput.value.trim();
  if (!authorizationCode) { accountStatusEl.textContent = "请粘贴网站领取的插件连接码。"; return; }
  const action = ++connectionActionSequence;
  accountStatusEl.textContent = "正在验证连接码...";
  try {
    const response = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_LOGIN", authorizationCode });
    const current = await readCurrentConnection();
    if (action !== connectionActionSequence) return;
    showLoginState(current);
    if (!response?.ok || !response.data?.token) throw new Error(response?.error || "连接失败");
    authorizationCodeInput.value = "";
    // 回执仅描述那次操作；其它页面可能已经换码或断开，以当前存储为准。
    accountStatusEl.textContent = hasCurrentConnection(current) && current.serverToken === response.data.token
      ? "连接成功，到期时间以网站为准。"
      : "连接状态已由其他操作更新，请以当前连接状态为准。";
  } catch (error) {
    if (action === connectionActionSequence) accountStatusEl.textContent = `连接失败：${error.message || ""}`;
  }
});

document.querySelector("#logout").addEventListener("click", async () => {
  const action = ++connectionActionSequence;
  let response;
  try {
    response = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_LOGOUT" });
  } catch (error) {
    response = { ok: false, error: error.message || "断开状态未确认，请重试。" };
  }
  const current = await readCurrentConnection();
  if (action !== connectionActionSequence) return;
  authorizationCodeInput.value = "";
  showLoginState(current);
  if (hasCurrentConnection(current)) {
    accountStatusEl.textContent = response?.data?.warning
      ? "当前插件仍有有效连接；原连接码的服务器撤销未确认，可到网页核对。"
      : "当前插件仍有有效连接，请以当前连接状态为准。";
    return;
  }
  accountStatusEl.textContent = response?.data?.warning || response?.data?.message || response?.error || "断开状态未确认，请重试。";
});

defaultModeInputs.forEach(input => input.addEventListener("change", async () => {
  const mode = normalizePanelDefaultMode(defaultModeInputs.find((input) => input.checked)?.value);
  defaultModeStatusEl.textContent = "正在保存...";
  try {
    await chrome.storage.local.set({ [PANEL_DEFAULT_MODE_KEY]: mode });
    defaultModeStatusEl.textContent = mode === "collapsed" ? "已保存：新面板默认最小化。" : "已保存：新面板默认正常展开。";
  } catch (error) {
    defaultModeStatusEl.textContent = `保存失败：${error.message || "请重试"}`;
  }
}));

document.querySelector("#test").addEventListener("click", async () => {
  apiStatusEl.textContent = "正在测试服务器连接...";
  try {
    const response = await chrome.runtime.sendMessage({ type: "SERVER_FETCH", url: `${FIXED_SERVER_URL}/api/health`, method: "GET" });
    if (!response?.ok) throw new Error(response?.error || "连接失败");
    apiStatusEl.textContent = `服务器连接正常：${response.data?.status || "ok"}`;
  } catch (error) { apiStatusEl.textContent = `连接失败：${error.message || ""}`; }
});

// 公开状态与来信始终匿名，不带插件连接码。
async function refreshPublicStatus() {
  const sequence = ++publicStatusSequence;
  try {
    const response = await chrome.runtime.sendMessage({ type: "PUBLIC_STATUS" });
    if (sequence !== publicStatusSequence) return;
    if (!response?.ok || typeof response.data?.public_accounts_enabled !== "boolean") throw new Error("账号状态暂不可用");
    publicAccountsEnabled = response.data.public_accounts_enabled;
    const email = String(response.data.contact_email || "").trim();
    const mail = document.querySelector("#contactMail");
    mail.hidden = !/^[^\s@?&#]+@[^\s@?&#]+\.[^\s@?&#]+$/.test(email);
    if (!mail.hidden) mail.href = `mailto:${email}`;
    accountStatusEl.textContent = publicAccountsEnabled ? "" : "账号暂未开放，收录与留言仍可使用。";
  } catch (_error) { if (sequence !== publicStatusSequence) return; publicAccountsEnabled = null; accountStatusEl.textContent = "暂未取得账号状态，请稍后再试；留言可独立发送。"; }
  document.querySelector("#connectionFields").disabled = false;
  document.querySelector("#loginSave").disabled = publicAccountsEnabled !== true;
  authorizationCodeInput.disabled = publicAccountsEnabled !== true;
  beginConnect.disabled = publicAccountsEnabled !== true;
  document.querySelector("#connectionRegion").dataset.closed = String(publicAccountsEnabled === false);
  showLoginState(await readCurrentConnection());
}
function selectTab(name) {
  const contact = name === "contact";
  name = contact ? "about" : ["account", "about"].includes(name) ? name : "appearance";
  document.querySelectorAll("[data-tab]").forEach(button => button.setAttribute("aria-selected", String(button.dataset.tab === name)));
  document.querySelectorAll("[data-pane]").forEach(pane => { pane.hidden = pane.dataset.pane !== name; });
  if (contact) document.querySelector("#feedbackMessage").focus();
}
document.querySelectorAll("[data-tab]").forEach(button => button.addEventListener("click", () => { history.replaceState(null, "", "#" + button.dataset.tab); selectTab(button.dataset.tab); refreshPublicStatus(); }));
let feedbackVideoKey = "";
function videoFromUrl(raw) {
  try { const u = new URL(raw); const match = u.pathname.match(/^\/video\/(BV[A-Za-z0-9]+)\/?$/); const page = Number(u.searchParams.get("p") || 1); return u.hostname === "www.bilibili.com" && match && Number.isSafeInteger(page) && page > 0 ? `${match[1]}_p${page}` : ""; } catch (_) { return ""; }
}
async function findCurrentVideo() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  feedbackVideoKey = videoFromUrl(tabs[0]?.url);
  // 页内“联系作者”打开本页时，仅带原页已验证的 BV+P；不携带任何正文或身份。
  if (new URL(location.href).searchParams.has("video") || !feedbackVideoKey) {
    const params = new URL(location.href).searchParams;
    const fromPage = params.get("video") || "";
    if (/^BV[A-Za-z0-9]+_p[1-9]\d*$/.test(fromPage)) {
      feedbackVideoKey = fromPage;
      document.querySelector("#feedbackVideo").checked = params.get("attach") === "1";
    }
  }
  document.querySelector("#feedbackVideoLabel").hidden = !feedbackVideoKey;
  document.querySelector("#feedbackVideoText").textContent = feedbackVideoKey;
}
document.querySelector("#feedbackMessage").addEventListener("input", event => { document.querySelector("#feedbackCount").textContent = `${event.target.value.length} / 500`; });
document.querySelector("#feedbackForm").addEventListener("submit", async event => {
  event.preventDefault();
  const status = document.querySelector("#feedbackStatus"), button = document.querySelector("#feedbackSend");
  if (button.disabled) return;
  const message = document.querySelector("#feedbackMessage").value.trim(), contact = document.querySelector("#feedbackContact").value.trim();
  if (!message || message.length > 500 || contact.length > 100) { status.textContent = "请填写 1–500 字正文，联系方式不超过 100 字。"; return; }
  button.disabled = true; status.textContent = "正在发送…";
  try {
    const response = await chrome.runtime.sendMessage({ type: "SEND_FEEDBACK", payload: { message, contact, video_key: document.querySelector("#feedbackVideo").checked ? feedbackVideoKey : "", source: "extension", website: document.querySelector("#feedbackWebsite").value } });
    if (!response?.ok) throw new Error(response?.status === 429 ? "每小时最多发送 3 条，请稍后再试。" : response?.error || "发送未确认，请稍后核对，避免重复提交。");
    status.textContent = `已收到您的留言，编号 ${response.data.id}。谢谢！`;
    document.querySelector("#feedbackMessage").value = ""; document.querySelector("#feedbackCount").textContent = "0 / 500";
  } catch (error) { status.textContent = error.message; } finally { button.disabled = false; }
});
selectTab(typeof location !== "undefined" ? location.hash.slice(1) : "settings");
refreshPublicStatus();
findCurrentVideo().catch(() => {});
if (typeof window !== "undefined") { window.addEventListener("hashchange", () => selectTab(location.hash.slice(1))); window.addEventListener("focus", refreshPublicStatus); window.setInterval(refreshPublicStatus, 60000); }
