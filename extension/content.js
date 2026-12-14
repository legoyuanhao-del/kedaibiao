const DEFAULT_SERVER = KDB_SITE;
const PANEL_DEFAULT_MODE_KEY = "panelDefaultMode";
const DEFAULT_PANEL_MODE = "expanded";
const PANEL_BODY_HEIGHT_KEY = "panelBodyHeight";
const DEFAULT_PANEL_BODY_HEIGHT = 460;
const MIN_PANEL_BODY_HEIGHT = 220;
// 与网页端 MainLayout 的站标保持一致：白色圆角屏幕、深色描边、粉蓝两条短线。
// 仅作装饰，面板的可访问名称仍由相邻文字和按钮 aria-label 提供。
const BLIH_LOGO_SVG = '<svg viewBox="0 0 120 120" aria-hidden="true" focusable="false"><rect x="18" y="26" width="84" height="64" rx="16" fill="#fff" stroke="#18191c" stroke-width="6"/><line x1="42" y1="90" x2="36" y2="104" stroke="#18191c" stroke-width="7" stroke-linecap="round"/><line x1="78" y1="90" x2="84" y2="104" stroke="#18191c" stroke-width="7" stroke-linecap="round"/><line x1="32" y1="50" x2="58" y2="50" stroke="#fb7299" stroke-width="7" stroke-linecap="round"/><line x1="88" y1="70" x2="62" y2="70" stroke="#00aeec" stroke-width="7" stroke-linecap="round"/></svg>';

let panel;
let currentPayload;
let currentBvid;
let currentPageNumber = 1;
let capturedSubtitle = null;
let capturedPlayer = null;
let hookReady = false;
let lastHookSignalAt = 0;
let currentOfficialConclusion = null;
let capturedConclusionCandidates = [];
let conclusionRequestSeq = 0;
const pendingConclusionRequests = new Map();
let activePanelTab = null;
let userSelectedPanelTab = false;
let autoTabSettled = false;
let panelTabPriority = null;
let knownProject = null;
let materialReadiness = {};
let readerIdentityEpoch = 0;
let savedStatusSeq = 0;
let panelRenderToken = 0;
let connectionWarning = "";
let collectionServerFact = null;
let collectionOfficialFact = null;
let collectionWritePending = null;
let noSubtitleFact = null;
let needsAccount = false;
let partsCount = 0;
let mergedUnit = null;
let lastReadingMessage = "正在查找可读内容";
let lastReadingKind = "loading";
let hoverCard = null;
let hoverTimer = null;
let hoverHideTimer = null;
let hoverBound = false;
let hoverBvid = "";
let panelBodyResizeBound = false;
let panelHeaderResizeObserver = null;
let activeUploadConsent = null;
let uploadConsentFlowPending = false;
const consumedCollectionClicks = new WeakSet();

// 只有 B 站单视频详情页的完整右侧面板可以读取项目服务器。列表卡片、悬浮预览
// 只消费 B 站数据，绝不能因为悬停或扫卡片而向项目服务器发请求。
function isSingleVideoDetailPage() {
  return /^\/video\/BV[a-zA-Z0-9]{10}\/?$/.test(location.pathname);
}

function createProjectDetailLoader(requestDetail, reusable = () => true) {
  const cache = new Map();
  return {
    async get(bvid, page = 1) {
      const key = `${bvid}:${page}`;
      if (!cache.has(key)) {
        const pending = Promise.resolve()
          .then(() => requestDetail(bvid, page))
          .then(result => {
            if (!reusable(result) && cache.get(key) === pending) cache.delete(key);
            return result;
          })
          .catch((error) => {
            if (cache.get(key) === pending) cache.delete(key);
            throw error;
          });
        cache.set(key, pending);
      }
      return cache.get(key);
    },
    clear(bvid, page = 1) {
      if (bvid) cache.delete(`${bvid}:${page}`);
      else cache.clear();
    },
  };
}

const CREATOR_BLOCKED_MESSAGE = "该 UP 主已选择不被收录";
function currentCreatorMid() {
  // B 站公开作者主页链接；昵称不能充当身份。
  const href = document.querySelector('.up-info-container a[href*="space.bilibili.com/"], .up-panel-container a[href*="space.bilibili.com/"]')?.href || "";
  return /^https?:\/\/space\.bilibili\.com\/(\d+)(?:[/?#]|$)/.exec(href)?.[1] || "";
}
const projectDetailLoader = createProjectDetailLoader(async (bvid, page) => {
  try {
    return await getFromServer(`/videos/by-bvid/${encodeURIComponent(bvid)}/detail?p=${page}&include_motion=true`);
  } catch (error) {
    if (error.code === "CREATOR_BLOCKED") return { creator_blocked: true };
    if (error.status === 404) {
      const mid = currentCreatorMid();
      if (mid) {
        const status = await getFromServer(`/videos/by-bvid/${encodeURIComponent(bvid)}/status?mid=${encodeURIComponent(mid)}`);
        if (status.creator_blocked) return { creator_blocked: true };
      }
    }
    throw error;
  }
});

// 只缓存成功读到的公共概要；空结果/失败可重试，BV 与分 P 各自隔离。
const biliConclusionLoader = createProjectDetailLoader(
  (bvid, page) => page !== 1 ? loadBiliConclusionForPage(bvid, page) : loadBiliConclusionByBvid(bvid),
  result => Boolean(result?.has_conclusion),
);

async function loadProjectDetailForPanel(bvid) {
  if (!isSingleVideoDetailPage() || bvid !== getBvid()) return null;
  const page = getPageNumber();
  if (!page) throw new Error("分P编号无效");
  if (sameCollectionIdentity(collectionServerFact) && collectionServerFact.state === "blocked") {
    throw Object.assign(new Error(CREATOR_BLOCKED_MESSAGE), { status: 403, code: "CREATOR_BLOCKED" });
  }
  const identityEpoch = readerIdentityEpoch;
  const project = await projectDetailLoader.get(bvid, page);
  if (identityEpoch !== readerIdentityEpoch || bvid !== getBvid() || page !== getPageNumber()) {
    const error = new Error("视频或分P已切换，忽略旧资料。");
    error.readingCancelled = true;
    throw error;
  }
  if (project?.creator_blocked) {
    collectionServerFact = { ...collectionIdentity(), state: "blocked", project: null, message: CREATOR_BLOCKED_MESSAGE };
    updateCollectionButton();
    throw Object.assign(new Error(CREATOR_BLOCKED_MESSAGE), { status: 403, code: "CREATOR_BLOCKED" });
  }
  const video = project?.video;
  if (video && ((video.bvid && video.bvid !== bvid) || Number(video.page_number || 1) !== page || video.source_type === "merged" || (capturedPlayer?.bvid === bvid && capturedPlayer.cid && video.cid && String(capturedPlayer.cid) !== String(video.cid)))) {
    const error = new Error("服务器未返回当前分P的对应资料，仅可读取当前B站公共资料。");
    error.materialMismatch = true;
    throw error;
  }
  return project;
}

function projectQuickToConclusion(paragraphSummary, summary, bvid) {
  if (paragraphSummary) {
    const summaryText = (value) => {
      if (typeof value === 'string') return value.trim();
      if (!value || typeof value !== 'object') return '';
      let parsed = null;
      try { parsed = typeof value.content_json === 'string' ? JSON.parse(value.content_json) : value.content_json; } catch (_error) {}
      return String(value.content_markdown || value.content || value.summary || parsed?.summary || parsed?.raw?.model_result?.summary || '').trim();
    };
    const overview = summaryText(paragraphSummary.overview);
    const outline = Array.isArray(paragraphSummary.outline) ? paragraphSummary.outline : [];
    const sourceName = (source, fallback) => source === 'bilibili' ? 'B站官方' : source === 'project' ? '项目生成' : fallback;
    const outlineMarkdown = outline.map((section) => {
      const timestamp = section?.timestamp === undefined || section?.timestamp === null || section?.timestamp === '' ? '' : formatSeconds(section.timestamp);
      const title = String(section?.title || '未命名章节').trim();
      const lines = [`## ${timestamp ? `${timestamp} ` : ''}${title}`];
      for (const part of Array.isArray(section?.part_outline) ? section.part_outline : []) {
        const content = String(part?.content || '').trim();
        if (content) {
          const partTimestamp = part?.timestamp === undefined || part?.timestamp === null || part?.timestamp === '' ? '' : formatSeconds(part.timestamp);
          lines.push(`${partTimestamp ? `${partTimestamp}：` : ''}${content}`);
        }
      }
      return lines.join('\n');
    }).filter(Boolean).join('\n\n');
    const lines = [];
    if (overview) lines.push(`## 总体摘要（来源：${sourceName(paragraphSummary.overview_source, '已保存内容')}）`, overview);
    if (outlineMarkdown) lines.push(`## 时间章节（来源：${sourceName(paragraphSummary.outline_source, '已保存内容')}）`, outlineMarkdown);
    else if (paragraphSummary.outline_summary) lines.push(`## 章节说明（来源：${sourceName(paragraphSummary.outline_source, '已保存内容')}）`, summaryText(paragraphSummary.outline_summary));
    if (lines.length) {
      return {
        bvid,
        has_conclusion: true,
        source: paragraphSummary.outline_source === 'project' ? 'library-project' : 'library-cache',
        summary_source: paragraphSummary.outline_source || paragraphSummary.overview_source || '',
        content_markdown: lines.join('\n\n'),
      };
    }
  }
  if (!summary?.content_markdown && !summary?.content_json) return null;
  let parsed = null;
  try {
    parsed = typeof summary.content_json === "string" ? JSON.parse(summary.content_json) : summary.content_json;
  } catch (_error) {}
  if (!String(summary.content_markdown || parsed?.summary || "").trim() && !parsed?.outline?.length) return null;
  const isBiliOfficial = summary.model_provider === "bilibili-official";
  const source = isBiliOfficial ? "library-cache" : "library-project";
  const summarySource = isBiliOfficial ? "bilibili" : "project";
  if (parsed?.has_conclusion) {
    return { ...parsed, bvid, source, summary_source: summarySource };
  }
  return {
    bvid,
    has_conclusion: true,
    source,
    summary_source: summarySource,
    content_markdown: summary.content_markdown || "",
    summary: parsed?.summary || "",
    outline: Array.isArray(parsed?.outline) ? parsed.outline : [],
  };
}

function getBvid() {
  const match = location.href.match(/BV[a-zA-Z0-9]{10}/);
  return match ? match[0] : null;
}

function getBvidFromText(value = "") {
  const match = String(value).match(/BV[a-zA-Z0-9]{10}/);
  return match ? match[0] : null;
}

// 视频页标题会随 SPA 路由异步替换；这里优先读页面可见标题，读不到时给出明确降级，
// 不把 document.title 的站点后缀误当成视频名。
function getCurrentVideoTitle() {
  const selectors = [
    "h1.video-title",
    "h1[class*='video-title']",
    ".video-title",
    "[class*='video-title'] h1",
  ];
  for (const selector of selectors) {
    const title = document.querySelector(selector)?.textContent?.trim();
    if (title) return title;
  }
  const fallback = (document.title || "")
    .replace(/\s*[-_｜|]\s*(?:哔哩哔哩|bilibili).*$/i, "")
    .trim();
  return fallback || "暂未读取到视频标题";
}

function refreshPanelVideoIdentity() {
  const title = panel?.querySelector("#blih-video-title");
  const bvid = panel?.querySelector("#blih-video-bvid");
  if (!title || !bvid) return;
  const videoTitle = getCurrentVideoTitle();
  title.textContent = videoTitle;
  title.title = videoTitle;
  bvid.textContent = getBvid() || "未识别到 BV 号";
}

function setReadingState(message, kind = "loading") {
  const state = panel?.querySelector("#blih-reading-state");
  if (!state) return;
  lastReadingMessage = message;
  lastReadingKind = kind;
  const collectionHint = collectionState().hint;
  const readingMessage = collectionHint ? `${message} · ${collectionHint}` : message;
  const text = connectionWarning && message !== connectionWarning ? `${connectionWarning} ${readingMessage}` : readingMessage;
  state.textContent = text;
  state.title = text;
  state.dataset.state = connectionWarning ? "error" : kind;
}

function getPanelBodyHeightLimit() {
  const body = panel?.querySelector(".blih-body");
  if (!panel || !body || panel.classList.contains("space-mode")) return DEFAULT_PANEL_BODY_HEIGHT;
  // 外壳有max-height时，offsetHeight-body.height会漏算被裁掉的头部；直接量固定兄弟。
  const fixedHeight = [...panel.children].filter(child => child !== body).reduce((height, child) => {
    const style = window.getComputedStyle(child);
    if (style.display === "none") return height;
    return height + child.getBoundingClientRect().height + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0);
  }, 0) + (panel.offsetHeight - panel.clientHeight);
  const maxHeight = parseFloat(window.getComputedStyle(panel).maxHeight) || Infinity;
  const budget = Math.min(maxHeight, window.innerHeight - panel.getBoundingClientRect().top - 16);
  return Math.max(0, Math.floor(budget - fixedHeight));
}

function clampPanelBodyHeight(value) {
  const limit = getPanelBodyHeightLimit();
  const minimum = Math.min(MIN_PANEL_BODY_HEIGHT, limit);
  return Math.max(minimum, Math.min(Number(value) || DEFAULT_PANEL_BODY_HEIGHT, limit));
}

function applyPanelBodyHeight(value) {
  if (!panel || panel.classList.contains("space-mode")) return DEFAULT_PANEL_BODY_HEIGHT;
  panel.dataset.preferredBodyHeight = String(Number(value) || DEFAULT_PANEL_BODY_HEIGHT);
  const height = clampPanelBodyHeight(value);
  panel.style.setProperty("--blih-body-height", `${height}px`);
  panel.dataset.bodyHeight = String(height);
  return height;
}

async function restorePanelBodyHeight() {
  try {
    const prefs = await readPanelPreferences();
    if (document.documentElement) document.documentElement.dataset.kdbTheme = prefs.theme;
    if (!panel) return;
    panel.dataset.theme = prefs.theme;
    if (panel.classList.contains("space-mode")) return;
    const switcher = panel.querySelector("#blih-theme");
    if (switcher) switcher.textContent = prefs.theme === "classic" ? "切换到暖纸阅读" : "切换到经典粉蓝";
    applyPanelBodyHeight(prefs.height);
    showPanelHeightControl(prefs.height);
    return prefs;
  } catch (_error) {
    applyPanelBodyHeight(DEFAULT_PANEL_BODY_HEIGHT);
    return panelPreferences();
  }
}

function bindPanelBodyResize() {
  if (panelBodyResizeBound) return;
  panelBodyResizeBound = true;
  window.addEventListener("resize", () => {
    if (panel && !panel.classList.contains("space-mode")) {
      applyPanelBodyHeight(panel.dataset.preferredBodyHeight || DEFAULT_PANEL_BODY_HEIGHT);
    }
  });
}

function showPanelHeightControl(height) {
  const overlay = document.querySelector("#blih-panel-height-overlay");
  if (!overlay) return;
  overlay.querySelector("input").value = String(height);
  overlay.querySelector(".blih-panel-height-value b").textContent = `${height} px`;
  overlay.querySelector(".blih-panel-height-value span").textContent = panelHeightLabel(height);
}

function openPanelHeightModal() {
  if (!panel || panel.classList.contains("space-mode")) return;
  document.getElementById("blih-panel-height-overlay")?.remove();
  const current = Number(panel.dataset.preferredBodyHeight || DEFAULT_PANEL_BODY_HEIGHT);
  const mask = document.createElement("div");
  mask.id = "blih-panel-height-overlay";
  mask.className = "blih-panel-height-mask";
  mask.innerHTML = `
    <div class="blih-panel-height-dialog" role="dialog" aria-modal="true" aria-labelledby="blih-panel-height-title">
      <div class="blih-panel-height-head"><h3 id="blih-panel-height-title">调整插件高度</h3><button type="button" aria-label="关闭">×</button></div>
      <p>拖动滑块调整插件面板高度，正文可见区域实时变化。</p>
      <input id="blih-panel-height-range" type="range" aria-label="插件面板高度" min="240" max="800" step="10" value="${current}" />
      <div class="blih-panel-height-value"><b>${Math.round(current)} px</b><span>${panelHeightLabel(current)}</span></div>
      <div class="blih-panel-height-actions"><button id="blih-panel-height-reset" type="button">恢复默认高度</button></div>
    </div>`;
  document.body.appendChild(mask);
  const heightPanel = panel;
  heightPanel.classList.add("blih-height-adjusting");
  const close = () => { mask.remove(); heightPanel.classList.remove("blih-height-adjusting"); };
  const range = mask.querySelector("#blih-panel-height-range");
  const update = async next => {
    const height = Number(next);
    applyPanelBodyHeight(height);
    showPanelHeightControl(height);
    await chrome.storage.local.set({ [PANEL_BODY_HEIGHT_KEY]: height });
  };
  range.addEventListener("input", () => { update(range.value).catch(() => {}); });
  mask.querySelector(".blih-panel-height-head button")?.addEventListener("click", close);
  mask.querySelector("#blih-panel-height-reset")?.addEventListener("click", () => update(DEFAULT_PANEL_BODY_HEIGHT).catch(() => {}));
  mask.addEventListener("click", (event) => { if (event.target === mask) close(); });
  mask.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); } });
  range.focus();
}

function getPageNumber() {
  const url = new URL(location.href);
  const raw = url.searchParams.get("p");
  const page = raw === null ? 1 : Number(raw);
  return Number.isSafeInteger(page) && page > 0 ? page : 0;
}

function isSpacePage() {
  return location.hostname === "space.bilibili.com";
}

function isCollectionPage() {
  return location.pathname.includes("/channel/collectiondetail") && new URL(location.href).searchParams.has("sid");
}

function isFavoritePage() {
  return location.pathname.includes("/favlist") && new URL(location.href).searchParams.has("fid");
}


function getCollectionSid() {
  return new URL(location.href).searchParams.get("sid") || "";
}

function getFavoriteFid() {
  return new URL(location.href).searchParams.get("fid") || "";
}

function getSpaceCreatorName() {
  const candidates = [
    ".h-name",
    ".nickname",
    ".name",
    "[class*='nickname']",
    "[class*='user-name']",
  ];
  for (const selector of candidates) {
    const text = document.querySelector(selector)?.textContent?.trim();
    if (text) {
      // M17.5: 剥掉B站后缀（个人空间/个人动态等），只留纯UP主名
      return text.replace(/[\s-]*的?个人空间.*$/, "").replace(/[\s-]*的?个人动态.*$/, "").replace(/[\s-]*-\s*哔哩哔哩.*$/, "").trim();
    }
  }
  // M17.5: fallback 标题路径——取首段并剥所有已知后缀（个人动态/个人空间/投稿视频/视频分享等）
  return (document.title || "").split("-")[0].replace(/(的?个人空间|的?个人动态|的?投稿视频|视频分享|个人主页).*$/, "").trim();
}

function getServerUrl() {
  return Promise.resolve(DEFAULT_SERVER);
}

function setBody(content, isError = false, renderToken = null) {
  if (renderToken !== null && renderToken !== panelRenderToken) return false;
  const body = panel.querySelector(".blih-body");
  body.className = `blih-body ${activePanelTab === "model" ? "blih-body-model" : ""} ${isError ? "blih-error" : ""}`;
  destroyMotionEmbed();
  body.innerHTML = renderSummary(content);
  refreshReadingDirectory();
  playPanelContentEntrance(body);
  return true;
}

function setBodyHtml(html, isError = false, renderToken = null) {
  if (renderToken !== null && renderToken !== panelRenderToken) return false;
  const body = panel?.querySelector(".blih-body");
  if (!body) return false;
  body.className = `blih-body ${activePanelTab === "model" ? "blih-body-model" : ""} ${isError ? "blih-error" : ""}`;
  destroyMotionEmbed();
  body.innerHTML = html;
  globalThis.BlihReading?.bind(body);
  refreshReadingDirectory();
  playPanelContentEntrance(body);
  return true;
}

// 只让正文区域进入，不移动面板外壳、视频身份或导航。每次 Tab 切换的加载态和结果态
// 都会走 setBody / setBodyHtml，因此视觉节奏保持一致。
function playPanelContentEntrance(body) {
  if (!body || !panel || panel.classList.contains("space-mode")) return;
  body.classList.remove("blih-content-enter");
  void body.offsetWidth;
  body.classList.add("blih-content-enter");
}

// X2：无字幕且无段落总结时给面板挂 blih-no-body，正文区收起、不再撑满 640px。
// 三个字幕信号都是现有流程的被动产出（播放器字幕轨列表 / 字幕文件捕获 / 主动读取成功），不为此发新请求。
function updatePanelBodyCollapse() {
  if (!panel) return;
  const hasConclusion = Boolean(currentOfficialConclusion?.has_conclusion);
  const hasSubtitle = Boolean(
    capturedPlayer?.subtitles?.length
    || capturedSubtitle?.body?.length
    || materialReady("transcript")
    || currentPayload?.subtitle_segments?.length
  );
  panel.classList.toggle("blih-no-body", ["official", "transcript"].includes(activePanelTab) && !hasConclusion && !hasSubtitle);
}

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  })[char]);
}

function parseTimeToSeconds(value) {
  if (/^\d+(\.\d+)?$/.test(value)) return Math.floor(Number(value));
  const parts = value.split(":").map(Number);
  if (parts.some(Number.isNaN)) return null;
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  return null;
}

function renderSummary(content) {
  const escaped = escapeHtml(content);
  return escaped.replace(/(^|\n)(\d{1,2}:\d{2}(?::\d{2})?|\d+(?:\.\d+)?)\s*[:：]/g, (match, prefix, time) => {
    const seconds = parseTimeToSeconds(time);
    if (seconds === null) return match;
    return `${prefix}<button class="blih-time" data-seek="${seconds}">${time}</button>：`;
  });
}

