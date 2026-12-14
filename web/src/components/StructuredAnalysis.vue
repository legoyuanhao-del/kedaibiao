<script setup>
import '@/styles/mobile-reading.css'
import '@/styles/reading-notes.css'
import { computed, inject, nextTick, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { setChapterExpanded, resetChapterFold } from '@/utils/chapterFold.js'
import { renderAnalysisRichBody } from '@/utils/analysisRender.js'
import { applyNoteInk } from '@/utils/noteInk.js'
import { buildComponentPlan } from '@/utils/analysisComponents.js'
import MarkdownRenderer from './MarkdownRenderer.vue'
import ComponentCard from './analysis/ComponentCard.vue'

const props = defineProps({
  source: { type: Object, default: null },
  anchorPrefix: { type: String, default: '' },
  highlightTerm: { type: String, default: '' },
})

const mobile = inject('mobileDetailReading', ref(false))
const bodyRef = ref(null)
const foldUnits = new Map()

// 组件模式：structure.status=completed 且 components 非空时，正文纯 Markdown 分段渲染 + 组件卡片插入；
// 否则 plan=null，走既有 renderAnalysisRichBody 启发式兜底（二选一，不叠加）。
const plan = ref(null)
const planReady = ref(false)
let planToken = 0
watch(
  () => [props.source?.content_markdown, props.source?.content_json],
  async () => {
    const token = ++planToken
    planReady.value = false
    const next = await buildComponentPlan(props.source)
    if (token !== planToken) return
    plan.value = next
    planReady.value = true
  },
  { immediate: true },
)

const markdown = computed(() => String(props.source?.content_markdown || ''))

const content = computed(() => {
  const md = markdown.value
  return md.trim() ? renderAnalysisRichBody(md) : ''
})

const meta = computed(() => {
  const s = props.source
  if (!s) return []
  let modelLine = s.model_name ? `模型：${s.model_name}` : ''
  // C7：回退可见化——写作 pass 实际走了备用模型时，署名显示「（由 X 回退）」；
  // 旧数据没有 fallback_used / 未回退时不额外展示。
  let fb = s.fallback_used
  if (fb === undefined || fb === null) {
    try {
      const cj = typeof s.content_json === 'string' ? JSON.parse(s.content_json) : (s.content_json || {})
      fb = cj?.model_meta?.fallback_used
    } catch {
      fb = undefined
    }
  }
  if (fb === true && modelLine) {
    const planned = [s.planned_provider, s.planned_model].filter(Boolean).join('/')
    modelLine += planned ? `（由 ${planned} 回退）` : '（发生模型回退）'
  }
  return [
    modelLine,
    s.created_by_display ? `作者：${s.created_by_display}` : '',
    s.created_at ? `时间：${s.created_at}` : '',
  ].filter(Boolean)
})

function decorateBody() {
  const root = bodyRef.value
  if (!root) return
  root.querySelectorAll('mark.review-focus').forEach((mark) => mark.replaceWith(mark.textContent || ''))
  const anchors = props.source?.sections || []
  if (props.anchorPrefix && Array.isArray(anchors)) {
    root.querySelectorAll('h1, h2, h3, h4, h5').forEach((heading) => {
      // 目录折叠按钮是运行时附加的，不应参与原有章节标题的锚点匹配。
      const title = Array.from(heading.childNodes)
        .filter((node) => !(node instanceof Element && node.classList.contains('analysis-fold-toggle')))
        .map((node) => node.textContent || '')
        .join('')
        .trim()
      const matched = anchors.find((section) => String(section?.title || '').trim() === title)
      if (matched?.section_id) heading.id = `${props.anchorPrefix}${matched.section_id}`
    })
  }
  setupHeadingFolds(root)
  applyNoteInk(root, plan.value?.ink)
  const needle = String(props.highlightTerm || '').trim()
  if (!needle) return
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let node = walker.nextNode()
  const lowerNeedle = needle.toLocaleLowerCase()
  while (node) {
    const value = node.nodeValue || ''
    const index = value.toLocaleLowerCase().indexOf(lowerNeedle)
    if (index >= 0 && node.parentElement?.tagName !== 'MARK') {
      const range = document.createRange()
      range.setStart(node, index)
      range.setEnd(node, index + needle.length)
      const mark = document.createElement('mark')
      mark.className = 'review-focus'
      range.surroundContents(mark)
      mark.scrollIntoView({ behavior: 'smooth', block: 'center' })
      break
    }
    node = walker.nextNode()
  }
}

function headingLevel(node) {
  return Number(String(node.tagName || '').slice(1)) || 6
}

function setupHeadingFolds(root) {
  foldUnits.clear()
  root.querySelectorAll('.analysis-fold-toggle').forEach((button) => { resetChapterFold(button); button.remove() })
  root.querySelectorAll('.analysis-fold-hidden').forEach((node) => node.classList.remove('analysis-fold-hidden'))
  // 仅折叠文章的一级章节（Markdown 的 h2，即 1 / 2 / 3…）。
  // 1.1、2.3 这类小节只负责阅读定位，不能各自再形成一层折叠。
  const headings = Array.from(root.querySelectorAll('h2')).filter(
    (node) => !node.closest('.component-card, .sa-section-head'),
  )
  const units = Array.from(root.querySelectorAll('h1, h2, h3, h4, h5, p, ul, ol, table, pre, blockquote, hr, section.component-card, .cc-unresolved')).filter(
    (node) => node.matches('.component-card') || !node.closest('.component-card'),
  )
  headings.forEach((heading, index) => {
    const id = `fold-${index}`
    const start = units.indexOf(heading)
    const level = headingLevel(heading)
    if (start < 0) return
    const targets = []
    for (let pos = start + 1; pos < units.length; pos += 1) {
      const unit = units[pos]
      if (unit.closest('.note-appendix')) break
      if (/^H[1-5]$/.test(unit.tagName) && headingLevel(unit) <= level) break
      targets.push(unit)
    }
    if (!targets.length) return
    foldUnits.set(id, targets)
    heading.classList.add('analysis-fold-heading')
    const button = document.createElement('button')
    button.type = 'button'
    button.className = 'analysis-fold-toggle'
    button.dataset.foldId = id
    button.dataset.foldTitle = heading.textContent.trim()
    button.setAttribute('aria-expanded', 'true')
    button.setAttribute('aria-label', `收起本节：${button.dataset.foldTitle}`)
    const icon = document.createElement('span')
    icon.className = 'analysis-fold-icon'
    icon.setAttribute('aria-hidden', 'true')
    icon.textContent = '−'
    button.append(icon)
    heading.append(button)
  })
}

function onBodyClick(event) {
  const button = event.target instanceof Element ? event.target.closest('.analysis-fold-toggle') : null
  if (!button) return
  const id = button.dataset.foldId
  const targets = foldUnits.get(id)
  if (!targets) return
  const collapsed = button.getAttribute('aria-expanded') === 'false'
  setChapterExpanded(button, targets, collapsed)
}

async function refreshDecoration() {
  await nextTick()
  decorateBody()
}

onMounted(refreshDecoration)
onBeforeUnmount(() => bodyRef.value?.querySelectorAll('.analysis-fold-toggle').forEach(resetChapterFold))
watch(() => [content.value, plan.value, props.highlightTerm, props.anchorPrefix], refreshDecoration)
</script>

<template>
  <div v-if="!planReady" class="empty">加载中…</div>
  <div v-else-if="plan" class="struct-analysis">
    <div ref="bodyRef" class="analysis-body" :class="{ 'note-reading': !plan.legacyBody }" @click="onBodyClick">
      <div v-if="plan.legacyBody" v-html="content" />
      <MarkdownRenderer v-else-if="plan.bodyOnly" :source="plan.markdown || markdown" />
      <template v-else>
        <template v-for="(seg, idx) in plan.segments" :key="idx">
          <MarkdownRenderer v-if="seg.kind === 'md'" :source="seg.text" />
          <ComponentCard v-else :component="seg.component" />
        </template>
      </template>
      <aside v-if="plan.tail?.length" class="note-appendix" :class="{ 'note-reading': plan.legacyBody }" aria-label="笔记附页">
        <div class="note-divider">笔记附页</div>
        <ComponentCard v-for="(c, idx) in plan.tail" :key="`tail-${c.component_id || idx}`" :component="c" />
      </aside>
      <template v-if="!plan.bodyOnly">
        <div v-for="(f, idx) in plan.fallbacks" :key="`fb-${idx}`" class="cc-unresolved">
          <p v-if="f.title" class="cc-unresolved-title">{{ f.title }}</p>
          <div v-html="f.html" />
        </div>
      </template>
    </div>
    <details v-if="mobile && plan.legacyBody" class="mobile-original-material">
      <summary>展开完整原文对照</summary>
      <pre>{{ markdown }}</pre>
    </details>
    <div v-if="meta.length" class="meta">
      <span v-for="(m, idx) in meta" :key="idx">{{ m }}</span>
    </div>
  </div>
  <div v-else-if="!content" class="empty">暂无结构化内容</div>
  <div v-else class="struct-analysis">
    <div ref="bodyRef" class="analysis-body" v-html="content" @click="onBodyClick" />
    <details v-if="mobile" class="mobile-original-material">
      <summary>展开完整原文对照</summary>
      <pre>{{ markdown }}</pre>
    </details>
    <div v-if="meta.length" class="meta">
      <span v-for="(m, idx) in meta" :key="idx">{{ m }}</span>
    </div>
  </div>
</template>

<style scoped>
/* 结构化正文与嵌套组件共用的角色色。 */
.struct-analysis {
  --line: var(--ui-line);
  --line-2: var(--paper-soft, #f1f2f3);
  --surface: var(--ui-card);
  --surface-2: var(--ui-soft);
  --t1: var(--ui-text);
  --t2: var(--ui-secondary);
  --t3: var(--ui-muted);
  --pink: var(--ui-accent);
  --pink-soft: var(--ui-accent-soft);
  --pink-press: var(--ui-accent-hover);
  --blue: var(--ui-second);
  --blue-soft: var(--ui-secondary-soft);
  --green: var(--ui-success);
  --green-soft: var(--ui-success-soft);
  --amber: var(--paper-second, #f59f00);
  --amber-soft: var(--paper-secondary-soft, #fff3cd);
  --red: var(--paper-error, #f85f4e);
  --red-soft: var(--paper-accent-soft, #fee2e2);
  --purple: var(--paper-contrast-ink, #8b5cf6);
  --purple-soft: var(--paper-contrast, #f3e8ff);
  --indigo: var(--paper-method-ink, #6366f1);
  --indigo-soft: var(--paper-method, #eef2ff);
  --sh-sm: 0 2px 6px var(--ui-shadow);

  display: flex;
  flex-direction: column;
  gap: 12px;
}
.analysis-body {
  /* 正文尺寸固定为 V4 的最大正文尺寸，不受详情页/对比页容器继承影响。 */
  container-type: inline-size;
  font-family: "PingFang SC", "Microsoft YaHei", sans-serif;
  font-size: 0.9375rem;
  line-height: 1.9;
}
.empty {
  padding: 24px 0;
  text-align: center;
  color: var(--ui-muted);
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 0.75rem;
  color: var(--ui-muted);
  padding: 4px 2px;
}

/* 组件模式：anchor 对不上的组件降级为普通段落（任务书 §6） */
.cc-unresolved {
  margin: 12px 0;
  font-size: 0.8125rem;
  line-height: 1.7;
  color: var(--t1);
}
.cc-unresolved-title {
  margin: 0 0 4px;
  font-size: 0.75rem;
  font-weight: 700;
  color: var(--t3);
}
.cc-unresolved :deep(p) { margin: 0 0 8px; }
.cc-unresolved :deep(p:last-child) { margin-bottom: 0; }

/* ---- ts-unit section wrapper ---- */
:deep(.ts-unit) {
  margin: 16px 0 22px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  overflow: hidden;
  box-shadow: var(--sh-sm);
}
:deep(.ts-unit-head) {
  padding: 12px 16px 9px;
  background: linear-gradient(180deg, var(--surface-2), var(--surface));
  border-bottom: 1px solid var(--line-2);
}
:deep(.ts-unit-head h2) { margin: 0; font-size: 1.125rem; color: var(--t1); }
:deep(.ts-unit-head h3) { margin: 0; font-size: 1.0625rem; color: var(--t1); }
:deep(.ts-unit-head h4) { margin: 0; font-size: 0.9375rem; color: var(--t1); }
:deep(.ts-unit-body) {
  padding: 12px 16px 16px;
  line-height: 1.7;
  color: var(--t1);
}
:deep(.ts-heading-only) {
  margin: 22px 0 8px;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

/* 段落金句：仍在原句位置，只作轻量强调，不占整行。 */
:deep(.analysis-inline-quote) {
  display: inline;
  margin: 0 2px;
  padding: 1px 5px;
  border: 1px solid var(--ui-accent-line);
  border-radius: 4px;
  background: var(--paper-accent-soft, #fff6f8);
  color: var(--t1);
  font-weight: 700;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}

/* ---- level-2 section cards (Vue early style) ---- */
:deep(.sa-section) {
  margin: 14px 0;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--ui-card);
  overflow: hidden;
}
:deep(.sa-section:first-child) { margin-top: 0; }
:deep(.sa-section-head) {
  padding: 12px 14px;
  background: var(--ui-soft);
  border-left: 4px solid var(--pink);
}
:deep(.sa-section-head h2) { margin: 0; font-size: 1.0rem; font-weight: 700; color: var(--ui-text); }
:deep(.sa-section-body) {
  padding: 12px 14px;
  line-height: 1.7;
}
:deep(.sa-type-evidence-grade .sa-section-head) { border-left-color: var(--green); }
:deep(.sa-type-timeline .sa-section-head) { border-left-color: var(--amber); }
:deep(.sa-type-glossary .sa-section-head) { border-left-color: var(--blue); }

/* ---- common markdown lite inside ---- */
.analysis-body :deep(p) { margin: 0 0 10px; font-size: 0.9375rem; line-height:1.9; }
.analysis-body :deep(p:last-child) { margin-bottom: 0; }
.analysis-body :deep(ul),
.analysis-body :deep(ol) { margin: 0 0 10px 18px; padding: 0; }
.analysis-body :deep(li) { margin-bottom: 4px; }
.analysis-body :deep(h1) { margin: 0 0 20px; font-size: 1.625rem; line-height:1.35; font-weight:800; color:var(--t1); }
.analysis-body :deep(h2) { margin:28px 0 12px; padding-left:12px; border-left:4px solid var(--pink); font-size: 1.5rem; line-height:1.4; font-weight:800; color:var(--t1); }
.analysis-body :deep(h3) { margin:18px 0 9px; padding-left:10px; border-left:2px solid var(--ui-accent-line); font-size: 1.0625rem; line-height:1.45; font-weight:800; color:var(--t1); }
.analysis-body :deep(h4) { margin:14px 0 8px; padding-left:9px; border-left:2px solid var(--ui-accent-line); font-size: 0.9375rem; line-height:1.5; font-weight:800; color:var(--t1); }
.analysis-body :deep(h5) { margin:12px 0 7px; font-size: 0.875rem; line-height:1.5; font-weight:800; color:var(--t1); }
:deep(.analysis-fold-heading) { position:relative; padding-inline-end:34px !important; cursor:pointer; }
:deep(.analysis-fold-heading a) { position:relative; z-index:2; }
:deep(.analysis-fold-toggle) { position:absolute; inset:0; width:100%; height:100%; display:flex; align-items:center; justify-content:flex-end; padding:2px; border:0; border-radius:4px; background:transparent; color:var(--t3); font:inherit; cursor:pointer; }
:deep(.analysis-fold-icon) { display:inline-flex; align-items:center; justify-content:center; flex:none; width:22px; height:22px; border:1px solid var(--line); border-radius:50%; background:var(--surface); font-size:16px; line-height:1; }
:deep(.analysis-fold-toggle:hover) { border-color:var(--pink); color:var(--pink-press); }
:deep(.analysis-fold-toggle:focus-visible) { outline:2px solid var(--blue); outline-offset:2px; }
:deep(.analysis-fold-hidden) { display:none !important; }
.analysis-body :deep(blockquote) {
  margin: 0 0 10px;
  padding: 8px 14px;
  border-left: 3px solid var(--indigo);
  background: transparent;
  color: var(--t1);
}
.analysis-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.75rem;
  padding: 1px 4px;
  background: var(--paper-soft, #f1f2f3);
  border-radius: 4px;
}
.analysis-body :deep(pre.code-block) {
  background: var(--ui-soft);
  padding: 14px;
  border-radius: 8px;
  overflow: auto;
  margin: 0 0 14px;
}
.analysis-body :deep(.finance-up) { color: var(--paper-accent-hover, #d9363e); font-weight: 700; }
.analysis-body :deep(.finance-down) { color: var(--paper-success, #0f8f4d); font-weight: 700; }
.analysis-body :deep(.summary-time-link) {
  color: var(--blue);
  text-decoration: underline;
  cursor: pointer;
  background: none;
  border: none;
  padding: 0;
  font: inherit;
}

/* ---- viewpoint card ---- */
:deep(.viewpoint-card-light) {
  border: 1px solid var(--line-2);
  border-radius: 10px;
  background: var(--surface);
  padding: 14px 16px;
}
:deep(.viewpoint-card-light .vp-claim) {
  margin: 0 0 10px;
  padding: 0 0 0 14px;
  border-left: 3px solid var(--indigo);
  background: transparent;
  color: var(--t1);
  font-size: 0.9375rem;
  line-height: 1.7;
  font-weight: 650;
}
:deep(.viewpoint-card-light .vp-claim p) { margin: 0; }
:deep(.vp-bands) {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px;
}
:deep(.vp-band) {
  min-width: 0;
  padding: 9px 10px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px solid transparent;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t2);
}
:deep(.vp-band.support) { background: var(--paper-method, #f7fbff); border-color: var(--paper-line, #d8eef8); }
:deep(.vp-band.data) { background: var(--paper-soft, #fff9f1); border-color: var(--paper-secondary-line, #f4e2c2); }
:deep(.vp-band.risk) { background: var(--paper-accent-soft, #fff5f8); border-color: var(--paper-line, #ffd9e4); }
:deep(.vp-band b) { display: block; margin-bottom: 4px; font-size: 0.75rem; color: var(--t3); }
:deep(.viewpoint-parent) { margin-bottom: 6px; }
:deep(.viewpoint-children) {
  margin-top: 10px;
  padding-left: 16px;
  border-left: 3px solid var(--pink-soft);
}

/* ---- logic chain / ring cards ---- */
:deep(.logic-chain) {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0;
  margin: 14px 0;
}
:deep(.logic-card) {
  position: relative;
  border: 1px solid var(--line);
  border-left: 4px solid var(--pink);
  border-radius: 10px;
  background: var(--surface);
  box-shadow: var(--sh-sm);
  overflow: hidden;
}
:deep(.logic-card.speculative) {
  border-left-color: var(--amber);
  background: var(--paper-soft, #fffbeb);
}
:deep(.logic-card.speculative)::after {
  content: '推测';
  position: absolute;
  top: 8px;
  right: 10px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--amber);
  color: #fff;
  font-size: 0.625rem;
  font-weight: 800;
}
:deep(.logic-card .lc-title) {
  padding: 10px 14px;
  background: var(--pink-soft);
  color: var(--t1);
  font-weight: 700;
  font-size: 0.875rem;
  border-bottom: 1px solid var(--line);
}
:deep(.logic-card.speculative .lc-title) { background: var(--paper-secondary-soft, #fef3c7); color: var(--paper-link, #92400e); }
:deep(.logic-card .lc-intro) {
  padding: 8px 14px;
  color: var(--t2);
  font-size: 0.8125rem;
  border-bottom: 1px dashed var(--line);
}
:deep(.logic-card .lc-field) {
  display: grid;
  grid-template-columns: 64px 1fr;
  gap: 10px;
  padding: 10px 14px;
  align-items: start;
  border-top: 1px solid var(--surface-2);
}
:deep(.logic-card .lc-label) {
  font-size: 0.75rem;
  font-weight: 700;
  text-align: center;
  padding: 3px 0;
  border-radius: 6px;
  color: #fff;
  line-height: 1.4;
}
:deep(.lc-claim .lc-label) { background: var(--pink); }
:deep(.lc-mech .lc-label) { background: var(--paper-link, #3b82f6); }
:deep(.lc-evid .lc-label) { background: var(--paper-success, #10b981); }
:deep(.lc-nature .lc-label) { background: var(--amber); }
:deep(.logic-card .lc-text) {
  min-width: 0;
  color: var(--t1);
  font-size: 0.8125rem;
  line-height: 1.7;
}
:deep(.logic-card .lc-text p) { margin: 4px 0; }
:deep(.logic-card .lc-text ul),
:deep(.logic-card .lc-text ol) { margin: 4px 0; padding-left: 18px; }
:deep(.logic-arrow) {
  align-self: center;
  color: var(--pink);
  font-size: 1.25rem;
  line-height: 1;
  padding: 4px 0;
}
:deep(.logic-chain-frame) {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface-2);
  padding: 14px 16px;
  margin-top: 10px;
}
:deep(.logic-chain-nested) { margin: 0; }
:deep(.logic-chain-nested .logic-card) { box-shadow: none; }

/* ---- interview cards ---- */
:deep(.interview-cards-block) { display: grid; gap: 14px; }
:deep(.interview-card) {
  position: relative;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--surface);
  padding: 16px 18px 14px;
  box-shadow: var(--sh-sm);
}
:deep(.interview-kicker) {
  margin-bottom: 6px;
  width: max-content;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--indigo-soft);
  color: var(--indigo);
  font-size: 0.6875rem;
  font-weight: 800;
}
:deep(.interview-card blockquote) {
  margin: 0 0 8px;
  padding: 0 0 0 14px;
  border-left: 3px solid var(--indigo);
  background: transparent;
  color: var(--t1);
  font-size: 0.875rem;
  line-height: 1.6;
}
:deep(.interview-card h4) { margin: 0 0 8px; font-size: 0.875rem; color: var(--t2); }
:deep(.interview-bands) {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px;
}
:deep(.interview-band) {
  min-width: 0;
  padding: 9px 10px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px solid transparent;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t2);
}
:deep(.interview-band.support) { background: var(--paper-method, #f7fbff); border-color: var(--paper-line, #d8eef8); }
:deep(.interview-band.data) { background: var(--paper-soft, #fff9f1); border-color: var(--paper-secondary-line, #f4e2c2); }
:deep(.interview-band.risk) { background: var(--paper-accent-soft, #fff5f8); border-color: var(--paper-line, #ffd9e4); }
:deep(.interview-band b) { display: block; margin-bottom: 4px; font-size: 0.75rem; color: var(--t3); }

/* ---- 旧正文兜底：步骤流程 ----
 * 旧文章由 analysisRender 识别；视觉仍须和 V4 的正式步骤组件保持一致。 */
:deep(.step-cards-block) {
  position: relative;
  display: grid;
  gap: 0;
  margin-left: 10px;
  padding-left: 28px;
}
:deep(.step-cards-block)::before {
  content: '';
  position: absolute;
  left: 5px;
  top: 16px;
  bottom: 16px;
  border-left: 2px solid var(--ui-accent-line);
}
:deep(.step-card) {
  position: relative;
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  border: 0;
  border-radius: 0;
  background: transparent;
  padding: 7px 0 18px;
  box-shadow: none;
}
:deep(.step-num) {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--pink-soft);
  color: var(--pink-press);
  font-size: 0.75rem;
  font-weight: 900;
}
:deep(.step-main h4) { margin: 2px 0 4px; font-size: 0.875rem; color: var(--t1); }
:deep(.step-main .step-body) { font-size: 0.8125rem; line-height: 1.75; color: var(--t1); }
:deep(.step-main .step-body p) { margin: 4px 0; }

/* ---- 旧正文兜底：时间线 ----
 * 禁止保留旧的粉色大号编号圆点；V4 是细灰轴 + 9px 小圆点。 */
:deep(.timeline-block) {
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}
:deep(.timeline-vertical) { margin-left: 10px; padding: 0 0 0 20px; border-left: 2px solid var(--paper-line, #dce5e8); }
:deep(.timeline-vertical .tl-item) {
  display: grid;
  grid-template-columns: 0 minmax(0, 1fr);
  gap: 0;
  position: relative;
  padding: 0 0 15px;
}
:deep(.timeline-vertical .tl-rail) { position: relative; }
:deep(.tl-dot) {
  position: absolute;
  left: -26px;
  top: 5px;
  display: block;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--blue);
  box-shadow: none;
}
:deep(.timeline-vertical .tl-item:nth-child(even) .tl-dot) { background: var(--pink); }
:deep(.tl-content header) { display: inline; margin: 0; }
:deep(.tl-marker) {
  font-size: 0.8125rem;
  font-weight: 800;
  color: var(--t1);
  background: transparent;
  padding: 0;
  border-radius: 0;
}
:deep(.tl-date) {
  margin-left: 7px;
  font-size: 0.75rem;
  font-weight: 700;
  color: var(--paper-link, #087ea4);
  background: transparent;
  padding: 0;
  border-radius: 0;
}
:deep(.tl-content h4) { display: inline; margin: 0; font-size: 0.8125rem; color: var(--t1); }
:deep(.tl-content h4::before) { content: '　'; }
:deep(.tl-body) { margin-top: 4px; font-size: 0.8125rem; line-height: 1.7; color: var(--t1); }

/* ---- evidence grade ---- */
:deep(.evidence-grade-block) { display: grid; gap: 8px; }
:deep(.evidence-row-list .ev-row) {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) minmax(420px, 1.35fr);
  gap: 14px;
  align-items: stretch;
}
:deep(.evidence-card-grid) { grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }
:deep(.ev-row) {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  padding: 10px 12px;
  box-shadow: var(--sh-sm);
}
:deep(.ev-main) { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 9px; align-items: start; }
:deep(.ev-badge) {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 46px;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  font-size: 0.75rem;
  font-weight: 800;
}
:deep(.ev-confirmed) { border-left: 4px solid var(--green); }
:deep(.ev-confirmed .ev-badge) { background: var(--green-soft); color: var(--green); }
:deep(.ev-speculated) { border-left: 4px solid var(--amber); }
:deep(.ev-speculated .ev-badge) { background: var(--amber-soft); color: var(--paper-link, #a05a00); }
:deep(.ev-debated) { border-left: 4px solid var(--purple); }
:deep(.ev-debated .ev-badge) { background: var(--purple-soft); color: var(--paper-contrast-ink, #6d28d9); }
:deep(.ev-weak) { border-left: 4px solid var(--red); }
:deep(.ev-weak .ev-badge) { background: var(--red-soft); color: var(--paper-accent-hover, #b91c1c); }
:deep(.ev-unknown) { border-left: 4px solid var(--line); }
:deep(.ev-unknown .ev-badge) { background: var(--surface-2); color: var(--t2); }
:deep(.ev-meta) { display: grid; gap: 8px; }
:deep(.ev-source) { font-size: 0.8125rem; line-height: 1.6; }
:deep(.ev-source b) { display: block; font-size: 0.75rem; color: var(--t3); margin-bottom: 2px; }

/* ---- fact check ---- */
:deep(.fact-check-block) {
  display: grid;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: linear-gradient(180deg, var(--ui-card), var(--paper-soft, #fafbfc));
}
:deep(.fact-check-row) { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }
:deep(.fact-check-cell) {
  min-width: 0;
  padding: 13px 15px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  font-size: 0.8125rem;
  line-height: 1.65;
}
:deep(.fact-check-cell.claim) { border-left: 4px solid var(--pink); }
:deep(.fact-check-cell.fact) { border-left: 4px solid var(--blue); }
:deep(.fact-check-label) { font-size: 0.75rem; font-weight: 700; color: var(--t3); margin-bottom: 6px; }

/* ---- asset grid ---- */
/* asset-card-* 类名同时被 analysis/StockHoldingsSummary.vue 复用（其自身不写 CSS），勿按本文件引用误判为未使用 */
:deep(.asset-card-grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }
:deep(.asset-analysis-card) {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: var(--sh-sm);
  overflow: hidden;
}
:deep(.asset-analysis-card header) {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  background: linear-gradient(180deg, var(--ui-card), var(--paper-soft, #fff7fa));
  border-bottom: 1px solid var(--line-2);
}
:deep(.asset-analysis-card header strong) { font-size: 0.9375rem; color: var(--t1); }
:deep(.asset-analysis-card header code) {
  font-size: 0.75rem;
  padding: 2px 6px;
  background: var(--paper-soft, #f1f2f3);
  border-radius: 4px;
  color: var(--t2);
}
:deep(.asset-card-field) {
  display: grid;
  grid-template-columns: minmax(74px, auto) minmax(0, 1fr);
  gap: 10px;
  padding: 9px 14px;
  border-top: 1px solid var(--line-2);
  align-items: start;
  font-size: 0.8125rem;
}
:deep(.asset-card-field span) { color: var(--t3); }

/* ---- glossary ---- */
:deep(.glossary-block) {
  display: grid;
  grid-template-columns: repeat(auto-fill, 180px);
  gap: 12px;
  align-items: start;
  justify-content: start;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface-2);
}
:deep(.glossary-item) {
  width: 180px;
  min-height: 112px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  overflow: hidden;
  box-shadow: var(--sh-sm);
}
:deep(.glossary-item[open]) { border-color: var(--blue); box-shadow: 0 4px 16px var(--paper-shadow, rgba(0, 174, 236, 0.12)); }
:deep(.glossary-item summary) { cursor: pointer; list-style: none; padding: 10px 12px; }
:deep(.glossary-item summary::-webkit-details-marker) { display: none; }
:deep(.glossary-title-row) { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
:deep(.glossary-term) {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 700;
  font-size: 0.8125rem;
  color: var(--t1);
}
:deep(.glossary-info) { color: var(--blue); font-size: 0.75rem; }
:deep(.glossary-preview) {
  font-size: 0.75rem;
  line-height: 1.5;
  color: var(--t2);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  margin-top: 4px;
}
:deep(.glossary-toggle) { font-size: 0.6875rem; color: var(--blue); margin-top: 4px; display: block; }
:deep(.glossary-def) { padding: 9px 14px 12px; font-size: 0.8125rem; line-height: 1.65; color: var(--t2); background: var(--ui-card); }
:deep(mark.review-focus) { padding: 0 2px; border-radius: 2px; background: var(--paper-secondary-soft, #fff0b8); }

@container (max-width: 680px) {
  :deep(.evidence-row-list .ev-row) { grid-template-columns: 1fr; }
  :deep(.logic-card .lc-field) { grid-template-columns: 1fr; gap: 4px; }
  :deep(.logic-card .lc-label) { justify-self: start; padding: 3px 10px; }
}
</style>
