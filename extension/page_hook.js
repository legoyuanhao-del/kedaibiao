(() => {
  if (window.__BLIH_HOOKED__) return;
  window.__BLIH_HOOKED__ = true;

  function currentBvid() {
    const match = location.href.match(/BV[a-zA-Z0-9]{10}/);
    return match ? match[0] : "";
  }

  function post(type, payload) {
    window.postMessage({ source: "BLIH_PAGE", type, payload }, "*");
  }

  function maybePostSubtitle(url, data) {
    if (!data || !Array.isArray(data.body)) return;
    post("SUBTITLE", {
      bvid: currentBvid(),
      url,
      body: data.body,
    });
  }

  function maybePostPlayer(url, data) {
    const subtitles = data?.data?.subtitle?.subtitles || data?.subtitle?.subtitles;
    if (!Array.isArray(subtitles)) return;
    if (!subtitles.length && (data?.code !== 0 || !/\/x\/player\/(?:wbi\/)?v2(?:\?|$)/.test(url))) return;
    post("PLAYER", {
      bvid: currentBvid(),
      url,
      subtitles,
    });
  }

  function normalizeOutline(outline) {
    return Array.isArray(outline) ? outline : [];
  }

  // 过滤 B站导航菜单等垃圾文本
  function isValidSummary(text) {
    if (!text || !text.trim()) return false;
    var t = text.trim();
    if (t.length < 30) return false;
    var garbageKeywords = ["首页番剧", "热门番剧", "直播游戏中心", "会员购", "漫画赛事",
      "消息回复", "我的消息", "动态收藏", "历史创作中心", "大会员", "下载客户端"];
    var hit = 0;
    for (var i = 0; i < garbageKeywords.length; i++) {
      if (t.indexOf(garbageKeywords[i]) !== -1) hit++;
    }
    if (hit >= 1 && t.length < 200) return false;
    if (hit >= 2) return false;
    if (t.indexOf("首页") === 0 && t.length < 300) return false;
    return true;
  }

  function postConclusionCandidate(url, payload) {
    if (!payload) return;
    let cid = payload.cid;
    try { cid ||= new URL(url, location.href).searchParams.get("cid"); } catch {}
    post("CONCLUSION_CANDIDATE", {
      bvid: currentBvid(),
      url,
      ...payload,
      cid,
    });
  }

  function buildConclusionPayload(raw, source, path) {
    const data = raw?.data && raw.data.model_result ? raw.data : raw;
    const modelResult = data?.model_result || data;
    const summary = String(modelResult?.summary || modelResult?.abstract || "").trim();
    const outline = normalizeOutline(modelResult?.outline || modelResult?.sections || modelResult?.chapter || modelResult?.chapters);
    if (!isValidSummary(summary) && !outline.length) return null;
    return {
      source,
      path,
      code: raw?.code,
      inner_code: data?.code,
      message: raw?.message,
      has_conclusion: true,
      summary,
      outline,
      raw: {
        code: data?.code,
        status: data?.status,
        stid: data?.stid,
        model_result: {
          result_type: modelResult?.result_type,
          summary,
          outline,
        },
      },
    };
  }

  function maybePostConclusion(url, data) {
    // 只拦截真正是 AI 总结的 API 响应，避免把章节列表/视频信息误判为摘要
    var urlStr = String(url || "");
    var isConclusionUrl = urlStr.indexOf("conclusion") !== -1
      || urlStr.indexOf("ai_summary") !== -1
      || urlStr.indexOf("ai-summary") !== -1;
    if (!isConclusionUrl) return;

    const direct = buildConclusionPayload(data, "page-hook-response", "root");
    if (direct) {
      postConclusionCandidate(url, direct);
      return;
    }

    const stack = [{ value: data, path: "root", depth: 0 }];
    const seen = new Set();
    let visited = 0;
    const diagnostic = [];
    while (stack.length && visited < 800) {
      const item = stack.pop();
      const value = item.value;
      if (!value || typeof value !== "object" || seen.has(value)) continue;
      seen.add(value);
      visited += 1;

      const payload = buildConclusionPayload(value, "page-hook-response", item.path);
      if (payload) {
        postConclusionCandidate(url, payload);
        return;
      }

      const keys = Object.keys(value);
      if (diagnostic.length < 8 && keys.some((key) => /summary|outline|conclusion|abstract|chapter|model_result|智能|摘要|总结/i.test(key))) {
        diagnostic.push(`${item.path}: ${keys.slice(0, 8).join(",")}`);
      }
      if (item.depth >= 6) continue;
      for (const key of keys.slice(0, 80)) {
        const child = value[key];
        if (child && typeof child === "object") {
          stack.push({ value: child, path: `${item.path}.${key}`, depth: item.depth + 1 });
        }
      }
    }

    const urlText = String(url || "");
    if (diagnostic.length || /conclusion|summary|outline|ai|智能|摘要|总结/i.test(urlText)) {
      postConclusionCandidate(url, {
        source: "page-hook-diagnostic",
        has_conclusion: false,
        diagnostic,
      });
    }
  }

  async function inspectResponse(url, response) {
    try {
      const cloned = response.clone();
      const contentType = cloned.headers.get("content-type") || "";
      if (!contentType.includes("json") && !String(url).includes("subtitle")) return;
      const data = await cloned.json();
      maybePostSubtitle(String(url), data);
      maybePostPlayer(String(url), data);
      maybePostConclusion(String(url), data);
    } catch (_error) {
      // Ignore non-JSON or consumed responses.
    }
  }

  const nativeFetch = window.fetch;
  window.fetch = async (...args) => {
    const response = await nativeFetch(...args);
    const url = typeof args[0] === "string" ? args[0] : args[0]?.url || response.url;
    inspectResponse(url, response);
    return response;
  };

  const nativeOpen = XMLHttpRequest.prototype.open;
  const nativeSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    this.__blih_url = url;
    return nativeOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function(...args) {
    this.addEventListener("load", () => {
      try {
        const url = String(this.__blih_url || this.responseURL || "");
        const text = typeof this.responseText === "string" ? this.responseText : "";
        if (!text) return;
        const data = JSON.parse(text);
        maybePostSubtitle(url, data);
        maybePostPlayer(url, data);
        maybePostConclusion(url, data);
      } catch (_error) {
        // Ignore non-JSON responses.
      }
    });
    return nativeSend.apply(this, args);
  };

  function postPageState() {
    try {
      post("STATE", {
        bvid: currentBvid(),
        initialState: window.__INITIAL_STATE__ || null,
        playinfo: window.__playinfo__ || null,
      });
    } catch (_error) {
      post("STATE", { bvid: currentBvid() });
    }
  }

  window.addEventListener("message", (event) => {
    if (event.data?.source === "BLIH_CONTENT" && event.data?.type === "REQUEST_STATE") {
      postPageState();
    }
  });

  postPageState();
  post("HOOK_READY", { bvid: currentBvid(), href: location.href });
})();