function renderMarkdownHtml(markdown = "") {
  const inline = (value) => escapeHtml(value).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`([^`]+)`/g, "<code>$1</code>");
  let listOpen = false;
  const output = [];
  String(markdown).split(/\r?\n/).forEach((line) => {
    const list = line.match(/^\s*[-*]\s+(.+)/);
    if (list) {
      if (!listOpen) { output.push("<ul>"); listOpen = true; }
      output.push(`<li>${inline(list[1])}</li>`);
      return;
    }
    if (listOpen) { output.push("</ul>"); listOpen = false; }
    const heading = line.match(/^(#{1,4})\s+(.+)/);
    if (heading) output.push(`<h${Math.min(heading[1].length + 1, 5)}>${inline(heading[2])}</h${Math.min(heading[1].length + 1, 5)}>`);
    else if (line.trim()) output.push(`<p>${inline(line)}</p>`);
  });
  if (listOpen) output.push("</ul>");
  return output.join("");
}

function formatSeconds(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds || 0) || 0));
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const sec = value % 60;
  const pad = (item) => String(item).padStart(2, "0");
  return hours ? `${pad(hours)}:${pad(minutes)}:${pad(sec)}` : `${pad(minutes)}:${pad(sec)}`;
}

function formatOfficialConclusion(conclusion) {
  if (!conclusion?.has_conclusion) {
    return formatConclusionEmptyState(conclusion);
  }
  const isProjectSummary = conclusion.source === "library-project" || conclusion.summary_source === "project";
  const sourceLabel = isProjectSummary
    ? "来源：服务器项目生成的段落总结"
    : conclusion.source === "library-cache"
      ? "来源：服务器已保存的 B站官方结构"
      : "来源：B站官方结构";
  const lines = ["段落总结", sourceLabel, ""];
  if (conclusion.content_markdown) {
    lines.push(conclusion.content_markdown);
    return lines.join("\n").trim();
  }
  if (conclusion.summary) {
    lines.push("概要", conclusion.summary, "");
  }
  if (Array.isArray(conclusion.outline) && conclusion.outline.length) {
    lines.push("章节");
    for (const section of conclusion.outline) {
      const title = section.title || "未命名章节";
      lines.push(`${formatSeconds(section.timestamp)}：${title}`);
      for (const part of section.part_outline || []) {
        if (part.content) lines.push(`${formatSeconds(part.timestamp)}：${part.content}`);
      }
      lines.push("");
    }
  }
  return lines.join("\n").trim();
}

function officialConclusionUnavailableMessage() {
  return [
    "B站 AI 总结暂时不可用。",
    "",
    "目前看是 B站官方 AI 摘要服务临时关闭或降级：页面会判断这个视频支持 AI 总结，但正文接口暂时不返回摘要。",
    "功能已保留，之后 B站恢复服务时，这里会自动显示官方 AI 总结。",
    "",
    "你现在仍然可以切到“字幕”页读取完整字幕。",
  ].join("\n");
}

// 1B：AI 总结失败时，正文只显示精简文案；下面这些调用层诊断信息存到 lastConclusionDiag，由「诊断详情」弹窗按需展示
let lastConclusionDiag = "";

function formatConclusionEmptyState(conclusion) {
  lastConclusionDiag = "";
  const base = officialConclusionUnavailableMessage();
  if (!conclusion) return base;
  const raw = conclusion.raw || {};
  const modelResult = raw.model_result || {};
  const lines = [];
  const debug = [
    conclusion.source ? `来源：${conclusion.source}` : "",
    conclusion.code !== undefined ? `外层code：${conclusion.code}` : "",
    conclusion.inner_code !== undefined ? `内层code：${conclusion.inner_code}` : "",
    raw.status !== undefined ? `status：${raw.status}` : "",
    modelResult.result_type !== undefined ? `result_type：${modelResult.result_type}` : "",
    conclusion.message ? `message：${conclusion.message}` : "",
    conclusion._page_error ? `页面主环境：${conclusion._page_error}` : "",
    conclusion._server_error ? `服务器兜底：${conclusion._server_error}` : "",
  ].filter(Boolean);
  if (debug.length) {
    lines.push("诊断信息", ...debug);
  }
  if (Array.isArray(conclusion.attempts) && conclusion.attempts.length) {
    lines.push("", "cid尝试记录");
    for (const item of conclusion.attempts.slice(0, 12)) {
      lines.push(`cid=${item.cid} / poll=${item.poll ?? 0} / judge=${item.judge ?? "-"} / inner=${item.inner_code} / status=${item.status} / stid=${item.stid ?? "-"} / result_type=${item.result_type} / summary=${item.has_summary ? "yes" : "no"}`);
    }
  }
  if (Array.isArray(conclusion._candidates) && conclusion._candidates.length) {
    lines.push("", "页面候选记录");
    for (const item of conclusion._candidates.slice(0, 8)) {
      const status = item.has_conclusion ? "summary=yes" : "summary=no";
      const path = item.path ? ` / ${item.path}` : "";
      lines.push(`${item.source || "unknown"} / ${status}${path}`);
      if (Array.isArray(item.diagnostic) && item.diagnostic.length) {
        lines.push(`  ${item.diagnostic.slice(0, 2).join(" | ")}`);
      }
      if (item.url) {
        lines.push(`  ${String(item.url).slice(0, 120)}`);
      }
    }
  }
  lastConclusionDiag = lines.join("\n").trim();
  return base;
}

// 1B：诊断详情弹窗（点遮罩或关闭按钮即关闭）
function openDiagModal() {
  if (!lastConclusionDiag) return;
  const old = document.getElementById("blih-diag-overlay");
  if (old) old.remove();
  const overlay = document.createElement("div");
  overlay.id = "blih-diag-overlay";
  overlay.innerHTML = '<div class="blih-diag-modal"><div class="blih-diag-modal-head"><span>诊断详情</span><button class="blih-diag-close" type="button">×</button></div><pre class="blih-diag-modal-body"></pre></div>';
  overlay.querySelector(".blih-diag-modal-body").textContent = lastConclusionDiag;
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay || event.target.closest(".blih-diag-close")) overlay.remove();
  });
  document.body.appendChild(overlay);
}

function rememberConclusionCandidate(candidate) {
  if (!candidate || !sameBvid(candidate.bvid)) return;
  const normalized = {
    ...candidate,
    captured_at: Date.now(),
    bvid: candidate.bvid || getBvid(),
  };
  capturedConclusionCandidates = [normalized, ...capturedConclusionCandidates]
    .filter((item, index, arr) => {
      const key = `${item.source || ""}|${item.path || ""}|${item.url || ""}|${item.summary || ""}`;
      return arr.findIndex((other) => `${other.source || ""}|${other.path || ""}|${other.url || ""}|${other.summary || ""}` === key) === index;
    })
    .slice(0, 20);
  if (isSingleVideoDetailPage()) rememberOfficialCollection(normalized, normalized.bvid, getPageNumber());
  if (normalized.has_conclusion && (!isSingleVideoDetailPage() || isCurrentConclusionCandidate(normalized))) {
    currentOfficialConclusion = normalized;
    if (panel && activePanelTab === "official" && !isSingleVideoDetailPage()) {
      setBody(formatOfficialConclusion(normalized));
    }
    updatePanelBodyCollapse();
  }
}

function isCurrentConclusionCandidate(item) {
  const cid = collectionIdentity().cid;
  return Boolean(cid && item.cid && String(item.cid) === String(cid));
}

function bestCapturedConclusion(bvid) {
  return capturedConclusionCandidates.find((item) => item.bvid === bvid && item.has_conclusion && isCurrentConclusionCandidate(item));
}

function conclusionDiagnostics() {
  return capturedConclusionCandidates.map((item) => ({
    source: item.source,
    path: item.path,
    url: item.url,
    has_conclusion: item.has_conclusion,
    diagnostic: item.diagnostic,
  }));
}

function compactSubtitleSegments(segments, maxChars = 60000) {
  const compacted = [];
  let total = 0;
  for (const item of segments || []) {
    const text = String(item.content || item.text || "").trim();
    if (!text) continue;
    const start = Number(item.from ?? item.start ?? 0) || 0;
    const end = Number(item.to ?? item.end ?? start) || start;
    if (total + text.length > maxChars) break;
    compacted.push({ start, end, text });
    total += text.length + 1;
  }
  return compacted;
}

function buildSubtitleText(segments) {
  return (segments || []).map((item) => item.text || item.content || "").filter(Boolean).join("\n");
}

function getSegmentText(item) {
  return String(item?.text || item?.content || "").trim();
}

function getSegmentStart(item) {
  return Number(item?.from ?? item?.start ?? 0) || 0;
}

function getSegmentEnd(item) {
  const start = getSegmentStart(item);
  return Number(item?.to ?? item?.end ?? start) || start;
}

function normalizeSubtitleUrl(url) {
  const value = String(url || "").trim();
  if (!value || value === "https:" || value === "http:") return "";
  if (value.startsWith("//")) return `https:${value}`;
  if (value.startsWith("http")) return value;
  return value;
}

function collectSubtitleCandidates(value, results = [], seen = new Set()) {
  if (!value || typeof value !== "object" || seen.has(value)) return results;
  seen.add(value);
  if (Array.isArray(value)) {
    value.forEach((item) => collectSubtitleCandidates(item, results, seen));
    return results;
  }

  const rawUrl = value.subtitle_url || value.url || value.ai_subtitle_url;
  const subtitleUrl = normalizeSubtitleUrl(rawUrl);
  if (subtitleUrl && (subtitleUrl.includes("subtitle") || subtitleUrl.includes("/bfs/"))) {
    results.push({
      subtitle_url: subtitleUrl,
      lan: value.lan || value.language || "",
      lan_doc: value.lan_doc || value.language_doc || "",
    });
  }

  Object.values(value).forEach((item) => collectSubtitleCandidates(item, results, seen));
  return results;
}

function chooseSubtitleCandidate(candidates) {
  const usable = candidates.filter((item) => item.subtitle_url);
  return usable.find((item) => ["zh-CN", "zh-Hans", "ai-zh"].includes(item.lan)) || usable[0] || null;
}

async function loadSubtitleFromCandidate(candidate) {
  if (!candidate?.subtitle_url) return false;
  try {
    const response = await chrome.runtime.sendMessage({ type: "FETCH_JSON", url: candidate.subtitle_url });
    if (!response?.ok) return false;
    const data = response.data || {};
    if (!Array.isArray(data.body) || !data.body.length) return false;
    capturedSubtitle = {
      url: candidate.subtitle_url,
      body: data.body,
      captured_at: Date.now(),
      source: "page-state",
    };
    return true;
  } catch (_error) {
    return false;
  }
}

async function loadSubtitleFromLocalServer(bvid, pageNumber) {
  const serverUrl = await getServerUrl();
  const url = `${serverUrl}/api/bilibili/subtitle?bvid=${encodeURIComponent(bvid)}&page=${encodeURIComponent(pageNumber || 1)}`;
  return requestServerUrl(url);
}

async function loadOfficialConclusion(force = false) {
  const bvid = getBvid();
  if (!bvid) throw new Error("当前页面不是B站BV视频页");
  if (!force && !isSingleVideoDetailPage() && currentOfficialConclusion?.bvid === bvid) {
    return currentOfficialConclusion;
  }
  if (force) biliConclusionLoader.clear(bvid, getPageNumber());
  const conclusion = await loadOfficialConclusionByBvid(bvid, { useProject: isSingleVideoDetailPage() });
  currentOfficialConclusion = conclusion;
  return conclusion;
}

async function loadOfficialConclusionByBvid(bvid, { useProject = false } = {}) {
  if (!bvid) throw new Error("缺少BV号");
  const expectedPage = useProject ? getPageNumber() : 1;
  const identityEpoch = readerIdentityEpoch;
  let note = "";
  if (useProject) {
    try {
      const project = await loadProjectDetailForPanel(bvid);
      knownProject = project;
      if (project?.safety_refusals?.paragraph) return { bvid, has_conclusion: false, reading_source: "课代表服务器" };
      const savedQuick = projectQuickToConclusion(project?.paragraph_summary, project?.quick_summary, bvid);
      if (savedQuick?.has_conclusion) return { ...savedQuick, reading_source: "课代表服务器" };
      note = "服务器暂无该项概要，仅读当前B站公共资料";
    } catch (error) {
      if (error.readingCancelled || error.code === "CREATOR_BLOCKED") throw error;
      if (identityEpoch !== readerIdentityEpoch || bvid !== getBvid() || expectedPage !== getPageNumber()) {
        throw Object.assign(new Error("视频或身份已切换，忽略旧概要。"), { readingCancelled: true });
      }
      if (error.status !== 404 && !error.materialMismatch) throw error;
      knownProject = null;
      note = error.materialMismatch ? "服务器资料分P不匹配，仅读当前P的B站公共资料" : "服务器尚未收录或当前不可见，仅读当前B站公共资料";
    }
  }
  if (!useProject) return biliConclusionLoader.get(bvid, expectedPage);
  return readPublicPanelConclusion(bvid, expectedPage, identityEpoch, note);
}

async function readPublicPanelConclusion(bvid, page, epoch, note) {
  const current = () => epoch === readerIdentityEpoch && bvid === getBvid() && page === getPageNumber();
  if (!current()) throw Object.assign(new Error("视频或身份已切换，未抓取旧页面资料。"), { readingCancelled: true });
  const result = await biliConclusionLoader.get(bvid, page);
  if (!current()) throw Object.assign(new Error("视频或分P已切换，忽略旧概要。"), { readingCancelled: true });
  rememberOfficialCollection(result, bvid, page);
  return { ...result, reading_source: "B站公共资料", server_read_note: note };
}

async function loadBiliConclusionForPage(bvid, page) {
  const epoch = readerIdentityEpoch;
  const info = await fetchVideoPages(bvid);
  if (epoch !== readerIdentityEpoch || bvid !== getBvid() || page !== getPageNumber()) {
    const error = new Error("视频或分P已切换，未读取旧页面概要。");
    error.readingCancelled = true;
    throw error;
  }
  const cid = info.pages?.find(item => Number(item.page) === page)?.cid;
  if (!cid) throw new Error("未找到当前分P的B站资料，未使用其它P替代。");
  const response = await chrome.runtime.sendMessage({ type: "LOAD_BILI_CONCLUSION_CID", bvid, cid });
  if (!response?.ok) throw new Error(response?.error || "当前分P概要读取失败");
  return { ...response.payload, bvid, cid, page_number: page };
}

function confirmedEmptyConclusion(value) {
  return value?.has_conclusion === false && value.code === 0 && (value.inner_code == null || value.inner_code === 0);
}

async function loadBiliConclusionByBvid(bvid) {
  const captured = getPageNumber() === 1 ? bestCapturedConclusion(bvid) : null;
  if (captured) return captured;
  let pageConclusion = null;
  let pageError = "";
  try {
    pageConclusion = await requestPageConclusion(bvid);
    if (pageConclusion?.has_conclusion) return pageConclusion;
  } catch (error) {
    pageError = error?.message || "页面主环境读取失败";
    // 页面主环境请求失败时继续走后台和服务器兜底。
  }

  try {
    const response = await chrome.runtime.sendMessage({ type: "LOAD_BILI_CONCLUSION", bvid, pageNumber: 1 });
    if (!response?.ok) throw new Error(response?.error || "读取失败");
    if (response.payload?.has_conclusion) return response.payload;
    const candidatePayload = confirmedEmptyConclusion(response.payload) ? response.payload : pageConclusion || response.payload || {};
    return { ...candidatePayload, _page_error: pageError, _candidates: conclusionDiagnostics() };
  } catch (error) {
    if (String(error?.message || "").includes("Extension context invalidated")) {
      throw new Error("扩展刚刚更新，请刷新当前B站页面后重试。");
    }
    throw error;
  }
}

function requestPageConclusion(bvid) {
  return new Promise((resolve, reject) => {
    const requestId = `conclusion-${Date.now()}-${conclusionRequestSeq += 1}`;
    const timer = window.setTimeout(() => {
      pendingConclusionRequests.delete(requestId);
      reject(new Error("页面内读取B站官方摘要超时"));
    }, 4500);
    pendingConclusionRequests.set(requestId, {
      resolve: (payload) => {
        window.clearTimeout(timer);
        resolve(payload);
      },
      reject: (error) => {
        window.clearTimeout(timer);
        reject(error);
      },
    });
    window.postMessage({ source: "BLIH_CONTENT", type: "REQUEST_CONCLUSION", requestId, bvid, pageNumber: 1 }, "*");
  });
}

// 从 space.bilibili.com/<mid> 解析 UP 主 mid
function getSpaceMid() {
  const seg = location.pathname.split("/").filter(Boolean)[0] || "";
  return /^\d+$/.test(seg) ? seg : "";
}

// 跨上下文请求 UP 主视频列表（走 bili_api.js 的 WBI 签名）
function requestCreatorVideos(mid, pageNumber = 1, pageSize = 30) {
  return new Promise((resolve, reject) => {
    const requestId = `creator-${Date.now()}-${conclusionRequestSeq += 1}`;
    const timer = window.setTimeout(() => {
      pendingConclusionRequests.delete(requestId);
      reject(new Error("读取UP主视频列表超时"));
    }, 15000);
    pendingConclusionRequests.set(requestId, {
      resolve: (payload) => { window.clearTimeout(timer); resolve(payload); },
      reject: (error) => { window.clearTimeout(timer); reject(error); },
    });
    window.postMessage({ source: "BLIH_CONTENT", type: "REQUEST_CREATOR_VIDEOS", requestId, mid, pageNumber, pageSize }, "*");
  });
}

function formatHoverConclusion(conclusion) {
  if (!conclusion?.has_conclusion) {
    return "B站 AI 总结暂时不可用。\n\nB站官方摘要服务目前像是临时关闭或降级；功能已保留，恢复后会自动显示。";
  }
  const lines = [];
  const title = conclusion.metadata?.title || conclusion.bvid || "视频";
  lines.push(title, "");
  if (conclusion.summary) {
    lines.push(conclusion.summary, "");
  }
  const outline = Array.isArray(conclusion.outline) ? conclusion.outline.slice(0, 4) : [];
  if (outline.length) {
    lines.push("章节");
    for (const section of outline) {
      lines.push(`${formatSeconds(section.timestamp)} ${section.title || "未命名章节"}`);
    }
  }
  return lines.join("\n").trim();
}

function extractTitleKeywords(value = "") {
  const chunks = String(value)
    .normalize("NFKC")
    .toLowerCase()
    .replace(/[【】《》「」“”"'.,，。！？!?、:：()[\]（）]/g, " ")
    .split(/\s+/)
    .flatMap((part) => part.match(/[\u4e00-\u9fa5]{2,}|[A-Za-z0-9]{3,}/g) || []);
  const keywords = [];
  for (const chunk of chunks) {
    if (/^[\u4e00-\u9fa5]+$/.test(chunk) && chunk.length > 6) {
      for (let i = 0; i <= chunk.length - 4; i += 1) keywords.push(chunk.slice(i, i + 4));
    } else {
      keywords.push(chunk);
    }
  }
  const genericKeywords = new Set([
    "这个视频", "这期视频", "今天我们", "我们一起", "一起看看", "来看一下",
    "到底怎么", "究竟如何", "为什么呢", "你知道吗", "什么情况", "发生什么",
    "完整解析", "深度解析", "详细解读", "最新消息", "万万没想", "没想到吧",
    "不得不说", "真的没想", "事情竟然", "变成这样", "bilibili", "video",
  ]);
  return [...new Set(keywords.filter((item) => item.length >= 2 && !genericKeywords.has(item)))].slice(0, 32);
}

function normalizeRelationText(value = "") {
  return String(value).normalize("NFKC").toLowerCase().replace(/\s+/g, "");
}

const subtitleTopicTerms = {
  politics: ["外交", "大国外交", "外交枢纽", "国际政治", "国际关系", "中美", "美伊", "伊朗", "美国", "中国", "台湾", "政府", "总统", "峰会", "会晤", "谈判", "战争", "军事", "主权", "地缘", "国家"],
  food: ["美食", "街头小吃", "小吃", "餐厅", "菜市场", "火锅", "烧烤", "炒菜", "烹饪", "锅巴", "糍粑", "豆豉", "米粉", "面条", "食材", "厨师", "好吃", "味道", "点菜"],
  finance: ["股票", "股市", "基金", "投资", "行情", "大盘", "个股", "收益率", "亏损", "盈利", "估值", "资产", "交易", "美股", "a股", "市场下跌", "仓位"],
  technology: ["人工智能", "ai", "模型", "编程", "代码", "算法", "软件", "芯片", "架构", "开发", "deepseek", "大模型", "机器人", "互联网", "数据集"],
  history: ["历史", "战争史", "二战", "会战", "帝国", "王朝", "皇帝", "古代", "公元前", "抗战", "军队", "将军", "战役", "朝代"],
  science: ["科普", "演化", "进化", "生物", "动物", "植物", "化石", "物种", "生态", "基因", "实验", "研究", "科学", "气候", "海洋"],
  travel: ["旅行", "旅游", "自驾", "酒店", "景点", "古城", "城市漫步", "探店", "当地人", "机场", "火车站", "行程", "民宿"],
};

function dominantSubtitleTopic(value, minimum) {
  const normalized = normalizeRelationText(value);
  const ranked = Object.entries(subtitleTopicTerms)
    .map(([topic, terms]) => [topic, terms.filter((term) => normalized.includes(normalizeRelationText(term))).length])
    .sort((a, b) => b[1] - a[1]);
  if (!ranked.length || ranked[0][1] < minimum || (ranked[1] && ranked[0][1] === ranked[1][1])) return null;
  return { topic: ranked[0][0], score: ranked[0][1] };
}

function looksRelatedToVideo(payload, text) {
  const title = payload.metadata?.title || payload.page_title || "";
  const desc = payload.metadata?.desc || "";
  const rawPartTitle = payload.metadata?.part_title || payload.metadata?.part || "";
  const partTitle = typeof rawPartTitle === "string" ? rawPartTitle : "";
  const coreKeywords = extractTitleKeywords(`${title} ${partTitle}`);
  const contextKeywords = extractTitleKeywords(desc).filter((item) => !coreKeywords.includes(item));
  const keywords = [...coreKeywords, ...contextKeywords].slice(0, 40);
  if (!keywords.length) {
    return { related: true, hits: [], keywords: [], reason: "no_keywords" };
  }
  // 标题短、抽象或只有常见词时，缺少足够证据做硬拦截，只给 warning。
  const sample = normalizeRelationText(String(text || "").slice(0, 8000));
  const hits = keywords.filter((keyword) => sample.includes(keyword));
  const coreHits = coreKeywords.filter((keyword) => sample.includes(keyword));
  const hitCount = hits.length;
  const titleTopic = dominantSubtitleTopic(`${title} ${partTitle}`, 2);
  const transcriptTopic = dominantSubtitleTopic(sample, 3);
  if (hitCount === 0 && titleTopic && transcriptTopic && titleTopic.topic !== transcriptTopic.topic) {
    return { related: false, hits, keywords, coreKeywords, titleTopic, transcriptTopic, reason: "strong_topic_conflict" };
  }
  if (hitCount === 0) {
    return { related: true, hits, keywords, coreKeywords, reason: "insufficient_evidence" };
  }
  if (coreKeywords.length >= 3 && coreHits.length / coreKeywords.length < 0.1) {
    return { related: true, hits, keywords, coreKeywords, reason: "weak" };
  }
  return { related: true, hits, keywords, coreKeywords, reason: "ok" };
}

function subtitleDurationRatio(payload, segments = payload.subtitle_segments || []) {
  // 优先用当前分P的时长；多分P视频 metadata.duration 是总时长，会把单P字幕误判成"太短"。
  const duration = Number(payload.page_duration) || Number(payload.metadata?.duration || 0);
  const last = segments.length ? segments[segments.length - 1] : null;
  const end = getSegmentEnd(last);
  if (!duration || !end) return 1;
  return end / duration;
}

function validateSubtitlePayload(payload, segments, text) {
  const cleanSegments = segments.filter((item) => getSegmentText(item));
  const cleanText = String(text || "").trim();
  if (!cleanSegments.length || !cleanText) {
    return {
      ok: false,
      reason: "这个视频没有可读取字幕，已停止处理。",
      code: "no-subtitle",
    };
  }
  if (cleanSegments.length < 5 || cleanText.length < 80) {
    return {
      ok: false,
      reason: "读取到的字幕内容太少，无法确认是完整字幕，已停止处理。",
      code: "too-short",
    };
  }

  const ratio = subtitleDurationRatio(payload, cleanSegments);
  if (ratio < 0.55) {
    return {
      ok: false,
      reason: `字幕时长明显短于视频，疑似抓到了错误字幕，已停止处理。\n视频时长覆盖比例：${Math.round(ratio * 100)}%`,
      code: "duration-mismatch",
    };
  }

  const relation = looksRelatedToVideo(payload, cleanText);
  if (!relation.related) {
    const hitsText = relation.hits?.length ? `命中关键词：${relation.hits.join(" / ")}` : "命中关键词：无";
    const keywordsText = relation.keywords?.length ? `标题关键词：${relation.keywords.join(" / ")}` : "标题关键词：无";
    return {
      ok: false,
      reason: `当前字幕疑似不属于这个视频，已停止保存/分析。\n${keywordsText}\n${hitsText}\n请刷新页面或重新抓取字幕。如果该视频本来没有字幕，不会保存这份错误字幕。`,
      code: "keyword-mismatch",
    };
  }
  if (relation.reason === "weak" || relation.reason === "insufficient_evidence") {
    return {
      ok: true,
      warning: relation.reason === "insufficient_evidence"
        ? "标题信息较少，暂时无法自动确认字幕归属，请先看预览再决定是否可信。"
        : "字幕与标题关键词弱相关，请先看预览再决定是否可信。",
      code: "keyword-warning",
    };
  }
  return { ok: true, code: "ok" };
}

function formatSubtitleValidationError(payload, validation) {
  return `${validation.reason}\n来源：${payload.subtitle_source || "unknown"} / hook:${hookReady ? "on" : "off"}\nURL：${payload.subtitle_url || ""}`;
}

function onReadingBodyClick(event) {
  if (event.target.closest(".blih-diag-btn")) { openDiagModal(); return; }
  const target = event.target.closest("button[data-board-target]")?.dataset.boardTarget;
  if (target !== undefined && /^\d+$/.test(target)) {
    const body = panel.querySelector(".blih-body");
    const section = body.querySelector(`[data-board="${target}"]`);
    if (section) {
      section.focus({ preventScroll: true });
      body.scrollTop += section.getBoundingClientRect().top - body.getBoundingClientRect().top - 8;
    }
    return;
  }
  const button = event.target.closest("button[data-seek]");
  if (button) { event.preventDefault(); seekVideo(Number(button.dataset.seek)); }
}

function seekVideo(seconds) {
  const video = document.querySelector("video");
  if (video) {
    video.currentTime = seconds;
    video.play().catch(() => {});
    return;
  }
  window.postMessage({ type: "goto", content: String(seconds) }, "*");
}

function ensureHoverCard() {
  if (hoverCard) return hoverCard;
  hoverCard = document.createElement("div");
  hoverCard.id = "blih-hover-card";
  hoverCard.innerHTML = `
    <div class="blih-hover-head">课代表</div>
    <div class="blih-hover-body">正在读取B站官方AI摘要...</div>
  `;
  // 鼠标移到浮窗上时保持显示，可在浮窗内上下滚动看更多内容
  hoverCard.addEventListener("mouseenter", cancelHideHoverCard);
  hoverCard.addEventListener("mouseleave", () => scheduleHideHoverCard());
  document.body.appendChild(hoverCard);
  return hoverCard;
}

function hideHoverCard() {
  if (hoverTimer) {
    window.clearTimeout(hoverTimer);
    hoverTimer = null;
  }
  if (hoverHideTimer) {
    window.clearTimeout(hoverHideTimer);
    hoverHideTimer = null;
  }
  hoverBvid = "";
  if (hoverCard) hoverCard.classList.remove("visible");
}

// 延迟隐藏：给鼠标从视频卡片移动到浮窗上留出时间
function scheduleHideHoverCard(delay = 240) {
  if (hoverHideTimer) window.clearTimeout(hoverHideTimer);
  hoverHideTimer = window.setTimeout(hideHoverCard, delay);
}

function cancelHideHoverCard() {
  if (hoverHideTimer) {
    window.clearTimeout(hoverHideTimer);
    hoverHideTimer = null;
  }
}

function positionHoverCard(target) {
  const card = ensureHoverCard();
  const rect = target.getBoundingClientRect();
  const width = 360;
  const gap = 10;
  // 默认放在被悬停视频的右侧；右侧空间不够时翻到左侧
  let left = rect.right + gap;
  if (left + width > window.innerWidth - 8) {
    left = rect.left - width - gap;
    if (left < 8) left = Math.max(8, window.innerWidth - width - 8);
  }
  // 顶部与视频卡片对齐，避免超出视口上下边界
  let top = Math.max(8, Math.min(rect.top, window.innerHeight - 80));
  card.style.left = `${left + window.scrollX}px`;
  card.style.top = `${top + window.scrollY}px`;
}

function setHoverBody(content, isError = false) {
  const card = ensureHoverCard();
  const body = card.querySelector(".blih-hover-body");
  body.className = `blih-hover-body ${isError ? "blih-error" : ""}`;
  body.innerHTML = renderSummary(content);
}

function findVideoLinkTarget(target) {
  const element = target instanceof Element ? target : null;
  if (!element) return null;
  // B 站导航中的历史、收藏等原生浮层自行处理悬停，避免在其视频链接上弹出摘要卡。
  if (element.closest(".bili-header")) return null;
  const link = element.closest("a[href*='/video/BV'], a[href*='bilibili.com/video/BV']");
  if (!link) return null;
  const bvid = getBvidFromText(link.href);
  if (!bvid) return null;
  return { link, bvid };
}

function bootHoverCards() {
  if (hoverBound) return;
  hoverBound = true;
  document.addEventListener("mouseover", (event) => {
    if (isSingleVideoDetailPage()) return;
    const target = findVideoLinkTarget(event.target);
    if (!target) return;
    const { link, bvid } = target;
    // 鼠标重新回到同一个视频时，取消待执行的隐藏
    cancelHideHoverCard();
    if (hoverBvid === bvid && hoverCard?.classList.contains("visible")) return;
    if (hoverTimer) window.clearTimeout(hoverTimer);
    hoverTimer = window.setTimeout(async () => {
      hoverBvid = bvid;
      positionHoverCard(link);
      ensureHoverCard().classList.add("visible");
      setHoverBody("正在读取B站官方AI摘要...");
      try {
        const conclusion = await loadOfficialConclusionByBvid(bvid, { useProject: false });
        if (hoverBvid === bvid) setHoverBody(formatHoverConclusion(conclusion), !conclusion.has_conclusion);
      } catch (error) {
        if (hoverBvid === bvid) setHoverBody(`读取失败：${error.message}`, true);
      }
    }, 450);
  });
  document.addEventListener("mouseout", (event) => {
    if (hoverTimer) {
      // 还没弹出就移开了，取消弹出
      const stillOnLink = findVideoLinkTarget(event.relatedTarget);
      if (!stillOnLink) { window.clearTimeout(hoverTimer); hoverTimer = null; }
    }
    if (!hoverCard?.classList.contains("visible")) return;
    const related = event.relatedTarget instanceof Element ? event.relatedTarget : null;
    // 如果移入的是浮窗或仍在视频链接内，则保持显示
    if (related && (hoverCard.contains(related) || findVideoLinkTarget(related))) return;
    scheduleHideHoverCard();
  });
  // 只在页面整体滚动时隐藏；在浮窗内部滚动时保留，方便查看更多内容
  document.addEventListener("scroll", (event) => {
    if (hoverCard && event.target instanceof Node && hoverCard.contains(event.target)) return;
    hideHoverCard();
  }, true);
}

function triggerSubtitleLoad() {
  const selectors = [
    ".bpx-player-ctrl-subtitle",
    ".bilibili-player-video-subtitle",
    ".bpx-player-ctrl-btn[aria-label*='字幕']",
    ".bpx-player-ctrl-btn[title*='字幕']",
    "[class*='subtitle']",
  ];
  for (const selector of selectors) {
    const el = document.querySelector(selector);
    if (!el) continue;
    try {
      el.click();
      setTimeout(() => el.click(), 300);
      return true;
    } catch (_error) {
      return false;
    }
  }
  return false;
}

function isNoSubtitleError(message = "") {
  // 通用的"无字幕"错误识别，用于单视频和批量抓取
  const m = String(message || "").toLowerCase();
  return m.includes("未找到可读取字幕") || m.includes("没有可读取字幕") || m.includes("后台字幕列表没有可下载地址") || m.includes("暂无可读取字幕") || m.includes("no subtitle") || m.includes("暂时没有可用字幕");
}

function sameBvid(payloadBvid) {
  return payloadBvid && payloadBvid === getBvid();
}

async function waitForSubtitleCapture(timeoutMs = 5000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (capturedSubtitle?.body?.length) return true;
    await delay(250);
  }
  return false;
}

window.addEventListener("message", async (event) => {
  const data = event.data;
  if (data?.source !== "BLIH_PAGE") return;
  if (data.type === "CONCLUSION" || data.type === "CONCLUSION_ERROR") {
    const pending = pendingConclusionRequests.get(data.requestId);
    if (!pending) return;
    pendingConclusionRequests.delete(data.requestId);
    if (data.type === "CONCLUSION") {
      pending.resolve(data.payload);
    } else {
      pending.reject(new Error(data.payload?.error || "页面内读取B站官方摘要失败"));
    }
    return;
  }
  if (data.type === "CREATOR_VIDEOS" || data.type === "CREATOR_VIDEOS_ERROR") {
    const pending = pendingConclusionRequests.get(data.requestId);
    if (!pending) return;
    pendingConclusionRequests.delete(data.requestId);
    if (data.type === "CREATOR_VIDEOS") pending.resolve(data.payload);
    else pending.reject(new Error(data.payload?.error || "读取UP主视频列表失败"));
    return;
  }
  if (data.type === "HOOK_READY") {
    hookReady = true;
    lastHookSignalAt = Date.now();
  }
  if (data.type === "CONCLUSION_CANDIDATE" && sameBvid(data.payload?.bvid)) {
    hookReady = true;
    lastHookSignalAt = Date.now();
    rememberConclusionCandidate(data.payload);
  }
  if (data.type === "SUBTITLE" && sameBvid(data.payload?.bvid)) {
    hookReady = true;
    lastHookSignalAt = Date.now();
    capturedSubtitle = {
      url: data.payload.url,
      body: data.payload.body,
      captured_at: Date.now(),
      source: "page-captured",
    };
    updatePanelBodyCollapse();
  }
  if (data.type === "PLAYER" && sameBvid(data.payload?.bvid)) {
    hookReady = true;
    lastHookSignalAt = Date.now();
    capturedPlayer = {
      bvid: data.payload.bvid,
      cid: data.payload.cid || (() => { try { return new URL(data.payload.url).searchParams.get("cid"); } catch { return null; } })(),
      url: data.payload.url,
      subtitles: data.payload.subtitles,
      captured_at: Date.now(),
    };
    syncPlayerSubtitleFact();
    updateCollectionButton();
    updatePanelBodyCollapse();
  }
  if (data.type === "STATE" && sameBvid(data.payload?.bvid)) {
    hookReady = true;
    lastHookSignalAt = Date.now();
    const video = data.payload.initialState?.videoData;
    if (video?.bvid === getBvid() && Array.isArray(video.pages) && video.pages.length) {
      _partsCache = { bvid: video.bvid, data: video, pages: video.pages };
      partsCount = video.pages.length;
      syncPlayerSubtitleFact();
      updateCollectionButton();
    }
    if (!capturedSubtitle?.body?.length) {
      const candidates = collectSubtitleCandidates(data.payload || {});
      const candidate = chooseSubtitleCandidate(candidates);
      await loadSubtitleFromCandidate(candidate);
    }
  }
});

async function getStoredModelState() {
  const stored = await chrome.storage.local.get({
    serverToken: "",
    serverTokenExpiresAt: 0,
    serverTokenNeverExpires: false,
    serverTokenTtlMode: "",
    serverAuthorizationKind: "",
  });
  if (stored.serverToken && !activeConnection(stored)) {
    await chrome.runtime.sendMessage({ type: "SERVER_AUTH_STATE" });
    stored.serverToken = "";
  }
  // 不读取旧密码，只在升级后主动删除其遗留值。
  await chrome.storage.local.remove("serverPassword");
  return stored;
}

function hasServerLogin(stored) {
  return activeConnection(stored);
}

let publicAccountsEnabled = null;
const CLOSED_ACCOUNT_HINT = "目前尚未开放账号功能，但不注册账号也可以把您想要的分析上传到服务器";
async function refreshPanelAuthState() {
  const authText = panel?.querySelector("#blih-auth-state");
  const loginBtn = panel?.querySelector("#blih-login");
  if (!authText || !loginBtn) return;
  const identityEpoch = readerIdentityEpoch;
  const [stored, response] = await Promise.all([getStoredModelState(), chrome.runtime.sendMessage({ type: "PUBLIC_STATUS" }).catch(() => null)]);
  if (identityEpoch !== readerIdentityEpoch) return;
  publicAccountsEnabled = response?.ok && typeof response.data?.public_accounts_enabled === "boolean" ? response.data.public_accounts_enabled : null;
  loginBtn.disabled = !hasServerLogin(stored) && publicAccountsEnabled !== true;
  authText.hidden = !hasServerLogin(stored);
  const region = panel.querySelector(".blih-connection-region");
  region.dataset.closed = String(publicAccountsEnabled === false);
  region.title = publicAccountsEnabled === false ? CLOSED_ACCOUNT_HINT : publicAccountsEnabled === null ? "暂未取得账号开放状态，请稍后重试" : "";
  if (identityEpoch !== readerIdentityEpoch) return;
  if (hasServerLogin(stored)) {
    authText.textContent = connectionLabel(stored);
    authText.title = authText.textContent;
    loginBtn.textContent = "断开连接";
  } else {
    authText.textContent = "未连接";
    loginBtn.textContent = "一键前往网站连接（支持 30 天 / 长期有效）";
  }
  renderContextBar();
}

async function openOptionsPage() {
  try {
    const response = await chrome.runtime.sendMessage({ type: "OPEN_OPTIONS_PAGE" });
    if (!response?.ok) throw new Error("无法打开设置页");
    return true;
  } catch (_error) {
    setReadingState("暂时无法打开插件设置。请点击浏览器工具栏的插件图标，调整默认展开或收起。", "error");
    return false;
  }
}

// 13D：默认模式只作用于新建面板，页面内手动收起/展开仍然优先。
function applyDefaultPanelMode(targetPanel) {
  if (!targetPanel) return;
  const apply = (items = {}) => {
    if (targetPanel !== panel || !targetPanel.isConnected || targetPanel.dataset.userToggled === "true") return;
    const mode = items[PANEL_DEFAULT_MODE_KEY] === "collapsed" ? "collapsed" : DEFAULT_PANEL_MODE;
    targetPanel.classList.toggle("collapsed", mode === "collapsed");
    if (targetPanel === panel) motionPanelVisibilityChanged();
    const toggleBtn = targetPanel.querySelector("#blih-toggle");
    if (toggleBtn) toggleBtn.textContent = mode === "collapsed" ? "展开" : "收起";
  };

  // 捕获阶段记录用户在读取完成前的手动操作，避免异步读取覆盖当前面板状态。
  targetPanel.addEventListener("click", (event) => {
    const clickedToggle = event.target.closest("#blih-toggle");
    const clickedCollapsedTitle = event.target.closest(".blih-title") && targetPanel.classList.contains("collapsed");
    if (clickedToggle || clickedCollapsedTitle) targetPanel.dataset.userToggled = "true";
  }, true);

  try {
    chrome.storage.local.get({ [PANEL_DEFAULT_MODE_KEY]: DEFAULT_PANEL_MODE }, (items) => {
      if (chrome.runtime.lastError) {
        apply();
        return;
      }
      apply(items);
    });
  } catch (_error) {
    apply();
  }
}

function downloadTextFile(filename, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url; link.download = filename; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// 阅读UI只消费已有产物；生成、账号与上传动作继续沿原流程。
function readerMarkdown(value) {
  return globalThis.BlihReading?.renderMarkdown(String(value || "")) || renderMarkdownHtml(String(value || ""));
}

// 这里只解释已有只读状态，不代替网页/服务端最终资格，也不触发模型。
function missingReadingGuide(project, kind, logged) {
  const label = kind === "model" ? "全文梳理" : "站内专题解读";
  const other = kind === "model" ? "专题解读" : "全文梳理";
  const otherExists = kind === "model" ? Boolean(project?.analyses?.length || project?.analysis) : Boolean(project?.formal_summary?.content_markdown || project?.formal_summary?.content_json);
  if (project?.creator_blocked) return { state: "blocked", text: CREATOR_BLOCKED_MESSAGE, actions: [] };
  if (!project?.video) return { state: "unavailable", text: `尚未收录或当前身份不可见，暂时无法确认${label}状态。若尚未收录，可先收录当前B站资料；收录不会自动分析。若已有收录，请登录或到网页核对。`, actions: ["collect", ...(logged ? [] : ["login"]), "inspect"] };
  if (isNonKnowledgeProject(project)) return { state: "restricted", text: `这条视频当前为非知识类，不提供${label}分析。`, actions: ["inspect"] };
  if (project.merge_guidance?.merge_required) return { state: "merge", text: "当前是待合并/转正的分P资料，不可直接分析。请到网页由导入者或管理员确认合并方式。", actions: ["inspect"] };
  if (!project.transcript?.content_text?.trim()) return { state: "missing-material", text: `已收录视频信息，但当前没有可用于分析的字幕。尚无${label}；请先核对或补齐资料，不能仅凭视频行已存在就分析。${otherExists ? `已有${other}仍可切换阅读。` : ""}`, actions: ["inspect"] };
  return { state: "pending", text: `资料已收录，${label}待分析。${otherExists ? `已有${other}可切换阅读。` : ""}收录只上传资料，不会自动生成分析。${project.classification?.knowledge_status !== "knowledge" ? "当前知识类资格尚待判定；" : ""}${logged ? "请到网页查看分析条件与现有入口，是否可以执行由网页及服务端判断。" : "登录后可到网页查看分析条件与现有入口；已有公开结果无需登录即可阅读。"}`, actions: [...(logged ? [] : ["login"]), logged ? "analyze" : "inspect"] };
}

async function renderMissingReading(project, kind, renderToken) {
  const bvid = getBvid();
  const stored = await getStoredModelState();
  if (renderToken !== panelRenderToken || activePanelTab !== kind || bvid !== getBvid()) return false;
  const guide = missingReadingGuide(project, kind, hasServerLogin(stored));
  needsAccount = guide.actions.includes("login") && !hasServerLogin(stored);
  renderContextBar();
  const labels = { collect: "查看收录说明", login: "登录后查看分析条件", inspect: "在网页查看资料", analyze: "去网页查看分析入口" };
  setBodyHtml(`<div class="blih-reader-empty" data-collection-state="${guide.state}"><p>${escapeHtml(guide.text)}</p><div class="blih-reader-downloads">${guide.actions.filter(action => action !== "login").map(action => `<button type="button" data-reading-guide="${action}">${labels[action]}</button>`).join("")}</div></div>`, false, renderToken);
  setReadingState(guide.state === "pending" ? `资料已收录 · ${kind === "model" ? "梳理" : "解读"}待分析` : guide.state === "unavailable" ? "尚未收录或当前不可见" : guide.state === "restricted" ? "非知识类，不提供分析" : guide.state === "merge" ? "分P资料待转正，不可分析" : "资料待补齐，尚不可确认分析条件", "empty");
  return true;
}

function renderLogicNotes(guide) {
  const seek = (time, label) => time === null ? escapeHtml(label) :
    `<button class="blih-time" type="button" data-seek="${time}">${escapeHtml(label)}</button>`;
  const structure = guide.structure.map(item => seek(item.time, item.text)).join(" → ");
  const claims = guide.claims.map(item => item.target === null ? escapeHtml(item.text) :
    `<button class="blih-guide-target" type="button" data-board-target="${item.target}">${escapeHtml(item.text)} ↗</button>`).join("<br>");
  const overview = `<details class="blih-guide"><summary>要点速览</summary>
    <b>主题</b><p>${escapeHtml(guide.theme)}</p><b>视频结构</b><p>${structure}</p>
    <b>逻辑来源</b><p>${escapeHtml(guide.logic)}</p><b>核心论点</b><p>${claims}</p></details>`;
  return overview + guide.sections.map((item, i) =>
    `<section class="blih-board" data-board="${i}" tabindex="-1"><h2>${escapeHtml(item.title)}</h2>
    ${readerMarkdown(item.body)}${item.times.length ? "回看 " + item.times.map(t => seek(t, formatSeconds(t))).join(" ") : ""}</section>`
  ).join("");
}

function renderStoredModelSummary(result, renderToken) {
  const summary = result.analysis;
  const content = readerMarkdown(summary.content_markdown || "");
  const guide = globalThis.BlihReading?.readingGuide?.(summary, knownProject?.transcript, Boolean(knownProject?.merge_map?.length));
  const display = guide ? renderLogicNotes(guide) : content;
  const rendered = setBodyHtml(`<div class="blih-reader-document"><div class="blih-reader-article">${display || '<p>暂无可显示正文。</p>'}</div><div class="blih-reader-downloads"><button id="blih-save-model-md" type="button">保存MD</button><button id="blih-save-model-html" type="button">保存HTML</button></div></div>`, false, renderToken);
  if (rendered) {
    const baseName = `${getBvid() || "bili"}_p${getPageNumber()}-全文梳理`;
    panel.querySelector("#blih-save-model-md")?.addEventListener("click", () => downloadTextFile(`${baseName}.md`, summary.content_markdown || "", "text/markdown;charset=utf-8"));
    panel.querySelector("#blih-save-model-html")?.addEventListener("click", () => downloadTextFile(`${baseName}.html`, `<!doctype html><meta charset="utf-8"><title>${escapeHtml(baseName)}</title><main>${content}</main>`, "text/html;charset=utf-8"));
  }
}

async function renderModelSummaryTab(renderToken = panelRenderToken) {
  if (renderToken !== panelRenderToken || activePanelTab !== "model") return;
  try {
    const project = await loadProjectDetailForPanel(getBvid());
    if (renderToken !== panelRenderToken || activePanelTab !== "model") return;
    knownProject = project;
    if (renderRestriction(project, "formal_summary", renderToken)) return;
    const summary = project?.formal_summary;
    if (!String(summary?.content_markdown || "").trim()) {
      await renderMissingReading(project, "model", renderToken);
      return;
    }
    renderStoredModelSummary({ analysis: summary }, renderToken);
    setReadingState("站内全文梳理已加载", "success");
  } catch (error) {
    if (renderToken !== panelRenderToken) return;
    if (error.code === "CREATOR_BLOCKED") {
      setBodyHtml(`<div class="blih-reader-empty">${CREATOR_BLOCKED_MESSAGE}</div>`, false, renderToken);
      setReadingState(CREATOR_BLOCKED_MESSAGE, "empty");
      return;
    }
    const unavailable = error?.status === 404;
    if (unavailable) await renderMissingReading(null, "model", renderToken);
    else {
      setBodyHtml('<div class="blih-reader-empty">暂时无法读取站内内容。请稍后重试，或在网页深读中查看。</div>', true, renderToken);
      setReadingState("站内内容读取失败", "error");
    }
  }
  refreshPanelAuthState().catch(() => {});
}

function isNonKnowledgeProject(project) {
  return project?.classification?.knowledge_status === "non_knowledge" || (project?.video?.sub_category === "非知识类" && project?.video?.sub_category_status === "not_recommended");
}

async function renderAnalysisTab(renderToken = panelRenderToken) {
  const bvid = getBvid();
  try {
    const project = await loadProjectDetailForPanel(bvid);
    if (renderToken !== panelRenderToken || activePanelTab !== "analysis" || bvid !== getBvid()) return;
    knownProject = project;
    if (renderRestriction(project, "analysis", renderToken)) return;
    // 沿用原初始站内默认：服务端数组首项；数组为空时不改取其它来源。
    const official = Array.isArray(project?.analyses) ? project.analyses : project?.analysis ? [project.analysis] : [];
    const analysis = official[0];
    if (!analysis) {
      await renderMissingReading(project, "analysis", renderToken);
      return;
    }
    const html = await globalThis.BlihReading.renderAnalysis(analysis);
    if (renderToken !== panelRenderToken || activePanelTab !== "analysis" || bvid !== getBvid()) return;
    setBodyHtml(`<div class="blih-reader-document">${html}</div>`, false, renderToken);
    setReadingState("站内解读已加载", "success");
  } catch (error) {
    if (renderToken !== panelRenderToken) return;
    if (error.code === "CREATOR_BLOCKED") {
      setBodyHtml(`<div class="blih-reader-empty">${CREATOR_BLOCKED_MESSAGE}</div>`, false, renderToken);
      setReadingState(CREATOR_BLOCKED_MESSAGE, "empty");
      return;
    }
    const unavailable = error?.status === 404;
    if (unavailable) await renderMissingReading(null, "analysis", renderToken);
    else {
      setBodyHtml('<div class="blih-reader-empty">暂时无法读取专题解读。请稍后重试或在网页深读中查看。</div>', true, renderToken);
      setReadingState("专题解读读取失败", "error");
    }
  }
}

async function beginPanelConnection() {
  try {
    const reply = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_BEGIN_WEB_CONNECT" });
    if (!reply?.ok) throw new Error(reply?.error || "无法打开网站");
  } catch (error) { setReadingState(error.message, "error"); }
}

async function openLoginModal() {
  await refreshPanelAuthState();
  if (publicAccountsEnabled !== true) { setReadingState(publicAccountsEnabled === false ? CLOSED_ACCOUNT_HINT : "暂未取得账号开放状态，请稍后再试。", "info"); return; }
  const old = document.querySelector(".blih-login-mask");
  if (old) old.remove();
  const stored = await getStoredModelState();
  const mask = document.createElement("div");
  mask.className = "blih-login-mask";
  mask.innerHTML = `
    <div class="blih-login-dialog">
      <button class="blih-login-close" aria-label="关闭">×</button>
      <h3>连接课代表</h3>
      <p>到<a href="${DEFAULT_SERVER}/me?tab=account#plugin-connection" target="_blank" rel="noopener">网站“我的账户”领取插件连接码</a>，可选择 30 天或长期有效。插件不会读取邮箱密码或刷新令牌。旧版连接需重新连接。</p>
      <label>授权码<input id="blih-authorization-code" type="password" value="" autocomplete="off" /></label>
      <div class="blih-login-error"></div>
      <button id="blih-login-submit" class="primary blih-login-submit-btn">连接</button>
    </div>
  `;
  document.body.appendChild(mask);
  const close = () => mask.remove();
  mask.querySelector(".blih-login-close")?.addEventListener("click", close);
  mask.addEventListener("click", (event) => { if (event.target === mask) close(); });
  // 回车直接提交授权码。
  mask.querySelector("#blih-authorization-code")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") mask.querySelector("#blih-login-submit")?.click();
  });
  mask.querySelector("#blih-login-submit")?.addEventListener("click", async () => {
    const authorizationCode = mask.querySelector("#blih-authorization-code")?.value.trim();
    const errorEl = mask.querySelector(".blih-login-error");
    if (!authorizationCode) {
      errorEl.textContent = "请粘贴网站领取的插件连接码。";
      return;
    }
    try {
      const resp = await chrome.runtime.sendMessage({
        type: "SERVER_AUTH_LOGIN",
        authorizationCode,
      });
      if (!resp?.ok || !resp.data?.token) throw new Error(resp?.error || "登录失败");
      const codeInput = mask.querySelector("#blih-authorization-code");
      if (codeInput) codeInput.value = "";
      close();
      connectionWarning = "";
      await refreshPanelAuthState();
      // storage.onChanged统一使所有页签的旧身份缓存失效并重读。
    } catch (error) {
      errorEl.textContent = error.message || "连接失败";
    }
  });
}

async function logoutServerModel() {
  const response = await chrome.runtime.sendMessage({ type: "SERVER_AUTH_LOGOUT" });
  await refreshPanelAuthState();
  // 断开等待期间若其它页面已连接新身份，不用旧退出回执覆盖新状态。
  if (hasServerLogin(await getStoredModelState())) return;
  const data = response?.data;
  connectionWarning = data?.warning || (!response?.ok ? response?.error || "本机断开状态未确认，请重试。" : "");
  if (!response?.ok || data?.warning) setReadingState(data?.warning || response?.error || "本机断开状态未确认，请重试。", "error");
  else setReadingState(data?.message || "本机已断开。", "success");
}

function createPanel() {
  if (panel) return panel;
  panel = document.createElement("div");
  panel.id = "blih-panel";
  panel.className = "blih-video-panel";
  collectionServerFact = null;
  collectionOfficialFact = null;
  collectionWritePending = null;
  ++readerIdentityEpoch;
  partsCount = 0; mergedUnit = null; noSubtitleFact = null; needsAccount = false;
  activePanelTab = null;
  lastReadingMessage = "正在查找可读内容";
  lastReadingKind = "loading";
  userSelectedPanelTab = false;
  autoTabSettled = false;
  panelTabPriority = null;
  knownProject = null;
  panel.innerHTML = `
    <div class="blih-title">
      <span class="blih-logo">${BLIH_LOGO_SVG}</span><strong class="blih-name">课代表</strong>
      <div class="blih-disclosure"><button id="blih-inline-consent" type="button" aria-label="收录说明：可能公开" aria-describedby="blih-upload-disclosure">?</button><div class="blih-disclosure-popover"><p id="blih-upload-disclosure">查询已有资料会发送当前BV号到配套网站。点击顶部收录或补全按钮表示同意本次将字幕、概要和视频信息（含B站UID/昵称）上传至课代表配套网站，长期保存并可能公开；不自动分析。此主动点击只同意本次当前视频，普通阅读或展开说明不算同意。批量和分P仍保留原当次确认。<a href="${DEFAULT_SERVER}/privacy.html" target="_blank" rel="noopener">隐私说明</a> · <a href="${DEFAULT_SERVER}/support.html" target="_blank" rel="noopener">支持</a></p></div></div>
      <span id="blih-auth-state" class="blih-auth-state" hidden>未连接</span>
      <details class="blih-menu"><summary aria-label="更多设置">更多</summary><div class="blih-menu-popover">
        <button id="blih-theme" type="button">切换到经典粉蓝</button>
        <div class="blih-connection-region" tabindex="0"><button id="blih-login" type="button" disabled>一键前往网站连接（支持 30 天 / 长期有效）</button><details><summary>手动粘贴连接码（兜底）</summary><button id="blih-manual">输入连接码</button></details><span class="blih-connection-tip">${CLOSED_ACCOUNT_HINT}</span></div>
        <button id="blih-panel-height" type="button">插件高度</button><button id="blih-default-mode" type="button">默认展开 / 收起</button>
        <button id="blih-help" type="button">使用帮助</button><button id="blih-contact" type="button">联系作者</button>
        <span class="blih-menu-version">版本 ${escapeHtml(chrome.runtime.getManifest().version)}</span>
      </div></details>
      <button id="blih-toggle" type="button">收起</button><button id="blih-reopen" type="button" aria-label="展开 课代表 面板">${BLIH_LOGO_SVG}<span>展开</span></button>
    </div>
    <div class="blih-video-context"><span id="blih-video-title" class="blih-video-title">正在识别当前视频...</span><span id="blih-video-bvid" class="blih-video-bvid" hidden>未识别到 BV 号</span></div>
    <div class="blih-actions"><button id="blih-save-all" class="primary" aria-describedby="blih-inline-consent blih-upload-disclosure">收录本视频</button><button id="blih-library">在网页深读</button></div>

    <div class="blih-tabs" role="tablist" aria-label="视频阅读入口">
      <button id="blih-main-official" type="button" role="tab" aria-selected="false" aria-controls="blih-content-panel" data-primary="official"><span>段落</span><b class="blih-tab-ready" aria-hidden="true">✓</b></button>
      <button id="blih-main-transcript" type="button" role="tab" aria-selected="false" aria-controls="blih-content-panel" data-primary="transcript"><span>字幕</span><b class="blih-tab-ready" aria-hidden="true">✓</b></button>
      <button id="blih-main-model" type="button" role="tab" aria-selected="false" aria-controls="blih-content-panel" data-primary="model"><span>全文梳理</span><b class="blih-tab-ready" aria-hidden="true">✓</b></button>
      <button id="blih-main-analysis" type="button" role="tab" aria-selected="false" aria-controls="blih-content-panel" data-primary="analysis"><span>专题分析</span><b class="blih-tab-ready" aria-hidden="true">✓</b></button>
      <button id="blih-main-motion" type="button" role="tab" aria-selected="false" aria-controls="blih-content-panel" data-primary="motion"><span>重点动画</span><b class="blih-tab-ready" aria-hidden="true">✓</b></button>
    </div>
    <div id="blih-content-panel" class="blih-body" role="tabpanel" aria-label="视频阅读内容" aria-live="polite"><span class="blih-status">正在查找可读内容…</span></div>
    <div class="blih-context-bar" hidden><button id="blih-parts" type="button" hidden></button><a id="blih-merged" target="_blank" rel="noopener" hidden>查看已合并专题</a><button id="blih-special" type="button" hidden></button><span class="blih-context-hint"></span></div>
    <div class="blih-reader-footer"><details id="blih-reader-directory"><summary>目录</summary><nav aria-label="当前正文目录"></nav></details><div id="blih-reading-state" class="blih-reading-state" data-state="loading" aria-live="polite" title="正在查找可读内容">正在查找可读内容</div><button id="blih-reader-top" type="button">回到顶部</button></div>
  `;
  document.body.appendChild(panel);
  window.postMessage({ source: "BLIH_CONTENT", type: "REQUEST_STATE" }, location.origin);
  refreshPanelVideoIdentity();
  // B 站标题有时比面板晚一点写入，延迟一次刷新避免 SPA 后残留旧标题。
  window.setTimeout(refreshPanelVideoIdentity, 400);
  applyDefaultPanelMode(panel);
  renderReadingNavigation();
  bindPanelBodyResize();
  bindReaderHeaderSizing();
  const toggleBtn = panel.querySelector("#blih-toggle");
  const applyToggle = () => {
    panel.classList.toggle("collapsed");
    motionPanelVisibilityChanged();
    toggleBtn.textContent = panel.classList.contains("collapsed") ? "展开" : "收起";
  };
  toggleBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    applyToggle();
  });
  // 折叠成小钮后，点击标题区（logo）即可重新展开
  panel.querySelector(".blih-title").addEventListener("click", () => {
    if (panel.classList.contains("collapsed")) applyToggle();
  });
  panel.querySelector("#blih-reopen").addEventListener("click", (event) => {
    event.stopPropagation();
    if (panel.classList.contains("collapsed")) applyToggle();
  });
  panel.querySelector("#blih-library").addEventListener("click", openLibrary);
  panel.querySelector("#blih-save-all").addEventListener("click", collectCurrentVideo);
  panel.querySelector(".blih-body").addEventListener("click", (event) => {
    const action = event.target.closest("[data-reading-guide]")?.dataset.readingGuide;
    if (action === "collect") panel.querySelector("#blih-save-all")?.focus({ preventScroll: true });
    else if (action === "login") beginPanelConnection();
    else if (action === "inspect" || action === "analyze") openLibrary();
  });
  panel.querySelector("#blih-manual").addEventListener("click", openLoginModal);
  panel.querySelector("#blih-theme").addEventListener("click", () => chrome.storage.local.set({ panelTheme: panel.dataset.theme === "classic" ? "warm-paper" : "classic" }));
  panel.querySelector("#blih-special").addEventListener("click", event => {
    if (event.currentTarget.dataset.action === "login") beginPanelConnection();
    else chrome.runtime.sendMessage({ type: "OPEN_CONTACT", attach: true });
  });
  panel.querySelector("#blih-parts").addEventListener("click", openPartsModal);
  panel.querySelector("#blih-parts").title = "把这个视频的多个分P 一次性分段下载字幕，之后可在网页库里合并成主题单元";
  panel.querySelector("#blih-panel-height").addEventListener("click", () => {
    panel.querySelector(".blih-menu").open = false;
    openPanelHeightModal();
  });
  panel.querySelector("#blih-login").addEventListener("click", async () => {
    const stored = await getStoredModelState();
    if (hasServerLogin(stored)) await logoutServerModel();
    else beginPanelConnection();
  });
  panel.querySelector("#blih-contact").addEventListener("click", () => { panel.querySelector(".blih-menu").open = false; chrome.runtime.sendMessage({ type: "OPEN_CONTACT" }).catch(() => {}); });
  panel.querySelector(".blih-menu").addEventListener("toggle", () => { if (panel.querySelector(".blih-menu").open) refreshPanelAuthState().catch(() => {}); });
  panel.querySelector("#blih-default-mode").addEventListener("click", () => { panel.querySelector(".blih-menu").open = false; openOptionsPage(); });
  panel.querySelector("#blih-help").addEventListener("click", () => { panel.querySelector(".blih-menu").open = false; chrome.runtime.sendMessage({ type: "OPEN_READING_HELP" }).catch(() => {}); });
  panel.querySelectorAll("[data-primary]").forEach(button => button.addEventListener("click", () => switchPanelTab(button.dataset.primary, { userInitiated: true })));
  panel.querySelector("#blih-reader-top").addEventListener("click", () => panel.querySelector(".blih-body").scrollTo({ top: 0, behavior: "auto" }));
  panel.querySelector("#blih-library").title = "在新标签跳转到当前视频的分析页";
  updateCollectionButton();
  panel.querySelector("#blih-panel-height").title = "调整插件面板高度，实时预览正文可见区域";
  panel.addEventListener("keydown", (event) => {
    const tabs = [...(event.target.closest("[role='tablist']")?.querySelectorAll("[role='tab']") || [])];
    const activeIndex = tabs.indexOf(document.activeElement);
    if ((event.key === "ArrowLeft" || event.key === "ArrowRight") && activeIndex !== -1) {
      event.preventDefault();
      event.stopPropagation();
      const next = (activeIndex + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length;
      tabs[next].focus();
      tabs[next].click();
    }
    if (event.key === "Escape" && !panel.classList.contains("collapsed")) {
      if (document.getElementById("blih-panel-height-overlay")) return;
      event.preventDefault();
      event.stopPropagation();
      applyToggle();
      panel.querySelector("#blih-reopen")?.focus();
    }
  });
  refreshPanelAuthState().catch(() => {});
  panel.querySelector(".blih-body").addEventListener("click", onReadingBodyClick);
  return panel;
}

function bindReaderHeaderSizing() {
  panelHeaderResizeObserver?.disconnect();
  if (typeof ResizeObserver === "undefined" || !panel) return;
  const target = panel;
  panelHeaderResizeObserver = new ResizeObserver(() => {
    if (panel !== target || target.classList.contains("collapsed")) return;
    applyPanelBodyHeight(target.dataset.preferredBodyHeight || DEFAULT_PANEL_BODY_HEIGHT);
  });
  for (const child of target.children) if (!child.classList.contains("blih-body")) panelHeaderResizeObserver.observe(child);
}

function renderReadingNavigation() {
  if (!panel || panel.classList.contains("space-mode")) return;
  panel.querySelectorAll("[data-primary]").forEach(button => { const on = button.dataset.primary === activePanelTab; button.classList.toggle("on", on); button.setAttribute("aria-selected", String(on)); });
  if (activePanelTab) panel.querySelector("#blih-content-panel")?.setAttribute("aria-labelledby", `blih-main-${activePanelTab}`);
}

function refreshReadingDirectory() {
  const nav = panel?.querySelector("#blih-reader-directory nav");
  const body = panel?.querySelector(".blih-body");
  if (!nav || !body) return;
  const headings = [...body.querySelectorAll("h2,h3,h4,.blih-material-chapter > summary")].filter(heading => heading.matches("summary") || !heading.closest("details"));
  nav.replaceChildren();
  for (const [index, heading] of headings.entries()) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = heading.textContent;
    button.addEventListener("click", () => { if (heading.matches("summary")) heading.parentElement.open = true; body.scrollTo({ top: Math.max(0, body.scrollTop + heading.getBoundingClientRect().top - body.getBoundingClientRect().top - 8), behavior: "auto" }); panel.querySelector("#blih-reader-directory").open = false; heading.tabIndex = -1; heading.focus({ preventScroll: true }); });
    nav.appendChild(button);
  }
  if (!headings.length) nav.textContent = "当前正文没有章节标题。";
}

async function switchPanelTab(tab, { userInitiated = false, material } = {}) {
  createPanel();
  destroyMotionEmbed();
  if (userInitiated) userSelectedPanelTab = true;
  activePanelTab = tab;
  needsAccount = false;
  renderContextBar();
  const renderToken = ++panelRenderToken;
  renderReadingNavigation();
  panel.classList.remove("blih-no-body");
  const label = tab === "official" ? "分段概要" : tab === "transcript" ? "字幕" : tab === "model" ? "全文梳理" : tab === "motion" ? "重点动画" : "专题分析";
  setReadingState(`正在加载${label}`, "loading");
  setBody("正在读取...", false, renderToken);
  if (tab === "official") return loadAndRenderOfficialConclusion(false, renderToken, material);
  if (tab === "model") return renderModelSummaryTab(renderToken);
  if (tab === "analysis") return renderAnalysisTab(renderToken);
  if (tab === "motion") return renderMotionTab(renderToken);
  return loadAndRenderTranscript(renderToken, material);
}

function createSpacePanel() {
  if (panel) return panel;
  const creatorName = getSpaceCreatorName() || "当前UP主";
  panel = document.createElement("div");
  panel.id = "blih-panel";
  panel.className = "space-mode";
  panel.innerHTML = `
    <div class="blih-title">
      <span class="blih-logo">${BLIH_LOGO_SVG}</span>
      <span class="blih-name">课代表</span>
      <button id="blih-toggle">收起</button>
    </div>
    <div class="blih-actions two">
      <button id="blih-batch" class="primary">批量抓取该UP主</button>
      <button id="blih-creator-library">查看UP主已分析内容</button>
    </div>
    <div class="blih-local-status">UP主主页：${escapeHtml(creatorName)}</div>
    <div class="blih-body">点「批量抓取该UP主」，拉取这个 UP 主的投稿列表，勾选后批量抓字幕导入。</div>
  `;
  document.body.appendChild(panel);
  applyDefaultPanelMode(panel);
  const toggleBtn = panel.querySelector("#blih-toggle");
  const applyToggle = () => {
    panel.classList.toggle("collapsed");
    toggleBtn.textContent = panel.classList.contains("collapsed") ? "展开" : "收起";
  };
  toggleBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    applyToggle();
  });
  panel.querySelector(".blih-title").addEventListener("click", () => {
    if (panel.classList.contains("collapsed")) applyToggle();
  });
  panel.querySelector("#blih-batch").addEventListener("click", openBatchPanel);
  // M17.5: 点击时现取 UP主名（页面加载瞬间 .nickname 还没渲染，定格值会是整串标题）
  panel.querySelector("#blih-creator-library").addEventListener("click", () => openLibraryForCreator(getSpaceCreatorName() || creatorName, getSpaceMid()));
  return panel;
}

function createCollectionPanel() {
  if (panel) return panel;
  const sid = getCollectionSid();
  panel = document.createElement("div");
  panel.id = "blih-panel";
  panel.className = "space-mode";
  panel.innerHTML = `
    <div class="blih-title">
      <span class="blih-logo">${BLIH_LOGO_SVG}</span>
      <span class="blih-name">课代表</span>
      <button id="blih-toggle">收起</button>
    </div>
    <div class="blih-actions two">
      <button id="blih-batch-series" class="primary">抓取本合集</button>
      <button id="blih-creator-library">查看UP主已分析内容</button>
    </div>
    <div class="blih-local-status">合集页 · sid=${escapeHtml(sid)}</div>
    <div class="blih-body">点「抓取本合集」，拉取合集视频列表，勾选后批量抓字幕导入。</div>
  `;
  document.body.appendChild(panel);
  applyDefaultPanelMode(panel);
  const toggleBtn = panel.querySelector("#blih-toggle");
  const applyToggle = () => {
    panel.classList.toggle("collapsed");
    toggleBtn.textContent = panel.classList.contains("collapsed") ? "展开" : "收起";
  };
  toggleBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    applyToggle();
  });
  panel.querySelector(".blih-title").addEventListener("click", () => {
    if (panel.classList.contains("collapsed")) applyToggle();
  });
  panel.querySelector("#blih-batch-series").addEventListener("click", () => openSeriesPanel());
  panel.querySelector("#blih-creator-library").addEventListener("click", () => {
    const name = getSpaceCreatorName();
    if (name) openLibraryForCreator(name);
  });
  return panel;
}

function createFavoritePanel() {
  if (panel) return panel;
  const fid = getFavoriteFid();
  panel = document.createElement("div");
  panel.id = "blih-panel";
  panel.className = "space-mode";
  panel.innerHTML = `
    <div class="blih-title">
      <span class="blih-logo">${BLIH_LOGO_SVG}</span>
      <span class="blih-name">课代表</span>
      <button id="blih-toggle">收起</button>
    </div>
    <div class="blih-actions two">
      <button id="blih-batch-fav" class="primary">抓取本收藏夹</button>
      <button id="blih-creator-library">查看UP主已分析内容</button>
    </div>
    <div class="blih-local-status">收藏夹页 · fid=${escapeHtml(fid)}</div>
    <div class="blih-body">点「抓取本收藏夹」，拉取收藏夹视频列表，勾选后批量抓字幕导入。</div>
  `;
  document.body.appendChild(panel);
  applyDefaultPanelMode(panel);
  const toggleBtn = panel.querySelector("#blih-toggle");
  const applyToggle = () => {
    panel.classList.toggle("collapsed");
    toggleBtn.textContent = panel.classList.contains("collapsed") ? "展开" : "收起";
  };
  toggleBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    applyToggle();
  });
  panel.querySelector(".blih-title").addEventListener("click", () => {
    if (panel.classList.contains("collapsed")) applyToggle();
  });
  panel.querySelector("#blih-batch-fav").addEventListener("click", () => openFavoritePanel());
  panel.querySelector("#blih-creator-library").addEventListener("click", () => {
    const name = getSpaceCreatorName();
    if (name) openLibraryForCreator(name);
  });
  return panel;
}

/* ===== 批量抓取（M8 · Phase 1：枚举 UP 主视频 + 勾选）===== */
const batchState = { mid: "", page: 1, count: 0, videos: [], selected: new Set(), loading: false, running: false, stop: false, statusMap: {}, delayRange: [1200, 2500], pages: {} };

function formatBatchCreated(sec) {
  if (!sec) return "";
  const d = new Date(Number(sec) * 1000);
  // M17.4: 只显示月-日
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function resetBatchPages() {
  batchState.page = 1;
  batchState.count = 0;
  batchState.videos = [];
  batchState.pages = {};
  batchState._viewPage = 1;
  batchState._pageSize = 30;
  batchState._favHasMore = undefined;
}

function rememberBatchPage(pageNumber, pageSize, videos) {
  const normalized = (videos || []).map((video) => ({
    ...video,
    _pageNumber: pageNumber,
    _pageSize: pageSize,
  }));
  batchState.pages[pageNumber] = normalized;
  batchState.page = Math.max(batchState.page || 1, pageNumber);
  batchState._pageSize = pageSize;
  batchState.videos = Object.keys(batchState.pages)
    .map(Number)
    .sort((a, b) => a - b)
    .flatMap((page) => batchState.pages[page] || []);
}

function getBatchPageVideos(pageNumber = batchState._viewPage || 1) {
  return batchState.pages?.[pageNumber] || [];
}

function isBatchPaidVideo(video) {
  return Boolean(video?.is_paid || video?.pay_label);
}

function getBatchVideoByBvid(bvid) {
  return batchState.videos.find((video) => video.bvid === bvid);
}

async function goBatchPage(pageNumber) {
  const target = Math.max(1, Number(pageNumber) || 1);
  batchState._viewPage = target;
  if (batchState.pages?.[target]) {
    renderBatchTable();
    return;
  }
  const key = batchState._sourceKey || "";
  if (key.startsWith("fav_")) await loadFavoritePage(target);
  else if (key.includes("_series_")) await loadSeriesPage(target);
  else await loadBatchPage(target);
}

async function openBatchPanel() {
  const mid = getSpaceMid();
  if (!mid) {
    setSpaceBody("没能识别这个 UP 主的 mid（请在 UP 主主页 space.bilibili.com/数字 打开）。", true);
    return;
  }
  const key = `creator_${mid}`;
  if (batchState.mid !== mid || batchState._sourceKey !== key) {
    batchState.mid = mid;
    batchState._sourceKey = key;
    resetBatchPages();
    batchState.selected = new Set();
  }
  if (!batchState.videos.length) await loadBatchPage(1);
  else renderBatchTable();
}

// 合集：生成唯一 key（mid+seriesId）
function batchSeriesKey() {
  return `${batchState.mid}_series_${getCollectionSid()}`;
}

// 收藏夹：生成唯一 key  
function batchFavKey() {
  return `fav_${getFavoriteFid()}`;
}

async function openSeriesPanel() {
  const mid = getSpaceMid();
  const seriesId = getCollectionSid();
  if (!mid || !seriesId) {
    setSpaceBody("没能识别合集参数（mid/sid）。", true);
    return;
  }
  const key = batchSeriesKey();
  if (batchState.mid !== mid || batchState._sourceKey !== key) {
    batchState.mid = mid;
    batchState._sourceKey = key;
    resetBatchPages();
    batchState.selected = new Set();
  }
  if (!batchState.videos.length) await loadSeriesPage(1);
  else renderBatchTable();
}

async function openFavoritePanel() {
  const fid = getFavoriteFid();
  if (!fid) {
    setSpaceBody("没能识别收藏夹参数（fid）。", true);
    return;
  }
  const key = batchFavKey();
  if (batchState._sourceKey !== key) {
    batchState.mid = "";
    batchState._sourceKey = key;
    resetBatchPages();
    batchState.selected = new Set();
  }
  if (!batchState.videos.length) await loadFavoritePage(1);
  else renderBatchTable();
}

async function loadSeriesPage(pageNumber) {
  if (batchState.loading) return;
  batchState.loading = true;
  setSpaceBody(`正在读取合集第 ${pageNumber} 页…`);
  try {
    const mid = getSpaceMid();
    const seriesId = getCollectionSid();
    const requestId = `series_${Date.now()}`;
    return new Promise((resolve, reject) => {
      const handler = (event) => {
        const msg = event.data || {};
        if (msg.source !== "BLIH_PAGE" || msg.requestId !== requestId) return;
        window.removeEventListener("message", handler);
        if (msg.type === "SERIES_VIDEOS") {
          const data = msg.payload;
          batchState.count = data.count || batchState.count;
          rememberBatchPage(pageNumber, 30, data.videos || []);
          batchState._viewPage = pageNumber;
          batchState.loading = false;
          renderBatchTable();
          if (pageNumber === 1) batchCheckExistingSilent();
          resolve();
        } else {
          batchState.loading = false;
          setSpaceBody(`读取合集失败：${msg.payload?.error || "未知错误"}`, true);
          reject(new Error(msg.payload?.error));
        }
      };
      window.addEventListener("message", handler);
      window.postMessage({
        source: "BLIH_CONTENT",
        type: "REQUEST_SERIES_VIDEOS",
        requestId,
        mid,
        seriesId,
        pageNumber,
        pageSize: 30,
      }, "*");
      setTimeout(() => {
        window.removeEventListener("message", handler);
        if (batchState.loading) {
          batchState.loading = false;
          setSpaceBody("读取合集超时。", true);
          reject(new Error("timeout"));
        }
      }, 15000);
    });
  } catch (error) {
    batchState.loading = false;
    setSpaceBody(`读取合集失败：${error.message}`, true);
  }
}

async function loadFavoritePage(pageNumber) {
  if (batchState.loading) return;
  batchState.loading = true;
  setSpaceBody(`正在读取收藏夹第 ${pageNumber} 页…`);
  try {
    const mediaId = getFavoriteFid();
    const requestId = `fav_${Date.now()}`;
    return new Promise((resolve, reject) => {
      const handler = (event) => {
        const msg = event.data || {};
        if (msg.source !== "BLIH_PAGE" || msg.requestId !== requestId) return;
        window.removeEventListener("message", handler);
        if (msg.type === "FAVORITE_VIDEOS") {
          const data = msg.payload;
          batchState.count = data.count || batchState.count;
          batchState._favHasMore = data.hasMore;
          rememberBatchPage(pageNumber, 20, data.videos || []);
          batchState._viewPage = pageNumber;
          batchState.loading = false;
          renderBatchTable();
          if (pageNumber === 1) batchCheckExistingSilent();
          resolve();
        } else {
          batchState.loading = false;
          setSpaceBody(`读取收藏夹失败：${msg.payload?.error || "未知错误"}`, true);
          reject(new Error(msg.payload?.error));
        }
      };
      window.addEventListener("message", handler);
      window.postMessage({
        source: "BLIH_CONTENT",
        type: "REQUEST_FAVORITE_VIDEOS",
        requestId,
        mediaId,
        pageNumber,
        pageSize: 20,
      }, "*");
      setTimeout(() => {
        window.removeEventListener("message", handler);
        if (batchState.loading) {
          batchState.loading = false;
          setSpaceBody("读取收藏夹超时。", true);
          reject(new Error("timeout"));
        }
      }, 15000);
    });
  } catch (error) {
    batchState.loading = false;
    setSpaceBody(`读取收藏夹失败：${error.message}`, true);
  }
}

async function loadBatchPage(pageNumber) {
  if (batchState.loading) return;
  batchState.loading = true;
  setSpaceBody(`正在读取第 ${pageNumber} 页视频列表…`);
  try {
    const data = await requestCreatorVideos(batchState.mid, pageNumber, 30);
    batchState.count = data.count || batchState.count;
    rememberBatchPage(pageNumber, 30, data.videos || []);
    batchState._viewPage = pageNumber;
    batchState.loading = false;
    renderBatchTable();
    // 首次加载此 UP 主列表时，自动和本地库对比
    if (pageNumber === 1) batchCheckExistingSilent();
  } catch (error) {
    setSpaceBody(`读取视频列表失败：${error.message}`, true);
  } finally {
    batchState.loading = false;
  }
}

function setSpaceBody(html, isError = false) {
  const body = panel?.querySelector(".blih-body");
  if (!body) return;
  body.className = `blih-body ${isError ? "blih-error" : ""}`;
  body.innerHTML = html;
}

function renderBatchTable() {
  // 保存滚动位置
  var listEl = panel?.querySelector(".blih-batch-list");
  var savedScroll = listEl ? listEl.scrollTop : 0;
  
  const loaded = batchState.videos.length;
  const perPage = batchState._pageSize || 30;
  const loadedPages = Object.keys(batchState.pages || {}).map(Number).filter(Boolean);
  const maxLoadedPage = loadedPages.length ? Math.max(...loadedPages) : 1;
  const totalPages = Math.max(1, Math.ceil((batchState.count || loaded || perPage) / perPage));
  if (!batchState._viewPage) batchState._viewPage = 1;
  const viewVideos = getBatchPageVideos(batchState._viewPage);
  const rows = viewVideos.map((v) => {
    const st = batchState.statusMap[v.bvid] || {};
    const subSt = st.sub || {};
    const conSt = st.conclusion || {};
    const paid = isBatchPaidVideo(v);
    const subText = paid ? "无法" : (subSt.label || "");
    const subClass = paid ? "status-paid" : (subSt.code ? `status-${subSt.code}` : "");
    const conText = paid ? "收费" : (conSt.label || "");
    const conClass = paid ? "status-paid" : (conSt.code ? `status-${conSt.code}` : "");
    return `<label class="blih-batch-row ${paid ? "is-paid" : ""}">
      <input type="checkbox" data-bvid="${escapeHtml(v.bvid)}" ${batchState.selected.has(v.bvid) ? "checked" : ""} ${(batchState.running || paid) ? "disabled" : ""} />
      <span class="blih-batch-title" title="${escapeHtml(v.title)}">${escapeHtml(v.title)}${paid ? '<em class="blih-paid-tag">收费</em>' : ""}</span>
      <span class="blih-batch-meta">${escapeHtml(v.length || "")} · ${formatBatchCreated(v.created)}</span>
      <span class="blih-batch-status ${subClass}" data-status-bvid="${escapeHtml(v.bvid)}" data-target="sub" title="${escapeHtml(subSt.detail || "")}">${escapeHtml(subText)}</span>
      <span class="blih-batch-status ${conClass}" data-status-bvid="${escapeHtml(v.bvid)}" data-target="conclusion" title="${escapeHtml(conSt.detail || "")}">${escapeHtml(conText)}</span>
    </label>`;
  }).join("");

  // 翻页即加载
  const key = batchState._sourceKey || "";
  const isFav = key.startsWith("fav_");
  const canNext = batchState._viewPage < totalPages || (isFav && batchState._favHasMore !== false && batchState._viewPage >= maxLoadedPage);
  const optionPages = Math.max(totalPages, maxLoadedPage, batchState._viewPage + (canNext ? 1 : 0));
  var moreBtns = '<span class="blih-batch-pager">';
  moreBtns += '<button id="blih-batch-prev" class="blih-link" ' + (batchState._viewPage > 1 ? '' : 'disabled') + '>◀</button>';
  if (optionPages > 1) {
    moreBtns += '<select id="blih-batch-goto" class="blih-batch-select">';
    for (let pg = 1; pg <= optionPages; pg++) {
      moreBtns += '<option value="' + pg + '"' + (pg === batchState._viewPage ? ' selected' : '') + '>第' + pg + '页</option>';
    }
    moreBtns += '</select>';
  } else {
    moreBtns += '<span class="blih-batch-meta">第1页</span>';
  }
  moreBtns += '<button id="blih-batch-next" class="blih-link" ' + (canNext ? '' : 'disabled') + '>▶</button>';
  moreBtns += '<span class="blih-batch-meta">（共' + (batchState.count || loaded) + '个，已加载' + loaded + '）</span>';
  moreBtns += '</span>';

  // M17.2: 操作按钮移顶部
  setSpaceBody(`
    <div class="blih-batch-head">
      <span>共 ${batchState.count} 个 · 已加载 ${loaded} · 已选 <b id="blih-batch-count">${batchState.selected.size}</b></span>
      <span class="blih-batch-tools">
        <button id="blih-batch-all" class="blih-link">全选本页</button>
        <button id="blih-batch-none" class="blih-link">清空</button>
        <button id="blih-batch-check" class="blih-link">查重</button>
        <button id="blih-batch-go" class="btn-primary-sm" ${batchState.selected.size ? "" : "disabled"}>批量导入服务器</button>
        <button id="blih-batch-retry-conclusion" class="blih-link" ${batchState.selected.size ? "" : "disabled"} title="补抓B站官方总结">补抓总结</button>
      </span>
    </div>
    <div class="blih-batch-header">
      <span class="blih-batch-h-check"></span>
      <span class="blih-batch-h-title">标题</span>
      <span class="blih-batch-h-meta">时长 · 日期</span>
      <span class="blih-batch-h-status">字幕</span>
      <span class="blih-batch-h-status">总结</span>
    </div>
    <div class="blih-batch-list">${rows || (batchState.loading ? "正在加载本页..." : "（没有公开投稿，或读取失败）")}</div>
    <div class="blih-batch-foot">
      ${moreBtns}
    </div>
  `);
  wireBatchEvents();
  // 恢复滚动位置
  setTimeout(function() {
    var newList = panel?.querySelector(".blih-batch-list");
    if (newList && savedScroll > 0) newList.scrollTop = savedScroll;
  }, 50);
}

function wireBatchEvents() {
  const body = panel?.querySelector(".blih-body");
  if (!body) return;
  body.querySelectorAll("input[type=checkbox][data-bvid]").forEach((cb) => {
    cb.addEventListener("change", () => {
      if (cb.checked) batchState.selected.add(cb.dataset.bvid);
      else batchState.selected.delete(cb.dataset.bvid);
      const cnt = body.querySelector("#blih-batch-count");
      if (cnt) cnt.textContent = String(batchState.selected.size);
      const go = body.querySelector("#blih-batch-go");
      if (go) go.disabled = batchState.selected.size === 0;
    });
  });
  body.querySelector("#blih-batch-check")?.addEventListener("click", () => batchCheckExisting());
  body.querySelector("#blih-batch-all")?.addEventListener("click", () => {
    getBatchPageVideos().forEach((v) => {
      if (!isBatchPaidVideo(v)) batchState.selected.add(v.bvid);
    });
    renderBatchTable();
  });
  body.querySelector("#blih-batch-none")?.addEventListener("click", () => {
    batchState.selected.clear();
    renderBatchTable();
  });
  body.querySelector("#blih-batch-go")?.addEventListener("click", () => runBatchImport());
  body.querySelector("#blih-batch-retry-conclusion")?.addEventListener("click", () => retryConclusions());
  // 翻页按钮
  body.querySelector("#blih-batch-prev")?.addEventListener("click", () => {
    if (batchState._viewPage > 1) goBatchPage(batchState._viewPage - 1);
  });
  body.querySelector("#blih-batch-next")?.addEventListener("click", () => {
    goBatchPage((batchState._viewPage || 1) + 1);
  });
  body.querySelector("#blih-batch-goto")?.addEventListener("change", (e) => {
    goBatchPage(parseInt(e.target.value) || 1);
  });
  if (batchState.running) wireBatchStop();
}

async function getVideoData() {
  const bvid = getBvid();
  if (!bvid) throw new Error("当前页面不是B站BV视频页");
  const page = getPageNumber();
  if (!page) throw new Error("分P编号无效");

  // 已为当前视频成功读取并校验过字幕，直接复用缓存，不再重复抓取、不再重复调用 B 站 API
  if (currentPayload && currentPayload.bvid === bvid && Number(currentPayload.page_number) === page && currentPayload.subtitle_validation) {
    return currentPayload;
  }

  window.postMessage({ source: "BLIH_CONTENT", type: "REQUEST_STATE" }, "*");
  triggerSubtitleLoad();
  await waitForSubtitleCapture(6000);
  if (getBvid() !== bvid || getPageNumber() !== page) throw new Error("视频或分P已切换，请重新读取字幕。");

  if (panel) setReadingState("正在向B站接口读取当前视频资料…", "loading");
  const captured = capturedSubtitle;
  const capturedCid = capturedPlayer?.bvid === bvid ? capturedPlayer.cid : null;
  const trackUrl = normalizeSubtitleUrl(captured?.url).split("?")[0];
  const trackMatched = Boolean(trackUrl && capturedCid && capturedPlayer?.subtitles?.some(
    track => normalizeSubtitleUrl(track.subtitle_url).split("?")[0] === trackUrl
  ));
  const requestVideo = (skipSubtitle) => chrome.runtime.sendMessage({
    type: "LOAD_BILI_VIDEO", bvid, pageNumber: page, skipSubtitle,
  });
  let response = await requestVideo(trackMatched);
  const useCaptured = trackMatched && String(response?.payload?.cid) === String(capturedCid);
  if (trackMatched && !useCaptured && response?.ok) response = await requestVideo(false);
  if (!response?.ok) {
    const message = response?.error || "无法读取视频信息";
    if (isNoSubtitleError(message) && !useCaptured) {
      rememberNoSubtitle(bvid, page);
      throw new Error(
        "这个视频暂无可读取字幕，已停止处理。\n" +
        "已尝试页面捕获与 B站接口，仍未拿到可用字幕。\n" +
        "不会用项目服务器字幕替代本次读取，也不会保存或生成文件。",
        { cause: message }
      );
    } else {
      throw new Error(message);
    }
  } else {
    if (getBvid() !== bvid || getPageNumber() !== page || response.payload?.bvid !== bvid || Number(response.payload?.page_number) !== page) {
      throw new Error("字幕归属与当前视频或分P不一致，请重新读取。");
    }
    currentPayload = { ...response.payload, url: location.href };
  }
  if (useCaptured) {
    currentPayload.subtitle_segments = captured.body;
    currentPayload.subtitle_source = captured.source || "page-captured";
    currentPayload.subtitle_url = captured.url;
  } else if (!currentPayload.subtitle_source?.startsWith("server-")) {
    currentPayload.subtitle_source = currentPayload.subtitle_source || "background-api";
    currentPayload.subtitle_url = response.payload.subtitle_url || "";
    currentPayload.subtitle_meta = response.payload.subtitle_meta || null;
    const trustedBackgroundSource = currentPayload.subtitle_source.startsWith("boc-player-");
    if (!trustedBackgroundSource && !hookReady) {
      throw new Error(
        "页面字幕捕获没有启动，已停止使用后台字幕，避免保存到不属于当前视频的字幕。\n" +
        "请先刷新当前 B 站视频页；如果仍然显示 hook:off，请到 Chrome 扩展管理页重新加载 课代表 插件后再刷新视频页。"
      );
    }
  }
  currentPayload.hook_ready = hookReady;
  currentPayload.hook_last_signal_at = lastHookSignalAt;
  const originalSegments = currentPayload.subtitle_segments || [];
  let originalText = buildSubtitleText(originalSegments);
  let validation = validateSubtitlePayload(currentPayload, originalSegments, originalText);
  if (!validation.ok) {
    throw new Error(formatSubtitleValidationError(currentPayload, validation));
  }
  const compacted = compactSubtitleSegments(currentPayload.subtitle_segments || [], 300000);
  currentPayload.subtitle_text = buildSubtitleText(compacted);
  currentPayload.subtitle_segments = compacted;
  if (validation.warning) {
    currentPayload.subtitle_warning = validation.warning;
  }
  currentPayload.subtitle_validation = validation.code;
  currentPayload.bvid = bvid;
  checkSavedStatus().catch(() => {});
  return currentPayload;
}

function showUploadConsentModal(itemCount, actionName) {
  const message = [
    "发送学习资料前，请先确认",
    `本次操作：${actionName}（最多 ${itemCount} 个视频）。`,
    "发送内容可能包括当前视频页面链接、视频标题、BV号/分P信息、字幕、B站官方段落总结，以及插件可读取到的B站UID和昵称。",
    "资料会发送到 课代表配套网站，长期保留并可能进入公开知识库。署名按账号设置显示，可能是遮罩后的手机号或B站昵称。目前没有自助物理删除功能。",
    `此确认只适用于本次操作。取消不会提交资料。隐私说明：${DEFAULT_SERVER}/privacy.html`,
    `支持页面：${DEFAULT_SERVER}/support.html`,
    "",
    "选择“确定”表示你已了解上述用途并同意本次发送。",
  ].join("\n\n");
  return Promise.resolve(window.confirm(message));
}

async function withUploadConsent(itemCount, actionName, upload, ask = showUploadConsentModal) {
  if (!Number.isInteger(itemCount) || itemCount <= 0 || uploadConsentFlowPending) return false;
  uploadConsentFlowPending = true;
  try {
    const accepted = await ask(itemCount, actionName);
    if (!accepted) return false;
    const consentToken = {};
    activeUploadConsent = consentToken;
    await upload();
    return true;
  } finally {
    activeUploadConsent = null;
    uploadConsentFlowPending = false;
  }
}

function assertUploadWriteConsent(url, method = "GET") {
  const verb = String(method || "GET").toUpperCase();
  if (verb === "GET" || verb === "HEAD" || verb === "OPTIONS") return;
  let pathname = "";
  try { pathname = new URL(url, location.href).pathname; } catch (_error) { return; }
  const protectedPath = /\/api\/videos\/(?:capture|transcript|summary)\/?$/.test(pathname);
  if (protectedPath && !activeUploadConsent) {
    throw new Error("发送学习资料前需要先阅读并确认上传说明。");
  }
}

async function postToServer(path, payload) {
  const serverUrl = await getServerUrl();
  const identity = collectionIdentity();
  try {
    return await requestServerUrl(`${serverUrl}/api${path}`, { method: "POST", body: payload, serverUrl });
  } catch (error) {
    if (error.code === "CREATOR_BLOCKED" && sameCollectionIdentity(identity) && (!payload?.bvid || payload.bvid === identity.bvid)) {
      collectionServerFact = { ...identity, state: "blocked", project: null, message: CREATOR_BLOCKED_MESSAGE };
      updateCollectionButton();
    }
    throw error;
  }
}

async function getFromServer(path) {
  const identityEpoch = readerIdentityEpoch;
  const serverUrl = await getServerUrl();
  const result = await requestServerUrl(`${serverUrl}/api${path}`, { serverUrl });
  if (identityEpoch !== readerIdentityEpoch) {
    const error = new Error("插件连接已切换，忽略旧身份返回的资料。");
    error.readingCancelled = true;
    throw error;
  }
  return result;
}

async function requestServerUrl(url, { method = "GET", body = null, serverUrl = "" } = {}) {
  try {
    assertUploadWriteConsent(url, method);
    const response = await chrome.runtime.sendMessage({
      type: "SERVER_FETCH",
      url,
      method,
      body,
    });
    if (!response?.ok) {
      const error = new Error(response?.error || "Background fetch failed");
      error.status = response?.status || 0;
      error.code = response?.code;
      throw error;
    }
    return response.data;
  } catch (error) {
    const base = serverUrl || new URL(url).origin;
    // 插件被重新加载/更新后，旧页面里的脚本会失联，调用后台时抛 "Extension context invalidated"。
    // 这不是服务器或密码问题，给出准确指引，避免误导成"连不上服务器/密码错误"。
    if (/Extension context invalidated|context invalidated/i.test(error.message || "")) {
      throw new Error(
        "插件刚刚更新或被重新加载，当前 B 站页面上的旧脚本已失效。\n" +
        "请刷新本页面后再重试。"
      );
    }
    if (error.status === 405 || /method not allowed/i.test(error.message || "")) {
      throw new Error(
        `服务器接口返回 405 Method Not Allowed：${base}\n` +
        "这通常不是网页打不开，而是公网代理没有把 POST /api/* 正确转发到 FastAPI。\n" +
        "请确认公网服务允许 GET / POST / OPTIONS，并且 /api/videos/capture 走后端服务。\n" +
        `原始错误：${error.message}`
      );
    }
    if (error.status && error.status >= 400) {
      throw error;
    }
    throw new Error(`无法连接服务器：${base}\n请确认公网服务可访问，或在插件设置中检测服务器状态。\n原始错误：${error.message}`);
  }
}

function collectionIdentity() {
  const bvid = getBvid(), page = getPageNumber();
  const cid = capturedPlayer?.bvid === bvid ? capturedPlayer.cid || null : null;
  return { bvid, page, cid };
}

function sameCollectionIdentity(fact, identity = collectionIdentity()) {
  return Boolean(fact && fact.bvid === identity.bvid && Number(fact.page) === identity.page
    && !(identity.cid && fact.cid && String(identity.cid) !== String(fact.cid)));
}

function collectionState() {
  const fact = collectionServerFact;
  const unavailable = { disabled: true, label: "收录状态待确认", hint: "服务器收录状态待确认", missingSubtitle: false, missingSummary: false };
  if (!sameCollectionIdentity(fact)) return unavailable;
  if (fact.state === "blocked") return { ...unavailable, label: "暂不收录", hint: CREATOR_BLOCKED_MESSAGE };
  if (fact.state === "error") return { ...unavailable, hint: fact.message || unavailable.hint };
  const project = fact.project;
  const identity = collectionIdentity();
  if (fact.state !== "absent" && (!project?.video || project.video.bvid !== identity.bvid || Number(project.video.page_number || 1) !== identity.page || (identity.cid && !project.video.cid))) return unavailable;
  const hasSubtitle = Boolean(storedTranscriptPayload(project?.transcript));
  const quick = project?.quick_summary || project?.paragraph_summary?.overview;
  const hasSummary = Boolean(materialText(quick));
  const hasOutline = Boolean(project?.paragraph_summary?.has_outline);
  const official = sameCollectionIdentity(collectionOfficialFact) ? collectionOfficialFact : null;
  const missingSummary = !hasSummary && official?.available !== false;
  const outlineLabel = project?.paragraph_summary?.outline_source === "project" ? "本站分段概要" : project?.paragraph_summary?.outline_source === "bilibili" ? "B站分段概要" : "分段概要";
  if (hasSubtitle && !missingSummary) return {
    disabled: true, label: "已收录 ✓", hint: hasOutline ? `字幕及${outlineLabel}已收录` : hasSummary ? "字幕及总体摘要已收录，章节待补；保留原件不覆盖" : official?.available === false ? "B站暂无概要，字幕已完成收录" : "字幕已收录，分段待确认",
    missingSubtitle: false, missingSummary: false,
  };
  if (!hasSubtitle && sameCollectionIdentity(noSubtitleFact)) return { ...unavailable, label: "暂无可收录字幕", hint: "当前分P在B站没有可下载字幕。" };
  const label = hasSubtitle || hasSummary || hasOutline ? "补全缺失资料" : partsCount > 1 ? `收录当前 P${identity.page}` : "收录本视频";
  return { disabled: false, label, hint: hasSubtitle ? !official ? "字幕已收录，分段待确认；点击核对可补的B站概要" : hasOutline ? `字幕及${outlineLabel}已收录，仅补B站总体摘要` : "字幕已收录，仅补分段概要" : hasOutline ? `${outlineLabel}已收录，仅补${missingSummary ? "字幕和B站总体摘要" : "字幕"}` : hasSummary ? "总体摘要已收录，仅补字幕；章节待补" : "仅收录当前可获取的字幕和B站概要，不自动分析", missingSubtitle: !hasSubtitle, missingSummary: !hasSummary };
}

function updateCollectionButton() {
  const button = panel?.querySelector("#blih-save-all");
  if (!button) return;
  const state = collectionState();
  button.disabled = Boolean(collectionWritePending) || state.disabled;
  button.textContent = collectionWritePending ? "正在收录…" : state.label;
  button.title = state.hint;
  button.dataset.collectionState = state.disabled ? state.label === "已收录 ✓" ? "saved" : "unknown" : "available";
  renderContextBar();
  setReadingState(lastReadingMessage, lastReadingKind);
}

function rememberOfficialCollection(result, bvid, page) {
  if (!result || result.source?.startsWith("library-") || result.reading_source === "课代表服务器" || bvid !== getBvid() || page !== getPageNumber()) return;
  const expectedCid = collectionIdentity().cid || result.metadata?.pages?.find(item => Number(item.page) === page)?.cid;
  const cid = result.cid || null;
  if ((expectedCid && cid && String(expectedCid) !== String(cid)) || (Number(result.page_number || 1) !== page && !(expectedCid && cid && String(expectedCid) === String(cid)))) return;
  // 失败或没有明确成功码的空结果仍是未知，不能伪称B站没有概要。
  if (!result.has_conclusion && !(result.code === 0 && (result.inner_code == null || result.inner_code === 0))) return;
  collectionOfficialFact = { bvid, page, cid: cid || expectedCid || null, available: Boolean(result.has_conclusion), result };
  updateCollectionButton();
}

async function collectCurrentVideo(event) {
  const button = panel?.querySelector("#blih-save-all");
  const notice = panel?.querySelector("#blih-inline-consent");
  // 只有用户在可见说明旁主动点击此按钮，才是这次单视频同意。阅读/脚本点击不算。
  if (!event?.isTrusted || event.currentTarget !== button || button.disabled || collectionState().disabled || collectionWritePending || panel.classList.contains("collapsed") || !notice?.getClientRects().length || consumedCollectionClicks.has(event)) return false;
  consumedCollectionClicks.add(event);
  const bvid = getBvid();
  const page = getPageNumber();
  const identity = collectionIdentity();
  const plan = collectionState();
  const requestToken = { identity, epoch: readerIdentityEpoch };
  collectionWritePending = requestToken;
  updateCollectionButton();
  try {
    const identityEpoch = requestToken.epoch;
    await saveAllToServer(() => sameCollectionIdentity(identity) && identityEpoch === readerIdentityEpoch, bvid, page, { ...plan, identity, identityEpoch });
    if (collectionWritePending !== requestToken || identityEpoch !== readerIdentityEpoch || !sameCollectionIdentity(identity)) return;
    projectDetailLoader.clear(bvid, page);
    biliConclusionLoader.clear(bvid, page);
    await checkSavedStatus();
  } finally {
    if (collectionWritePending === requestToken) {
      collectionWritePending = null;
      updateCollectionButton();
    }
  }
}

function materialReady(key) {
  return materialReadiness.identity === `${readerIdentityEpoch}:${getBvid()}:${getPageNumber()}` && materialReadiness[key] === true;
}
function rememberReadableMaterial(key, ready) {
  const identity = `${readerIdentityEpoch}:${getBvid()}:${getPageNumber()}`;
  if (materialReadiness.identity !== identity) materialReadiness = { identity };
  materialReadiness[key] = ready;
  setTabReady(key, ready);
}

function hasAnalysisContent(analysis) {
  if (String(analysis?.content_markdown || analysis?.content_text || "").trim()) return true;
  let content = analysis?.content_json;
  if (typeof content === "string") { try { content = JSON.parse(content); } catch { return false; } }
  return Boolean(content && typeof content === "object" && Object.keys(content).length);
}

function setTabReady(key, ready, explanation = "") {
  const tab = panel?.querySelector(`[data-primary="${key}"]`);
  if (!tab) return;
  tab.classList.toggle("is-ready", ready === true);
  tab.title = explanation || (ready === true ? "已有可读内容" : "暂无就绪内容");
  tab.setAttribute("aria-label", `${({official:"段落",transcript:"字幕",model:"全文梳理",analysis:"专题分析",motion:"重点动画"})[key]}：${tab.title}`);
}

async function initializePanelReading() {
  const epoch = readerIdentityEpoch;
  const prefs = await restorePanelBodyHeight();
  if (!prefs || epoch !== readerIdentityEpoch) return;
  panelTabPriority = prefs.priority;
  await checkSavedStatus();
}

async function probeUnknownTab(key, motionStatus, serverNote) {
  const bvid = getBvid(), page = getPageNumber();
  if (key === "motion") return { state: await motionStatus };
  if (key === "official") {
    const material = await readPublicPanelConclusion(bvid, page, readerIdentityEpoch, serverNote);
    if (material.has_conclusion) return { state: "ready", material };
    return { state: confirmedEmptyConclusion(material) ? "empty" : "unknown", material };
  }
  try {
    const material = await readPublicPanelTranscript(bvid, page, serverNote);
    const readable = material?.subtitle_segments?.length || material?.subtitle_text?.trim();
    return { state: readable ? "ready" : "empty", material };
  } catch (error) {
    if (isNoSubtitleError(error.message)) return { state: "empty" };
    throw error;
  }
}

// 只探测排在第一个未决位置的资料。读完再切签，用户不会看到中间空页。
async function chooseDefaultTab(states, motionStatus, current, serverNote) {
  const canChoose = () => current() && panelTabPriority && !userSelectedPanelTab && !autoTabSettled;
  if (!canChoose()) return;
  const materials = {};
  let target = panelTabPriority[0];
  for (const key of panelTabPriority) {
    if (states[key] === "unknown") {
      try {
        const result = await probeUnknownTab(key, motionStatus, serverNote);
        if (!canChoose()) return;
        states[key] = result.state;
        materials[key] = result.material;
        if (result.state === "unknown") {
          showDefaultTabError(key, "当前内容暂时无法确认，请稍后再试");
          return;
        }
        if (key !== "motion") rememberReadableMaterial(key, result.state === "ready");
      } catch (error) {
        if (canChoose() && !error.readingCancelled) showDefaultTabError(key, error.message);
        return;
      }
    }
    if (states[key] === "ready") {
      target = key;
      break;
    }
  }
  autoTabSettled = true;
  // 字幕已明确为空时，复用刚探测过的段落空态，避免再次请求字幕。
  if (target === "transcript" && states.transcript === "empty" && materials.official) target = "official";
  return switchPanelTab(target, { material: materials[target] });
}

function showDefaultTabError(key, message) {
  activePanelTab = key;
  autoTabSettled = true;
  renderReadingNavigation();
  setBody(message, true);
  setReadingState(message, "error");
}

async function checkSavedStatus() {
  const identityEpoch = readerIdentityEpoch;
  const request = ++savedStatusSeq;
  const bvid = getBvid();
  const identity = collectionIdentity();
  const current = () => sameCollectionIdentity(identity) && identityEpoch === readerIdentityEpoch && request === savedStatusSeq;
  if (!bvid) return;
  try {
    const st = await loadProjectDetailForPanel(bvid);
    if (!st || !current()) return;
    knownProject = st;
    collectionServerFact = { ...identity, cid: st.video?.cid || identity.cid, state: "ready", project: st };
    updateCollectionButton();
    if (panelTabPriority && !autoTabSettled) refreshPartsButton(bvid, { allowFetch: false }).catch(() => {});
    const analysis = Array.isArray(st.analyses) ? st.analyses[0] : st.analysis;
    const ready = {
      transcript: materialReady("transcript") || Boolean(storedTranscriptPayload(st.transcript)),
      official: !st.safety_refusals?.paragraph && (materialReady("official") || Boolean(projectQuickToConclusion(st.paragraph_summary, st.quick_summary, bvid)?.has_conclusion)),
      model: !st.safety_refusals?.formal_summary && !isNonKnowledgeProject(st) && Boolean(String(st.formal_summary?.content_markdown || "").trim()),
      analysis: !st.safety_refusals?.analysis && !isNonKnowledgeProject(st) && hasAnalysisContent(analysis),
    };
    for (const [key, value] of Object.entries(ready)) setTabReady(key, value);
    const states = {
      transcript: ready.transcript ? "ready" : "unknown",
      official: ready.official ? "ready" : st.safety_refusals?.paragraph ? "empty" : "unknown",
      model: ready.model ? "ready" : "empty",
      analysis: ready.analysis ? "ready" : "empty",
      motion: "unknown",
    };
    setTabReady("motion", false, "正在核对动画");
    const motionStatus = loadPanelMotions(st).then(items => {
      if (current()) setTabReady("motion", items.length > 0, items.length ? "当前分P有可播动画" : "当前分P暂无可播动画");
      return items.length ? "ready" : "empty";
    }, () => {
      if (current()) setTabReady("motion", false, "动画暂时无法确认，请到网页查看");
      return "unknown";
    });
    await Promise.all([motionStatus, chooseDefaultTab(states, motionStatus, current, "服务器暂无该项资料，仅读当前B站公共资料")]);
  } catch (error) {
    if (!error.readingCancelled && current()) {
      if (error.code === "CREATOR_BLOCKED") {
        collectionServerFact = { ...identity, state: "blocked", project: null, message: CREATOR_BLOCKED_MESSAGE };
        updateCollectionButton();
        for (const key of ["official", "transcript", "model", "analysis", "motion"]) setTabReady(key, false, CREATOR_BLOCKED_MESSAGE);
        if (panelTabPriority && !userSelectedPanelTab && !autoTabSettled) {
          autoTabSettled = true;
          activePanelTab = panelTabPriority[0];
          renderReadingNavigation();
          setBody(CREATOR_BLOCKED_MESSAGE);
        }
        setReadingState(CREATOR_BLOCKED_MESSAGE, "empty");
        return;
      }
      collectionServerFact = { ...identity, state: error?.status === 404 ? "absent" : "error", project: null, message: error.materialMismatch ? "服务器未确认当前分P资料" : "服务器收录状态读取失败" };
      updateCollectionButton();
      const message = error.materialMismatch ? "服务器未返回当前分P资料" : error?.status === 404 ? "尚未收录或当前不可见" : "服务器资料暂时无法读取";
      for (const key of ["official","transcript","model","analysis","motion"]) setTabReady(key, materialReady(key), materialReady(key) ? "当前B站资料已就绪" : message);
      if (error.status === 404 || error.materialMismatch) {
        await chooseDefaultTab({ analysis: "empty", model: "empty", motion: "empty", official: "unknown", transcript: "unknown" }, null, current, message + "，仅读当前B站公共资料");
      } else if (panelTabPriority && !userSelectedPanelTab && !autoTabSettled) {
        showDefaultTabError(panelTabPriority[0], message);
      }
    }
  }
}

let motionRead = null;
let motionEmbed = null;
function destroyMotionEmbed() { motionEmbed?.destroy(); }
function motionPanelVisibilityChanged() {
  destroyMotionEmbed();
  // 显隐只取消动画挂载，不得废弃其它页签仍在进行的读取。
  if (activePanelTab !== 'motion') return;
  ++panelRenderToken;
  if (!panel?.classList.contains('collapsed')) {
    renderMotionTab(panelRenderToken).catch(() => {});
  }
}
async function loadPanelMotions(project) {
  const id = project?.video?.id;
  if (!Number.isSafeInteger(id) || id <= 0 || isNonKnowledgeProject(project)) return [];
  if (motionRead?.project === project && motionRead.epoch === readerIdentityEpoch) return motionRead.promise;
  const entry = { project, epoch: readerIdentityEpoch };
  entry.promise = (async () => {
    const status = project.motion_status;
    if (status?.schema !== "extension-motion-status/v2" || !["ready", "none"].includes(status.availability)
        || !Array.isArray(status.dynamic) || !Array.isArray(status.fixed)) {
      throw new Error("服务器暂未提供可核验的动画状态，请到网页查看");
    }
    return globalThis.BlihReading.playableMotionCards(project, status.dynamic);
  })().catch(error => { if (motionRead === entry) motionRead = null; throw error; });
  motionRead = entry;
  return entry.promise;
}

async function renderMotionTab(renderToken = panelRenderToken) {
  if (panel?.classList.contains("collapsed")) return;
  const bvid = getBvid(), page = getPageNumber(), epoch = readerIdentityEpoch;
  const current = () => !panel?.classList.contains("collapsed") && renderToken === panelRenderToken && activePanelTab === "motion" && bvid === getBvid() && page === getPageNumber() && epoch === readerIdentityEpoch;
  try {
    const project = await loadProjectDetailForPanel(bvid);
    const items = await loadPanelMotions(project);
    const server = await getServerUrl();
    if (!current()) return;
    const url = `${server.replace(/\/$/, "")}/video/${encodeURIComponent(bvid)}?p=${page}&tab=motion`;
    setTabReady("motion", items.length > 0, items.length ? "当前分P有可播动画" : "当前分P暂无可播动画");
    const options = items.map((item, index) => `<button type="button" data-motion-index="${index}" aria-pressed="${index === 0}">${escapeHtml(item.title)}</button>`).join("");
    setBodyHtml(`<div class="blih-motion-reader">${items.length > 1 ? `<div class="blih-motion-options" role="group" aria-label="选择重点动画">${options}</div>` : ''}${items.length ? '<div class="blih-motion-slot"></div>' : '<p class="blih-reader-empty">当前分 P 暂无重点动画</p>'}<a class="blih-motion-link" href="${escapeHtml(url)}" target="_blank" rel="noopener">在网页查看</a></div>`, false, renderToken);
    if (items.length && current()) {
      const slot = panel.querySelector('.blih-motion-slot');
      motionEmbed ||= globalThis.BlihReading.createMotionEmbedController();
      motionEmbed.mount(slot, server, items[0]);
      panel.querySelector('.blih-motion-options')?.addEventListener('click', event => {
        const button = event.target.closest("[data-motion-index]");
        if (!button || !current() || button.getAttribute("aria-pressed") === "true") return;
        for (const item of event.currentTarget.children) item.setAttribute("aria-pressed", String(item === button));
        motionEmbed.mount(slot, server, items[Number(button.dataset.motionIndex)]);
      });
    }
    setReadingState(items.length ? "重点动画已就绪" : "当前分P暂无重点动画", items.length ? "success" : "empty");
  } catch (error) {
    const server = await getServerUrl();
    if (!current()) return;
    setTabReady("motion", false, "动画暂时无法确认");
    if (error.code === "CREATOR_BLOCKED") {
      setBodyHtml(`<div class="blih-reader-empty">${CREATOR_BLOCKED_MESSAGE}</div>`, false, renderToken);
      setReadingState(CREATOR_BLOCKED_MESSAGE, "empty");
      return;
    }
    const message = error.status === 404 ? "当前分P尚未收录或不可见，无法确认动画。" : "动画状态读取失败或校验未通过，请稍后重试或到网页查看。";
    setBodyHtml(`<div class="blih-reader-empty"><p>${message}</p><a class="blih-motion-link" href="${escapeHtml(server.replace(/\/$/, ""))}/video/${encodeURIComponent(bvid)}?p=${page}&tab=motion" target="_blank" rel="noopener">去网页查看重点动画</a></div>`, error.status !== 404, renderToken);
    setReadingState(message, error.status === 404 ? "empty" : "error");
  }
}

function materialText(value) {
  if (!value) return "";
  if (typeof value === "string") return value.trim();
  let parsed = value.content_json;
  if (typeof parsed === "string") { try { parsed = JSON.parse(parsed); } catch { parsed = null; } }
  return String(parsed?.summary || parsed?.raw?.model_result?.summary || value.content_markdown || value.content || value.summary || "").trim();
}

function materialOverview(markdown) {
  // 明确的概要标题取其正文；无结构的原始文本由渲染器兜底。
  const lines = String(markdown || "").split(/\r?\n/);
  const start = lines.findIndex(line => /^#{1,6}\s*(?:概要|摘要|总体摘要|总体概要)\s*$/.test(line.trim()));
  if (start < 0) return /(^|\n)#{1,6}\s/.test(markdown) ? "" : markdown;
  let end = start + 1;
  while (end < lines.length && !/^#{1,6}\s/.test(lines[end])) end++;
  return lines.slice(start + 1, end).join("\n").trim();
}

// 时间只是机械切分点；保留全部原文与重复时间，不推断章节含义。
function splitTimedMaterial(value) {
  const original = String(value ?? "");
  const points = [];
  const pattern = /\d{1,3}:\d{2}(?::\d{2})?/g;
  for (const match of original.matchAll(pattern)) {
    const index = match.index;
    const before = original[index - 1] || "";
    const after = original[index + match[0].length] || "";
    const tokenStart = original.slice(0, index).search(/\S+$/);
    const tokenEnd = original.slice(index).search(/\s/);
    const token = original.slice(tokenStart < 0 ? index : tokenStart, tokenEnd < 0 ? original.length : index + tokenEnd);
    if (/(?:https?:\/\/|www\.)/i.test(token)) continue;
    // URL、词内片段、年份和更长的非法时间不拆成伪时间。
    if (/[A-Za-z0-9_/:.]/.test(before) || /[A-Za-z0-9_]/.test(after) || (after === ":" && /[0-9]/.test(original[index + match[0].length + 1] || ""))) continue;
    const parts = match[0].split(":").map(Number);
    if (parts.at(-1) >= 60 || (parts.length === 3 && parts[1] >= 60)) continue;
    const seconds = parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : parts[0] * 60 + parts[1];
    points.push({ index, label: match[0], seconds });
  }
  return {
    original,
    prefix: points.length ? original.slice(0, points[0].index) : original,
    rows: points.map((point, index) => ({ label: point.label, seconds: point.seconds, text: original.slice(point.index + point.label.length, points[index + 1]?.index ?? original.length) })),
  };
}

function renderTimedMaterial(value) {
  const parsed = splitTimedMaterial(value);
  if (!parsed.rows.length) return "";
  return `${parsed.prefix ? `<p class="blih-material-prefix">${escapeHtml(parsed.prefix)}</p>` : ""}${parsed.rows.map(row => `<p class="blih-material-time-row"><button type="button" class="blih-time" data-seek="${row.seconds}" aria-label="播放 ${escapeHtml(row.label)}">${escapeHtml(row.label)}</button><span>${escapeHtml(row.text)}</span></p>`).join("")}`;
}

function renderMaterialConclusion(conclusion) {
  const paragraph = knownProject?.paragraph_summary;
  const original = materialText(paragraph?.overview) || conclusion.summary || conclusion.content_markdown || "";
  const sections = paragraph?.outline?.length ? paragraph.outline : conclusion.outline || [];
  const summary = paragraph?.outline?.length ? globalThis.BlihReading.desktopParagraphOverview(paragraph, original, materialText(paragraph.outline_summary)) : materialOverview(original);
  const source = value => value === "bilibili" ? "B站" : value === "project" ? "项目生成" : "已保存内容";
  const overviewSource = paragraph?.overview_source || conclusion.summary_source || (conclusion.source?.includes("bilibili") ? "bilibili" : "");
  const outlineSource = paragraph?.outline_source || overviewSource;
  const timestamp = (value, label) => {
    if (value === null || value === undefined || value === "" || !Number.isFinite(Number(value)) || Number(value) < 0) return "";
    return `<button type="button" class="blih-time" data-seek="${Number(value)}" aria-label="播放 ${escapeHtml(label || "")} ${formatSeconds(value)}">${formatSeconds(value)}</button>`;
  };
  const outline = sections.map(section => {
    const parts = Array.isArray(section.part_outline) ? section.part_outline : [];
    const header = `${timestamp(section.timestamp, section.title)}<span>${escapeHtml(section.title || "未命名章节")}</span>`;
    if (!parts.length) return `<h3 class="blih-material-time-row">${header}</h3>`;
    const rows = parts.map(part => `<p class="blih-material-time-row">${timestamp(part.timestamp, part.content)}<span>${escapeHtml(part.content || "")}</span></p>`).join("");
    return `<details class="blih-material-chapter"><summary class="blih-material-time-row blih-material-heading">${header}</summary>${rows}</details>`;
  }).join("");
  const timed = !outline ? renderTimedMaterial(original) : "";
  return `<div class="blih-reader-document">${timed ? `<h2>时间分段</h2><p class="blih-reader-meta">来源：${source(overviewSource)} · 按原文时间分行</p>${timed}` : summary ? `<h2>总体摘要</h2><p class="blih-reader-meta">来源：${source(overviewSource)}</p>${readerMarkdown(summary)}` : ""}${outline ? `<h2>时间章节</h2><p class="blih-reader-meta">来源：${source(outlineSource)}</p><div class="blih-material-outline">${outline}</div>` : ""}${original && !summary && !outline && !timed ? `<details class="blih-original-summary"><summary>查看原始摘要全文 · ${source(overviewSource)}</summary>${readerMarkdown(original)}</details>` : ""}${!summary && !outline && !original ? readerMarkdown(formatOfficialConclusion(conclusion)) : ""}</div>`;
}

async function loadAndRenderOfficialConclusion(force = false, renderToken = panelRenderToken, material) {
  createPanel();
  if (activePanelTab !== "official" || renderToken !== panelRenderToken) return null;
  const bvid = getBvid();
  const page = getPageNumber();
  if (!bvid) {
    setBody("当前页面不是B站BV视频页。", true, renderToken);
    return null;
  }
  setReadingState("正在读取分段概要", "loading");
  setBody("正在读取分段概要...", false, renderToken);
  try {
    const conclusion = material ?? await loadOfficialConclusion(force);
    if (renderToken !== panelRenderToken || activePanelTab !== "official" || (bvid !== getBvid() || page !== getPageNumber())) return null;
    currentOfficialConclusion = conclusion;
    refreshPartsButton(bvid, { allowFetch: conclusion.reading_source !== "课代表服务器" }).catch(() => {});
    if (renderRestriction(knownProject, "paragraph", renderToken)) return;
    rememberReadableMaterial("official", Boolean(conclusion.has_conclusion));
    if (conclusion.has_conclusion) setBodyHtml(renderMaterialConclusion(conclusion), false, renderToken);
    else setBody(formatOfficialConclusion(conclusion), true, renderToken);
    const source = conclusion.reading_source || (conclusion.source?.startsWith("library-") ? "课代表服务器" : "B站公共资料");
    setReadingState(conclusion.has_conclusion ? `${source} · 分段概要已加载${conclusion.server_read_note ? ` · ${conclusion.server_read_note}` : ""}` : `${source} · 暂无可用分段概要${conclusion.server_read_note ? ` · ${conclusion.server_read_note}` : ""}`, conclusion.has_conclusion ? "success" : "empty");
    // 1B：AI 总结失败且有诊断信息时，正文末尾挂一个「诊断详情」按钮 → 弹窗
    if (renderToken === panelRenderToken && activePanelTab === "official" && !conclusion.has_conclusion && lastConclusionDiag) {
      const body = panel.querySelector(".blih-body");
      if (body) body.insertAdjacentHTML("beforeend", '<button class="blih-diag-btn" type="button">诊断详情</button>');
    }
    updatePanelBodyCollapse();
    return conclusion;
  } catch (error) {
    if (renderToken !== panelRenderToken || activePanelTab !== "official" || (bvid !== getBvid() || page !== getPageNumber())) return null;
    if (error.readingCancelled) return null;
    setBody(`分段概要读取失败。\n${error.message}\n\n未自动使用其它来源掩盖服务器错误。`, true, renderToken);
    setReadingState("分段概要读取失败，服务器状态未确认", "error");
    updatePanelBodyCollapse();
    return null;
  }
}

function storedTranscriptPayload(transcript) {
  if (!transcript) return null;
  const text = typeof transcript.content_text === "string" ? transcript.content_text : "";
  let segments = transcript.segments_json;
  try { if (typeof segments === "string") segments = JSON.parse(segments); } catch { segments = null; }
  const rows = Array.isArray(segments) ? segments.map(item => {
    const value = item?.text ?? item?.content;
    if (typeof value !== "string" || !value.trim()) return null;
    const raw = item.start ?? item.from ?? item.timestamp;
    let time = typeof raw === "number" || (typeof raw === "string" && raw.trim()) ? Number(raw) : null;
    if (!Number.isFinite(time) || time < 0) {
      const parsed = typeof raw === "string" && /^\d{1,3}:\d{2}(?::\d{2})?$/.test(raw) ? splitTimedMaterial(raw).rows[0] : null;
      time = parsed?.seconds ?? null;
    }
    return { text: value, start: time };
  }).filter(Boolean) : [];
  if (!text.trim() && !rows.length) return null;
  return { subtitle_text: text, subtitle_segments: rows, reading_source: "课代表服务器", server_transcript: true };
}

async function readBiliTranscriptForPage(bvid, page) {
  // 阅读用独立当前P payload，不走上传捕获的全局缓存/等待/副作用。
  // 同一验证函数保持；不和按BV缓存或页面捕获拼接，避免混入另一P。
  const epoch = readerIdentityEpoch;
  const response = await chrome.runtime.sendMessage({ type: "LOAD_BILI_VIDEO", bvid, pageNumber: page, skipSubtitle: false });
  if (epoch !== readerIdentityEpoch || bvid !== getBvid() || page !== getPageNumber()) {
    throw Object.assign(new Error("视频或身份已切换，忽略旧字幕。"), { readingCancelled: true });
  }
  if (!response?.ok) {
    if (isNoSubtitleError(response?.error)) rememberNoSubtitle(bvid, page);
    throw new Error(response?.error || "当前分P字幕读取失败");
  }
  if (getBvid() === bvid && getPageNumber() === page) { noSubtitleFact = null; updateCollectionButton(); }
  const payload = response.payload || {};
  if (payload.bvid !== bvid || Number(payload.page_number) !== page) throw new Error("B站字幕归属不匹配，未使用其它分P替代。");
  const segments = payload.subtitle_segments || [];
  const text = buildSubtitleText(segments);
  const validation = validateSubtitlePayload(payload, segments, text);
  if (!validation.ok) throw new Error(formatSubtitleValidationError(payload, validation));
  return { ...payload, subtitle_text: text };
}

async function loadReadableTranscript(bvid, page) {
  let note = "";
  try {
    const project = await loadProjectDetailForPanel(bvid);
    knownProject = project;
    const stored = storedTranscriptPayload(project?.transcript);
    if (stored) return stored;
    note = "服务器暂无字幕，仅读当前B站公共资料";
  } catch (error) {
    if (error.readingCancelled || error.code === "CREATOR_BLOCKED") throw error;
    if (error.status !== 404 && !error.materialMismatch) throw error;
    note = error.materialMismatch ? "服务器资料分P不匹配，仅读当前P的B站公共资料" : "服务器尚未收录或当前不可见，仅读当前B站公共资料";
  }
  return readPublicPanelTranscript(bvid, page, note);
}

async function readPublicPanelTranscript(bvid, page, note) {
  if (bvid !== getBvid() || page !== getPageNumber()) return null;
  const payload = await readBiliTranscriptForPage(bvid, page);
  if (payload?.page_number && Number(payload.page_number) !== page) throw new Error("B站返回了其它分P字幕，未作当前P替代。");
  return { ...payload, reading_source: "B站公共资料", server_read_note: note };
}

async function loadAndRenderTranscript(renderToken = panelRenderToken, material) {
  createPanel();
  if (activePanelTab !== "transcript" || renderToken !== panelRenderToken) return null;
  const bvid = getBvid(), page = getPageNumber();
  setReadingState("正在优先读取服务器字幕", "loading");
  setBody("正在读取字幕...", false, renderToken);
  try {
    const payload = material ?? await loadReadableTranscript(bvid, page);
    if (renderToken !== panelRenderToken || activePanelTab !== "transcript" || bvid !== getBvid() || page !== getPageNumber() || !payload) return null;
    const segments = payload.subtitle_segments || [];
    const rows = segments.map(item => {
      const raw = item.start ?? item.from;
      const valid = raw !== null && raw !== undefined && raw !== "" && Number.isFinite(Number(raw)) && Number(raw) >= 0;
      return `<p class="blih-transcript-row">${valid ? `<button type="button" class="blih-time" data-seek="${Number(raw)}">${formatSeconds(raw)}</button>` : '<span aria-label="无可用时间"></span>'}<span>${escapeHtml(item.text || item.content || "")}</span></p>`;
    }).join("");
    const fullText = payload.subtitle_text || "";
    const original = payload.server_transcript && rows && fullText ? `<details class="blih-original-summary"><summary>查看服务器字幕原文</summary><div class="blih-material-prefix">${escapeHtml(fullText)}</div></details>` : "";
    setBodyHtml(`<div class="blih-reader-document">${rows || (fullText ? `<div class="blih-material-prefix">${escapeHtml(fullText)}</div>` : '<p>当前来源暂无可用字幕。</p>')}${original}</div>`, false, renderToken);
    rememberReadableMaterial("transcript", Boolean(segments.length || fullText.trim()));
    const count = segments.length ? `${segments.length}条` : fullText ? `纯文本${fullText.length}字` : "暂无字幕";
    setReadingState(`${payload.reading_source} · ${count}${payload.server_read_note ? ` · ${payload.server_read_note}` : ""}`, segments.length || fullText ? "success" : "empty");
    updatePanelBodyCollapse();
    return payload;
  } catch (error) {
    if (renderToken !== panelRenderToken || activePanelTab !== "transcript" || bvid !== getBvid() || page !== getPageNumber() || error.readingCancelled) return null;
    setBody(error.message, true, renderToken);
    setReadingState("字幕读取失败，未自动掩盖服务器错误", "error");
    updatePanelBodyCollapse();
    return null;
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// 打开分析站：优先直达当前视频的分析概览页，找不到入库记录时回到分析站首页。
// 16C：Vue 前端 history 路由的正式地址是 /video/<bvid>?tab=overview；
// 旧的 /?video_id=... 查询参数前端不再消费（根路径会重定向到 /library）。
async function openLibrary() {
  let serverUrl = DEFAULT_SERVER;
  try {
    serverUrl = await getServerUrl();
  } catch (_error) {
    // 读取失败时退回默认地址
  }
  // 根地址末尾可能带 /（16A HTTPS 域名），统一去掉再拼路径，避免 //video/...
  const base = serverUrl.replace(/\/+$/, "");
  const bvid = getBvid();
  const page = getPageNumber();
  if (!bvid || !Number.isSafeInteger(page) || page < 1) {
    window.open(base, "_blank", "noopener");
    return;
  }
  try {
    // J26：按当前分 P 核对真实入库记录，不能用默认 P1 或合并记录代替。
    const detail = await getFromServer(`/videos/by-bvid/${encodeURIComponent(bvid)}/detail?p=${page}`);
    if (detail?.video?.bvid !== bvid || Number(detail.video.page_number) !== page || getBvid() !== bvid || getPageNumber() !== page) {
      throw new Error("视频或分P来源不一致");
    }
    window.open(`${base}/video/${encodeURIComponent(bvid)}?tab=overview&p=${page}`, "_blank", "noopener");
    return;
  } catch (_error) {
    // 未入库时按普通分析站打开。
  }
  window.open(base, "_blank", "noopener");
}

// 打开该 UP 主的项目主页：/creator/<mid>（后端 _resolve_creator_id 接受 mid 或数字 id）。
// 16C：不再使用根路径旧参数 creator_home_mid/creator_home_name（Vue 前端不消费）。
// mid 不可用时按名字在库里精确查一次拿 key；都拿不到就回分析站首页。
async function openLibraryForCreator(creatorName, mid) {
  let serverUrl = DEFAULT_SERVER;
  try {
    serverUrl = await getServerUrl();
  } catch (_error) {
    // 读取失败时退回默认地址
  }
  const base = serverUrl.replace(/\/+$/, "");
  let key = mid ? String(mid) : "";
  if (!key && creatorName) {
    try {
      const creators = await getFromServer("/creators");
      const list = Array.isArray(creators) ? creators : creators?.items || [];
      const hit = list.find((c) => c && c.name === creatorName);
      if (hit) key = String(hit.mid || hit.id || "");
    } catch (_error) {
      // 查询失败按无 key 处理，回首页
    }
  }
  const url = key ? `${base}/creator/${encodeURIComponent(key)}` : base;
  window.open(url, "_blank", "noopener");
}

async function buildCapturePayload(plan = null) {
  if (!plan) {
    const subtitlePayload = await getVideoData();
    return { ...subtitlePayload, ...await getBiliIdentity() };
  }
  if (!sameCollectionIdentity(plan.identity) || plan.identityEpoch !== readerIdentityEpoch) throw Object.assign(new Error("当前视频已切换，收录已中断。"), { collectionChanged: true });
  const fact = collectionServerFact;
  if (!sameCollectionIdentity(fact) || fact.state === "error") throw new Error("服务器收录状态未确认，请重试。");
  if (!plan.missingSubtitle && plan.missingSummary && !sameCollectionIdentity(collectionOfficialFact)) {
    const { bvid, page } = plan.identity;
    const result = await biliConclusionLoader.get(bvid, page);
    if (plan.identityEpoch !== readerIdentityEpoch || !sameCollectionIdentity(plan.identity)) throw new Error("视频或身份已切换，请重新确认。");
    rememberOfficialCollection(result, bvid, page);
  }
  const official = sameCollectionIdentity(collectionOfficialFact) ? collectionOfficialFact : null;
  const conclusion = plan.missingSummary && official?.available ? official.result : null;
  const subtitlePayload = plan.missingSubtitle ? await getVideoData() : null;
  if (plan.missingSubtitle && !subtitlePayload?.subtitle_segments?.length) throw new Error("当前分P没有可收录的字幕。");
  if (!subtitlePayload && !conclusion?.has_conclusion) throw new Error("当前没有确认可补收录的字幕或B站概要。");
  const video = fact.project?.video;
  const metadata = subtitlePayload?.metadata || {
    bvid: video.bvid, title: video.title, owner: { name: video.creator_name, mid: video.creator_mid },
    cid: video.cid, page_number: video.page_number,
  };
  return { url: location.href, bvid: plan.identity.bvid, page_number: plan.identity.page, metadata,
    subtitle_segments: subtitlePayload?.subtitle_segments || [], subtitle_text: subtitlePayload?.subtitle_text || "",
    official_conclusion: conclusion || {}, ...await getBiliIdentity() };
}

let cachedBiliIdentity = null;
async function getBiliIdentity() {
  if (cachedBiliIdentity) return cachedBiliIdentity;
  const cookieUid = document.cookie.split(";").map((item) => item.trim()).find((item) => item.startsWith("DedeUserID="))?.split("=")[1] || "";
  let biliName = "";
  let biliUid = cookieUid;
  try {
    const response = await chrome.runtime.sendMessage({ type: "FETCH_JSON", url: "https://api.bilibili.com/x/web-interface/nav" });
    if (response?.ok && response.data?.code === 0 && response.data?.data?.isLogin) {
      biliUid = String(response.data.data.mid || biliUid || "");
      biliName = String(response.data.data.uname || "");
    }
  } catch (_error) {}
  cachedBiliIdentity = { bili_uid: biliUid || null, bili_name: biliName || null };
  return cachedBiliIdentity;
}

// M26.2：取当前视频的分P 列表（走后台 FETCH_JSON，不依赖页面 hook）。
const videoPagesLoader = createProjectDetailLoader(fetchVideoPagesUncached);
function fetchVideoPages(bvid) { return videoPagesLoader.get(bvid); }
async function fetchVideoPagesUncached(bvid) {
  const resp = await chrome.runtime.sendMessage({
    type: "FETCH_JSON",
    url: `https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`,
  });
  if (!resp?.ok || resp.data?.code !== 0) {
    throw new Error(resp?.error || resp?.data?.message || "读取视频信息失败");
  }
  return { data: resp.data.data, pages: resp.data.data?.pages || [] };
}

// M26.2：视频页加载后，多分P 才显示「下载全部分P」按钮（带分P数）。
let _partsCache = null;
function syncPlayerSubtitleFact() {
  const page = getPageNumber();
  const row = _partsCache?.bvid === getBvid() && _partsCache.pages.find(item => Number(item.page) === page);
  if (!row || !capturedPlayer?.cid || String(row.cid) !== String(capturedPlayer.cid)) return;
  if (Array.isArray(capturedPlayer.subtitles)) noSubtitleFact = capturedPlayer.subtitles.length ? null : collectionIdentity();
}

function rememberNoSubtitle(bvid, page) {
  if (bvid !== getBvid() || page !== getPageNumber()) return;
  noSubtitleFact = collectionIdentity();
  updateCollectionButton();
}

function renderRestriction(project, stage, token) {
  let reason = "";
  if (project?.safety_refusals?.[stage]) reason = "该环节触发模型安全限制，暂未自动生成。系统已记录，管理员可复核处理。";
  else if (stage !== "paragraph" && isNonKnowledgeProject(project)) reason = "模型初判为非知识类，暂不自动生成梳理与专题，模型判定不代表视频本身无价值。";
  if (!reason) return false;
  setBodyHtml(`<div class="blih-reader-empty">${reason}</div>`, false, token);
  setReadingState(project?.safety_refusals?.[stage] ? "该环节触发模型安全限制" : "模型初判非知识类", "empty");
  renderContextBar();
  return true;
}

function renderContextBar() {
  const bar = panel?.querySelector?.(".blih-context-bar");
  if (!bar) return;
  const blocked = sameCollectionIdentity(collectionServerFact) && collectionServerFact.state === "blocked";
  const refused = Object.values(knownProject?.safety_refusals || {}).some(Boolean);
  const nonKnowledge = isNonKnowledgeProject(knownProject);
  const multi = !blocked && partsCount > 1;
  const login = publicAccountsEnabled === true && needsAccount;
  const special = bar.querySelector("#blih-special");
  special.textContent = refused ? "触发模型安全限制 · 反馈管理员" : nonKnowledge ? "模型初判非知识类 · 留言申诉" : "一键连接课代表账号";
  special.hidden = blocked || !(refused || nonKnowledge || login);
  special.dataset.action = refused || nonKnowledge ? "feedback" : "login";
  const parts = bar.querySelector("#blih-parts");
  parts.hidden = !multi;
  parts.textContent = `批量收录全部分P (共${partsCount}集)`;
  const link = bar.querySelector("#blih-merged");
  link.hidden = !multi || !mergedUnit;
  if (!link.hidden) link.href = DEFAULT_SERVER + "/video/" + encodeURIComponent(mergedUnit);
  bar.querySelector(".blih-context-hint").textContent = blocked ? "该 UP 主已设暂不收录" : multi ? "多 P 可在网页合并成一篇专题" : "";
  bar.hidden = !(blocked || multi || !special.hidden);
}

async function refreshPartsButton(bvid, { allowFetch = true } = {}) {
  const epoch = readerIdentityEpoch;
  const current = () => epoch === readerIdentityEpoch && bvid === getBvid();
  let metadata = knownProject?.video?.metadata_json || {};
  if (typeof metadata === "string") { try { metadata = JSON.parse(metadata); } catch { metadata = {}; } }
  let total = Number(metadata.pages?.length || metadata.total_pages || knownProject?.video?.total_pages || 0);
  let mid = metadata.owner?.mid || (_partsCache?.bvid === bvid && _partsCache.data?.owner?.mid) || currentCreatorMid();
  if (!total && allowFetch) {
    const info = await fetchVideoPages(bvid);
    if (!current()) return;
    _partsCache = { bvid, ...info };
    syncPlayerSubtitleFact();
    total = info.pages.length;
    mid = info.data?.owner?.mid || mid;
  }
  partsCount = total || (_partsCache?.bvid === bvid ? _partsCache.pages.length : 0);
  updateCollectionButton();
  if (partsCount > 1 && mid) {
    const reply = await chrome.runtime.sendMessage({ type: "PUBLIC_MERGED_UNIT", mid, bvid });
    if (!current()) return;
    mergedUnit = reply?.ok ? reply.key : null;
    renderContextBar();
  }
}

// M26.2：弹出分P 勾选清单（默认全选、可取消），确认后逐个分段下载。
async function openPartsModal() {
  const bvid = getBvid();
  if (!bvid) return;
  const identityEpoch = readerIdentityEpoch;
  let info = _partsCache && _partsCache.bvid === bvid ? _partsCache : null;
  if (!info) {
    try { info = await fetchVideoPages(bvid); _partsCache = { bvid, ...info }; }
    catch (e) { alert("读取分P 列表失败：" + e.message); return; }
  }
  const pages = info.pages || [];
  if (pages.length < 2) { alert("这个视频只有一个分P，直接用「保存到服务器」即可。"); return; }

  // M26 #1：先到服务端查各分P 的字幕/段落是否已存(去重 + 双勾)
  let status = {};
  try { status = await getFromServer(`/videos/parts-status?bvid=${encodeURIComponent(bvid)}`); } catch (_e) { status = {}; }

  if (identityEpoch !== readerIdentityEpoch || bvid !== getBvid()) return;
  const old = document.getElementById("blih-parts-overlay");
  if (old) old.remove();
  const overlay = document.createElement("div");
  overlay.id = "blih-parts-overlay";
  overlay.className = "blih-diag-overlay";
  const dot = (ok) => `<span class="blih-pdot ${ok ? "on" : "off"}">${ok ? "✓" : "✗"}</span>`;
  const rows = pages.map((p) => {
    const mm = Math.floor((p.duration || 0) / 60);
    const ss = String((p.duration || 0) % 60).padStart(2, "0");
    const st = status[String(p.page)] || {};
    const both = st.has_transcript && st.has_quick;
    return `<label class="blih-part-item"><input type="checkbox" data-page="${p.page}" ${both ? "" : "checked"}> ` +
      `P${p.page} · ${mm}:${ss} · ${escapeHtml(String(p.part || "").slice(0, 32))}` +
      `<span class="blih-pstat" data-page="${p.page}">段落${dot(st.has_quick)} 字幕${dot(st.has_transcript)}</span></label>`;
  }).join("");
  overlay.innerHTML = `
    <div class="blih-diag-modal blih-parts-modal">
      <div class="blih-diag-modal-head">
        <span>下载分P（共 ${pages.length} 个，默认全选）</span>
        <button class="blih-diag-close" type="button">×</button>
      </div>
      <div class="blih-parts-toolbar">
        <button type="button" data-sel="all">全选</button>
        <button type="button" data-sel="none">全不选</button>
        <span class="blih-parts-hint">取消勾选片头/片尾/广告分P</span>
      </div>
      <div class="blih-parts-list">${rows}</div>
      <div class="blih-parts-foot">
        <div class="blih-parts-progress"></div>
        <button class="blih-parts-start primary" type="button">开始下载</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.querySelector(".blih-diag-close").addEventListener("click", close);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
  overlay.querySelectorAll("button[data-sel]").forEach((b) => b.addEventListener("click", () => {
    const on = b.dataset.sel === "all";
    overlay.querySelectorAll("input[type=checkbox]").forEach((c) => { c.checked = on; });
  }));
  overlay.querySelector(".blih-parts-start").addEventListener("click", async () => {
    const selected = [...overlay.querySelectorAll("input[type=checkbox]:checked")].map((c) => Number(c.dataset.page));
    if (!selected.length) { alert("请至少勾选一个分P。"); return; }
    await downloadSelectedParts(bvid, info, selected, overlay);
  });
}

