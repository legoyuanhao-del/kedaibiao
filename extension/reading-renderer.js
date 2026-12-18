var BlihReading = (function(exports) {
	Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
	//#region web/src/utils/overview.js
	function parseSummaryJson(value) {
		if (!value) return null;
		if (typeof value === "object") return value;
		try {
			return JSON.parse(value);
		} catch {
			return null;
		}
	}
	function overviewSummaryData(formalSummary) {
		const data = parseSummaryJson(formalSummary?.content_json);
		return data?.["标准总结"] || data || {};
	}
	//#endregion
	//#region web/src/utils/readingGuide.js
	function locateQuotes(segments) {
		let source = "";
		const ranges = [];
		for (const seg of segments) {
			const text = String(seg?.text ?? seg?.content ?? "").replace(/\s/g, "");
			if (!text) continue;
			ranges.push({
				offset: source.length,
				start: seg.start ?? seg.from
			});
			source += text;
		}
		return (quote) => {
			if (typeof quote !== "string" || quote.length < 6 || quote.length > 48) return null;
			const offset = source.indexOf(quote);
			if (offset < 0 || source.lastIndexOf(quote) !== offset) return null;
			const value = ranges.findLast((item) => item.offset <= offset)?.start;
			return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
		};
	}
	function readingGuide(summary, transcript, merged = false) {
		const data = overviewSummaryData(summary);
		const guide = data?.reading_guide;
		const md = String(summary?.content_markdown || "").trim();
		if (!Array.isArray(guide?.titles) || !md.startsWith("## ") || /^\s*(?:```|~~~)/m.test(md)) return null;
		if ([
			"主题",
			"视频结构",
			"逻辑来源",
			"核心论点"
		].some((k) => typeof data[k] !== "string" || !data[k].trim())) return null;
		const headings = [...md.matchAll(/^##[ \t]+([^\r\n]+)/gm)];
		if (!headings.length || headings.length !== guide.titles.length || headings.some((h, i) => h[1].trim() !== guide.titles[i])) return null;
		const segments = parseSummaryJson(transcript?.segments_json);
		const locate = locateQuotes(!(transcript?.content_hash && summary.source_transcript_hash && transcript.content_hash !== summary.source_transcript_hash) && !merged && Array.isArray(segments) ? segments : []);
		const sections = headings.map((h, i) => {
			const quotes = guide.sources?.[i];
			const times = Array.isArray(quotes) ? quotes.slice(0, 3).map(locate).filter(Number.isFinite) : [];
			return {
				title: h[1].trim(),
				body: md.slice(h.index + h[0].length, headings[i + 1]?.index).trim(),
				times: [...new Set(times)].sort((a, b) => a - b)
			};
		});
		if (sections.some((s) => !s.body)) return null;
		const split = (key, sep) => data[key].split(sep).map((x) => x.trim()).filter(Boolean);
		const labels = split("视频结构", "→");
		const lines = split("核心论点", /\r?\n/);
		const structure = labels.map((text, i) => ({
			text,
			time: guide.structure?.length === labels.length ? locate(guide.structure[i]) : null
		}));
		const claims = lines.map((text, i) => {
			const target = guide.claims?.length === lines.length ? guide.claims[i] : null;
			return {
				text,
				target: Number.isInteger(target) && sections[target] ? target : null
			};
		});
		return {
			theme: data.主题,
			logic: data.逻辑来源,
			structure,
			claims,
			sections
		};
	}
	//#endregion
	//#region web/src/utils/transcriptReading.js
	function transcriptTime(value) {
		if (typeof value === "string") {
			const time = value.trim();
			if (/^\d+(?::[0-5]\d){1,2}(?:\.\d+)?$/.test(time)) return time.split(":").reduce((seconds, piece) => seconds * 60 + Number(piece), 0);
			if (time) value = Number(time);
		}
		return Number.isFinite(value) && value >= 0 ? value : null;
	}
	function readingChapters(...outlines) {
		for (const outline of outlines) {
			if (!Array.isArray(outline)) continue;
			const chapters = outline.filter((chapter) => chapter && (chapter.title || chapter.part_outline?.length)).map((chapter) => ({
				...chapter,
				timestamp: transcriptTime(chapter.timestamp)
			}));
			if (chapters.length) return chapters;
		}
		return [];
	}
	function storedReadingChapters(paragraph, quick) {
		const data = parseSummaryJson(quick?.content_json);
		return readingChapters(paragraph?.outline, data?.outline, data?.raw?.model_result?.outline);
	}
	function groupTranscript(segments, chapters = [], parts = []) {
		const offsets = parts.map((part) => transcriptTime(part.time_offset_sec));
		const partAt = (time) => time === null ? -1 : offsets.findLastIndex((offset) => offset !== null && offset <= time);
		const chaptersByPart = /* @__PURE__ */ new Map();
		for (const chapter of chapters) {
			if (chapter.timestamp === null) continue;
			const part = partAt(chapter.timestamp);
			if (!chaptersByPart.has(part)) chaptersByPart.set(part, []);
			chaptersByPart.get(part).push(chapter);
		}
		for (const entries of chaptersByPart.values()) entries.sort((a, b) => a.timestamp - b.timestamp);
		const groups = [];
		segments.forEach((segment, index) => {
			const text = segment?.text ?? segment?.content;
			if (typeof text !== "string" || !text.trim()) return;
			const time = transcriptTime(segment.from ?? segment.start ?? segment.timestamp);
			const part = partAt(time);
			const sourceStart = transcriptTime(parts[part]?.src_from_sec) ?? 0;
			const sourceTime = part < 0 ? time : time - offsets[part] + sourceStart;
			const entries = chaptersByPart.get(part);
			const first = entries?.[0];
			const opening = first && first.timestamp - (offsets[part] ?? 0) < 60 ? first : void 0;
			const chapter = time === null ? null : entries?.findLast((entry) => entry.timestamp <= time) ?? opening;
			const minute = sourceTime === null ? null : Math.floor(sourceTime / 60);
			let group = groups.at(-1);
			if (!group || group.part !== part || group.chapter !== chapter || !chapter && group.minute !== minute) {
				const start = chapter ? Math.min(chapter.timestamp, time) : time;
				group = {
					id: index,
					title: chapter ? chapter.title || "未命名章节" : minute === null ? "无时间标记的字幕" : `第 ${minute + 1} 分钟`,
					chapter,
					minute,
					part,
					partLabel: parts[part]?.page_number != null ? `原 P${parts[part].page_number}` : "",
					start,
					sourceStart: part < 0 ? start : start - offsets[part] + sourceStart,
					rows: []
				};
				groups.push(group);
			}
			group.rows.push({
				index,
				text,
				time,
				sourceTime
			});
		});
		return groups;
	}
	function transcriptOriginal(groups, text) {
		if (typeof text !== "string" || !text.trim()) return "";
		return groups.flatMap((group) => group.rows.map((row) => row.text)).join("\n") === text ? "" : text;
	}
	function searchTranscript(groups, original, query) {
		const term = query.trim().toLowerCase();
		const visible = term ? groups.map((group) => ({
			...group,
			rows: group.rows.filter((row) => row.text.toLowerCase().includes(term))
		})).filter((group) => group.rows.length) : groups;
		const count = visible.reduce((total, group) => total + group.rows.length, 0);
		return {
			groups: visible,
			original: term ? original.split("\n").filter((line) => line.toLowerCase().includes(term)).join("\n") : original,
			count,
			expand: Boolean(term && count <= 300)
		};
	}
	//#endregion
	//#region web/src/utils/motionContentFrameworks.js
	var motionContentFrameworks_default = {
		"motion-picture-form/v1": "930925fe3138f1df7837a5d0f1e75508f8d8e6c693e1ef7bf9d91a62f1641d4a",
		"motion-picture-form/v2": "51a44db411ae8178f2f202666a55f9e37eff456d78738355577c4692007fb16c"
	};
	const COMPATIBLE_FRAMEWORKS = {
		"motion-picture-form/v1": ["930925fe3138f1df7837a5d0f1e75508f8d8e6c693e1ef7bf9d91a62f1641d4a"],
		"motion-picture-form/v2": [
			"51a44db411ae8178f2f202666a55f9e37eff456d78738355577c4692007fb16c",
			"e4b6cef9446a0e12d7fa8e2fc0f115cfc04235beb784c8f5f151f225d3d2c33d",
			"591eb118e44271f190a0cf0f214cde6effc7e4aec463074427b3c1bb10941e9f",
			"04acab0c6e49f249a7c34a901af0dea293d05e6895f40584078137019784edc9"
		]
	};
	//#endregion
	//#region web/src/utils/videoLinks.js
	function isVideoBvid(value) {
		return /^BV[0-9A-Za-z]{10}(::[0-9A-Za-z_-]+)?$/i.test(String(value || ""));
	}
	function parseVideoKey(value) {
		const raw = String(value || "");
		const exact = raw.match(/^(.+)_p([1-9]\d*)$/);
		if (exact && isVideoBvid(exact[1]) && Number.isSafeInteger(Number(exact[2]))) return {
			bvid: exact[1],
			page: Number(exact[2])
		};
		const legacy = raw.match(/^(BV[0-9A-Za-z]{10})::p([1-9]\d*)$/i);
		if (legacy && Number.isSafeInteger(Number(legacy[2]))) return {
			bvid: legacy[1],
			page: Number(legacy[2])
		};
		return isVideoBvid(raw) && !/(?:_p|::p)[0-9]+$/.test(raw) ? {
			bvid: raw,
			page: null
		} : null;
	}
	function videoKey(videoOrKey) {
		if (videoOrKey && typeof videoOrKey === "object") {
			const saved = parseVideoKey(videoOrKey.video_key || videoOrKey.videoKey);
			const bvid = videoOrKey.bvid || videoOrKey.video_bvid || saved?.bvid;
			const page = videoOrKey.page_number ?? videoOrKey.pageNumber ?? saved?.page;
			if (!isVideoBvid(bvid) || !/^[1-9]\d*$/.test(String(page)) || !Number.isSafeInteger(Number(page))) return "";
			return `${bvid}_p${page}`;
		}
		const parsed = parseVideoKey(videoOrKey);
		return parsed?.page ? `${parsed.bvid}_p${parsed.page}` : "";
	}
	//#endregion
	//#region web/src/utils/motionPresentation.js
	const sha = (value) => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
	const text = (value, max, required = false) => typeof value === "string" && value.length <= max && (!required || !!value.trim()) && !/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(value);
	const finite = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 86400;
	function sameMotionBinding(binding, entry) {
		if (!binding || binding.analysisId !== entry?.analysisId || binding.articleSha256 !== entry?.articleSha256 || !sha(binding.articleSha256) || !Array.isArray(binding.components) || !binding.components.length || binding.components.length !== entry?.components?.length) return false;
		const ids = /* @__PURE__ */ new Set();
		return binding.components.every((c) => c && text(c.componentId, 200, true) && sha(c.sha256) && !ids.has(c.componentId) && (ids.add(c.componentId), entry.components.some((e) => e.componentId === c.componentId && e.sha256 === c.sha256)));
	}
	function validateMotionPresentation(value, entry) {
		if (!value || value.schema !== "motion-presentation/v1" || !sameMotionBinding(value.binding, entry) || !text(value.title, 200, true) || !Array.isArray(value.steps) || !value.steps.length || value.steps.length > 256 || !value.capabilities || ![
			"inspect",
			"theme",
			"accent"
		].every((k) => typeof value.capabilities[k] === "boolean")) return null;
		const ids = /* @__PURE__ */ new Set();
		for (const s of value.steps) {
			if (!s || !text(s.id, 200, true) || ids.has(s.id) || !text(s.title, 500, true) || !text(s.text, 2e4, true) || !text(s.sourceQuote, 2e4) || !Array.isArray(s.fieldPaths) || !s.fieldPaths.length || s.fieldPaths.length > 256 || !s.fieldPaths.every((p) => text(p, 500, true)) || !finite(s.start) || !finite(s.boundaryEnd) || s.boundaryEnd < s.start || (s.timeSource === "unknown" ? s.motionEnd !== null : !["authored", "timeline"].includes(s.timeSource) || !finite(s.motionEnd) || s.motionEnd < s.start || s.motionEnd > s.boundaryEnd)) return null;
			ids.add(s.id);
		}
		return {
			schema: value.schema,
			binding: {
				analysisId: value.binding.analysisId,
				articleSha256: value.binding.articleSha256,
				components: value.binding.components.map((c) => ({
					componentId: c.componentId,
					sha256: c.sha256
				}))
			},
			title: value.title,
			steps: value.steps.map((s) => ({
				id: s.id,
				title: s.title,
				text: s.text,
				sourceQuote: s.sourceQuote,
				fieldPaths: [...s.fieldPaths],
				start: s.start,
				boundaryEnd: s.boundaryEnd,
				motionEnd: s.motionEnd,
				timeSource: s.timeSource
			})),
			capabilities: {
				inspect: value.capabilities.inspect,
				theme: value.capabilities.theme,
				accent: value.capabilities.accent
			}
		};
	}
	//#endregion
	//#region web/src/utils/componentMotionRegistry.js
	/**
	* 组件规范化序列化：对象键递归排序（sort() 字典序）、数组保序、忽略 undefined
	* 值的键（数组位退化为 null），等价于「JSON.stringify 排序键」口径。
	* 指纹 = sha256hex(utf8(canonicalStringify(component)))。
	* @param {*} value
	* @returns {string}
	*/
	function canonicalStringify(value) {
		if (value === null || typeof value !== "object") return JSON.stringify(value);
		if (Array.isArray(value)) return "[" + value.map((v) => canonicalStringify(v === void 0 ? null : v)).join(",") + "]";
		return "{" + Object.keys(value).filter((k) => value[k] !== void 0).sort().map((k) => JSON.stringify(k) + ":" + canonicalStringify(value[k])).join(",") + "}";
	}
	const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
	const SHA256 = /^[0-9a-f]{64}$/;
	function verifiedContentForm(item) {
		const f = item?.contentForm;
		return !!f && f.schema === "motion-content-form/v1" && Object.hasOwn(motionContentFrameworks_default, f.framework) && COMPATIBLE_FRAMEWORKS[f.framework]?.includes(f.frameworkSha256) && f.slotsPath === "assets/content-slots.json" && SHA256.test(f.slotsSha256 || "") && !!validateMotionPresentation(item.presentation, item);
	}
	function dynamicMotionCandidates(items, analysisId) {
		if (!Array.isArray(items) || items.length > 100) return [];
		const seen = /* @__PURE__ */ new Set();
		return items.filter((item) => {
			if (!item || item.transport !== "isolated" || !UUID.test(item.artifactId || "") || !Number.isSafeInteger(item.analysisId) || item.analysisId <= 0 || item.analysisId !== Number(analysisId) || !SHA256.test(item.articleSha256 || "") || item.playerPath !== `/api/motion-player/${item.artifactId}` || typeof item.title !== "string" || !item.title.trim() || item.title.length > 200 || !Array.isArray(item.components) || !item.components.length || item.components.length > 256 || item.packageSha256 !== void 0 && !SHA256.test(item.packageSha256) || item.presentation != null && !validateMotionPresentation(item.presentation, item) || Object.hasOwn(item, "contentForm") && !verifiedContentForm(item) || seen.has(item.artifactId)) return false;
			const ids = /* @__PURE__ */ new Set();
			for (const component of item.components) {
				if (!component || typeof component.componentId !== "string" || !component.componentId || component.componentId.length > 200 || !SHA256.test(component.sha256 || "") || ids.has(component.componentId)) return false;
				ids.add(component.componentId);
			}
			seen.add(item.artifactId);
			return true;
		}).map(({ artifactId, analysisId, articleSha256, components, title, playerPath, transport, presentation, packageSha256, contentForm }) => ({
			...contentForm ? { contentForm } : {},
			artifactId,
			analysisId,
			articleSha256,
			components: components.map((c) => ({
				componentId: c.componentId,
				sha256: c.sha256
			})),
			title,
			playerPath,
			transport,
			...packageSha256 ? { packageSha256 } : {},
			...presentation ? { presentation: validateMotionPresentation(presentation, {
				analysisId,
				articleSha256,
				components
			}) } : {}
		}));
	}
	function matchDynamicMotions(items, { analysisId, articleSha256, componentFingerprints } = {}) {
		if (!articleSha256 || !componentFingerprints) return [];
		return dynamicMotionCandidates(items, analysisId).filter((item) => item.articleSha256 === articleSha256 && item.components.every((c) => Object.hasOwn(componentFingerprints, c.componentId) && componentFingerprints[c.componentId] === c.sha256));
	}
	//#endregion
	//#region web/src/utils/correctionNotes.js
	const CORRECTION_NOTES_TYPE = "correction_notes";
	const CORRECTION_NOTES_TITLE = "校对与纠错";
	const labels$1 = {
		correction: "纠正",
		uncertain: "待核实"
	};
	function normalizeNotes(notes) {
		if (!Array.isArray(notes)) return [];
		return notes.filter((note) => typeof note?.kind === "string" && Object.hasOwn(labels$1, note.kind) && typeof note.original === "string" && note.original.trim() && typeof note.explanation === "string" && note.explanation.trim()).slice(0, 3).map(({ kind, original, explanation }) => ({
			kind,
			original: original.trim(),
			explanation: explanation.trim()
		}));
	}
	function correctionNotesCard(structure) {
		if (structure?.status && !["completed", "partial"].includes(structure.status)) return null;
		const items = normalizeNotes(structure?.correction_notes);
		return items.length ? {
			type: CORRECTION_NOTES_TYPE,
			title: CORRECTION_NOTES_TITLE,
			items
		} : null;
	}
	function escapeText(value) {
		return value.replace(/[&<>"']/g, (char) => ({
			"&": "&amp;",
			"<": "&lt;",
			">": "&gt;",
			"\"": "&quot;",
			"'": "&#39;"
		})[char]);
	}
	function renderCorrectionNotes(items) {
		const notes = normalizeNotes(items);
		if (!notes.length) return "";
		return `<ul class="correction-notes">${notes.map(({ kind, original, explanation }) => `
    <li class="correction-note">
      <span class="correction-kind correction-kind-${kind === "uncertain" ? "uncertain" : "correction"}">${labels$1[kind]}</span>
      <dl><dt>字幕原话</dt><dd>${escapeText(original)}</dd><dt>说明</dt><dd>${escapeText(explanation)}</dd></dl>
    </li>`).join("")}</ul>`;
	}
	//#endregion
	//#region web/src/utils/noteInk.js
	const labels = {
		thesis: "全文主旨",
		summary: "段落小结",
		key: "重要信息",
		term: "核心概念"
	};
	const ranks = [
		"thesis",
		"summary",
		"key",
		"term"
	];
	function resolveNoteInk(source, markdown, components) {
		let json = source?.content_json;
		if (typeof json === "string") try {
			json = JSON.parse(json);
		} catch {
			return [];
		}
		const st = json?.structure;
		if (st?.status !== "completed" || !Array.isArray(st.note_marks)) return [];
		const lines = markdown.replaceAll("**", "");
		const ink = [];
		for (const kind of ranks.slice(0, 3)) for (const mark of st.note_marks.slice(0, 64)) {
			const text = mark?.excerpt;
			if (mark?.kind !== kind || typeof text !== "string" || text.length < 8 || text.length > 128 || !lines.includes(text) || lines.indexOf(text) !== lines.lastIndexOf(text) || ink.some((item) => item.excerpt === text)) continue;
			ink.push({
				kind,
				excerpt: text
			});
		}
		for (const c of components || []) {
			if (c.type !== "concept_collection" || !Array.isArray(c.items)) continue;
			for (const item of c.items) {
				const text = item?.canonical_name;
				if (typeof text === "string" && text.trim().length >= 2 && text.length <= 30 && lines.includes(text) && !ink.some((x) => x.excerpt === text)) ink.push({
					kind: "term",
					excerpt: text
				});
			}
		}
		return ink.slice(0, 64);
	}
	function applyNoteInk(root, ink) {
		if (!root?.ownerDocument || !Array.isArray(ink) || !ink.length) return;
		if (root.querySelector(".note-ink")) return;
		const doc = root.ownerDocument;
		const blocks = root.querySelectorAll("h3, h4, p, li, dd, .cc-text, .gp-node, .gc-row > div, .ev-claim, blockquote");
		const used = /* @__PURE__ */ new Map();
		for (const block of blocks) {
			if (block.closest(".note-appendix, .cc-head, .cc-type-evidence_check, pre, button, .cc-fallback") || block.querySelector("p, li, dd, .cc-text, button, code, a, .time-link")) continue;
			const text = block.textContent;
			const ranges = [];
			for (const { kind, excerpt } of ink) {
				if (!ranks.includes(kind) || !excerpt || (used.get(excerpt) || 0) >= (kind === "term" ? 3 : 1)) continue;
				const start = text.indexOf(excerpt);
				if (start < 0) continue;
				const end = start + excerpt.length;
				if (ranges.some((r) => r.start < end && start < r.end)) continue;
				used.set(excerpt, (used.get(excerpt) || 0) + 1);
				ranges.push({
					start,
					end,
					kind
				});
			}
			if (!ranges.length) continue;
			const walker = doc.createTreeWalker(block, 4);
			let offset = 0;
			const nodes = [];
			while (walker.nextNode()) {
				const node = walker.currentNode;
				nodes.push({
					node,
					offset,
					end: offset + node.length
				});
				offset += node.length;
			}
			ranges.sort((a, b) => b.start - a.start);
			for (const entry of nodes) for (const r of ranges) {
				const start = Math.max(entry.offset, r.start);
				const end = Math.min(entry.end, r.end);
				if (start >= end) continue;
				const slice = entry.node.splitText(start - entry.offset);
				slice.splitText(end - start);
				const span = doc.createElement("span");
				span.className = "note-ink ink-" + r.kind + (start === r.start ? " ink-first" : "");
				span.title = labels[r.kind];
				slice.replaceWith(span);
				span.append(slice);
			}
		}
	}
	//#endregion
	//#region web/src/utils/componentReadingTitle.js
	const MATRIX_READING_TITLE = "要点对比";
	function componentReadingTitle(component, currentTitle) {
		if (component?.type === "role_relation" && !component.coverage && currentTitle === "角色职责") return "人物与立场";
		if (component?.type === "attribute_matrix" && typeof currentTitle === "string" && /^【?(?:属性矩阵|要点对比)】?$/.test(currentTitle.trim())) return MATRIX_READING_TITLE;
		return currentTitle;
	}
	//#endregion
	//#region web/src/utils/analysisRender.js
	function escapeHtml$1(value = "") {
		return String(value).replace(/[&<>"']/g, (char) => ({
			"&": "&amp;",
			"<": "&lt;",
			">": "&gt;",
			"\"": "&quot;",
			"'": "&#039;"
		})[char]);
	}
	function stripCodeFences(md) {
		const s = String(md || "").trim();
		const m = s.match(/^```[a-zA-Z]*\s*\n([\s\S]*?)\n```$/);
		return m ? m[1].trim() : s;
	}
	function parseTimestampText(text) {
		const parts = String(text || "").split(":").map((item) => Number(item));
		if (parts.some((item) => Number.isNaN(item))) return null;
		if (parts.length === 2) return parts[0] * 60 + parts[1];
		if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
		return null;
	}
	function renderMarkdownLite(markdown) {
		const lines = String(markdown || "").split(/\r?\n/);
		const html = [];
		let i = 0;
		let listMode = null;
		const closeList = () => {
			if (listMode) {
				html.push(`</${listMode}>`);
				listMode = null;
			}
		};
		const openList = (mode) => {
			if (listMode === mode) return;
			closeList();
			html.push(`<${mode}>`);
			listMode = mode;
		};
		function parseMarkdownTableRow(row) {
			const trimmed = String(row || "").trim();
			const cells = trimmed.split("|").map((c) => c.trim());
			if (trimmed.startsWith("|")) cells.shift();
			if (trimmed.endsWith("|")) cells.pop();
			return cells;
		}
		function inlineFormat(text) {
			let t = escapeHtml$1(text);
			t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
			t = t.replace(/==([^=\n]+?)==/g, "<span class=\"analysis-inline-quote\">$1</span>");
			t = t.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
			t = t.replace(/(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)/g, "<em>$1</em>");
			t = t.replace(/(^|[^\d])((?:\d{1,2}:)?\d{1,2}:\d{2})(?=\s|[：:]|$)/g, (match, prefix, timestamp) => {
				const seconds = parseTimestampText(timestamp);
				if (seconds === null) return match;
				return `${prefix}<button class="summary-time-link" data-action="jump-transcript" data-seek="${seconds}">${timestamp}</button>`;
			});
			t = t.replace(/(上涨|涨幅|涨停|涨|反弹|回升|盈利|增持|高股息|红利)/g, "<span class=\"finance-up\">$1</span>").replace(/(下跌|跌幅|跌停|跌|回撤|亏损|减持|杀估值|破净|绿色)/g, "<span class=\"finance-down\">$1</span>");
			return t;
		}
		while (i < lines.length) {
			const text = lines[i].trim();
			if (!text) {
				closeList();
				i++;
				continue;
			}
			if (text.startsWith("```")) {
				closeList();
				const lang = text.slice(3).trim();
				i++;
				const codeLines = [];
				while (i < lines.length && !lines[i].trim().startsWith("```")) {
					codeLines.push(lines[i]);
					i++;
				}
				i++;
				html.push(`<pre class="code-block"><code class="language-${escapeHtml$1(lang)}">${escapeHtml$1(codeLines.join("\n"))}</code></pre>`);
				continue;
			}
			if (/^[-*_]{3,}$/.test(text)) {
				closeList();
				html.push("<hr>");
				i++;
				continue;
			}
			if (text.includes("|") && i + 1 < lines.length && /^\|?[-: |]*-[-: |]*\|?$/.test(lines[i + 1].trim()) && lines[i + 1].trim().includes("-")) {
				closeList();
				const headerRow = text;
				const sepRow = lines[i + 1].trim();
				i += 2;
				const bodyRows = [];
				while (i < lines.length && lines[i].trim().includes("|")) {
					const bodyLine = lines[i].trim();
					if ((bodyLine.match(/\|/g) || []).length < 2) break;
					bodyRows.push(bodyLine);
					i++;
				}
				const headers = parseMarkdownTableRow(headerRow);
				const aligns = parseMarkdownTableRow(sepRow).map((c) => {
					const s = c.trim();
					if (s.startsWith(":") && s.endsWith(":")) return "center";
					if (s.endsWith(":")) return "right";
					return "left";
				}).slice(0, headers.length);
				let tableHtml = "<table class=\"md-table\"><thead><tr>";
				headers.forEach((h, idx) => {
					tableHtml += `<th style="text-align:${aligns[idx] || "left"}">${inlineFormat(h)}</th>`;
				});
				tableHtml += "</tr></thead><tbody>";
				bodyRows.forEach((row) => {
					let cells = parseMarkdownTableRow(row);
					while (cells.length < headers.length) cells.push("");
					tableHtml += "<tr>";
					cells.slice(0, headers.length).forEach((cell, idx) => {
						tableHtml += `<td style="text-align:${aligns[idx] || "left"}">${inlineFormat(cell)}</td>`;
					});
					tableHtml += "</tr>";
				});
				tableHtml += "</tbody></table>";
				html.push(tableHtml);
				continue;
			}
			if (text.startsWith("> ")) {
				closeList();
				const quoteLines = [];
				while (i < lines.length && lines[i].trim().startsWith(">")) {
					quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
					i++;
				}
				html.push(`<blockquote><p>${quoteLines.map((l) => inlineFormat(l)).join("<br>")}</p></blockquote>`);
				continue;
			}
			if (text.startsWith("### ")) {
				closeList();
				html.push(`<h3>${inlineFormat(text.slice(4))}</h3>`);
				i++;
				continue;
			}
			if (text.startsWith("## ")) {
				closeList();
				html.push(`<h2>${inlineFormat(text.slice(3))}</h2>`);
				i++;
				continue;
			}
			if (text.startsWith("# ")) {
				closeList();
				html.push(`<h1>${inlineFormat(text.slice(2))}</h1>`);
				i++;
				continue;
			}
			if (/^\d+[.)]\s+/.test(text)) {
				openList("ol");
				html.push(`<li>${inlineFormat(text.replace(/^\d+[.)]\s+/, ""))}</li>`);
				i++;
				continue;
			}
			if (/^[-*]\s+/.test(text)) {
				openList("ul");
				html.push(`<li>${inlineFormat(text.slice(2))}</li>`);
				i++;
				continue;
			}
			closeList();
			html.push(`<p>${inlineFormat(text)}</p>`);
			i++;
		}
		closeList();
		return html.join("");
	}
	const RING_HEAD_RE = /^\s*(?:[-*]\s*)?#{0,4}\s*\**\s*(第?\s*[一二三四五六七八九十百零\d]+\s*环[^*\n]*?)\**\s*$/;
	const RING_FIELDS = [
		["主张", /^(?:作者)?\s*(?:主张|论点|核心主张)\s*[：:]/],
		["机制", /^(?:机制|逻辑|运作机制)\s*[：:]/],
		["证据", /^(?:证据|论据|数据|关键证据)\s*[：:]/],
		["性质", /^性质\s*[：:]/]
	];
	function renderRingCard(title, bodyLines) {
		const fields = {};
		const order = [];
		const intro = [];
		let cur = null;
		bodyLines.forEach((raw) => {
			const t = raw.replace(/\*\*/g, "").replace(/^\s*[-*]\s*/, "").trim();
			let hit = null;
			let rest = t;
			for (const [name, re] of RING_FIELDS) if (re.test(t)) {
				hit = name;
				rest = t.replace(re, "").trim();
				break;
			}
			if (hit) {
				cur = hit;
				if (!fields[cur]) {
					fields[cur] = [];
					order.push(cur);
				}
				if (rest) fields[cur].push(rest);
			} else if (cur) fields[cur].push(raw);
			else if (raw.trim()) intro.push(raw);
		});
		let isSpeculative = false;
		order.forEach((name) => {
			if (name === "性质" && fields[name] && fields[name].length) {
				const natureText = fields[name].join("").trim();
				if (/推测|假说|可能|待验|间接|不够充分|尚无定论|有待/.test(natureText)) isSpeculative = true;
			}
		});
		const inner = order.map((name) => {
			return `<div class="${"lc-field lc-" + (name === "主张" ? "claim" : name === "机制" ? "mech" : name === "性质" ? "nature" : "evid")}"><span class="lc-label">${name}</span><div class="lc-text">${renderMarkdownLite(fields[name].join("\n"))}</div></div>`;
		}).join("");
		const introHtml = intro.length ? `<div class="lc-intro">${renderMarkdownLite(intro.join("\n"))}</div>` : "";
		return `<div class="logic-card${isSpeculative ? " speculative" : ""}"><div class="lc-title">${escapeHtml$1(title)}</div>${introHtml}${inner}</div>`;
	}
	function renderAnalysisRichBody(content) {
		const md = stripCodeFences(content || "");
		const lines = md.split(/\r?\n/);
		const segments = [{
			type: "pre",
			lines: []
		}];
		let current = segments[0];
		for (let index = 0; index < lines.length; index++) {
			const ringMatch = lines[index].match(RING_HEAD_RE);
			if (ringMatch) {
				current = {
					type: "ring",
					title: ringMatch[1].trim(),
					lines: []
				};
				segments.push(current);
				continue;
			}
			if (current.type === "ring" && /^\s*#{1,4}\s+\S/.test(lines[index])) {
				current = {
					type: "post",
					lines: []
				};
				segments.push(current);
			}
			current.lines.push(lines[index]);
		}
		const rings = segments.filter((segment) => segment.type === "ring");
		if (!rings.length) return renderStructuredMarkdownSegment(md);
		const preLines = (segments.find((s) => s.type === "pre") || {}).lines || [];
		const preText = preLines.join("\n").trim();
		let preLastHeading = null;
		for (let i = preLines.length - 1; i >= 0; i--) {
			const hm = preLines[i].match(/^\s*#{3,4}\s+(\S.*)/);
			if (hm) {
				preLastHeading = hm[1].trim();
				break;
			}
		}
		if (preLastHeading && (/核心观点|观点判断|主要观点|核心主张|立场判断/.test(preLastHeading) || /核心观点|观点[：:]/.test(preText.slice(-300)))) {
			const combinedLines = preLines.concat();
			rings.forEach((r) => {
				combinedLines.push(r.title);
				combinedLines.push(...r.lines);
			});
			const postSeg = segments.find((s) => s.type === "post");
			if (postSeg && postSeg.lines.length) combinedLines.push(...postSeg.lines);
			return renderStructuredMarkdownSegment(combinedLines.join("\n"));
		}
		const output = [];
		segments.forEach((segment) => {
			if (segment.type === "ring") return;
			const text = segment.lines.join("\n").trim();
			if (text) output.push(renderStructuredMarkdownSegment(text));
			if (segment.type === "pre") output.push(`<div class="logic-chain">${rings.map((ring) => renderRingCard(ring.title, ring.lines)).join("<div class=\"logic-arrow\" aria-hidden=\"true\">↓</div>")}</div>`);
		});
		return output.join("");
	}
	function renderStructuredMarkdownSegment(markdown) {
		const lines = String(markdown || "").split(/\r?\n/);
		const sections = [];
		let preSectionLines = [];
		let currentSection = null;
		for (let i = 0; i < lines.length; i++) {
			const headingMatch = lines[i].match(/^\s*(#{2,4})\s+(\S.*)/);
			if (headingMatch) {
				const level = headingMatch[1].length;
				const headingText = headingMatch[2].trim();
				if (currentSection) sections.push(currentSection);
				currentSection = {
					heading: {
						level,
						text: headingText,
						lineIdx: i
					},
					bodyLines: []
				};
			} else if (currentSection) currentSection.bodyLines.push(lines[i]);
			else preSectionLines.push(lines[i]);
		}
		if (currentSection) sections.push(currentSection);
		const output = [];
		if (preSectionLines.length) output.push(renderStructuredBody(preSectionLines));
		for (const sec of sections) output.push(renderTsUnit(sec));
		return output.join("");
	}
	function renderTsUnit(sec) {
		const heading = sec.heading;
		const bodyLines = sec.bodyLines;
		const bodyText = bodyLines.join("\n").trim();
		const structType = detectSectionStructType(heading.text, bodyLines);
		let bodyHtml = "";
		if (structType === "viewpoint+chain") bodyHtml = renderViewpointWithChain(bodyLines);
		else if (structType === "viewpoint+support") bodyHtml = renderViewpointWithSupport(bodyLines);
		else if (structType === "evidence-grade") bodyHtml = renderStructuredBody(bodyLines);
		else if (structType === "timeline") bodyHtml = renderStructuredBody(bodyLines);
		else if (structType === "glossary") bodyHtml = renderStructuredBody(bodyLines);
		else bodyHtml = renderStructuredBodyLight(bodyLines);
		const safeType = structType.replace(/\+/g, "-");
		if (heading.level === 2) {
			if (!bodyText) return `<section class="sa-section sa-heading-only sa-type-${safeType}"><div class="sa-section-head"><h2>${escapeHtml$1(heading.text)}</h2></div></section>`;
			return `<section class="sa-section sa-type-${safeType}"><div class="sa-section-head"><h2>${escapeHtml$1(heading.text)}</h2></div><div class="sa-section-body">${bodyHtml}</div></section>`;
		}
		let extraClass = "";
		if (!bodyText) extraClass += " ts-heading-only";
		if (heading.level === 3) extraClass += " ts-level-3";
		else if (heading.level === 4) extraClass += " ts-level-4";
		const headHtml = `<div class="ts-unit-head"><h${heading.level}>${escapeHtml$1(heading.text)}</h${heading.level}></div>`;
		if (!bodyText) return `<section class="ts-unit ts-${structType}${extraClass}">${headHtml}</section>`;
		return `<section class="ts-unit ts-${structType}${extraClass}">${headHtml}<div class="ts-unit-body">${bodyHtml}</div></section>`;
	}
	function detectSectionStructType(headingText, bodyLines) {
		const heading = String(headingText || "");
		const preview = bodyLines.slice(0, 8).join("\n");
		let hasViewpoint = /核心观点|观点判断|主要观点|核心主张|立场判断|核心判断|主要判断/.test(heading);
		if (!hasViewpoint && /观点|判断|看法|立场|主张|认为|表态|结论|答案|反思|预测|态度/.test(heading)) {
			if (/核心观点|观点判断|核心判断|主要判断|核心主张|主张\s*[：:]|判断\s*[：:]|认为\s*[：:]|结论\s*[：:]|表态\s*[：:]|支撑依据|数据\/例子|数据|例子|风险|待核验/.test(preview)) hasViewpoint = true;
		}
		if (!hasViewpoint) {
			if (/^\s*(?:[-*]\s*)?\*{0,2}\s*(?:核心观点|观点判断|核心主张|核心判断|主要判断|主张|判断|结论|看法|立场)\*{0,2}\s*[：:]/m.test(preview)) hasViewpoint = true;
		}
		let ringCount = 0;
		for (const line of bodyLines) if (RING_HEAD_RE.test(line)) ringCount++;
		if (hasViewpoint && ringCount >= 1) return "viewpoint+chain";
		if (hasViewpoint) return "viewpoint+support";
		for (let i = 0; i < bodyLines.length; i++) {
			const table = parseStructuredMarkdownTable(bodyLines, i);
			if (table) {
				const kind = classifyStructuredTable(table.headers);
				if (kind === "evidence-grade") return "evidence-grade";
				if (kind === "glossary" || kind === "glossary-rev") return "glossary";
				break;
			}
		}
		for (let i = 0; i < bodyLines.length; i++) if (TIMELINE_PHASE_RE.test(bodyLines[i])) return "timeline";
		return "general";
	}
	function renderViewpointWithChain(bodyLines) {
		const viewLines = [];
		const chainLines = [];
		let inChain = false;
		for (const line of bodyLines) {
			if (RING_HEAD_RE.test(line)) inChain = true;
			if (inChain) chainLines.push(line);
			else viewLines.push(line);
		}
		return `<div class="viewpoint-parent">${renderViewpointCardLight(viewLines)}<div class="viewpoint-children">${renderLogicChainFromLines(chainLines)}</div></div>`;
	}
	function renderViewpointWithSupport(bodyLines) {
		return `<div class="viewpoint-parent">${renderViewpointCardLight(bodyLines)}</div>`;
	}
	function renderViewpointCardLight(bodyLines) {
		const text = bodyLines.join("\n").trim();
		if (!text) return "";
		const groups = splitInterviewLineGroups(text);
		let claim = groups.claim.join("\n");
		let support = groups.support.join("\n");
		let data = groups.data.join("\n");
		let risk = groups.risk.join("\n");
		let other = groups.other.join("\n");
		if (!claim && other) {
			const fallbackLines = other.split(/\n/).map((line) => line.trim()).filter(Boolean);
			claim = fallbackLines.shift() || "";
			support = support || fallbackLines.join("\n");
		}
		if (!claim) return renderStructuredBodyLight(bodyLines);
		const bandItems = [];
		if (shouldRenderVpBand(support)) bandItems.push(`<div class="vp-band support"><b>支撑依据</b><div>${renderMarkdownLite(support)}</div></div>`);
		if (shouldRenderVpBand(data)) bandItems.push(`<div class="vp-band data"><b>数据/例子</b><div>${renderMarkdownLite(data)}</div></div>`);
		if (shouldRenderVpBand(risk)) bandItems.push(`<div class="vp-band risk"><b>风险/待核验</b><div>${renderMarkdownLite(risk)}</div></div>`);
		const bandsHtml = bandItems.length ? `<div class="vp-bands">${bandItems.join("")}</div>` : "";
		return `<div class="viewpoint-card-light"><blockquote class="vp-claim">${renderMarkdownLite(claim)}</blockquote>${bandsHtml}</div>`;
	}
	function shouldRenderVpBand(text) {
		const clean = String(text || "").replace(/\*\*/g, "").replace(/^\s*[-*]\s*/gm, "").replace(/(?:支撑依据|依据|数据\/例子|数据|例子|案例|风险\/待核验|风险|待核验)\s*[：:]/g, "").replace(/[，,。.;；:：\s]/g, "").trim();
		if (!clean) return false;
		if (/^(无|暂无|没有|未提及|未说明|不详|待补充|无明确|无直接)$/.test(clean)) return false;
		return clean.length >= 6;
	}
	function splitInterviewLineGroups(text) {
		const groups = {
			claim: [],
			support: [],
			data: [],
			risk: [],
			other: []
		};
		String(text || "").split(/\n/).forEach((line) => {
			const clean = String(line || "").trim();
			if (!clean) return;
			if (/核心观点|观点|主张|判断|认为|看法|立场|表态|结论|答案|态度/.test(clean)) groups.claim.push(clean);
			else if (/支撑|依据|原因|行动|具体行动|逻辑|因为|所以|解释|前提/.test(clean)) groups.support.push(clean);
			else if (/数据|例子|案例|研发投入|资金|团队|比例|目标|时间|交付/.test(clean)) groups.data.push(clean);
			else if (/风险|待核验|局限|问题|反面|不确定|争议/.test(clean)) groups.risk.push(clean);
			else groups.other.push(clean);
		});
		if (!groups.claim.length && groups.other.length) groups.claim.push(groups.other.shift());
		if (!groups.support.length && groups.other.length) groups.support = groups.other.splice(0, Math.ceil(groups.other.length / 2));
		if (!groups.data.length && groups.other.length) groups.data = groups.other.splice(0);
		return groups;
	}
	function renderLogicChainFromLines(lines) {
		const segs = [{
			type: "pre",
			lines: []
		}];
		let cur = segs[0];
		for (const line of lines) {
			const rm = line.match(RING_HEAD_RE);
			if (rm) {
				cur = {
					type: "ring",
					title: rm[1].trim(),
					lines: []
				};
				segs.push(cur);
				continue;
			}
			if (cur.type === "ring" && /^\s*#{1,4}\s+\S/.test(line)) {
				cur = {
					type: "post",
					lines: []
				};
				segs.push(cur);
			}
			cur.lines.push(line);
		}
		const rings = segs.filter((s) => s.type === "ring");
		if (!rings.length) return renderStructuredBody(lines);
		return `<div class="logic-chain-frame"><div class="logic-chain logic-chain-nested">${rings.map((r) => renderRingCard(r.title, r.lines)).join("<div class=\"logic-arrow\" aria-hidden=\"true\">↓</div>")}</div></div>`;
	}
	function renderStructuredBodyLight(bodyLines) {
		const output = [];
		let plainLines = [];
		const flushPlain = () => {
			const text = plainLines.join("\n").trim();
			if (text) output.push(renderMarkdownLite(text));
			plainLines = [];
		};
		let index = 0;
		while (index < bodyLines.length) {
			const table = parseStructuredMarkdownTable(bodyLines, index);
			if (table) {
				const kind = classifyStructuredTable(table.headers);
				if (kind === "table") plainLines.push(...table.sourceLines);
				else {
					flushPlain();
					if (kind === "fact-check") output.push(renderFactCheckBlock(table));
					else if (kind === "asset-grid") output.push(renderAssetCardGrid(table));
					else if (kind === "evidence-grade") output.push(renderEvidenceGradeTable(table));
					else if (kind === "glossary" || kind === "glossary-rev") output.push(renderGlossaryCards(table, kind));
					else plainLines.push(...table.sourceLines);
				}
				index = table.nextIndex;
				continue;
			}
			if (INTERVIEW_BLOCK_RE.test(bodyLines[index])) {
				flushPlain();
				const iv = parseInterviewBlocks(bodyLines, index);
				if (iv) {
					output.push(renderInterviewCardsLight(iv.blocks));
					index = iv.endIndex;
					continue;
				}
			}
			if (STEP_BLOCK_RE.test(bodyLines[index])) {
				flushPlain();
				const st = parseStepBlocks(bodyLines, index);
				if (st) {
					output.push(renderStepCards(st.steps));
					index = st.endIndex;
					continue;
				}
			}
			if (TIMELINE_PHASE_RE.test(bodyLines[index])) {
				flushPlain();
				const tl = parseTimelineSections(bodyLines, index);
				if (tl) {
					output.push(renderTimeline(tl.sections));
					index = tl.endIndex;
					continue;
				}
			}
			plainLines.push(bodyLines[index]);
			index++;
		}
		flushPlain();
		return output.join("");
	}
	function renderStructuredBody(bodyLines) {
		const output = [];
		let plainLines = [];
		const flushPlain = () => {
			const text = plainLines.join("\n").trim();
			if (text) output.push(renderMarkdownLite(text));
			plainLines = [];
		};
		let index = 0;
		while (index < bodyLines.length) {
			const table = parseStructuredMarkdownTable(bodyLines, index);
			if (table) {
				const kind = classifyStructuredTable(table.headers);
				if (kind === "table") plainLines.push(...table.sourceLines);
				else {
					flushPlain();
					if (kind === "fact-check") output.push(renderFactCheckBlock(table));
					else if (kind === "asset-grid") output.push(renderAssetCardGrid(table));
					else if (kind === "evidence-grade") output.push(renderEvidenceGradeTable(table));
					else if (kind === "glossary" || kind === "glossary-rev") output.push(renderGlossaryCards(table, kind));
					else plainLines.push(...table.sourceLines);
				}
				index = table.nextIndex;
				continue;
			}
			if (INTERVIEW_BLOCK_RE.test(bodyLines[index])) {
				flushPlain();
				const iv = parseInterviewBlocks(bodyLines, index);
				if (iv) {
					output.push(renderInterviewCards(iv.blocks));
					index = iv.endIndex;
					continue;
				}
			}
			if (STEP_BLOCK_RE.test(bodyLines[index])) {
				flushPlain();
				const st = parseStepBlocks(bodyLines, index);
				if (st) {
					output.push(renderStepCards(st.steps));
					index = st.endIndex;
					continue;
				}
			}
			if (/关键步骤|步骤拆解|操作流程|实操流程/.test(bodyLines[index] || "")) {
				const numberedSteps = parseNumberedStepList(bodyLines, index);
				if (numberedSteps) {
					flushPlain();
					output.push(renderStepCards(numberedSteps.steps));
					index = numberedSteps.endIndex;
					continue;
				}
			}
			if (TIMELINE_PHASE_RE.test(bodyLines[index])) {
				flushPlain();
				const tl = parseTimelineSections(bodyLines, index);
				if (tl) {
					output.push(renderTimeline(tl.sections));
					index = tl.endIndex;
					continue;
				}
			}
			if (/^\s*#{3,4}\s+\S/.test(bodyLines[index] || "")) {
				const headingInterview = parseInterviewHeadingBlocks(bodyLines, index);
				if (headingInterview) {
					flushPlain();
					output.push(renderInterviewCards(headingInterview.blocks));
					index = headingInterview.endIndex;
					continue;
				}
			}
			plainLines.push(bodyLines[index]);
			index++;
		}
		flushPlain();
		return output.join("");
	}
	const INTERVIEW_BLOCK_RE = /^[\s>*-]*【(受访者|观点|访谈)[^】]*】\s*(.*)/;
	function parseInterviewBlocks(lines, startIndex) {
		const blocks = [];
		let i = startIndex;
		while (i < lines.length) {
			const m = lines[i].match(INTERVIEW_BLOCK_RE);
			if (m) {
				blocks.push({
					title: m[2] || m[1],
					lines: [],
					startLine: i
				});
				i++;
				while (i < lines.length) {
					if (INTERVIEW_BLOCK_RE.test(lines[i])) break;
					if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break;
					blocks[blocks.length - 1].lines.push(lines[i]);
					i++;
				}
			} else if (blocks.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) break;
			else break;
		}
		return blocks.length >= 1 ? {
			blocks,
			endIndex: i
		} : null;
	}
	function parseInterviewHeadingBlocks(lines, startIndex) {
		const blocks = [];
		let i = startIndex;
		while (i < lines.length && /^\s*#{3,4}\s+\S/.test(lines[i])) {
			const title = stripMdLabel(String(lines[i]).replace(/^\s*#{3,4}\s+/, ""));
			const sectionLines = [];
			i++;
			while (i < lines.length) {
				if (/^\s*#{3,4}\s+\S/.test(lines[i])) break;
				if (/^\s*#{1,2}\s+\S/.test(lines[i])) break;
				sectionLines.push(lines[i]);
				i++;
			}
			const text = sectionLines.join("\n");
			if (/(核心观点|支撑依据|数据|例子|待核验|风险)/.test(text)) blocks.push({
				title,
				lines: sectionLines,
				startLine: i
			});
			else if (blocks.length) break;
			else return null;
		}
		return blocks.length ? {
			blocks,
			endIndex: i
		} : null;
	}
	function renderInterviewCardsLight(blocks) {
		return `<div class="interview-cards-block">${blocks.map((blk) => {
			const groups = splitInterviewLineGroups(blk.lines.join("\n").trim());
			const claim = groups.claim.join("\n") || blk.title;
			const band = (label, values, kind) => {
				if (!values || !values.length) return "";
				return `<section class="interview-band ${kind}"><b>${label}</b><div>${renderMarkdownLite(values.join("\n"))}</div></section>`;
			};
			return `<article class="interview-card interview-card-light"><blockquote>${renderMarkdownLite(claim)}</blockquote><h4>${escapeHtml$1(blk.title)}</h4><div class="interview-bands">${band("支撑依据", groups.support, "support")}${band("数据/例子", groups.data, "data")}${band("风险/待核验", groups.risk, "risk")}</div></article>`;
		}).join("")}</div>`;
	}
	function renderInterviewCards(blocks) {
		return `<div class="interview-cards-block">${blocks.map((blk) => {
			const groups = splitInterviewLineGroups(blk.lines.join("\n").trim());
			const claim = groups.claim.join("\n") || blk.title;
			const band = (label, values, kind) => {
				if (!values || !values.length) return "";
				return `<section class="interview-band ${kind}"><b>${label}</b><div>${renderMarkdownLite(values.join("\n"))}</div></section>`;
			};
			return `<article class="interview-card"><div class="interview-kicker">观点块</div><blockquote>${renderMarkdownLite(claim)}</blockquote><h4>${escapeHtml$1(blk.title)}</h4><div class="interview-bands">${band("支撑依据", groups.support, "support")}${band("数据/例子", groups.data, "data")}${band("风险/待核验", groups.risk, "risk")}</div></article>`;
		}).join("")}</div>`;
	}
	const STEP_BLOCK_RE = /^[\s>*-]*【(步骤[一二三四五六七八九十百零\d]+|第[一二三四五六七八九十百零\d]+步|操作[一二三四五六七八九十百零\d]+)[^】]*】\s*(.*)/;
	function parseStepBlocks(lines, startIndex) {
		const steps = [];
		let i = startIndex;
		while (i < lines.length) {
			const m = lines[i].match(STEP_BLOCK_RE);
			if (m) {
				steps.push({
					marker: m[1],
					title: m[2] || m[1],
					lines: [],
					startLine: i
				});
				i++;
				while (i < lines.length) {
					if (STEP_BLOCK_RE.test(lines[i])) break;
					if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break;
					steps[steps.length - 1].lines.push(lines[i]);
					i++;
				}
			} else if (steps.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) break;
			else break;
		}
		return steps.length >= 2 ? {
			steps,
			endIndex: i
		} : null;
	}
	function parseNumberedStepList(lines, startIndex) {
		const intro = [];
		const steps = [];
		let i = startIndex;
		while (i < lines.length) {
			const numbered = String(lines[i] || "").match(/^\s*(?:[-*]\s*)?(\d+)[\.、]\s+\*\*([^*]+)\*\*[：:：]?\s*(.*)/);
			if (numbered) {
				const step = {
					marker: "步骤" + numbered[1],
					title: stripMdLabel(numbered[2]),
					lines: [],
					startLine: i
				};
				if (numbered[3]) step.lines.push(numbered[3]);
				i++;
				while (i < lines.length) {
					if (/^\s*(?:[-*]\s*)?\d+[\.、]\s+\*\*[^*]+\*\*/.test(lines[i])) break;
					if (/^\s*#{1,3}\s+\S/.test(lines[i])) break;
					step.lines.push(lines[i]);
					i++;
				}
				steps.push(step);
			} else {
				if (steps.length) break;
				intro.push(lines[i]);
				i++;
			}
		}
		return steps.length >= 2 ? {
			intro,
			steps,
			endIndex: i
		} : null;
	}
	function renderStepCards(steps) {
		return `<div class="step-cards-block">${steps.map((step, idx) => {
			const body = renderMarkdownLite(step.lines.join("\n").trim());
			return `<article class="step-card"><div class="step-num">${idx + 1}</div><div class="step-main"><h4>${escapeHtml$1(step.title)}</h4>${body ? `<div class="step-body">${body}</div>` : ""}</div></article>`;
		}).join("")}</div>`;
	}
	const TIMELINE_PHASE_RE = /^[\s>*-]*【((?:阶段[一二三四五六七八九十百零\d]+|第[一二三四五六七八九十百零\d]+阶段|(?:时期|纪元|朝代)[^】]{0,20}))】\s*(.*)/;
	const STRUCTURED_BLOCK_BOUNDARY_RE = /^\s*#{1,2}\s+\S/;
	function parseTimelineSections(lines, startIndex) {
		const sections = [];
		let i = startIndex;
		while (i < lines.length) {
			const m = lines[i].match(TIMELINE_PHASE_RE);
			if (m) {
				sections.push({
					marker: m[1],
					title: m[2] || m[1],
					lines: [],
					startLine: i
				});
				i++;
				while (i < lines.length) {
					if (TIMELINE_PHASE_RE.test(lines[i])) break;
					if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break;
					sections[sections.length - 1].lines.push(lines[i]);
					i++;
				}
			} else if (sections.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) break;
			else break;
		}
		return sections.length >= 2 ? {
			sections,
			endIndex: i
		} : null;
	}
	function extractParentheticalMeta(value) {
		const text = String(value || "");
		const match = text.match(/[（(]([^）)]+)[）)]/);
		if (!match) return {
			title: text.trim(),
			meta: ""
		};
		return {
			title: text.replace(match[0], "").trim(),
			meta: match[1].trim()
		};
	}
	function renderTimeline(sections) {
		return `<div class="timeline-block timeline-vertical">${sections.map((sec, idx) => {
			const body = renderMarkdownLite(sec.lines.join("\n").trim());
			const meta = extractParentheticalMeta(sec.title);
			const title = meta.title || sec.title || sec.marker;
			const metaChip = meta.meta ? `<span class="tl-date">${escapeHtml$1(meta.meta)}</span>` : "";
			return `<article class="tl-item"><div class="tl-rail"><span class="tl-dot" aria-hidden="true"></span></div><div class="tl-content"><header><span class="tl-marker">${escapeHtml$1(sec.marker)}</span>${metaChip}</header><h4>${escapeHtml$1(title)}</h4>${body ? `<div class="tl-body">${body}</div>` : ""}</div></article>`;
		}).join("")}</div>`;
	}
	function normalizeStructuredHeader(value) {
		return String(value || "").replace(/[*_`#]/g, "").replace(/[\s（）()【】\[\]：:、，,/\\·-]+/g, "").toLowerCase();
	}
	function classifyStructuredTable(headers) {
		const normalized = (headers || []).map(normalizeStructuredHeader);
		if (normalized.length === 2) {
			if (/(作者|视频|原文).*(说法|判断|观点|主张)|(说法|判断|观点|主张).*(作者|视频|原文)/.test(normalized[0]) && /(公开|客观|核查|事实|实际|出入|差异|证据|查证)/.test(normalized[1])) return "fact-check";
		}
		const assetSignals = normalized.filter((header) => /(股票名称|证券名称|标的名称|股票代码|证券代码|标的代码|^股票$|^标的$|^代码$|板块|行业|逻辑|估值|涨跌|涨幅|跌幅|pe|市盈率|成交额|市值)/.test(header));
		if (normalized.some((header) => /(股票名称|证券名称|标的名称|股票代码|证券代码|标的代码|^股票$|^标的$|^代码$)/.test(header)) && assetSignals.length >= 3) return "asset-grid";
		if (classifyEvidenceTable(headers)) return "evidence-grade";
		const glossaryKind = parseGlossaryTable({
			headers,
			rows: []
		});
		if (glossaryKind) return glossaryKind;
		return "table";
	}
	function parseStructuredMarkdownTable(lines, startIndex) {
		const headerLine = String(lines[startIndex] || "").trim();
		const separatorLine = String(lines[startIndex + 1] || "").trim();
		if (!headerLine.includes("|") || !/^\|?[-: |]*-[-: |]*\|?$/.test(separatorLine) || !separatorLine.includes("-")) return null;
		const parseRow = (row) => {
			const trimmed = String(row || "").trim();
			const cells = trimmed.split("|").map((cell) => cell.trim());
			if (trimmed.startsWith("|")) cells.shift();
			if (trimmed.endsWith("|")) cells.pop();
			return cells;
		};
		const headers = parseRow(headerLine);
		const rows = [];
		let nextIndex = startIndex + 2;
		while (nextIndex < lines.length && String(lines[nextIndex] || "").trim().includes("|")) {
			if ((String(lines[nextIndex] || "").trim().match(/\|/g) || []).length < 2) break;
			let cells = parseRow(lines[nextIndex]);
			while (cells.length < headers.length) cells.push("");
			rows.push(cells.slice(0, headers.length));
			nextIndex++;
		}
		return {
			headers,
			rows,
			nextIndex,
			sourceLines: lines.slice(startIndex, nextIndex)
		};
	}
	function renderStructuredCell(value) {
		return renderMarkdownLite(String(value || ""));
	}
	function stripMdLabel(value) {
		return String(value || "").replace(/^[-*\s]+/, "").replace(/\*\*/g, "").replace(/[：:]\s*$/, "").trim();
	}
	function compactPlainText(value, limit) {
		let text = stripMdLabel(value || "").replace(/<[^>]+>/g, "").replace(/[`*_>#-]/g, "").replace(/\s+/g, " ").trim();
		if (!limit || text.length <= limit) return text;
		return text.slice(0, limit).trim() + "…";
	}
	function classifyEvidenceTable(headers) {
		const normalized = (headers || []).map(normalizeStructuredHeader);
		const evidenceSignals = normalized.filter((h) => /(说法|论点|声称|主张|陈述|观点)/.test(h));
		const levelSignals = normalized.filter((h) => /(证据类型|证据|来源|确证|推测|分级|可信度|可靠性|可靠|证实|证伪|支持|反对|充分|不足)/.test(h));
		if (evidenceSignals.length >= 1 && levelSignals.length >= 1 && normalized.length >= 2) return "evidence-grade";
		return null;
	}
	function guessEvidenceLevel(cellText) {
		const t = String(cellText || "").toLowerCase();
		if (/确[定证认]|充分|强证|直接证据|已证实|科学共识|实验验证/.test(t)) return {
			level: "confirmed",
			label: "确证"
		};
		if (/推测|假说|可能|待验|间接|不够充分|尚无定论|有待/.test(t)) return {
			level: "speculated",
			label: "推测"
		};
		if (/争议|分歧|有争议|两面|矛盾/.test(t)) return {
			level: "debated",
			label: "有争议"
		};
		if (/反对|反驳|证伪|不可靠|缺乏|不足/.test(t)) return {
			level: "weak",
			label: "薄弱"
		};
		return {
			level: "unknown",
			label: "待核验"
		};
	}
	function splitEvidenceConfidence(cellText, fallbackLabel) {
		const text = stripMdLabel(cellText || "");
		let label = fallbackLabel || "";
		let reason = text;
		const match = text.match(/^(确证|推测\/假说|推测|假说|有争议|争议|薄弱|待核验)[（(]([^）)]+)[）)]$/);
		if (match) {
			label = match[1];
			reason = match[2];
		} else if (label && text.indexOf(label) === 0) reason = text.slice(label.length).replace(/^[：:，,、\s]+/, "").replace(/^[（(]|[）)]$/g, "");
		return {
			label,
			reason
		};
	}
	function renderEvidenceGradeTable(table) {
		const normalized = table.headers.map(normalizeStructuredHeader);
		let levelColIndex = normalized.findIndex((h) => /(确证|推测|可信度|可靠性|确定性|结论等级|证据等级|分级)/.test(h));
		if (levelColIndex < 0) levelColIndex = normalized.findIndex((h) => /(证据类型|证据|来源)/.test(h));
		const claimIndex = normalized.findIndex((h) => /(说法|论点|声称|主张|陈述|观点|证据事项)/.test(h));
		const primaryIndex = claimIndex >= 0 ? claimIndex : 0;
		return `<div class="evidence-grade-block ${table.headers.filter((_, i) => i !== primaryIndex && i !== levelColIndex).length >= 1 ? "evidence-row-list" : "evidence-card-grid"}">${table.rows.map((row) => {
			const levelCell = levelColIndex >= 0 ? row[levelColIndex] : "";
			const level = guessEvidenceLevel(levelCell);
			const claim = row[primaryIndex] || "";
			const confidence = splitEvidenceConfidence(levelCell, level.label);
			const cells = table.headers.map((header, i) => {
				if (i === primaryIndex || i === levelColIndex) return "";
				return `<div class="ev-source"><b>${escapeHtml$1(header)}</b><div>${renderStructuredCell(row[i])}</div></div>`;
			}).filter(Boolean).join("");
			return `<article class="ev-row ev-${level.level}"><div class="ev-main"><span class="ev-badge">${escapeHtml$1(confidence.label)}</span><strong>${renderStructuredCell(claim)}</strong></div><div class="ev-meta">${cells}${confidence.reason ? `<div class="ev-source ev-confidence"><b>可信度</b><div>${escapeHtml$1(confidence.reason)}</div></div>` : ""}</div></article>`;
		}).join("")}</div>`;
	}
	function renderFactCheckBlock(table) {
		return `<div class="fact-check-block">${table.rows.map((row) => {
			return `<div class="fact-check-row"><section class="fact-check-cell claim"><div class="fact-check-label">${escapeHtml$1(table.headers[0])}</div>${renderStructuredCell(row[0])}</section><section class="fact-check-cell fact"><div class="fact-check-label">${escapeHtml$1(table.headers[1])}</div>${renderStructuredCell(row[1])}</section></div>`;
		}).join("")}</div>`;
	}
	function renderAssetCardGrid(table) {
		const normalized = table.headers.map(normalizeStructuredHeader);
		const titleIndex = normalized.findIndex((header) => /(股票名称|证券名称|标的名称|^股票$|^标的$)/.test(header));
		const codeIndex = normalized.findIndex((header) => /(股票代码|证券代码|标的代码|^代码$)/.test(header));
		return `<div class="asset-card-grid">${table.rows.map((row) => {
			const title = row[titleIndex >= 0 ? titleIndex : codeIndex >= 0 ? codeIndex : 0] || "未命名标的";
			const code = codeIndex >= 0 && codeIndex !== titleIndex ? row[codeIndex] : "";
			const fields = table.headers.map((header, index) => {
				if (index === titleIndex || index === codeIndex) return "";
				return `<div class="asset-card-field"><span>${escapeHtml$1(header)}</span><div>${renderStructuredCell(row[index])}</div></div>`;
			}).join("");
			return `<article class="asset-analysis-card"><header><strong>${escapeHtml$1(title)}</strong>${code ? `<code>${escapeHtml$1(code)}</code>` : ""}</header>${fields}</article>`;
		}).join("")}</div>`;
	}
	function parseGlossaryTable(table) {
		const normalized = table.headers.map(normalizeStructuredHeader);
		if (normalized.length !== 2) return null;
		const termSignal = /(术语|概念|名词|名称|关键词)/;
		const defSignal = /(释义|定义|解释|含义|说明)/;
		if (termSignal.test(normalized[0]) && defSignal.test(normalized[1])) return "glossary";
		if (defSignal.test(normalized[0]) && termSignal.test(normalized[1])) return "glossary-rev";
		return null;
	}
	function renderGlossaryCards(table, direction) {
		const termIdx = direction === "glossary" ? 0 : 1;
		const defIdx = direction === "glossary" ? 1 : 0;
		return `<div class="glossary-block">${table.rows.map((row) => {
			const term = row[termIdx] || "";
			const definition = row[defIdx] || "";
			return `<details class="glossary-item"><summary><span class="glossary-title-row"><span class="glossary-term">${escapeHtml$1(term)}</span><span class="glossary-info">ⓘ</span></span><span class="glossary-preview">${escapeHtml$1(compactPlainText(definition, 44))}</span><span class="glossary-toggle">展开</span></summary><div class="glossary-def">${renderStructuredCell(definition)}</div></details>`;
		}).join("")}</div>`;
	}
	//#endregion
	//#region web/src/utils/sha256.js
	async function sha256Hex(text) {
		if (!globalThis.crypto?.subtle) return null;
		const data = new TextEncoder().encode(String(text ?? ""));
		const digest = await globalThis.crypto.subtle.digest("SHA-256", data);
		return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
	}
	//#endregion
	//#region web/src/utils/analysisComponents.js
	function getStructure(source) {
		let parsed = source?.content_json;
		if (typeof parsed === "string") try {
			parsed = JSON.parse(parsed);
		} catch {
			return null;
		}
		return parsed?.structure ?? null;
	}
	function getStructureComponents(source) {
		const structure = getStructure(source);
		if (structure?.status !== "completed") return null;
		const components = Array.isArray(structure.components) ? structure.components.filter((c) => c && typeof c === "object" && c.type !== "correction_notes") : [];
		return components.length ? components : null;
	}
	function getStructureInlineQuotes(structure) {
		if (structure?.status !== "completed") return [];
		return Array.isArray(structure.inline_quotes) ? structure.inline_quotes.filter((quote) => quote && typeof quote === "object") : [];
	}
	function decorateInlineQuotes(text, absoluteStart, quotes) {
		if (!quotes.length || !text) return text;
		const absoluteEnd = absoluteStart + text.length;
		const matches = quotes.filter((quote) => {
			const start = quote?.start_offset;
			const end = quote?.end_offset;
			const excerpt = quote?.excerpt;
			return Number.isInteger(start) && Number.isInteger(end) && start >= absoluteStart && end <= absoluteEnd && end > start && text.slice(start - absoluteStart, end - absoluteStart) === excerpt;
		}).sort((a, b) => b.start_offset - a.start_offset);
		let result = text;
		for (const quote of matches) {
			const start = quote.start_offset - absoluteStart;
			const end = quote.end_offset - absoluteStart;
			result = `${result.slice(0, start)}==${result.slice(start, end)}==${result.slice(end)}`;
		}
		return result;
	}
	function structureMode(source) {
		const raw = source?.content_json;
		let parsed = raw;
		if (typeof raw === "string") try {
			parsed = JSON.parse(raw);
		} catch {
			return "";
		}
		return String(parsed?.structure?.mode || "");
	}
	const COVERAGE_REPLACEABLE_TYPES = /* @__PURE__ */ new Set([
		"causal_chain",
		"timeline",
		"process_steps",
		"attribute_matrix",
		"role_relation",
		"paired_cards",
		"generic_progression",
		"generic_parallel",
		"generic_contrast",
		"insight_card"
	]);
	function hideUncoveredRelationInReading(source, component) {
		if (component?.type === "role_relation" && component.coverage == null) {
			const excerpt = component.anchor?.excerpt;
			const md = source?.content_markdown || "";
			if (typeof excerpt === "string" && excerpt.trim() && md.includes(excerpt) && md.indexOf(excerpt) === md.lastIndexOf(excerpt) && Array.isArray(component.items) && component.items.length >= 2 && new Set(component.items.map((row) => String(row?.role_name ?? "").trim())).size === component.items.length && component.items.every((row) => typeof row?.role_name === "string" && row.role_name.trim() && md.includes(row.role_name.trim()) && typeof row?.function === "string" && row.function.trim())) return false;
		}
		return structureMode(source) === "full_pipeline" && COVERAGE_REPLACEABLE_TYPES.has(component?.type) && component?.type !== "insight_card";
	}
	async function verifyArticleHash(markdown, components) {
		const hashes = components.map((c) => c?.anchor?.article_sha256).filter(Boolean);
		if (!hashes.length) return true;
		const actual = await sha256Hex(markdown);
		if (!actual) return true;
		return hashes.every((h) => h === actual);
	}
	const HEADING_LINE_RE = /^(#{1,6})\s+(.*?)\s*$/;
	function scanHeadings(md) {
		const headings = [];
		let offset = 0;
		let inCode = false;
		for (const line of md.split("\n")) {
			const trimmed = line.trim();
			if (trimmed.startsWith("```")) inCode = !inCode;
			if (!inCode) {
				const m = HEADING_LINE_RE.exec(trimmed);
				if (m) headings.push({
					text: m[2].replace(/\s*#+\s*$/, "").trim(),
					level: m[1].length,
					lineStart: offset
				});
			}
			offset += line.length + 1;
		}
		return headings;
	}
	function paragraphEnd(md, pos) {
		const rest = md.slice(pos);
		const m = /\n[ \t]*\n/.exec(rest);
		return m ? pos + m.index : md.length;
	}
	function resolveAnchorPosition(md, component, headings) {
		const anchor = component?.anchor;
		if (!anchor || typeof anchor !== "object") return null;
		const excerpt = typeof anchor.excerpt === "string" && anchor.excerpt ? anchor.excerpt : "";
		if (excerpt) {
			const idx = md.indexOf(excerpt);
			if (idx >= 0) return paragraphEnd(md, idx + excerpt.length);
		}
		const start = anchor.start_offset;
		const end = anchor.end_offset;
		if (Number.isInteger(start) && Number.isInteger(end) && end > start && end <= md.length) {
			if (!excerpt || md.slice(start, end) === excerpt) return paragraphEnd(md, end);
		}
		const path = Array.isArray(anchor.heading_path) ? anchor.heading_path : [];
		const last = String(path[path.length - 1] || "").trim();
		if (last) {
			const occ = Number.isInteger(anchor.heading_occurrence) && anchor.heading_occurrence > 0 ? anchor.heading_occurrence : 1;
			const matches = headings.filter((h) => h.text === last);
			const target = matches[occ - 1] || matches[0];
			if (target) {
				const next = headings.find((h) => h.lineStart > target.lineStart && h.level <= target.level);
				return next ? next.lineStart : md.length;
			}
		}
		return null;
	}
	async function resolveCoverage(md, component) {
		const cov = component?.coverage;
		if (!cov || typeof cov !== "object") return null;
		if (cov.schema_version !== "article-coverage-v1" || cov.mode !== "replace") return null;
		const start = cov.start_offset;
		const end = cov.end_offset;
		if (!Number.isInteger(start) || !Number.isInteger(end)) return null;
		if (!(start >= 0 && start < end && end <= md.length)) return null;
		if (md.slice(start, end) !== cov.excerpt) return null;
		if (typeof cov.article_sha256 === "string" && cov.article_sha256) {
			const actual = await sha256Hex(md);
			if (actual && cov.article_sha256 !== actual) return null;
		}
		return {
			start,
			end
		};
	}
	async function buildComponentPlan(source) {
		const md = String(source?.content_markdown || "");
		const structure = getStructure(source);
		const correctionCard = correctionNotesCard(structure);
		const correctionTail = correctionCard ? [correctionCard] : [];
		if (!md.trim()) return correctionCard ? {
			segments: [],
			tail: correctionTail,
			fallbacks: []
		} : null;
		const components = getStructureComponents(source);
		const inlineQuotes = getStructureInlineQuotes(structure);
		const ink = resolveNoteInk(source, md, components);
		if (!components && !inlineQuotes.length && !ink.length) return correctionCard ? {
			legacyBody: true,
			tail: correctionTail,
			fallbacks: []
		} : null;
		if (components && !await verifyArticleHash(md, components)) return {
			bodyOnly: true,
			markdown: decorateInlineQuotes(md, 0, inlineQuotes),
			tail: correctionTail
		};
		if (!components) return {
			segments: [{
				kind: "md",
				text: decorateInlineQuotes(md, 0, inlineQuotes)
			}],
			tail: correctionTail,
			fallbacks: [],
			ink
		};
		const headings = scanHeadings(md);
		const mounts = [];
		const tail = [];
		const fallbacks = [];
		const entries = [];
		for (let index = 0; index < components.length; index += 1) {
			const component = components[index];
			if (component.type === "concept_collection" || component.type === "stock_holdings_summary") {
				tail.push(component);
				continue;
			}
			const coverage = await resolveCoverage(md, component);
			entries.push({
				component,
				index,
				coverage,
				hidden: !coverage && hideUncoveredRelationInReading(source, component)
			});
		}
		const acceptedRanges = [];
		const byStart = entries.filter((e) => e.coverage && e.component.type !== "role_relation").sort((a, b) => a.coverage.start - b.coverage.start || a.index - b.index);
		let maxEnd = -1;
		for (const entry of byStart) {
			if (entry.coverage.start < maxEnd) {
				entry.coverage = null;
				entry.hidden = hideUncoveredRelationInReading(source, entry.component);
				continue;
			}
			maxEnd = entry.coverage.end;
			acceptedRanges.push(entry.coverage);
		}
		for (const entry of entries) {
			if (entry.component.type === "role_relation" && !entry.hidden) {
				tail.push(entry.component);
				continue;
			}
			if (entry.coverage) {
				mounts.push({
					position: entry.coverage.start,
					end: entry.coverage.end,
					component: entry.component,
					index: entry.index
				});
				continue;
			}
			if (entry.hidden) continue;
			let position = resolveAnchorPosition(md, entry.component, headings);
			if (position === null) {
				fallbacks.push({
					title: componentReadingTitle(entry.component, String(entry.component.title || "")),
					html: renderMarkdownLite(entry.component.fallback_markdown || "")
				});
				continue;
			}
			for (const range of acceptedRanges) if (position >= range.start && position < range.end) {
				position = range.end;
				break;
			}
			mounts.push({
				position,
				component: entry.component,
				index: entry.index
			});
		}
		mounts.sort((a, b) => a.position - b.position || a.index - b.index);
		const segments = [];
		let cursor = 0;
		for (const mount of mounts) {
			const pos = Math.max(cursor, Math.min(mount.position, md.length));
			const text = decorateInlineQuotes(md.slice(cursor, pos), cursor, inlineQuotes);
			if (text.trim()) segments.push({
				kind: "md",
				text
			});
			segments.push({
				kind: "component",
				component: mount.component
			});
			cursor = Number.isInteger(mount.end) ? Math.max(pos, mount.end) : pos;
		}
		const rest = decorateInlineQuotes(md.slice(cursor), cursor, inlineQuotes);
		if (rest.trim()) segments.push({
			kind: "md",
			text: rest
		});
		tail.sort((a, b) => Number(b.type === "role_relation") - Number(a.type === "role_relation"));
		if (correctionCard) tail.push(correctionCard);
		return {
			segments,
			tail,
			ink,
			fallbacks: fallbacks.filter((f) => f.html.trim())
		};
	}
	//#endregion
	//#region extension/reader/motions.js
	async function playableMotionCards(project, dynamic) {
		const analysis = Array.isArray(project?.analyses) ? project.analyses[0] : project?.analysis;
		if (!analysis || project?.classification?.knowledge_status === "non_knowledge" || project?.video?.sub_category === "非知识类" && project?.video?.sub_category_status === "not_recommended") return [];
		const articleSha256 = await sha256Hex(analysis.content_markdown || "");
		if (!articleSha256) throw new Error("当前环境不能核对动画来源，请到网页查看");
		const components = getStructureComponents(analysis) || [];
		const componentFingerprints = Object.create(null);
		for (const component of components) {
			if (!component.component_id || Object.hasOwn(componentFingerprints, component.component_id)) throw new Error("专题组件标识无效");
			componentFingerprints[component.component_id] = await sha256Hex(canonicalStringify(component));
		}
		const binding = {
			analysisId: analysis.id,
			articleSha256,
			componentFingerprints
		};
		const entries = (Array.isArray(dynamic) ? dynamic : []).filter((item) => item?.contentForm?.framework === "motion-picture-form/v2" && verifiedContentForm(item));
		const key = videoKey(project.video);
		if (!key) return [];
		return matchDynamicMotions(entries, binding).map((item) => ({
			title: item.title,
			artifactId: item.artifactId,
			videoKey: key
		}));
	}
	function createMotionEmbedController() {
		let frame = null;
		function destroy() {
			if (!frame) return;
			const old = frame;
			frame = null;
			old.src = "about:blank";
			old.removeAttribute("src");
			old.remove();
		}
		return {
			destroy,
			mount(container, server, item) {
				destroy();
				if (!container || !videoKey(item?.videoKey) || !/^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(item?.artifactId || "")) return null;
				const base = new URL(server);
				if (!["http:", "https:"].includes(base.protocol) || base.username || base.password) return null;
				const url = new URL(`/embed/motion/${encodeURIComponent(item.videoKey)}`, base.origin);
				url.searchParams.set("mode", "plugin");
				url.searchParams.set("artifact", item.artifactId);
				const next = container.ownerDocument.createElement("iframe");
				next.title = "重点动画：" + item.title;
				next.className = "blih-motion-embed";
				next.setAttribute("referrerpolicy", "no-referrer");
				next.setAttribute("sandbox", "allow-scripts allow-same-origin");
				next.src = url.href;
				frame = next;
				container.appendChild(next);
				return next;
			}
		};
	}
	//#endregion
	//#region extension/reader/component-renderer.js
	const LABELS = {
		insight_card: "核心洞见",
		causal_chain: "因果链",
		timeline: "时间线",
		process_steps: "步骤流程",
		attribute_matrix: MATRIX_READING_TITLE,
		role_relation: "角色职责",
		evidence_check: "证据分级",
		paired_cards: "对照",
		concept_collection: "关键概念",
		generic_progression: "递进",
		generic_parallel: "并列展开",
		generic_contrast: "对照",
		stock_holdings_summary: "股票与投资建议"
	};
	const REQUIRED = {
		[CORRECTION_NOTES_TYPE]: [
			"kind",
			"original",
			"explanation"
		],
		insight_card: ["statement"],
		causal_chain: [
			"label",
			"input_or_cause",
			"mechanism",
			"result"
		],
		timeline: [
			"time_or_stage",
			"title",
			"description"
		],
		process_steps: [
			"step_no",
			"title",
			"action"
		],
		attribute_matrix: ["object_name", "attributes"],
		role_relation: ["role_name", "function"],
		evidence_check: [
			"claim",
			"status",
			"explanation"
		],
		paired_cards: [
			"left_label",
			"left_content",
			"right_label",
			"right_content",
			"relation"
		],
		concept_collection: [
			"canonical_name",
			"context",
			"importance_reason"
		],
		generic_progression: ["title", "content"],
		generic_parallel: ["object_name", "fields"],
		generic_contrast: [
			"left_label",
			"left_content",
			"right_label",
			"right_content",
			"relation"
		],
		stock_holdings_summary: [
			"stock_name",
			"stock_code",
			"sector",
			"investment_logic",
			"period_change",
			"outlook_risk"
		]
	};
	const NESTED_TYPES = /* @__PURE__ */ new Set([
		"insight_card",
		"causal_chain",
		"timeline",
		"process_steps",
		"attribute_matrix",
		"role_relation",
		"evidence_check",
		"paired_cards"
	]);
	const STATUS = {
		verified: ["已确证", "verified"],
		supported: ["有支撑", "supported"],
		uncertain: ["待核验", "uncertain"],
		disputed: ["有争议", "disputed"],
		opinion: ["作者观点", "opinion"]
	};
	let serial = 0;
	const boundRoots = /* @__PURE__ */ new WeakSet();
	function valueText(value) {
		if (value == null) return "";
		if (typeof value === "string") return value;
		if (typeof value === "object") try {
			return JSON.stringify(value);
		} catch {
			return String(value);
		}
		return String(value);
	}
	function esc(value) {
		return valueText(value).replace(/[&<>"']/g, (char) => ({
			"&": "&amp;",
			"<": "&lt;",
			">": "&gt;",
			"\"": "&quot;",
			"'": "&#39;"
		})[char]);
	}
	function present(value) {
		return value != null && (typeof value !== "string" || value.trim() !== "");
	}
	function textBlock(value, className = "") {
		return `<div class="cc-text ${className}">${esc(value)}</div>`;
	}
	function field(label, value, className = "") {
		return present(value) ? `<div class="cc-field ${className}"><span class="cc-field-label">${esc(label)}</span>${textBlock(value)}</div>` : "";
	}
	function valid(component) {
		if (!component || typeof component !== "object" || !Object.hasOwn(REQUIRED, component.type)) return false;
		const items = component.items;
		if (!Array.isArray(items) || !items.length) return false;
		if (component.type === "attribute_matrix" && (items.length < 2 || !Array.isArray(component.columns) || !component.columns.length || component.columns.some((col) => !col?.key || !col?.label))) return false;
		if (component.type === "generic_parallel") return items.length >= 2 && items.every((item) => item && typeof item === "object" && present(item.object_name) && Array.isArray(item.fields) && item.fields.length && item.fields.every((f) => f && present(f.label) && present(f.content)));
		return items.every((item) => item && typeof item === "object" && REQUIRED[component.type].every((key) => present(item[key])));
	}
	function cell(attributes, key) {
		if (Array.isArray(attributes)) {
			const match = attributes.find((entry) => entry && entry.key === key);
			return match?.value ?? match?.content ?? match?.text ?? "";
		}
		return attributes && typeof attributes === "object" && Object.hasOwn(attributes, key) ? attributes[key] ?? "" : "";
	}
	function safeHref$1(value) {
		try {
			const url = new URL(valueText(value));
			return ["https:", "http:"].includes(url.protocol) ? esc(url.href) : "";
		} catch {
			return "";
		}
	}
	function refsHtml(component) {
		const refs = Array.isArray(component.source_refs) ? component.source_refs.filter((r) => r && typeof r === "object" && r.ref) : [];
		return refs.length ? `<footer class="cc-refs">${refs.map((r) => `<span>${esc(r.label ? `${valueText(r.label)} · ${valueText(r.ref)}` : r.ref)}</span>`).join("")}</footer>` : "";
	}
	function childHtml(children, owner, options) {
		if (!Array.isArray(children) || !children.length) return "";
		const parentLabel = [options.parentLabel, owner].filter(Boolean).join(" › ");
		return `<div class="cc-child-group" data-parent-label="${esc(parentLabel)}"><div class="cc-child-label">补充 · ${esc(parentLabel)}</div>${children.map((child) => renderComponent(child, {
			...options,
			depth: options.depth + 1,
			parentLabel
		})).join("")}</div>`;
	}
	function owner(component, item, index) {
		return item.label || item.title || item.object_name || item.role_name || (item.left_label && item.right_label ? `${valueText(item.left_label)} / ${valueText(item.right_label)}` : `${LABELS[component.type] || "内容"} ${index + 1}`);
	}
	function nested(component, item, index, options) {
		return NESTED_TYPES.has(component.type) ? childHtml(item.children, owner(component, item, index), options) : "";
	}
	function pairHtml(component, options) {
		return `<div class="cc-pairs">${component.items.map((item, index) => `<article class="cc-pair"><div class="cc-pair-relation"><span class="cc-field-label">关系</span>${textBlock(item.relation)}</div><div class="cc-pair-object cc-pair-left"><h4>${esc(item.left_label)}</h4>${textBlock(item.left_content)}</div><div class="cc-pair-object cc-pair-right"><h4>${esc(item.right_label)}</h4>${textBlock(item.right_content)}</div>${nested(component, item, index, options)}</article>`).join("")}</div>`;
	}
	function matrixHtml(component, options) {
		return `${`<div class="cc-table-scroll" tabindex="0" role="region" aria-label="要点对比表"><table><thead><tr><th scope="col">对象</th>${component.columns.map((col) => `<th scope="col">${esc(col.label)}</th>`).join("")}</tr></thead><tbody>${component.items.map((item) => `<tr><th scope="row">${esc(item.object_name)}</th>${component.columns.map((col) => `<td>${textBlock(present(cell(item.attributes, col.key)) ? cell(item.attributes, col.key) : "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`}${component.items.map((item, index) => nested(component, item, index, options)).join("")}`;
	}
	function conceptHtml(component) {
		const id = `cc-concepts-${++serial}`;
		return `<div class="cc-concept-buttons" aria-label="关键概念">${component.items.map((item, index) => `<button type="button" class="cc-concept-button" data-cc-action="concept" data-concept-index="${index}" aria-expanded="false" aria-controls="${id}-${index}">${esc(item.canonical_name)}${Array.isArray(item.aliases) && item.aliases.length ? `<small>${item.aliases.map(esc).join(" / ")}</small>` : ""}</button>`).join("")}</div>${component.items.map((item, index) => {
			const state = item.definition_status === "loading" ? "loading" : valueText(item.definition_snapshot).trim() ? "loaded" : "missing";
			const definition = state === "loading" ? "<p class=\"cc-concept-status\" role=\"status\">正在加载资料</p>" : state === "loaded" ? textBlock(item.definition_snapshot) : "";
			const href = safeHref$1(item.definition_source);
			const source = state === "loaded" ? href ? `<a href="${href}" target="_blank" rel="noopener noreferrer">资料来源</a>` : field("资料来源", present(item.definition_source) ? item.definition_source : "全局概念库") : "";
			return `<section id="${id}-${index}" class="cc-concept-panel" data-concept-panel="${index}" data-definition-state="${state}" hidden><h4>${esc(item.canonical_name)}</h4>${Array.isArray(item.aliases) && item.aliases.length ? field("别名", item.aliases.join(" / ")) : ""}${field("文中语境", item.context)}${field("为什么重要", item.importance_reason)}${definition}${source}</section>`;
		}).join("")}`;
	}
	function roleRelations(relations) {
		if (!present(relations)) return "";
		if (!Array.isArray(relations)) return field("关系", relations);
		return relations.length ? `<div class="cc-field cc-role-relations"><span class="cc-field-label">关系指向</span><ul>${relations.map((r) => r && typeof r === "object" ? `<li><strong>${esc(r.target_role)}</strong>${textBlock(r.relation)}</li>` : `<li>${esc(r)}</li>`).join("")}</ul></div>` : "";
	}
	function bodyHtml(component, options) {
		const items = component.items;
		switch (component.type) {
			case "insight_card": return `<div class="cc-insights">${items.map((item, i) => `<article class="cc-insight"><blockquote>${esc(item.statement)}</blockquote>${present(item.explanation) ? textBlock(item.explanation, "cc-explanation") : ""}${field("适用条件", item.conditions)}${nested(component, item, i, options)}</article>`).join("")}</div>`;
			case "causal_chain": return `<ol class="cc-causal">${items.map((item, i) => `<li><div class="cc-causal-heading"><span class="cc-order">${i + 1}</span><h4>${esc(item.label)}</h4></div><div class="cc-causal-fields">${field("起因", item.input_or_cause)}<span class="cc-direction" aria-label="因果方向向下">↓</span>${field("机制", item.mechanism)}<span class="cc-direction" aria-label="因果方向向下">↓</span>${field("结果", item.result)}${field("成立条件", item.conditions)}</div>${nested(component, item, i, options)}</li>`).join("")}</ol>`;
			case "timeline": return `<ol class="cc-timeline">${items.map((item, i) => `<li><div class="cc-time-rail" aria-hidden="true"></div><div class="cc-time-content"><div class="cc-time-stage">${esc(item.time_or_stage)}</div>${item.title === item.time_or_stage ? "" : `<h4>${esc(item.title)}</h4>`}${textBlock(item.description)}${field("背景", item.background)}${field("转折", item.turning_point)}${field("影响", item.impact)}</div>${nested(component, item, i, options)}</li>`).join("")}</ol>`;
			case "process_steps": return `<ol class="cc-steps">${items.map((item, i) => `<li><span class="cc-step-number">${esc(item.step_no)}</span><div class="cc-step-body"><h4>${esc(item.title)}</h4>${textBlock(item.action)}${field("目标", item.goal)}${field("产出", item.result)}${field("注意", item.cautions, "cc-caution")}</div>${nested(component, item, i, options)}</li>`).join("")}</ol>`;
			case "attribute_matrix": return matrixHtml(component, options);
			case "role_relation": return `<div class="cc-roles">${items.map((item, i) => `<article class="cc-role"><header><h4>${esc(item.role_name)}</h4>${present(item.identity) ? `<span class="cc-role-identity">${esc(item.identity)}</span>` : ""}</header>${field(component.coverage ? "职责" : "作用与立场", item.function)}${field("输入", item.inputs)}${field("输出", item.outputs)}${roleRelations(item.relations)}${nested(component, item, i, options)}</article>`).join("")}</div>`;
			case "evidence_check": return `<div class="cc-evidence-list">${items.map((item, i) => {
				const [label, kind] = STATUS[valueText(item.status).trim()] || [valueText(item.status) || "未知", "unknown"];
				return `<article class="cc-evidence cc-evidence-${kind}"><span class="cc-evidence-state">${esc(label)}</span><h4>${esc(item.claim)}</h4>${field("依据与说明", item.explanation)}${field("证据", item.evidence)}${field("来源", item.source)}${field("局限", item.limitations)}${nested(component, item, i, options)}</article>`;
			}).join("")}</div>`;
			case "paired_cards":
			case "generic_contrast": return pairHtml(component, options);
			case CORRECTION_NOTES_TYPE: return renderCorrectionNotes(items);
			case "concept_collection": return conceptHtml(component);
			case "generic_progression": return `<ol class="cc-progression">${items.map((item, i) => `<li><span class="cc-progression-order">${i + 1}</span><div><h4>${esc(item.title)}</h4>${textBlock(item.content)}</div></li>`).join("")}</ol>`;
			case "generic_parallel": return `<div class="cc-parallel">${items.map((item) => `<article><h4>${esc(item.object_name)}</h4><dl>${item.fields.map((f) => `<div>${f.label === "说明" && item.fields.length === 1 ? "" : `<dt>${esc(f.label)}</dt>`}<dd>${textBlock(f.content)}</dd></div>`).join("")}</dl></article>`).join("")}</div>`;
			case "stock_holdings_summary": return `<div class="cc-assets">${items.map((item) => {
				const state = item.position_status === "持仓/已操作" ? ["持仓/已操作", "holding"] : item.position_status === "非持仓建议" ? ["非持仓建议", "recommendation"] : [present(item.position_status) ? valueText(item.position_status) : "状态未说明", "unknown"];
				return `<article class="cc-asset"><header><h4>${esc(item.stock_name)}</h4><span class="cc-position cc-position-${state[1]}">${esc(state[0])}</span></header>${field("代码", item.stock_code)}${field("板块", item.sector)}${field("逻辑与估值", item.investment_logic)}${field("本期操作", item.period_change)}${field("预期与风险", item.outlook_risk)}</article>`;
			}).join("")}</div>`;
			default: return "";
		}
	}
	function rawComponent(component) {
		const seen = /* @__PURE__ */ new WeakSet();
		return JSON.stringify(component, (_, value) => {
			if (value && typeof value === "object") {
				if (seen.has(value)) return "[重复引用]";
				seen.add(value);
			}
			return value;
		}, 2);
	}
	function renderComponent(component, options = {}) {
		if (!component || typeof component !== "object" || Array.isArray(component)) return "";
		const depth = Number.isFinite(options.depth) ? options.depth : 0;
		const path = options._path || /* @__PURE__ */ new Set();
		const canRender = valid(component) && !path.has(component);
		const title = componentReadingTitle(component, present(component.title) ? component.title : LABELS[component.type] || "内容");
		const intro = present(component.intro_markdown) ? `<div class="cc-intro">${renderMarkdownLite(valueText(component.intro_markdown))}</div>` : "";
		path.add(component);
		const fallback = canRender ? "" : present(component.fallback_markdown) ? renderMarkdownLite(valueText(component.fallback_markdown)) : `<details class="cc-raw-fallback"><summary>查看已保存的结构内容</summary><pre class="original-source">${esc(rawComponent(component))}</pre></details>`;
		const body = canRender ? bodyHtml(component, {
			...options,
			depth,
			_path: path
		}) : `<div class="cc-fallback">${fallback}</div>`;
		path.delete(component);
		return `<section class="component-card cc-type-${esc(component.type)}${depth ? " cc-nested" : ""}" data-component-type="${esc(component.type)}" data-component-id="${esc(component.component_id || "")}" data-depth="${depth}" data-render-path="${canRender ? "body" : "fallback"}"><header class="cc-head"><h3>${esc(title)}</h3></header>${intro}${body}${refsHtml(component)}</section>`;
	}
	function bindComponentInteractions(root) {
		if (!root?.addEventListener || boundRoots.has(root)) return () => {};
		const owned = (card, selector) => [...card.querySelectorAll(selector)].filter((el) => el.closest(".component-card") === card);
		const onClick = (event) => {
			const button = event.target.closest?.("button[data-cc-action]");
			if (!button || !root.contains(button)) return;
			const card = button.closest(".component-card");
			if (!card) return;
			if (button.dataset.ccAction === "concept") {
				const expanded = button.getAttribute("aria-expanded") !== "true";
				owned(card, "[data-concept-panel]").forEach((panel) => {
					panel.hidden = !expanded || panel.dataset.conceptPanel !== button.dataset.conceptIndex;
				});
				owned(card, "[data-cc-action=\"concept\"]").forEach((b) => b.setAttribute("aria-expanded", String(expanded && b === button)));
			}
		};
		root.addEventListener("click", onClick);
		boundRoots.add(root);
		return () => {
			root.removeEventListener("click", onClick);
			boundRoots.delete(root);
		};
	}
	//#endregion
	//#region extension/reader/markdown-renderer.js
	function escapeHtml(text) {
		return String(text || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
	}
	function safeHref(raw) {
		const value = String(raw || "").trim();
		if (/^#[\w\-\u4e00-\u9fff]+$/.test(value)) return value;
		try {
			const url = new URL(value);
			return ["https:", "http:"].includes(url.protocol) ? url.href : "";
		} catch {
			return "";
		}
	}
	function formatText(value) {
		let t = escapeHtml(value);
		t = t.replace(/==([^=\n]+?)==/g, "<span class=\"analysis-inline-quote\">$1</span>").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)/g, "<em>$1</em>");
		return t.replace(/(^|[^\d])((?:\d{1,2}:)?\d{1,2}:\d{2})(?=\s|[：:]|$)/g, (match, prefix, time) => {
			const parts = time.split(":").map(Number);
			return `${prefix}<button type="button" class="time-link" data-seek="${parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : parts[0] * 60 + parts[1]}">${time}</button>`;
		});
	}
	function inlineFormat(text) {
		const raw = String(text || "");
		const pattern = /`([^`]+)`|\[([^\]\n]+)\]\(([^\s)]*(?:\([^\s)]*\)[^\s)]*)?)\)/g;
		let result = "", cursor = 0, match;
		while (match = pattern.exec(raw)) {
			result += formatText(raw.slice(cursor, match.index));
			if (match[1] !== void 0) result += `<code>${escapeHtml(match[1])}</code>`;
			else {
				const href = safeHref(match[3]);
				result += href ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${formatText(match[2])}</a>` : formatText(match[0]);
			}
			cursor = pattern.lastIndex;
		}
		return result + formatText(raw.slice(cursor));
	}
	function parseTableRow(row) {
		const trimmed = String(row || "").trim();
		const cells = trimmed.split("|").map((c) => c.trim());
		if (trimmed.startsWith("|")) cells.shift();
		if (trimmed.endsWith("|")) cells.pop();
		return cells;
	}
	function renderMarkdown$1(source = "") {
		const raw = String(source || "");
		if (!raw.trim()) return "";
		const lines = raw.split(/\r?\n/);
		const html = [];
		let i = 0;
		let listMode = null;
		const closeList = () => {
			if (listMode) {
				html.push(`</${listMode}>`);
				listMode = null;
			}
		};
		const openList = (mode) => {
			if (listMode === mode) return;
			closeList();
			html.push(`<${mode}>`);
			listMode = mode;
		};
		while (i < lines.length) {
			const text = lines[i].trim();
			if (!text) {
				closeList();
				i++;
				continue;
			}
			if (text.startsWith("```")) {
				closeList();
				const lang = text.slice(3).trim();
				i++;
				const codeLines = [];
				while (i < lines.length && !lines[i].trim().startsWith("```")) {
					codeLines.push(lines[i]);
					i++;
				}
				i++;
				html.push(`<pre class="code-block"><code class="language-${escapeHtml(lang)}">${escapeHtml(codeLines.join("\n"))}</code></pre>`);
				continue;
			}
			if (/^[-*_]{3,}$/.test(text)) {
				closeList();
				html.push("<hr>");
				i++;
				continue;
			}
			if (text.includes("|") && i + 1 < lines.length && /^\|?[-: |]*-[-: |]*\|?$/.test(lines[i + 1].trim()) && lines[i + 1].trim().includes("-")) {
				closeList();
				const headers = parseTableRow(text);
				i += 2;
				const bodyRows = [];
				while (i < lines.length && lines[i].trim().includes("|")) {
					const bodyLine = lines[i].trim();
					if ((bodyLine.match(/\|/g) || []).length < 2) break;
					bodyRows.push(parseTableRow(bodyLine));
					i++;
				}
				const columns = Math.max(headers.length, ...bodyRows.map((row) => row.length));
				while (headers.length < columns) headers.push("");
				let tableHtml = "<table class=\"md-table\"><thead><tr>";
				headers.forEach((h) => {
					tableHtml += `<th>${inlineFormat(h)}</th>`;
				});
				tableHtml += "</tr></thead><tbody>";
				bodyRows.forEach((row) => {
					tableHtml += "<tr>";
					Array.from({ length: columns }, (_, index) => row[index] || "").forEach((cell) => {
						tableHtml += `<td>${inlineFormat(cell)}</td>`;
					});
					tableHtml += "</tr>";
				});
				tableHtml += "</tbody></table>";
				html.push(tableHtml);
				continue;
			}
			if (text.startsWith("> ")) {
				closeList();
				const quoteLines = [];
				while (i < lines.length && lines[i].trim().startsWith(">")) {
					quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
					i++;
				}
				html.push(`<blockquote>${quoteLines.map(inlineFormat).join("<br>")}</blockquote>`);
				continue;
			}
			if (text.startsWith("##### ")) {
				closeList();
				html.push(`<h5>${inlineFormat(text.slice(6))}</h5>`);
				i++;
				continue;
			}
			if (text.startsWith("#### ")) {
				closeList();
				html.push(`<h4>${inlineFormat(text.slice(5))}</h4>`);
				i++;
				continue;
			}
			if (text.startsWith("### ")) {
				closeList();
				html.push(`<h3>${inlineFormat(text.slice(4))}</h3>`);
				i++;
				continue;
			}
			if (text.startsWith("## ")) {
				closeList();
				html.push(`<h2>${inlineFormat(text.slice(3))}</h2>`);
				i++;
				continue;
			}
			if (text.startsWith("# ")) {
				closeList();
				html.push(`<h1>${inlineFormat(text.slice(2))}</h1>`);
				i++;
				continue;
			}
			if (/^\d+[.)]\s+/.test(text)) {
				openList("ol");
				html.push(`<li value="${text.match(/^\d+/)[0]}">${inlineFormat(text.replace(/^\d+[.)]\s+/, ""))}</li>`);
				i++;
				continue;
			}
			if (/^[-*]\s+/.test(text)) {
				openList("ul");
				html.push(`<li>${inlineFormat(text.slice(2))}</li>`);
				i++;
				continue;
			}
			closeList();
			html.push(`<p>${inlineFormat(text)}</p>`);
			i++;
		}
		closeList();
		return html.join("");
	}
	//#endregion
	//#region web/src/utils/paragraphDisplay.js
	function stripParagraphLead(markdown) {
		const raw = String(markdown || "");
		const notice = raw.match(/^> 时间定位由系统[^\n]*\n\s*/)?.[0] || "";
		return notice + raw.slice(notice.length).replace(/^(?:\s*#{1,6}\s*(?:分段概要|B站官方摘要|B站官方段落摘要|分析站模拟段落摘要|模拟B站段落摘要|站内整理(?:段落摘要)?|段落总结|概要|摘要)\s*#*\s*(?:\n|$))+/, "").trim();
	}
	function extractParagraphOverview(markdown) {
		const lines = String(markdown || "").split(/\r?\n/);
		let start = -1;
		let level = 0;
		let fence = "";
		for (let index = 0; index < lines.length; index += 1) {
			const line = lines[index];
			const fenced = line.match(/^\s*(`{3,}|~{3,})/);
			if (fenced) {
				if (!fence) fence = fenced[1][0];
				else if (fence === fenced[1][0]) fence = "";
				continue;
			}
			if (fence) continue;
			const atx = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
			const setext = index + 1 < lines.length && /^\s*(?:=+|-+)\s*$/.test(lines[index + 1]) && line.trim();
			const heading = atx ? {
				level: atx[1].length,
				text: atx[2],
				next: index + 1
			} : setext ? {
				level: lines[index + 1].trim()[0] === "=" ? 1 : 2,
				text: line.trim(),
				next: index + 2
			} : null;
			if (!heading) continue;
			if (start >= 0 && heading.level <= level) return lines.slice(start, index).join("\n").trim();
			const title = heading.text.replace(/[*_`]/g, "").trim();
			if (start < 0 && /^(?:总体)?(?:概要|摘要)(?:\s*[（(].*[）)])?$/.test(title)) {
				start = heading.next;
				level = heading.level;
				index = heading.next - 1;
			}
		}
		return start >= 0 ? lines.slice(start).join("\n").trim() : "";
	}
	function desktopParagraphOverview(paragraph, original, outlineSummary) {
		if (!paragraph?.outline?.length) return stripParagraphLead(original);
		const overview = paragraph.overview;
		if (!(overview?.id != null && overview.id === paragraph.outline_summary?.id) && original !== outlineSummary) return stripParagraphLead(original);
		const parsed = parseSummaryJson(overview?.content_json);
		return [parsed?.summary, parsed?.raw?.model_result?.summary].find((value) => typeof value === "string" && value.trim())?.trim() || extractParagraphOverview(original);
	}
	//#endregion
	//#region extension/reader/index.js
	const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
		"&": "&amp;",
		"<": "&lt;",
		">": "&gt;",
		"\"": "&quot;",
		"'": "&#39;"
	})[c]);
	const wrap = (html) => `<div class="blih-reading-content"><div class="reading-prose note-reading">${html}</div></div>`;
	function json(value) {
		if (typeof value !== "string") return value;
		try {
			return JSON.parse(value);
		} catch {
			return null;
		}
	}
	function serialize(value) {
		const seen = /* @__PURE__ */ new WeakSet();
		try {
			return JSON.stringify(value, (_, item) => {
				if (item && typeof item === "object") {
					if (seen.has(item)) return "[重复引用]";
					seen.add(item);
				}
				return item;
			}, 2) ?? "";
		} catch {
			return String(value ?? "");
		}
	}
	function savedStructure(raw) {
		if (raw == null) return "";
		const parsed = json(raw);
		if (parsed && typeof parsed === "object" && Object.keys(parsed).length === 0) return "";
		const stored = typeof raw === "string" ? raw : serialize(raw);
		return stored.trim() ? `<details class="original-material" data-reading-original><summary>原始已保存结构</summary><pre class="original-source">${escape(stored)}</pre></details>` : "";
	}
	function renderMarkdown(md) {
		return wrap(renderMarkdown$1(String(md ?? "")));
	}
	async function renderAnalysis(analysis) {
		const source = analysis && typeof analysis === "object" ? analysis : { content_markdown: typeof analysis === "string" ? analysis : "" };
		const text = String(source.content_markdown || source.content_text || "");
		const normalized = {
			...source,
			content_markdown: text
		};
		let body = "", plan;
		try {
			plan = await buildComponentPlan(normalized);
		} catch {
			plan = null;
		}
		if (plan) {
			if (plan.legacyBody) body = renderAnalysisRichBody(text);
			else if (plan.bodyOnly) body = renderMarkdown$1(plan.markdown || text);
			else body = plan.segments.map((segment) => segment.kind === "md" ? `<div class="markdown-region">${renderMarkdown$1(segment.text)}</div>` : renderComponent(segment.component)).join("");
			if (plan.tail?.length) body += "<aside class=\"note-appendix\" aria-label=\"笔记附页\"><div class=\"note-divider\">笔记附页</div>" + plan.tail.map((component) => renderComponent(component)).join("") + "</aside>";
			body += (plan.fallbacks || []).map((fallback) => `<section class="unresolved-fallback">${fallback.title ? `<h3>${escape(fallback.title)}</h3>` : ""}${fallback.html}</section>`).join("");
		} else if (text.trim()) body = renderAnalysisRichBody(text);
		else {
			const components = getStructureComponents(source);
			body = components ? `<p class="reading-muted">暂无正文，以下为已保存的结构内容。</p>${components.map((component) => renderComponent(component)).join("")}` : "<p class=\"reading-empty\">暂无专题解读正文。</p>" + savedStructure(source.content_json);
		}
		if (plan?.ink?.length) return wrap(`<div data-note-ink="${escape(JSON.stringify(plan.ink))}">${body}</div>`);
		return wrap(body);
	}
	const bindings = /* @__PURE__ */ new WeakMap();
	function bind(root) {
		if (!root?.querySelectorAll) return () => {};
		if (bindings.has(root)) bindings.get(root)();
		const cleanups = (root.matches?.(".blih-reading-content") ? [root] : [...root.querySelectorAll(".blih-reading-content")]).map((container) => {
			container.querySelectorAll("table.md-table").forEach((table) => {
				if (table.parentElement?.classList.contains("table-scroll")) return;
				const wrapper = table.ownerDocument.createElement("div");
				wrapper.className = "table-scroll";
				wrapper.tabIndex = 0;
				wrapper.setAttribute("role", "region");
				wrapper.setAttribute("aria-label", "完整表格，可左右滑动");
				table.before(wrapper);
				wrapper.append(table);
			});
			container.querySelectorAll("pre.code-block").forEach((pre) => {
				pre.tabIndex = 0;
				pre.setAttribute("aria-label", "完整代码，可左右滑动");
			});
			container.querySelectorAll("[data-note-ink]").forEach((page) => {
				let ink;
				try {
					ink = JSON.parse(page.dataset.noteInk);
				} catch {
					return;
				}
				applyNoteInk(page, ink);
			});
			return bindComponentInteractions(container);
		});
		const cleanup = () => {
			cleanups.forEach((fn) => fn());
			if (bindings.get(root) === cleanup) bindings.delete(root);
		};
		bindings.set(root, cleanup);
		return cleanup;
	}
	//#endregion
	exports.bind = bind;
	exports.createMotionEmbedController = createMotionEmbedController;
	exports.desktopParagraphOverview = desktopParagraphOverview;
	exports.groupTranscript = groupTranscript;
	exports.playableMotionCards = playableMotionCards;
	exports.readingChapters = readingChapters;
	exports.readingGuide = readingGuide;
	exports.renderAnalysis = renderAnalysis;
	exports.renderMarkdown = renderMarkdown;
	exports.searchTranscript = searchTranscript;
	exports.storedReadingChapters = storedReadingChapters;
	exports.transcriptOriginal = transcriptOriginal;
	exports.transcriptTime = transcriptTime;
	return exports;
})({});
