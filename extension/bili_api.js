(() => {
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

  async function fetchJson(url) {
    const response = await fetch(url, { credentials: "include", mode: "cors", cache: "no-store" });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    return response.json();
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
    const innerOk = data.code === undefined || data.code === 0;
    const resultTypeOk = modelResult.result_type === undefined || modelResult.result_type !== 0;
    return {
      bvid,
      cid,
      metadata,
      source,
      code: raw.code,
      inner_code: data.code,
      message: raw.message,
      has_conclusion: raw.code === 0 && innerOk && resultTypeOk && Boolean(summary || outline.length),
      summary,
      outline,
      raw: data,
      judge,
      attempts,
    };
  }

  function candidateCids(metadata, preferredPageNumber) {
    const pages = Array.isArray(metadata.pages) ? metadata.pages : [];
    const page = Number(preferredPageNumber ?? 1);
    if (!Number.isSafeInteger(page) || page < 1) return [];
    const selected = pages.find(item => Number(item.page) === page);
    const cid = selected?.cid || (!pages.length && Number(metadata.videos || 0) <= 1 && page === 1 ? metadata.cid : null);
    return cid ? [Number(cid)] : [];
  }

  async function fetchVideoConclusionByBvid(bvid, options = {}) {
    const view = await fetchJson(`https://api.bilibili.com/x/web-interface/view?bvid=${encodeURIComponent(bvid)}`);
    if (view.code !== 0) throw new Error(view.message || "无法读取视频信息");
    const metadata = view.data || {};
    const upMid = metadata.owner?.mid;
    const cids = candidateCids(metadata, options.pageNumber);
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
        const payload = conclusionPayload({ bvid, metadata, raw, cid, source: "bilibili-official-content", attempts, judge });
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
    return fallback ? { ...fallback, attempts } : {
      bvid,
      metadata,
      source: "bilibili-official-content",
      has_conclusion: false,
      summary: "",
      outline: [],
      raw: {},
      attempts,
    };
  }

  window.BLIH_fetchVideoConclusionByBvid = fetchVideoConclusionByBvid;

  function paidVideoLabel(item = {}) {
    const textParts = [
      item.title,
      item.badge,
      item.badge_pay,
      item.badgepay,
      item.pay_label,
      item.type_name,
      item.rights?.pay,
      item.rights?.charge,
      item.badge_info?.text,
      item.badge_info?.name,
    ].map((value) => String(value || "")).join(" ");
    if (/充电专属|充电视频|付费|收费|专属视频|会员专享/.test(textParts)) return "收费";
    const flags = [
      item.is_charge,
      item.is_pay,
      item.is_paid,
      item.pay,
      item.need_pay,
      item.charging,
      item.rights?.is_charge,
      item.rights?.is_pay,
      item.rights?.pay,
      item.rights?.charge,
    ];
    return flags.some((value) => value === true || Number(value) === 1) ? "收费" : "";
  }

  function normalizeListedVideo(item, fallback = {}) {
    const payLabel = paidVideoLabel(item);
    return {
      bvid: item.bvid,
      title: item.title,
      length: item.length || item.duration_text || item.duration || fallback.length || "",
      created: item.created || item.pubdate || item.pubtime || item.fav_time || 0,
      pic: item.pic || item.cover || "",
      is_paid: Boolean(payLabel),
      pay_label: payLabel,
    };
  }

  // 枚举某 UP 主的投稿视频（WBI 签名），用于插件批量抓取
  async function fetchCreatorVideos(mid, { pageNumber = 1, pageSize = 30 } = {}) {
    const params = await signedParams({
      mid,
      ps: pageSize,
      pn: pageNumber,
      order: "pubdate",
      platform: "web",
      web_location: 1550101,
    });
    const data = await fetchJson(`https://api.bilibili.com/x/space/wbi/arc/search?${toQuery(params)}`);
    if (data.code !== 0) throw new Error(data.message || "读取UP主视频列表失败");
    const vlist = data?.data?.list?.vlist || [];
    const count = Number(data?.data?.page?.count || 0);
    return {
      count,
      pageNumber,
      pageSize,
      videos: vlist.map((v) => normalizeListedVideo(v)),
    };
  }

  // 枚举合集的视频列表
  async function fetchSeriesVideos(mid, seriesId, { pageNumber = 1, pageSize = 30 } = {}) {
    const params = await signedParams({
      mid,
      series_id: seriesId,
      pn: pageNumber,
      ps: pageSize,
      web_location: 1550101,
    });
    const data = await fetchJson(`https://api.bilibili.com/x/series/archives?${toQuery(params)}`);
    if (data.code !== 0) throw new Error(data.message || "读取合集视频列表失败");
    const archives = data?.data?.archives || [];
    const count = Number(data?.data?.page?.total || 0);
    return {
      count,
      pageNumber,
      pageSize,
      videos: archives.map((a) => normalizeListedVideo(a)),
    };
  }
  window.BLIH_fetchSeriesVideos = fetchSeriesVideos;

  // 枚举收藏夹的视频列表
  async function fetchFavoriteVideos(mediaId, { pageNumber = 1, pageSize = 20 } = {}) {
    const params = await signedParams({
      media_id: mediaId,
      pn: pageNumber,
      ps: pageSize,
      platform: "web",
    });
    const data = await fetchJson(`https://api.bilibili.com/x/v3/fav/resource/list?${toQuery(params)}`);
    if (data.code !== 0) throw new Error(data.message || "读取收藏夹视频列表失败");
    const medias = data?.data?.medias || [];
    const hasMore = data?.data?.has_more;
    return {
      count: hasMore ? (pageNumber * pageSize + 1) : (pageNumber - 1) * pageSize + medias.length,
      pageNumber,
      pageSize,
      hasMore: Boolean(hasMore),
      videos: medias.map((m) => normalizeListedVideo(m)),
    };
  }
  window.BLIH_fetchFavoriteVideos = fetchFavoriteVideos;

  window.BLIH_fetchCreatorVideos = fetchCreatorVideos;

  window.addEventListener("message", async (event) => {
    const message = event.data || {};
    if (message.source !== "BLIH_CONTENT" || message.type !== "REQUEST_CREATOR_VIDEOS") return;
    const requestId = message.requestId;
    try {
      const payload = await fetchCreatorVideos(message.mid, {
        pageNumber: message.pageNumber,
        pageSize: message.pageSize,
      });
      window.postMessage({ source: "BLIH_PAGE", type: "CREATOR_VIDEOS", requestId, payload }, "*");
    } catch (error) {
      window.postMessage({
        source: "BLIH_PAGE",
        type: "CREATOR_VIDEOS_ERROR",
        requestId,
        payload: { error: error?.message || "读取UP主视频列表失败" },
      }, "*");
    }
  });


  // 合集视频请求
  window.addEventListener("message", async (event) => {
    const message = event.data || {};
    if (message.source !== "BLIH_CONTENT" || message.type !== "REQUEST_SERIES_VIDEOS") return;
    const requestId = message.requestId;
    try {
      const payload = await fetchSeriesVideos(message.mid, message.seriesId, {
        pageNumber: message.pageNumber,
        pageSize: message.pageSize,
      });
      window.postMessage({ source: "BLIH_PAGE", type: "SERIES_VIDEOS", requestId, payload }, "*");
    } catch (error) {
      window.postMessage({
        source: "BLIH_PAGE",
        type: "SERIES_VIDEOS_ERROR",
        requestId,
        payload: { error: error?.message || "读取合集视频列表失败" },
      }, "*");
    }
  });

  // 收藏夹视频请求
  window.addEventListener("message", async (event) => {
    const message = event.data || {};
    if (message.source !== "BLIH_CONTENT" || message.type !== "REQUEST_FAVORITE_VIDEOS") return;
    const requestId = message.requestId;
    try {
      const payload = await fetchFavoriteVideos(message.mediaId, {
        pageNumber: message.pageNumber,
        pageSize: message.pageSize,
      });
      window.postMessage({ source: "BLIH_PAGE", type: "FAVORITE_VIDEOS", requestId, payload }, "*");
    } catch (error) {
      window.postMessage({
        source: "BLIH_PAGE",
        type: "FAVORITE_VIDEOS_ERROR",
        requestId,
        payload: { error: error?.message || "读取收藏夹视频列表失败" },
      }, "*");
    }
  });

  window.addEventListener("message", async (event) => {
    const message = event.data || {};
    if (message.source !== "BLIH_CONTENT" || message.type !== "REQUEST_CONCLUSION") return;
    const requestId = message.requestId;
    try {
      const payload = await fetchVideoConclusionByBvid(message.bvid, { pageNumber: message.pageNumber });
      window.postMessage({ source: "BLIH_PAGE", type: "CONCLUSION", requestId, payload }, "*");
    } catch (error) {
      window.postMessage({
        source: "BLIH_PAGE",
        type: "CONCLUSION_ERROR",
        requestId,
        payload: { error: error?.message || "读取B站官方摘要失败" },
      }, "*");
    }
  });
})();