// M26.2：逐个分P 分段下载——后台 WBI 按 cid 抓字幕（对未播放的分P 也有效），
// 带 page_number 上传到 /videos/capture（已是分P 级存储）。失败的分P 可重试。
async function downloadSelectedParts(bvid, info, pages, overlay) {
  const progressEl = overlay.querySelector(".blih-parts-progress");
  const startBtn = overlay.querySelector(".blih-parts-start");
  startBtn.disabled = true;
  // M26 #1：下载前再查一次服务端状态，已有「字幕+段落」的分P 直接跳过，不重复下载
  let status = {};
  try { status = await getFromServer(`/videos/parts-status?bvid=${encodeURIComponent(bvid)}`); } catch (_e) { status = {}; }
  const pendingPages = pages.filter((pageNumber) => {
    const state = status[String(pageNumber)] || {};
    return !(state.has_transcript && state.has_quick);
  });
  if (!pendingPages.length) {
    progressEl.textContent = "所选分P都已保存，无需再次提交。";
    startBtn.disabled = false;
    return;
  }
  const consented = await withUploadConsent(pendingPages.length, "分P字幕与总结导入", async () => {
  const updateDot = (p, hasQuick, hasTranscript) => {
    const el = overlay.querySelector(`.blih-pstat[data-page="${p}"]`);
    if (el) el.innerHTML = `段落<span class="blih-pdot ${hasQuick ? "on" : "off"}">${hasQuick ? "✓" : "✗"}</span> 字幕<span class="blih-pdot ${hasTranscript ? "on" : "off"}">${hasTranscript ? "✓" : "✗"}</span>`;
  };
  const failed = [];
  let done = 0;
  let skipped = 0;
  const biliIdentity = await getBiliIdentity();
  for (const p of pages) {
    const st = status[String(p)] || {};
    if (st.has_transcript && st.has_quick) {
      skipped += 1; done += 1;
      progressEl.textContent = `P${p} 已存在，跳过（${done}/${pages.length}）…`;
      continue;
    }
    progressEl.textContent = `正在下载 P${p}（${done}/${pages.length} 完成）…`;
    try {
      const resp = await chrome.runtime.sendMessage({ type: "LOAD_BILI_VIDEO", bvid, pageNumber: p, skipSubtitle: false });
      if (!resp?.ok) throw new Error(resp?.error || "抓取失败");
      const payload = resp.payload || {};
      if (payload.bvid !== bvid || Number(payload.page_number) !== p) throw new Error("字幕归属与所选分P不一致");
      const segs = payload.subtitle_segments || [];
      if (!segs.length) throw new Error("该分P 无可用字幕");
      // M26 修复：逐个分P 抓「这一P 自己的」B站段落总结(按 cid)，否则只有 p1 有总结、合并没原料。
      let conclusion = {};
      try {
        const cid = payload.cid || (info.pages.find((x) => x.page === p) || {}).cid;
        if (cid) {
          const cr = await chrome.runtime.sendMessage({ type: "LOAD_BILI_CONCLUSION_CID", bvid, cid });
          if (cr?.ok && cr.payload?.has_conclusion) conclusion = cr.payload;
        }
      } catch (_e) { /* 段落总结抓不到不致命，字幕已足够合并 */ }
      await postToServer("/videos/capture", {
        url: `https://www.bilibili.com/video/${bvid}?p=${p}`,
        bvid,
        page_number: p,
        metadata: { ...(payload.metadata || info.data), total_pages: info.pages.length },
        subtitle_segments: segs,
        subtitle_text: buildSubtitleText(segs),
        official_conclusion: conclusion,
        ...biliIdentity,
      });
      // 更新该分P 的双勾：字幕一定有了；段落看是否抓到了 B站总结
      updateDot(p, Boolean(conclusion && conclusion.has_conclusion), true);
      done += 1;
    } catch (e) {
      failed.push({ page: p, error: e.message });
    }
    await delay(800); // 风控退避：分P 间隔
  }
  const okCount = pages.length - failed.length;
  const skipNote = skipped ? `（其中 ${skipped} 个已存在跳过）` : "";
  if (failed.length) {
    progressEl.innerHTML = `完成 ${okCount}/${pages.length}${skipNote}。失败 ${failed.length} 个：` +
      failed.map((f) => `P${f.page}(${escapeHtml(f.error)})`).join("、") +
      ` <button class="blih-parts-retry" type="button">重试失败项</button>`;
    overlay.querySelector(".blih-parts-retry").addEventListener("click", async () => {
      await downloadSelectedParts(bvid, info, failed.map((f) => f.page), overlay);
    });
  } else {
    progressEl.innerHTML = `✅ 完成 ${okCount}/${pages.length} 个分P${skipNote}。待合并原料，去 UP主主页合并后才进分析列表。 <button class="blih-go-merge" type="button">去合并</button>`;
    progressEl.querySelector(".blih-go-merge")?.addEventListener("click", () => openLibraryForCreator(info.data?.owner?.name || "", info.data?.owner?.mid || ""));
  }
  startBtn.disabled = false;
  });
  if (!consented) {
    startBtn.disabled = false;
    progressEl.textContent = "已取消，没有提交资料。";
  }
}

