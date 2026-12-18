importScripts("settings.js");
async function fetchJson(url) {
  const res = await fetch(url, {
    credentials: "include",
    cache: "no-store",
    headers: {
      "Accept": "application/json, text/plain, */*",
      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
      "Referer": "https://www.bilibili.com/",
      "Cache-Control": "no-cache",
      "Pragma": "no-cache",
    },
  });
  if (!res.ok) {
    throw new Error(`${res.status} ${res.statusText}`);
  }
  return res.json();
}

// 插件只保留经服务器核验的 Bearer 凭据，不保存用户密码，也不从网页读取任何 refresh token。
// 网页回跳的凭据须通过 /api/me 核验。
const BG_SERVER_URL = KDB_SITE;
const CONNECT_WINDOW_MS = 10 * 60 * 1000;
let serverConnectionOperation = 0;
let serverSessionQueue = Promise.resolve();

// 连接、断开与401清理共用队列，旧异步操作不能覆盖后来的连接。
function withServerSessionLock(task) {
  const result = serverSessionQueue.then(task, task);
  serverSessionQueue = result.catch(() => {});
  return result;
}

// 升级后尽快擦除旧版持久化的密码；不读取其内容，也不再以它续登。
chrome.storage.local.remove("serverPassword").catch(() => {});

async function clearStoredServerSession(expectedToken = null, reconnect = false) {
  return withServerSessionLock(async () => {
    if (expectedToken !== null) {
      const stored = await chrome.storage.local.get({ serverToken: "" });
      if (stored.serverToken !== expectedToken) return false;
    }
    await chrome.storage.local.remove(["serverToken", "serverTokenExpiresAt", "serverAuthorizationKind", "serverTokenTtlMode", "serverTokenNeverExpires", "serverPassword", "serverPhone"]);
    if (reconnect) await chrome.storage.local.set({ serverReconnectRequired: true });
    return true;
  });
}

async function getActiveServerToken() {
  const stored = await chrome.storage.local.get({ serverToken: "", serverTokenExpiresAt: 0, serverTokenNeverExpires: false, serverAuthorizationKind: "" });
  if (!activeConnection(stored)) {
    await clearStoredServerSession(stored.serverToken, Boolean(stored.serverToken));
    return "";
  }
  return stored.serverToken;
}

async function verifyWebConnection(token, operation) {
  if (typeof token !== "string" || !token.trim()) throw new Error("没有收到有效的插件连接，请重新连接。");
  // 不携带网页Cookie；普通网页登录身份不能代替有限插件连接。
  const res = await fetch(`${BG_SERVER_URL}/api/me`, {
    credentials: "omit",
    cache: "no-store",
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.detail || `连接失败（${res.status}）`);
  }
  const data = await res.json();
  const authorization = data?.extension_authorization;
  const scopes = authorization?.scopes;
  const expires = authorization?.expires_at;
  const serverExpiresAt = typeof expires === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/.test(expires) ? Date.parse(expires) : NaN;
  const validScopes = Array.isArray(scopes) && scopes.includes("extension:read")
    && scopes.every(scope => scope === "extension:read" || scope === "extension:write" || scope === "extension:analysis")
    && (!scopes.includes("extension:analysis") || scopes.includes("extension:write"))
    && new Set(scopes).size === scopes.length;
  if (!Number.isInteger(data?.id) || data.id <= 0 || authorization?.kind !== "extension" || !validScopes || !Number.isFinite(serverExpiresAt) || serverExpiresAt <= Date.now()) {
    throw new Error("插件授权无效或已过期，请到个人中心重新连接；普通网页登录令牌不能用于插件连接。");
  }
  const expiresAt = serverExpiresAt;
  const permanent = authorization.never_expires === true && authorization.ttl_mode === "permanent";
  await withServerSessionLock(async () => {
    if (operation !== serverConnectionOperation || expiresAt <= Date.now()) throw new Error("连接操作已被后续操作替代或授权已过期，请重新连接。");
    await chrome.storage.local.set({ serverReconnectRequired: false, serverToken: token, serverTokenExpiresAt: expiresAt, serverTokenNeverExpires: permanent, serverTokenTtlMode: permanent ? "permanent" : "30d", serverAuthorizationKind: "extension" });
    await chrome.storage.local.remove("serverPassword");
  });
  if (operation !== serverConnectionOperation) throw new Error("连接操作已被后续操作替代。");
}