async function postCollectedVideo(payload, expectedBvid, expectedPage = null, expectedCid = null, expectedIdentityEpoch = null) {
  const serverUrl = await getServerUrl();
  // 抓取资料和读取配置都可能等待；实际写入分发前才核本次视频归属。
  const payloadUrl = payload.url ? new URL(payload.url, location.href) : null;
  const payloadPage = Number(payload.page_number || payloadUrl?.searchParams.get("p") || 1);
  const urlPage = Number(payloadUrl?.searchParams.get("p") || 1);
  const payloadCid = payload.cid || payload.metadata?.cid;
  const currentCid = collectionIdentity().cid;
  if ((expectedIdentityEpoch !== null && expectedIdentityEpoch !== readerIdentityEpoch) || (currentCid && payloadCid && String(currentCid) !== String(payloadCid)) || (expectedCid && ((currentCid && String(currentCid) !== String(expectedCid)) || !payloadCid || String(payloadCid) !== String(expectedCid))) || getBvid() !== expectedBvid || payload.bvid !== expectedBvid || (expectedPage !== null && (getPageNumber() !== expectedPage || payloadPage !== expectedPage || (payloadUrl && urlPage !== expectedPage)))) {
    const error = new Error("视频已切换，请重新确认当前视频的收录。");
    error.collectionChanged = true;
    throw error;
  }
  return requestServerUrl(`${serverUrl}/api/videos/capture`, { method: "POST", body: payload, serverUrl });
}

async function saveAllToServer(ask = showUploadConsentModal, expectedBvid = "", expectedPage = null, plan = null) {
  return withUploadConsent(1, "保存当前视频", async () => {
  try {
    createPanel();
    setReadingState("正在收录当前视频资料", "loading");
    setBody("正在收录当前B站摘要和字幕...\n收录不会自动分析。");
    const payload = await buildCapturePayload(plan);
    const data = expectedBvid ? await postCollectedVideo(payload, expectedBvid, expectedPage, plan?.identity?.cid, plan?.identityEpoch ?? null) : await postToServer("/videos/capture", payload);
    if (plan && (plan.identityEpoch !== readerIdentityEpoch || !sameCollectionIdentity(plan.identity))) return;
    if (expectedBvid && (getBvid() !== expectedBvid || (expectedPage !== null && getPageNumber() !== expectedPage))) {
      return;
    }
    setBody(`资料已收录。\n收录不会自动分析；梳理和解读请分别查看上方状态。\n\nB站AI总结：${data.official_summary_used ? "已保存" : "无"}\n字幕：${data.transcript_count || 0} 条\n${data.merge_required ? "\n这是待合并原料，去 UP主主页合并后才进分析列表。\n" : ""}\n预览：${data.transcript_preview || data.summary || ""}`);
    setReadingState("资料已收录 · 梳理/解读状态独立刷新", "success");
    checkSavedStatus();
  } catch (error) {
    if (plan && (plan.identityEpoch !== readerIdentityEpoch || !sameCollectionIdentity(plan.identity))) return;
    if (expectedBvid && (getBvid() !== expectedBvid || (expectedPage !== null && getPageNumber() !== expectedPage))) return;
    if (error.collectionChanged) {
      setReadingState("本次资料归属不符，收录已中断；请重新确认当前视频", "empty");
      return;
    }
    setBody(error.message, true);
    setReadingState("保存失败，请检查网络或稍后重试", "error");
  }
  }, ask);
}