async function explicitServerLogout() {
  const operation = ++serverConnectionOperation;
  await withServerSessionLock(() => chrome.storage.local.remove(["pendingWebConnect", "serverReconnectRequired"]));
  const token = await getActiveServerToken();
  if (operation !== serverConnectionOperation) return { superseded: true, revoked: false, warning: "", message: "连接状态已由后续操作更新。" };
  // 先清本机，所有页面立即停止展示旧身份的缓存。只向服务器撤当前码。
  if (operation === serverConnectionOperation) await clearStoredServerSession(token);
  if (!token) return { revoked: false, alreadyInvalid: true, warning: "", message: "本机已断开，原授权已无效。" };
  try {
    const res = await fetch(`${BG_SERVER_URL}/api/me/extension-authorizations/current`, {
      method: "DELETE",
      credentials: "omit",
      cache: "no-store",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (res.status === 200 || res.status === 204) return { revoked: true, warning: "", message: "已断开，并撤销当前插件授权。" };
    if (res.status === 401) return { revoked: false, alreadyInvalid: true, warning: "", message: "本机已断开，原授权已无效。" };
    return { revoked: false, warning: "本机已断开，服务器撤销未确认，可到网页撤销全部连接。", status: res.status };
  } catch (_error) {
    return { revoked: false, warning: "本机已断开，服务器撤销未确认，可到网页撤销全部连接。" };
  }
}

async function createWebConnectState(tabId = null) {
  ++serverConnectionOperation;
  const state = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
  await withServerSessionLock(() => chrome.storage.local.set({ pendingWebConnect: { state, tabId, expiresAt: Date.now() + CONNECT_WINDOW_MS } }));
  return state;
}

async function beginWebConnect() {
  const state = await createWebConnectState();
  const url = BG_SERVER_URL + "/me?tab=credits&plugin_connect=1&panel_analysis=1&state=" + state;
  await chrome.tabs.create({ url });
  return { url };
}

function assertWebConnectSender(sender) {
  const page = new URL(sender.url);
  if (page.origin !== BG_SERVER_URL || page.pathname !== "/me" || sender.frameId !== 0) throw new Error("连接来源无效。");
}

async function startSiteWebConnect(sender) {
  assertWebConnectSender(sender);
  if (!Number.isInteger(sender.tab?.id) || sender.tab.id < 0) throw new Error("连接页面无效。");
  return { state: await createWebConnectState(sender.tab.id) };
}

async function acceptWebConnect(message, sender) {
  assertWebConnectSender(sender);
  const operation = await withServerSessionLock(async () => {
    const { pendingWebConnect: pending } = await chrome.storage.local.get({ pendingWebConnect: null });
    if (pending?.tabId != null && pending.tabId !== sender.tab?.id) throw new Error("连接页面不匹配。");
    if (!pending || pending.expiresAt <= Date.now()) {
      await chrome.storage.local.remove("pendingWebConnect");
      throw new Error("连接请求已失效。");
    }
    if (typeof message.state !== "string" || message.state.length !== 32) throw new Error("连接请求不匹配。");
    let difference = 0;
    for (let i = 0; i < 32; i++) difference |= pending.state.charCodeAt(i) ^ message.state.charCodeAt(i);
    if (difference) throw new Error("连接请求不匹配。");
    await chrome.storage.local.remove("pendingWebConnect");
    return ++serverConnectionOperation;
  });
  await verifyWebConnection(message.token, operation);
  return { connected: true };
}

async function readServerCredits() {
  const token = await getActiveServerToken();
  if (!token) return { connected: false };
  const response = await fetch(`${BG_SERVER_URL}/api/me?include_credits=1`, {
    credentials: "omit",
    cache: "no-store",
    signal: AbortSignal.timeout(10000),
    headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 401) {
    if (await clearStoredServerSession(token, true)) return { connected: false };
    return { stale: true };
  }
  if (!response.ok) throw new Error("暂时无法查询可用积分。");
  const account = await response.json();
  if (await getActiveServerToken() !== token) return { stale: true };
  const credits = account?.credits;
  return { connected: true, credits: Number.isSafeInteger(credits) && credits >= 0 ? credits : null };
}

function assertProjectServerUrl(url) {
  let parsed;
  try {
    parsed = new URL(String(url || ""));
  } catch (_error) {
    throw new Error("服务器地址无效");
  }
  if (parsed.origin !== BG_SERVER_URL) throw new Error("只允许请求项目服务器");
  if (parsed.pathname === "/api/auth/login" || parsed.pathname === "/api/auth/logout") {
    throw new Error("认证只能由显式授权动作发起");
  }
}

async function fetchServerJson({ url, method = "GET", body = null }) {
  assertProjectServerUrl(url);
  const path = decodeURIComponent(new URL(url).pathname);
  if (path.includes("/panel-analysis/") || (method !== "GET" && !(method === "POST" && path === "/api/videos/capture"))) {
    throw new Error("请从当前视频的对应功能操作。");
  }
  const token = await getActiveServerToken();

  const options = {
    method, redirect: "error",
    // 不让同浏览器中的网站 session 混入 extension origin 的跨域请求。否则有效
    // Cookie 会在服务端先被识别，绕开随后为插件码执行的端点+方法 allowlist。
    credentials: "omit",
    cache: "no-store",
    headers: {
      "Accept": "application/json, text/plain, */*",
    },
  };
  if (token) {
    options.headers.Authorization = `Bearer ${token}`;
  }
  if (body !== null && body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = typeof body === "string" ? body : JSON.stringify(body);
  }
  const res = await fetch(url, options);

  // 令牌失效只清理本地短会话并把 401 原样交给界面；绝不静默拿密码重登。
  if (res.status === 401) {
    await clearStoredServerSession(token, Boolean(token));
  }

  const text = await res.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (_error) {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    const detail = data.detail;
    const error = new Error(res.status === 401 && token ? "插件连接已失效，请重新连接课代表账号。" : (typeof detail === "string" ? detail : detail?.message) || `${res.status} ${res.statusText}`);
    error.status = res.status;
    error.code = typeof detail === "object" ? detail?.code : undefined;
    throw error;
  }
  return data;
}

const MIXIN_KEY_ENC_TAB = [
  46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
  27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
  37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
  22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
];

let mixinKey = "";
let mixinKeyAt = 0;

function add32(a, b) {
  return (a + b) & 0xffffffff;
}

function md5Cmn(q, a, b, x, s, t) {
  a = add32(add32(a, q), add32(x, t));
  return add32((a << s) | (a >>> (32 - s)), b);
}

function md5Ff(a, b, c, d, x, s, t) {
  return md5Cmn((b & c) | (~b & d), a, b, x, s, t);
}

function md5Gg(a, b, c, d, x, s, t) {
  return md5Cmn((b & d) | (c & ~d), a, b, x, s, t);
}

function md5Hh(a, b, c, d, x, s, t) {
  return md5Cmn(b ^ c ^ d, a, b, x, s, t);
}

function md5Ii(a, b, c, d, x, s, t) {
  return md5Cmn(c ^ (b | ~d), a, b, x, s, t);
}

function md5Cycle(state, block) {
  let [a, b, c, d] = state;
  a = md5Ff(a, b, c, d, block[0], 7, -680876936);
  d = md5Ff(d, a, b, c, block[1], 12, -389564586);
  c = md5Ff(c, d, a, b, block[2], 17, 606105819);
  b = md5Ff(b, c, d, a, block[3], 22, -1044525330);
  a = md5Ff(a, b, c, d, block[4], 7, -176418897);
  d = md5Ff(d, a, b, c, block[5], 12, 1200080426);
  c = md5Ff(c, d, a, b, block[6], 17, -1473231341);
  b = md5Ff(b, c, d, a, block[7], 22, -45705983);
  a = md5Ff(a, b, c, d, block[8], 7, 1770035416);
  d = md5Ff(d, a, b, c, block[9], 12, -1958414417);
  c = md5Ff(c, d, a, b, block[10], 17, -42063);
  b = md5Ff(b, c, d, a, block[11], 22, -1990404162);
  a = md5Ff(a, b, c, d, block[12], 7, 1804603682);
  d = md5Ff(d, a, b, c, block[13], 12, -40341101);
  c = md5Ff(c, d, a, b, block[14], 17, -1502002290);
  b = md5Ff(b, c, d, a, block[15], 22, 1236535329);

  a = md5Gg(a, b, c, d, block[1], 5, -165796510);
  d = md5Gg(d, a, b, c, block[6], 9, -1069501632);
  c = md5Gg(c, d, a, b, block[11], 14, 643717713);
  b = md5Gg(b, c, d, a, block[0], 20, -373897302);
  a = md5Gg(a, b, c, d, block[5], 5, -701558691);
  d = md5Gg(d, a, b, c, block[10], 9, 38016083);
  c = md5Gg(c, d, a, b, block[15], 14, -660478335);
  b = md5Gg(b, c, d, a, block[4], 20, -405537848);
  a = md5Gg(a, b, c, d, block[9], 5, 568446438);
  d = md5Gg(d, a, b, c, block[14], 9, -1019803690);
  c = md5Gg(c, d, a, b, block[3], 14, -187363961);
  b = md5Gg(b, c, d, a, block[8], 20, 1163531501);
  a = md5Gg(a, b, c, d, block[13], 5, -1444681467);
  d = md5Gg(d, a, b, c, block[2], 9, -51403784);
  c = md5Gg(c, d, a, b, block[7], 14, 1735328473);
  b = md5Gg(b, c, d, a, block[12], 20, -1926607734);

  a = md5Hh(a, b, c, d, block[5], 4, -378558);
  d = md5Hh(d, a, b, c, block[8], 11, -2022574463);
  c = md5Hh(c, d, a, b, block[11], 16, 1839030562);
  b = md5Hh(b, c, d, a, block[14], 23, -35309556);
  a = md5Hh(a, b, c, d, block[1], 4, -1530992060);
  d = md5Hh(d, a, b, c, block[4], 11, 1272893353);
  c = md5Hh(c, d, a, b, block[7], 16, -155497632);
  b = md5Hh(b, c, d, a, block[10], 23, -1094730640);
  a = md5Hh(a, b, c, d, block[13], 4, 681279174);
  d = md5Hh(d, a, b, c, block[0], 11, -358537222);
  c = md5Hh(c, d, a, b, block[3], 16, -722521979);
  b = md5Hh(b, c, d, a, block[6], 23, 76029189);
  a = md5Hh(a, b, c, d, block[9], 4, -640364487);
  d = md5Hh(d, a, b, c, block[12], 11, -421815835);
  c = md5Hh(c, d, a, b, block[15], 16, 530742520);
  b = md5Hh(b, c, d, a, block[2], 23, -995338651);

  a = md5Ii(a, b, c, d, block[0], 6, -198630844);
  d = md5Ii(d, a, b, c, block[7], 10, 1126891415);
  c = md5Ii(c, d, a, b, block[14], 15, -1416354905);
  b = md5Ii(b, c, d, a, block[5], 21, -57434055);
  a = md5Ii(a, b, c, d, block[12], 6, 1700485571);
  d = md5Ii(d, a, b, c, block[3], 10, -1894986606);
  c = md5Ii(c, d, a, b, block[10], 15, -1051523);
  b = md5Ii(b, c, d, a, block[1], 21, -2054922799);
  a = md5Ii(a, b, c, d, block[8], 6, 1873313359);
  d = md5Ii(d, a, b, c, block[15], 10, -30611744);
  c = md5Ii(c, d, a, b, block[6], 15, -1560198380);
  b = md5Ii(b, c, d, a, block[13], 21, 1309151649);
  a = md5Ii(a, b, c, d, block[4], 6, -145523070);
  d = md5Ii(d, a, b, c, block[11], 10, -1120210379);
  c = md5Ii(c, d, a, b, block[2], 15, 718787259);
  b = md5Ii(b, c, d, a, block[9], 21, -343485551);

  state[0] = add32(state[0], a);
  state[1] = add32(state[1], b);
  state[2] = add32(state[2], c);
  state[3] = add32(state[3], d);
}

function md5Hex(value) {
  const bytes = new TextEncoder().encode(value);
  const state = [1732584193, -271733879, -1732584194, 271733878];
  let i;
  for (i = 64; i <= bytes.length; i += 64) {
    const block = [];
    for (let j = i - 64; j < i; j += 4) {
      block.push(bytes[j] | (bytes[j + 1] << 8) | (bytes[j + 2] << 16) | (bytes[j + 3] << 24));
    }
    md5Cycle(state, block);
  }
  const tail = new Array(16).fill(0);
  const remaining = bytes.slice(i - 64);
  for (let j = 0; j < remaining.length; j += 1) {
    tail[j >> 2] |= remaining[j] << ((j % 4) << 3);
  }
  tail[remaining.length >> 2] |= 0x80 << ((remaining.length % 4) << 3);
  if (remaining.length > 55) {
    md5Cycle(state, tail);
    tail.fill(0);
  }
  const bitLength = bytes.length * 8;
  tail[14] = bitLength & 0xffffffff;
  tail[15] = Math.floor(bitLength / 0x100000000);
  md5Cycle(state, tail);
  return state
    .flatMap((n) => [n & 0xff, (n >>> 8) & 0xff, (n >>> 16) & 0xff, (n >>> 24) & 0xff])
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

async function getMixinKey() {
  if (mixinKey && Date.now() - mixinKeyAt < 3600_000) return mixinKey;
  const payload = await fetchJson("https://api.bilibili.com/x/web-interface/nav");
  const wbiImg = payload?.data?.wbi_img || {};
  const imgKey = String(wbiImg.img_url || "").split("/").pop().split(".")[0];
  const subKey = String(wbiImg.sub_url || "").split("/").pop().split(".")[0];
  const raw = imgKey + subKey;
  if (raw.length < 64) throw new Error("无法读取 B站 WBI 签名参数");
  mixinKey = MIXIN_KEY_ENC_TAB.map((index) => raw[index]).join("").slice(0, 32);
  mixinKeyAt = Date.now();
  return mixinKey;
}

async function signedParams(params) {
  const signed = { ...params, wts: Math.floor(Date.now() / 1000) };
  const paramString = Object.keys(signed)
    .sort()
    .map((key) => `${key}=${signed[key]}`)
    .join("&");
  signed.w_rid = md5Hex(paramString + await getMixinKey());
  return signed;
}

function toQuery(params) {
  return Object.entries(params)
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join("&");
}

function isPendingConclusion(payload) {
  return payload?.code === 0 &&
    payload?.inner_code === 1 &&
    payload?.raw?.status === 0 &&
    payload?.raw?.stid === "0" &&
    payload?.raw?.model_result?.result_type === 0;
}

function conclusionPayload({ bvid, metadata, raw, cid, source, attempts, judge }) {
  const data = raw.data || {};
  const modelResult = data.model_result || {};
  const summary = String(modelResult.summary || "").trim();
  const outline = Array.isArray(modelResult.outline) ? modelResult.outline : [];
  return {
    bvid,
    cid,
    metadata,
    source,
    code: raw.code,
    inner_code: data.code,
    message: raw.message,
    has_conclusion: raw.code === 0 && Boolean(summary || outline.length),
    summary,
    outline,
    raw: data,
    judge,
    attempts,
  };
}

function videoPage(metadata, requestedPage) {
  const page = Number(requestedPage);
  const pages = Array.isArray(metadata.pages) ? metadata.pages : [];
  const totalPages = Math.max(pages.length, Number(metadata.videos) || 0);
  if (!Number.isSafeInteger(page) || page < 1) throw new Error("分P编号无效");
  const selected = pages.find(item => Number(item.page) === page);
  if (selected?.cid) return { selected, totalPages };
  if (page === 1 && !pages.length && totalPages <= 1 && metadata.cid) return { selected: { cid: metadata.cid }, totalPages };
  throw new Error("B站没有返回指定分P");
}

async function fetchVideoConclusion(bvid, pageNumber = 1) {
  const view = await fetchJson(`https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`);
  if (view.code !== 0) throw new Error(view.message || "无法读取视频信息");
  const metadata = view.data || {};
  const upMid = metadata.owner?.mid;
  const cids = [videoPage(metadata, pageNumber).selected.cid];
  if (!cids.length || !upMid) throw new Error("无法读取视频 cid 或 UP 主 mid");

  const attempts = [];
  let fallback = null;
  for (const cid of cids) {
    const baseParams = { bvid, cid, up_mid: upMid, web_location: 333.788 };
    let judge = null;
    try {
      const judgeParams = await signedParams(baseParams);
      const judgeRaw = await fetchJson(`https://api.bilibili.com/x/web-interface/view/conclusion/judge?${toQuery(judgeParams)}`);
      judge = judgeRaw?.data?.judge;
    } catch (_error) {
      judge = null;
    }

    for (let poll = 0; poll < 1; poll += 1) {
      const params = await signedParams(baseParams);
      const raw = await fetchJson(`https://api.bilibili.com/x/web-interface/view/conclusion/get?${toQuery(params)}`);
      const payload = conclusionPayload({ bvid, metadata, raw, cid, source: "bilibili-official-browser", attempts, judge });
      attempts.push({
        cid,
        poll,
        judge,
        code: payload.code,
        inner_code: payload.inner_code,
        status: payload.raw?.status,
        stid: payload.raw?.stid,
        result_type: payload.raw?.model_result?.result_type,
        has_summary: Boolean(payload.summary || payload.outline?.length),
      });
      if (payload.has_conclusion) return { ...payload, attempts };
      fallback = payload;
      if (judge !== 1 || !isPendingConclusion(payload)) break;
    }
  }
  return fallback ? { ...fallback, attempts } : { bvid, metadata, source: "bilibili-official-browser", has_conclusion: false, summary: "", outline: [], raw: {}, attempts };
}

// M26.2 修复：按【指定分P 的 cid】抓 B站官方总结(段落总结)，供多分P 分段下载逐个抓。
async function fetchConclusionForCid(bvid, cid) {
  const view = await fetchJson(`https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`);
  if (view.code !== 0) throw new Error(view.message || "无法读取视频信息");
  const metadata = view.data || {};
  const upMid = metadata.owner?.mid;
  const safeCid = Number(cid || 0);
  const pages = Array.isArray(metadata.pages) ? metadata.pages : [];
  const matchingCid = pages.length ? pages.some(page => Number(page.cid) === safeCid) : Number(metadata.cid) === safeCid;
  if (!safeCid || !matchingCid || !upMid) throw new Error("无法读取该视频指定的分P cid 或 UP 主 mid");
  const baseParams = { bvid, cid: safeCid, up_mid: upMid, web_location: 333.788 };
  let judge = null;
  try {
    const judgeParams = await signedParams(baseParams);
    const judgeRaw = await fetchJson(`https://api.bilibili.com/x/web-interface/view/conclusion/judge?${toQuery(judgeParams)}`);
    judge = judgeRaw?.data?.judge;
  } catch (_error) {
    judge = null;
  }
  const params = await signedParams(baseParams);
  const raw = await fetchJson(`https://api.bilibili.com/x/web-interface/view/conclusion/get?${toQuery(params)}`);
  return conclusionPayload({ bvid, metadata, raw, cid: safeCid, source: "bilibili-official-browser", attempts: [], judge });
}

function normalizeSubtitleUrl(url) {
  const value = String(url || "").trim();
  if (!value || value === "https:" || value === "http:") return "";
  if (value.startsWith("//")) return `https:${value}`;
  if (value.startsWith("http")) return value;
  return value;
}

function subtitlePriority(item) {
  const lan = String(item?.lan || "").toLowerCase();
  const label = String(item?.lan_doc || "").toLowerCase();
  if (lan === "zh-cn" || lan === "zh-hans") return 0;
  if (lan === "zh") return 1;
  if (lan.includes("zh")) return 2;
  if (label.includes("中文")) return 3;
  if (lan === "en" || lan === "en-us" || lan === "en-gb") return 10;
  if (lan.includes("en")) return 11;
  if (label.includes("英文") || label.includes("英语") || label.includes("english")) return 12;
  return 50;
}

function mapSubtitleTracks(subtitles, source) {
  return (subtitles || [])
    .map((item) => ({
      id: item?.id === undefined || item?.id === null ? "" : String(item.id),
      lan: item?.lan || "",
      lan_doc: item?.lan_doc || "",
      subtitle_url: normalizeSubtitleUrl(item?.subtitle_url || ""),
      source,
    }))
    .filter((item) => item.subtitle_url)
    .sort((a, b) => {
      const priority = subtitlePriority(a) - subtitlePriority(b);
      if (priority !== 0) return priority;
      return String(a.lan_doc || a.lan).localeCompare(String(b.lan_doc || b.lan));
    });
}

// M14 C14.1+C14.2: 补 WBI 签名，浏览器端直抓，不依赖 VPS cookie
async function buildSubtitleInfoRequests({ bvid, cid, aid }) {
  const safeBvid = String(bvid || "");
  const safeCid = Number(cid || 0);
  const safeAid = Number(aid || 0);
  const requests = [];

  // player/wbi/v2：需要 WBI 签名
  const baseParams = {};
  if (safeAid) baseParams.aid = safeAid;
  if (safeCid) baseParams.cid = safeCid;
  if (safeBvid) baseParams.bvid = safeBvid;

  try {
    const signed = await signedParams(baseParams);
    const query = toQuery(signed);
    requests.push({
      source: "boc-player-wbi-v2",
      url: "https://api.bilibili.com/x/player/wbi/v2?" + query,
    });
  } catch (e) {
    console.warn("M14: WBI sign failed for player/wbi/v2, falling back to unsigned", e);
    // 退化到无签名版本（但大概率拿不到字幕）
    const fallbackUrl = "https://api.bilibili.com/x/player/wbi/v2?" +
      (safeAid ? "aid=" + safeAid + "&" : "") +
      "cid=" + safeCid +
      (safeBvid ? "&bvid=" + encodeURIComponent(safeBvid) : "");
    requests.push({ source: "boc-player-wbi-v2-unsigned", url: fallbackUrl });
  }

  // player/v2：作二级后备（不需要 WBI 签名）
  requests.push({
    source: "boc-player-v2",
    url:
      "https://api.bilibili.com/x/player/v2" +
      (safeBvid ? "?bvid=" + encodeURIComponent(safeBvid) : "?") +
      (safeBvid ? "&" : "") + "cid=" + safeCid +
      (safeAid ? "&aid=" + safeAid : ""),
  });

  return requests;
}

async function fetchSubtitleTracks({ bvid, cid, aid }) {
  const requests = await buildSubtitleInfoRequests({ bvid, cid, aid });
  let lastError = null;

  for (const request of requests) {
    try {
      const payload = await fetchJson(request.url);
      if (payload.code !== 0) {
        const error = new Error(payload.message || "无法获取字幕列表");
        error.code = payload.code;
        throw error;
      }
      const tracks = mapSubtitleTracks(payload.data?.subtitle?.subtitles || [], request.source);
      return { tracks, source: request.source };
    } catch (error) {
      lastError = error;
    }
  }

  if (lastError) throw lastError;
  return { tracks: [], source: "boc-player-api" };
}

function validateSubtitleDuration(body, duration) {
  if (!Array.isArray(body) || !body.length) {
    return { ok: false, reason: "字幕文件为空。" };
  }
  const videoDuration = Number(duration || 0);
  let maxTo = 0;
  for (const item of body) {
    const to = Number(item?.to);
    const from = Number(item?.from);
    if (Number.isFinite(to) && to > maxTo) maxTo = to;
    if (Number.isFinite(from) && from > maxTo) maxTo = from;
  }
  if (!(videoDuration > 0)) return { ok: true };
  const upperTolerance = Math.max(12, videoDuration * 0.15);
  if (maxTo > videoDuration + upperTolerance) {
    return { ok: false, reason: "字幕时长超过当前视频，已跳过该字幕轨。" };
  }
  let minCoverageRatio = 0;
  if (videoDuration >= 600) minCoverageRatio = 0.18;
  else if (videoDuration >= 300) minCoverageRatio = 0.22;
  else if (videoDuration >= 180) minCoverageRatio = 0.25;
  if (minCoverageRatio > 0 && maxTo < videoDuration * minCoverageRatio) {
    return { ok: false, reason: "字幕时长明显短于当前视频，已跳过该字幕轨。" };
  }
  return { ok: true };
}

async function loadFirstValidSubtitle(tracks, duration) {
  let lastError = null;
  for (const track of tracks || []) {
    try {
      const subtitle = await fetchJson(track.subtitle_url);
      const body = Array.isArray(subtitle.body) ? subtitle.body : [];
      const validation = validateSubtitleDuration(body, duration);
      if (!validation.ok) {
        throw new Error(validation.reason);
      }
      return { track, body };
    } catch (error) {
      lastError = error;
    }
  }
  if (lastError) throw lastError;
  throw new Error("这个视频暂时没有可用字幕。");
}

async function loadVideoPayload(bvid, pageNumber = 1, skipSubtitle = false) {
  const view = await fetchJson(`https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`);
  if (view.code !== 0) {
    throw new Error(view.message || "无法读取视频信息");
  }

  const metadata = view.data;
  const { selected: selectedPage, totalPages } = videoPage(metadata, pageNumber);
  const cid = selectedPage.cid;
  const pageMetadata = { ...metadata, cid, ...(totalPages && { total_pages: totalPages }) };

  // 多分P视频里 metadata.duration 是所有分P的总时长（可达几小时），
  // 而字幕只覆盖当前这一个分P，所以校验时必须用当前分P自己的时长。
  const pageDuration = Number(selectedPage.duration) || Number(metadata.duration) || 0;

  if (skipSubtitle) {
    return {
      bvid,
      cid,
      page_number: Number(pageNumber),
      page_title: selectedPage.part || metadata.title,
      page_duration: pageDuration,
      metadata: pageMetadata,
      subtitle_segments: [],
      subtitle_source: "metadata-only",
    };
  }

  const subtitleBundle = await fetchSubtitleTracks({ bvid, cid, aid: metadata.aid });
  if (!subtitleBundle.tracks.length) {
    throw new Error("B站API未找到可读取字幕，可能为B站临时关闭或UP主未开启B站自动字幕。考虑合规性，暂不提供语音识别字幕功能。");
  }

  const selected = await loadFirstValidSubtitle(subtitleBundle.tracks, pageDuration);

  return {
    bvid,
    cid,
    page_number: Number(pageNumber),
    page_title: selectedPage.part || metadata.title,
    page_duration: pageDuration,
    metadata: pageMetadata,
    subtitle_segments: selected.body,
    subtitle_url: selected.track.subtitle_url,
    subtitle_meta: selected.track,
    subtitle_tracks: subtitleBundle.tracks,
    subtitle_source: selected.track.source || subtitleBundle.source,
  };
}

async function publicRequest(path, payload) {
  const response = await fetch(`${BG_SERVER_URL}${path}`, { method: payload ? "POST" : "GET", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(15000), headers: payload ? { "Content-Type": "application/json" } : {}, ...(payload ? { body: JSON.stringify(payload) } : {}) });
  const data = await response.json();
  if (!response.ok) { const error = new Error(data.detail?.message || (typeof data.detail === "string" ? data.detail : "请求未完成，请稍后重试")); error.status = response.status; throw error; }
  return data;
}

// 只接收顶层视频页的结构化请求。消费接口不走通用转发，也不使用网页登录态。
async function panelAnalysisRequest(message, sender) {
  const invalid = { ok: false, status: 400, error: "请刷新当前分 P 后重试。" };
  const { action, bvid, page, scope, jobId, quoteKey } = message;
  const source = new URL(sender.url);
  if (sender.frameId !== 0 || !Number.isInteger(sender.tab?.id) || sender.tab.id < 0 ||
      source.origin !== "https://www.bilibili.com" || typeof bvid !== "string" ||
      !/^BV[A-Za-z0-9]{10}$/.test(bvid) || source.pathname.replace(/\/$/, "") !== "/video/" + bvid ||
      !Number.isSafeInteger(page) || page <= 0 || Number(source.searchParams.get("p") ?? "1") !== page ||
      !["quote", "submit", "status"].includes(action) ||
      !["standardize", "typed"].includes(scope) ||
      (action === "submit" && (typeof quoteKey !== "string" || !/^\d{10}\.[a-f0-9]{64}$/.test(quoteKey))) ||
      (jobId !== undefined && (action !== "status" || typeof jobId !== "string" || !/^[a-f0-9]{32}$/.test(jobId)))) return invalid;

  const token = await getActiveServerToken();
  const reconnect = { ok: false, status: 401, error: "请先连接账号。" };
  if (!token) return reconnect;
  const submit = action === "submit";
  const url = new URL(BG_SERVER_URL + "/api/videos/" + bvid + "/panel-analysis/" + (submit ? "confirm" : action));
  url.searchParams.set("page_number", String(page));
  if (action === "quote") url.searchParams.set("scope", scope);
  if (jobId) url.searchParams.set("job_id", jobId);
  const headers = { Authorization: "Bearer " + token };
  if (submit) headers["Content-Type"] = "application/json";
  const response = await fetch(url.href, {
    credentials: "omit", cache: "no-store", redirect: "error",
    method: submit ? "POST" : "GET", headers, signal: AbortSignal.timeout(12000),
    ...(submit ? { body: JSON.stringify({ scope, quote_key: quoteKey }) } : {}),
  });
  if (response.status === 401) {
    await clearStoredServerSession(token, true);
    return reconnect;
  }
  if (!response.ok) return { ok: false, status: response.status, error: "暂时无法完成本次请求。" };
  const data = await response.json();
  if (await getActiveServerToken() !== token) return reconnect;
  return { ok: true, data };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "PANEL_ANALYSIS") {
    panelAnalysisRequest(message, _sender).then(sendResponse).catch(() =>
      sendResponse({ ok: false, status: 0, error: "连接暂时中断，请核对进度。" }));
    return true;
  }
  if (message?.type === "SERVER_AUTH_BEGIN_WEB_CONNECT" || message?.type === "SERVER_AUTH_SITE_CONNECT" || message?.type === "SERVER_AUTH_CALLBACK") {
    const work = message.type === "SERVER_AUTH_CALLBACK" ? acceptWebConnect(message, _sender)
      : message.type === "SERVER_AUTH_SITE_CONNECT" ? startSiteWebConnect(_sender) : beginWebConnect();
    work.then(data => sendResponse({ ok: true, data })).catch(error => sendResponse({ ok: false, error: error.message }));
    return true;
  }
  if (message?.type === "PUBLIC_MERGED_UNIT" && /^\d{1,20}$/.test(message.mid)) {
    publicRequest("/api/creators/" + message.mid + "/home")
      .then(home => {
        const group = home.groups?.find(item => item.bvid === message.bvid);
        const unit = group?.merged_units?.[0];
        const key = unit?.bvid && unit?.page_number ? unit.bvid + "_p" + unit.page_number : null;
        sendResponse({ ok: true, key });
      }).catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (message?.type === "PUBLIC_STATUS" || message?.type === "SEND_FEEDBACK") {
    const payload = message.payload || {};
    const promise = message.type === "PUBLIC_STATUS" ? publicRequest("/api/auth-status") : publicRequest("/api/feedback", { message: payload.message, contact: payload.contact || "", video_key: payload.video_key || "", source: "extension", website: payload.website || "" });
    promise.then(data => sendResponse({ ok: true, data })).catch(error => sendResponse({ ok: false, error: error.message, status: error.status || 0, code: error.code }));
    return true;
  }
  if (message?.type === "OPEN_CONTACT") {
    let video = "";
    try { const u = new URL(_sender.tab?.url); const bv = u.pathname.match(/^\/video\/(BV[A-Za-z0-9]+)\/?$/)?.[1]; const p = Number(u.searchParams.get("p") || 1); if (u.hostname === "www.bilibili.com" && bv && Number.isSafeInteger(p) && p > 0) video = `${bv}_p${p}`; } catch (_) {}
    chrome.tabs.create({ url: chrome.runtime.getURL("options.html") + (video ? `?video=${encodeURIComponent(video)}${message.attach === true ? "&attach=1" : ""}` : "") + "#contact" }).then(() => sendResponse({ ok: true })).catch(() => sendResponse({ ok: false, error: "请点击插件图标，在「关于」中给作者留言" }));
    return true;
  }

  if (message?.type === "FETCH_JSON") {
    fetchJson(message.url)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type === "SERVER_AUTH_CREDITS") {
    readServerCredits()
      .then((data) => sendResponse({ ok: true, data }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (message?.type === "SERVER_AUTH_STATE") {
    getActiveServerToken()
      .then((token) => sendResponse({ ok: true, connected: Boolean(token) }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type === "SERVER_AUTH_LOGOUT") {
    explicitServerLogout()
      .then((data) => sendResponse({ ok: true, data }))
      .catch((error) => sendResponse({ ok: false, error: error.message, status: error.status || 0, code: error.code }));
    return true;
  }

  if (message?.type === "SERVER_FETCH") {
    fetchServerJson(message)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((error) => sendResponse({ ok: false, error: error.message, status: error.status || 0, code: error.code }));
    return true;
  }

  if (message?.type === "OPEN_READING_HELP") {
    chrome.tabs.create({ url: chrome.runtime.getURL("help.html") })
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: false, error: "暂时无法打开使用帮助" }));
    return true;
  }

  if (message?.type === "OPEN_OPTIONS_PAGE") {
    chrome.runtime.openOptionsPage()
      .then(() => sendResponse({ ok: true }))
      .catch((error) => sendResponse({ ok: false, error: error.message || "无法打开插件设置页" }));
    return true;
  }

  if (message?.type === "LOAD_BILI_CONCLUSION") {
    fetchVideoConclusion(message.bvid, message.pageNumber)
      .then((payload) => sendResponse({ ok: true, payload }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type === "LOAD_BILI_CONCLUSION_CID") {
    fetchConclusionForCid(message.bvid, message.cid)
      .then((payload) => sendResponse({ ok: true, payload }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type !== "LOAD_BILI_VIDEO") return false;

  loadVideoPayload(message.bvid, message.pageNumber, message.skipSubtitle)
    .then((payload) => sendResponse({ ok: true, payload }))
    .catch((error) => sendResponse({ ok: false, error: error.message }));

  return true;
});