function boot() {
  if (!isSingleVideoDetailPage()) restorePanelBodyHeight();
  watchUrlChange();
  bootHoverCards();
  if (isSingleVideoDetailPage() && getBvid()) {
    if (currentBvid !== getBvid()) {
      currentPayload = null;
      currentOfficialConclusion = null;
      capturedSubtitle = null;
      capturedPlayer = null;
      capturedConclusionCandidates = [];
      currentBvid = getBvid();
    }
    createPanel();
    initializePanelReading();
  } else if (isSpacePage()) {
    if (isCollectionPage()) createCollectionPanel();
    else if (isFavoritePage()) createFavoritePanel();
    else createSpacePanel();
  }
}

function watchUrlChange() {
  currentBvid = isSingleVideoDetailPage() ? getBvid() : null;
  currentPageNumber = getPageNumber();
  const checkLocation = () => {
    const nextBvid = isSingleVideoDetailPage() ? getBvid() : null;
    const nextPage = getPageNumber();
    if (nextBvid !== currentBvid || (nextBvid && nextPage !== currentPageNumber)) {
      currentBvid = nextBvid;
      currentPageNumber = nextPage;
      destroyMotionEmbed();
      ++readerIdentityEpoch;
      ++panelRenderToken;
      projectDetailLoader.clear();
      capturedConclusionCandidates = [];
      document.getElementById("blih-panel-height-overlay")?.remove();
      document.getElementById("blih-parts-overlay")?.remove();
      currentPayload = null;
      capturedSubtitle = null;
      capturedPlayer = null;
      currentOfficialConclusion = null;
      hookReady = false;
      hideHoverCard();
      if (nextBvid) {
        if (panel) {
          panel.remove();
          panel = null;
        }
        createPanel();
        initializePanelReading();
      } else if (isSpacePage()) {
        if (panel) {
          panel.remove();
          panel = null;
        }
        if (isCollectionPage()) createCollectionPanel();
        else if (isFavoritePage()) createFavoritePanel();
        else createSpacePanel();
      } else if (panel) {
        panel.remove();
        panel = null;
      }
    }
  };
  window.addEventListener("popstate", checkLocation);
  window.navigation?.addEventListener("currententrychange", checkLocation);
  const observer = new MutationObserver(checkLocation);
  observer.observe(document.body, { childList: true, subtree: true });
}



/* ===== M8 Phase 2: 批量抓取+导入核心循环 ===== */

function setBatchStatus(bvid, target, code, label, detail = "") {
  // target: "sub" = 字幕, "conclusion" = AI总结
  if (!batchState.statusMap[bvid]) batchState.statusMap[bvid] = { sub: {}, conclusion: {} };
  batchState.statusMap[bvid][target] = { code, label, detail, time: Date.now() };
  // 实时更新对应的 DOM 元素
  const el = panel?.querySelector(`[data-status-bvid="${CSS.escape(bvid)}"][data-target="${target}"]`);
  if (el) {
    el.className = `blih-batch-status status-${code}`;
    el.textContent = label;
    if (detail) el.title = detail;
    else el.removeAttribute("title");
  }
}

function batchDelay() {
  const [min, max] = batchState.delayRange;
  const ms = min + Math.random() * (max - min);
  return new Promise((resolve) => setTimeout(resolve, Math.floor(ms)));
}

// M13: 批量字幕抓取——后台播放器API失败/校验不过时，兜底到服务器Cookie字幕接口
// （批量跑在 space.bilibili.com，没有播放器可钩，与单视频页保持同样的降级链）
// 成功返回 { payload, validation }；彻底没字幕时抛出带 noSubtitle 标记的错误，风控等错误原样抛出
async function resolveBatchSubtitle(bvid) {
  let payload = null;
  let browserValidation = null;

  // 第一步：浏览器后台纯API（无播放器会话，AI/CC字幕常常拿不到列表）
  try {
    const resp = await chrome.runtime.sendMessage({
      type: "LOAD_BILI_VIDEO",
      bvid,
      pageNumber: 1,
      skipSubtitle: false,
    });
    if (resp?.ok) {
      payload = resp.payload;
    } else {
      const msg = resp?.error || "";
      // 非"无字幕"错误（如风控 429/412）向上抛，交给外层做指数退避
      if (!isNoSubtitleError(msg)) throw new Error(msg || "读取视频信息失败");
    }
  } catch (err) {
    if (!isNoSubtitleError(err.message || "")) throw err;
    // "无字幕"类错误：不抛，继续走服务器兜底
  }

  // 校验后台拿到的字幕；通过就直接用
  if (payload) {
    if (payload.bvid !== bvid || Number(payload.page_number) !== 1) throw new Error("字幕归属与所选视频 P1 不一致");
    const segments = payload.subtitle_segments || [];
    const text = buildSubtitleText(segments);
    const validation = validateSubtitlePayload(payload, segments, text);
    if (validation.ok) return { payload, validation };
    browserValidation = validation;
  }

  // 第二步（C14.4 降级为最低优先级）：服务器兜底——仅在浏览器端 WBI 签名也拿不到时尝试。VPS 无常驻 cookie，大概率也失败。
  let serverPayload;
  try {
    serverPayload = await loadSubtitleFromLocalServer(bvid, 1);
  } catch (serverErr) {
    if (browserValidation?.code === "keyword-mismatch") {
      const err = new Error(`${browserValidation.reason}\n已尝试另一字幕来源复核，但没有拿到可用字幕。`);
      err.subtitleMismatch = true;
      err.code = "keyword-mismatch";
      throw err;
    }
    // 服务器也拿不到（包括 Cookie 失效/视频本身无字幕）→ 视为彻底无字幕，标 ✗ 而非风控退避
    const err = new Error(serverErr.message || "服务器字幕接口未返回可用字幕");
    err.noSubtitle = true;
    throw err;
  }
  if (serverPayload?.bvid !== bvid || Number(serverPayload.page_number) !== 1) throw new Error("服务器字幕归属与所选视频 P1 不一致");
  const serverSegments = serverPayload.subtitle_segments || [];
  const serverText = buildSubtitleText(serverSegments);
  const serverValidation = validateSubtitlePayload(serverPayload, serverSegments, serverText);
  if (!serverValidation.ok) {
    const err = new Error(serverValidation.reason || "服务器字幕校验未通过");
    err.code = serverValidation.code;
    err.subtitleMismatch = serverValidation.code === "keyword-mismatch";
    err.noSubtitle = !err.subtitleMismatch;
    throw err;
  }
  return { payload: serverPayload, validation: serverValidation };
}

async function runBatchImport() {
  if (batchState.running) return;
  const bvids = [...batchState.selected];
  if (!bvids.length) {
    setSpaceBody("没有选中的视频。", true);
    return;
  }

  // M8.6: 只处理未完成项（两列都没 ✓ 的）
  const todoBvids = bvids.filter((bvid) => {
    const video = getBatchVideoByBvid(bvid);
    if (isBatchPaidVideo(video)) {
      setBatchStatus(bvid, "sub", "paid", "无法");
      setBatchStatus(bvid, "conclusion", "paid", "收费");
      return false;
    }
    const st = batchState.statusMap[bvid] || {};
    const subDone = st.sub?.code === "success";
    const conDone = st.conclusion?.code === "success";
    return !(subDone && conDone);
  });
  const skipped = bvids.length - todoBvids.length;
  if (!todoBvids.length) {
    setSpaceBody("所选视频均已完成或不可导入，无需发送资料。");
    return;
  }

  return withUploadConsent(todoBvids.length, "UP主批量导入", async () => {
  batchState.running = true;
  batchState.stop = false;
  if (skipped > 0) {
    // 短暂提示跳过的数量
    setSpaceBody(`已跳过 ${skipped} 个已完成项，正在处理 ${todoBvids.length} 个未完成项…`);
  }

  // 初始化未完成项的双状态为"排队"
  todoBvids.forEach((bvid) => {
    setBatchStatus(bvid, "sub", "queued", "⏳");
    setBatchStatus(bvid, "conclusion", "queued", "⏳");
  });

  // 切换到表格视图，显示进度
  renderBatchTable();
  wireBatchStop();

  const serverUrl = await getServerUrl();
  const total = todoBvids.length;
  let done = 0;
  let subOk = 0;
  let conOk = 0;
  let failCount = 0;  // M8.6: 连续失败计数（用于退避）

  for (const bvid of todoBvids) {
    if (batchState.stop) {
      setBatchStatus(bvid, "sub", "queued", "—");
      setBatchStatus(bvid, "conclusion", "queued", "—");
      break;
    }

    setBatchStatus(bvid, "sub", "fetching", "⏳");
    renderBatchTable();

    let payload = null;
    let conclusion = null;

    // 步骤1: 抓取视频字幕（后台播放器API + 服务器Cookie兜底）
    try {
      const resolved = await resolveBatchSubtitle(bvid);
      payload = resolved.payload;
    } catch (err) {
      // 区分"确实没字幕"和"风控/网络错误"
      if (err.subtitleMismatch || err.code === "keyword-mismatch") {
        setBatchStatus(bvid, "sub", "failed", "错配", err.message || "字幕与视频标题明显不一致");
        setBatchStatus(bvid, "conclusion", "failed", "跳过", "字幕疑似错配，已停止保存和后续处理");
        done++;
        renderBatchTable();
        await batchDelay();
        continue;
      }
      if (err.noSubtitle || isNoSubtitleError(err.message || "")) {
        setBatchStatus(bvid, "sub", "no-sub", "✗");
        setBatchStatus(bvid, "conclusion", "no-sub", "✗");
        await batchDelay();
        done++;
        renderBatchTable();
        continue;
      }
      failCount++;
      setBatchStatus(bvid, "sub", "failed", "✗");
      setBatchStatus(bvid, "conclusion", "failed", "✗");
      done++;
      renderBatchTable();
      // M8.6: 遇风控时指数退避（最多等30秒）
      if (/429|412|rate.?limit|too.?many|访问.*频繁/i.test(err.message || "")) {
        const backoff = Math.min(30000, 3000 * Math.pow(2, failCount));
        setSpaceBody(`触发风控，等待 ${Math.round(backoff/1000)} 秒后继续…`);
        await new Promise(r => setTimeout(r, backoff));
      }
      await batchDelay();
      continue;
    }

    const segments = payload?.subtitle_segments || [];
    const compacted = compactSubtitleSegments(segments, 300000);
    const subtitleText = buildSubtitleText(compacted);
    // 缓存字幕片段供后续导出 SRT/MD

    // UP主批量列表按 P1 收录。概要只从 B 站读取同一 CID。
    setBatchStatus(bvid, "conclusion", "fetching", "⏳");
    renderBatchTable();
    try {
      const response = await chrome.runtime.sendMessage({ type: "LOAD_BILI_CONCLUSION_CID", bvid, cid: payload.cid });
      if (response?.ok && response.payload?.has_conclusion) conclusion = response.payload;
    } catch (_error) {}
    setBatchStatus(bvid, "conclusion", conclusion ? "success" : "failed", conclusion ? "✓" : "✗");

    // 步骤3: 导入到本地服务器
    setBatchStatus(bvid, "sub", "importing", "⏳");
    renderBatchTable();

    const capturePayload = {
      url: `https://www.bilibili.com/video/${bvid}`,
      bvid,
      page_number: 1,
      metadata: payload.metadata || {},
      subtitle_segments: compacted,
      subtitle_text: subtitleText,
      official_conclusion: conclusion || {},
      ...await getBiliIdentity(),
    };

    try {
      await requestServerUrl(`${serverUrl}/api/videos/capture`, {
        method: "POST", body: capturePayload, serverUrl,
      });
      setBatchStatus(bvid, "sub", "success", "✓");
      subOk++;
      if (conclusion && conclusion.has_conclusion) {
        setBatchStatus(bvid, "conclusion", "success", "✓");
        conOk++;
      }
      failCount = 0;  // 成功后重置
    } catch (err) {
      setBatchStatus(bvid, "sub", "failed", "✗");
      failCount++;
    }

    done++;
    renderBatchTable();
    await batchDelay();
  }

  batchState.running = false;

  // M8.6: 统计待补抓数量
  let pendingConclusions = 0;
  bvids.forEach(bvid => {
    if (batchState.statusMap[bvid]?.conclusion?.code === "pending") pendingConclusions++;
  });

  // 在表格顶部显示汇总
  const foot = panel?.querySelector(".blih-batch-foot");
  if (foot) {
    const summary = document.createElement("span");
    summary.className = "blih-batch-meta";
    summary.textContent = `完成: ${done}/${total}  字幕入库 ${subOk}  AI总结 ${conOk}` + (pendingConclusions > 0 ? `  ⚠待补抓 ${pendingConclusions}` : "");
    const oldSummary = foot.querySelector(".blih-batch-summary");
    if (oldSummary) oldSummary.remove();
    summary.className += " blih-batch-summary";
    foot.prepend(summary);

    // 补抓官方总结按钮
    if (pendingConclusions > 0) {
      let retryBtn = foot.querySelector("#blih-batch-retry-conclusion");
      if (!retryBtn) {
        retryBtn = document.createElement("button");
        retryBtn.id = "blih-batch-retry-conclusion";
        retryBtn.textContent = `补抓官方总结（${pendingConclusions}）`;
        retryBtn.className = "blih-secondary";
        retryBtn.onclick = () => retryConclusions(bvids.filter(bvid =>
          batchState.statusMap[bvid]?.conclusion?.code === "pending"
        ));
        foot.appendChild(retryBtn);
      }
    }
  }
  });
}

function wireBatchStop() {
  // 在底部添加停止按钮
  const foot = panel?.querySelector(".blih-batch-foot");
  if (!foot) return;
  let stopBtn = foot.querySelector("#blih-batch-stop");
  if (!stopBtn) {
    stopBtn = document.createElement("button");
    stopBtn.id = "blih-batch-stop";
    stopBtn.textContent = "停止";
    stopBtn.className = "blih-danger";
    foot.appendChild(stopBtn);
  }
  stopBtn.onclick = () => {
    batchState.stop = true;
    stopBtn.textContent = "停止中…";
    stopBtn.disabled = true;
  };
  if (!batchState.running) {
    stopBtn.remove();
  }
}

async function retryConclusions(bvids = [...batchState.selected]) {
  if (batchState.running || !bvids.length) return;

  // 只处理字幕已成功但总结未成功的
  const todoBvids = bvids.filter((bvid) => {
    const st = batchState.statusMap[bvid] || {};
    return st.sub?.code === "success" && st.conclusion?.code !== "success";
  });
  if (!todoBvids.length) {
    setSpaceBody("没有需要补抓总结的视频（选中的视频要么字幕没成功，要么总结已OK）。");
    return;
  }

  return withUploadConsent(todoBvids.length, "补抓官方总结", async () => {
    batchState.running = true;
    batchState.stop = false;
    try {
      setSpaceBody(`正在为 ${todoBvids.length} 个视频补抓 B站官方总结…`);
      const serverUrl = await getServerUrl();
      let done = 0;
      let saved = 0;

      for (const bvid of todoBvids) {
        if (batchState.stop) break;
        setBatchStatus(bvid, "conclusion", "fetching", "⏳");
        renderBatchTable();

        try {
          const resp = await chrome.runtime.sendMessage({ type: "LOAD_BILI_CONCLUSION", bvid, pageNumber: 1 });
          const conclusionPayload = resp?.ok && resp.payload?.has_conclusion ? resp.payload : null;
          if (conclusionPayload) {
            // 把总结追加到服务器
            await requestServerUrl(`${serverUrl}/api/videos/capture`, {
              method: "POST",
              serverUrl,
              body: {
                bvid,
                page_number: 1,
                url: `https://www.bilibili.com/video/${bvid}`,
                metadata: conclusionPayload.metadata || {},
                subtitle_segments: [],
                subtitle_text: "",
                official_conclusion: conclusionPayload,
                ...await getBiliIdentity(),
              },
            });
            saved++;
            setBatchStatus(bvid, "conclusion", "success", "✓");
          } else {
            setBatchStatus(bvid, "conclusion", "failed", "✗");
          }
        } catch (_err) {
          setBatchStatus(bvid, "conclusion", "failed", "✗");
        }

        done++;
        renderBatchTable();
        await batchDelay();
      }

      setSpaceBody(`已处理 ${done}/${todoBvids.length}，成功保存 ${saved} 条`);
      setTimeout(() => renderBatchTable(), 2000);
    } finally {
      batchState.running = false;
    }
  });
}

/* ===== Phase 3: 批量查重 ===== */

async function _checkOneBvid(serverUrl, bvid, page = 1) {
  // 优先用 /status 端点（分别返回字幕和总结状态）
  try {
    const resp = await chrome.runtime.sendMessage({
      type: "SERVER_FETCH",
      url: `${serverUrl}/api/videos/by-bvid/${encodeURIComponent(bvid)}/status?p=${page}`,
      method: "GET",
    });
    if (resp?.ok && resp.data?.bvid === bvid && Number(resp.data.page_number) === page) {
      const d = resp.data;
      return {
        exists: true,
        hasSub: Boolean(d.has_transcript),
        // 「总结」勾 = 服务器已有段落总结(quick)，不分 B站官方/LLM兜底来源。
        // 原来只认 has_conclusion(仅B站官方且带标记)，导致 LLM 兜底总结不显示✓、增量下载误重下。
        hasCon: Boolean(d.has_quick_summary || d.has_conclusion),
      };
    }
  } catch (_e) {}
  // fallback：/status 端点不存在时，用 /by-bvid 但只确认字幕
  try {
    const resp = await chrome.runtime.sendMessage({
      type: "SERVER_FETCH",
      url: `${serverUrl}/api/videos/by-bvid/${encodeURIComponent(bvid)}?p=${page}`,
      method: "GET",
    });
    if (resp?.ok && resp.data?.bvid === bvid && Number(resp.data.page_number) === page) {
      return {
        exists: true,
        hasSub: Boolean(resp.data.has_subtitle),
        hasCon: false, // 无法确认，不盲目标✓
      };
    }
  } catch (_e) {}
  return { exists: false, hasSub: false, hasCon: false };
}

async function batchCheckExisting() {
  const bvids = batchState.videos.map((v) => v.bvid);
  if (!bvids.length) return;

  setSpaceBody("正在检查本地库已有视频…");
  const serverUrl = await getServerUrl();
  let existCount = 0;

  for (const bvid of bvids) {
    const r = await _checkOneBvid(serverUrl, bvid);
    if (r.exists) {
      setBatchStatus(bvid, "sub", r.hasSub ? "success" : "no-sub", r.hasSub ? "✓" : "✗");
      setBatchStatus(bvid, "conclusion", r.hasCon ? "success" : "pending", r.hasCon ? "✓" : "○");
      existCount++;
    }
  }

  renderBatchTable();
  setSpaceBody(`查重完成：${bvids.length} 个视频中 ${existCount} 个已在本地库。`, false);
  setTimeout(() => renderBatchTable(), 1500);
}

async function batchCheckExistingSilent() {
  const bvids = batchState.videos.map((v) => v.bvid);
  if (!bvids.length) return;
  const serverUrl = await getServerUrl();
  for (const bvid of bvids) {
    const r = await _checkOneBvid(serverUrl, bvid);
    if (r.exists) {
      if (r.hasSub) setBatchStatus(bvid, "sub", "success", "✓");
      if (r.hasCon) setBatchStatus(bvid, "conclusion", "success", "✓");
    }
  }
}


function refreshReaderIdentity(changes, area) {
  if (area !== "local" || !(changes.serverToken || changes.serverTokenExpiresAt || changes.serverAuthorizationKind || changes.serverUrl)) return;
  destroyMotionEmbed();
  ++readerIdentityEpoch;
  collectionServerFact = null;
  knownProject = null;
  mergedUnit = null; needsAccount = false;
  updateCollectionButton();
  if (changes.serverToken?.newValue) connectionWarning = "";
  projectDetailLoader.clear();
  biliConclusionLoader.clear();
  videoPagesLoader.clear();
  _partsCache = null;
  motionRead = null;
  for (const key of ["official","transcript","model","analysis","motion"]) setTabReady(key, false, "身份变化，重新核对");
  knownProject = null;
  currentOfficialConclusion = null;
  ++panelRenderToken;
  refreshPanelAuthState().catch(() => {});
  if (panel && !panel.classList.contains("space-mode")) {
    if (activePanelTab) {
      switchPanelTab(activePanelTab).catch(() => {});
      checkSavedStatus().catch(() => {});
    } else initializePanelReading();
  }
}
chrome.storage.onChanged?.addListener((changes, area) => {
  if (area === "local" && changes.serverReconnectRequired?.newValue) {
    connectionWarning = "插件连接已失效，请重新连接。";
    setReadingState(lastReadingMessage, lastReadingKind);
  }
  if (area === "local" && Object.keys(PANEL_SETTINGS).some(key => changes[key])) restorePanelBodyHeight();
  refreshReaderIdentity(changes, area);
});
window.addEventListener("pagehide", destroyMotionEmbed);

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}

window.setInterval?.(() => { if (panel?.isConnected && document.visibilityState === "visible") refreshPanelAuthState().catch(() => {}); }, 60000);
