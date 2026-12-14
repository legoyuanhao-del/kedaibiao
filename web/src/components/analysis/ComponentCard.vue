<script setup>
import { CORRECTION_NOTES_TYPE, renderCorrectionNotes } from '@/utils/correctionNotes.js'
import { MATRIX_READING_TITLE, componentReadingTitle } from '@/utils/componentReadingTitle.js'
// 结构组件通用外壳：标题 / intro / 类型分发 / 降级 / source_refs。
// 字段定义以 docs/task-kimi-component-render.md §3–§6 为准。
import { computed, inject, provide } from 'vue'
import { renderMarkdownLite } from '@/utils/analysisRender.js'
import InsightCard from './InsightCard.vue'
import CausalChain from './CausalChain.vue'
import TimelineBlock from './TimelineBlock.vue'
import ProcessSteps from './ProcessSteps.vue'
import AttributeMatrix from './AttributeMatrix.vue'
import RoleRelation from './RoleRelation.vue'
import EvidenceCheck from './EvidenceCheck.vue'
import PairedCards from './PairedCards.vue'
import ConceptCollection from './ConceptCollection.vue'
import GenericProgression from './GenericProgression.vue'
import GenericParallel from './GenericParallel.vue'
import GenericContrast from './GenericContrast.vue'
import StockHoldingsSummary from './StockHoldingsSummary.vue'

const props = defineProps({
  component: { type: Object, required: true },
  nested: { type: Boolean, default: false },
})

const BODY_BY_TYPE = {
  insight_card: InsightCard,
  causal_chain: CausalChain,
  timeline: TimelineBlock,
  process_steps: ProcessSteps,
  attribute_matrix: AttributeMatrix,
  role_relation: RoleRelation,
  evidence_check: EvidenceCheck,
  paired_cards: PairedCards,
  concept_collection: ConceptCollection,
  generic_progression: GenericProgression,
  generic_parallel: GenericParallel,
  generic_contrast: GenericContrast,
  stock_holdings_summary: StockHoldingsSummary,
}

const TYPE_LABEL = {
  insight_card: '核心洞见',
  causal_chain: '因果链',
  timeline: '时间线',
  process_steps: '步骤流程',
  attribute_matrix: MATRIX_READING_TITLE,
  role_relation: '角色职责',
  evidence_check: '证据分级',
  paired_cards: '对照',
  concept_collection: '关键概念',
  generic_progression: '递进',
  generic_parallel: '并列展开',
  generic_contrast: '对照',
  stock_holdings_summary: '股票与投资建议',
}

// 各类型的必有字段（任务书 §4）；缺失 → 整体降级 fallback_markdown。
const REQUIRED_FIELDS = {
  insight_card: ['statement'],
  causal_chain: ['label', 'input_or_cause', 'mechanism', 'result'],
  timeline: ['time_or_stage', 'title', 'description'],
  process_steps: ['step_no', 'title', 'action'],
  attribute_matrix: ['object_name', 'attributes'],
  role_relation: ['role_name', 'function'],
  evidence_check: ['claim', 'status', 'explanation'],
  paired_cards: ['left_label', 'left_content', 'right_label', 'right_content', 'relation'],
  concept_collection: ['canonical_name', 'context', 'importance_reason'],
  generic_progression: ['title', 'content'],
  generic_parallel: ['object_name', 'fields'],
  generic_contrast: ['left_label', 'left_content', 'right_label', 'right_content', 'relation'],
  stock_holdings_summary: ['stock_name', 'stock_code', 'sector', 'investment_logic', 'period_change', 'outlook_risk'],
}

function fieldPresent(value) {
  if (value === null || value === undefined) return false
  if (typeof value === 'string') return value.trim() !== ''
  if (Array.isArray(value) || typeof value === 'object') return true
  return true
}

const bodyComponent = computed(() => BODY_BY_TYPE[props.component?.type] || null)
const typeLabel = computed(() => TYPE_LABEL[props.component?.type] || String(props.component?.type || '组件'))
const visibleTitle = computed(() => componentReadingTitle(props.component, String(props.component?.title || '').trim() || typeLabel.value))
const parentPath = inject('mobileReadingPath', computed(() => []))
provide('mobileReadingPath', computed(() => [...parentPath.value, visibleTitle.value]))

const itemsValid = computed(() => {
  const c = props.component
  if (!bodyComponent.value) return false
  const items = Array.isArray(c?.items) ? c.items : []
  if (!items.length) return false
  if (c.type === 'attribute_matrix') {
    const cols = Array.isArray(c.columns) ? c.columns : []
    // 属性矩阵至少需要两个被比较对象。一行“矩阵”既不构成比较，历史异常数据
    // 也会在表格布局中看似空白；降级为 fallback，确保读者仍能看到原文。
    if (items.length < 2 || !cols.length || cols.some((col) => !col?.key || !col?.label)) return false
  }
  if (c.type === 'generic_parallel') {
    return items.length >= 2 && items.every((item) =>
      item && typeof item === 'object'
      && fieldPresent(item.object_name)
      && Array.isArray(item.fields) && item.fields.length
      && item.fields.every((field) => field && fieldPresent(field.label) && fieldPresent(field.content)),
    )
  }
  const required = REQUIRED_FIELDS[c.type] || []
  return items.every((item) => item && typeof item === 'object' && required.every((f) => fieldPresent(item[f])))
})

const correctionHtml = computed(() => props.component.type === CORRECTION_NOTES_TYPE
  ? renderCorrectionNotes(props.component.items)
  : '')

const introHtml = computed(() =>
  props.component?.intro_markdown ? renderMarkdownLite(props.component.intro_markdown) : '',
)
const fallbackHtml = computed(() => renderMarkdownLite(props.component?.fallback_markdown || ''))

const refs = computed(() =>
  (Array.isArray(props.component?.source_refs) ? props.component.source_refs : []).filter(
    (r) => r && typeof r === 'object' && r.ref,
  ),
)

function refText(ref) {
  return ref.label ? `${ref.label} · ${ref.ref}` : String(ref.ref)
}
</script>

<template>
  <section
    class="component-card"
    :class="[`cc-type-${component.type}`, { 'cc-is-nested': nested }]"
    :data-component-type="component.type"
  >
    <header class="cc-head">
      <span class="cc-title">{{ visibleTitle }}</span>
    </header>
    <div v-if="introHtml" class="cc-intro" v-html="introHtml" />
    <div v-if="correctionHtml" v-html="correctionHtml" />
    <component :is="bodyComponent" v-else-if="bodyComponent && itemsValid" :component="component" />
    <div v-else-if="fallbackHtml" class="cc-fallback" v-html="fallbackHtml" />
    <footer v-if="refs.length" class="cc-refs">
      <span v-for="(ref, idx) in refs" :key="idx" class="cc-ref-chip">{{ refText(ref) }}</span>
    </footer>
  </section>
</template>

<style scoped>
.component-card {
  --component-ground: var(--paper-note);
  --component-edge: var(--paper-secondary-line);
  --component-heading: var(--paper-link);
  --component-stripe: var(--paper-note-stripe);
  margin: 12px 0;
  border: 1px solid var(--component-edge, var(--line, #e3e5e7));
  border-radius: 12px;
  background: var(--component-ground, var(--surface, #fff));
  box-shadow: var(--component-stripe, none);
  padding: 18px 22px;
  min-width: 0;
  container-type: inline-size;
}
.cc-type-process_steps, .cc-type-attribute_matrix, .cc-type-concept_collection,
.cc-type-role_relation, .cc-type-causal_chain, .cc-type-generic_progression {
  --component-ground: var(--paper-method);
  --component-edge: var(--paper-method-line);
  --component-heading: var(--paper-method-ink);
  --component-stripe: none;
}
.cc-type-paired_cards, .cc-type-generic_contrast, .cc-type-evidence_check {
  --component-ground: var(--paper-contrast);
  --component-edge: var(--paper-contrast-line);
  --component-heading: var(--paper-contrast-ink);
  --component-stripe: none;
}
.cc-is-nested {
  margin: 0;
  border-radius: 8px;
}
.cc-type-generic_progression,
.cc-type-generic_parallel,
.cc-type-generic_contrast {
  border-style: dashed;
  border-color: var(--component-edge, #cbd6da);
  box-shadow: none;
  background: var(--component-ground, #fcfdfd);
  padding: 10px 12px;
}
.cc-is-nested.cc-type-generic_progression,
.cc-is-nested.cc-type-generic_parallel,
.cc-is-nested.cc-type-generic_contrast {
  border-width: 0;
  border-left: 2px solid var(--paper-secondary-line, #b7d6e1);
  border-radius: 0;
  background: transparent;
  padding: 4px 0 4px 10px;
}
.cc-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 11px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--paper-line, #f0f1f2);
}
.cc-title {
  font-size: 1.0625rem;
  font-weight: 800;
  color: var(--component-heading, var(--t1, #18191c));
}
.cc-intro {
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--t2, #61666d);
  margin-bottom: 12px;
}
.cc-intro :deep(p) { margin: 0 0 6px; }
.cc-intro :deep(p:last-child) { margin-bottom: 0; }
.cc-fallback {
  font-size: 0.8125rem;
  line-height: 1.7;
  color: var(--t1, #18191c);
}
.cc-fallback :deep(p) { margin: 0 0 8px; }
.cc-fallback :deep(p:last-child) { margin-bottom: 0; }
.cc-refs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}
.cc-ref-chip {
  font-size: 0.6875rem;
  color: var(--t3, #9499a0);
  background: var(--surface-2, #f6f7f8);
  border: 1px solid var(--line-2, #f1f2f3);
  padding: 2px 8px;
  border-radius: 999px;
}

@container (max-width: 680px) {
  .component-card { padding: 14px 16px; }
}

:global(html[data-theme="warm-paper"] .reader-shell :is(.cc-type-timeline, .cc-type-stock_holdings_summary, .cc-type-generic_parallel)) {
  --component-heading: var(--ui-note-ink);
  border-left: 3px solid var(--ui-note-rule);
  box-shadow: none;
}
:global(html[data-theme="warm-paper"] .reader-shell .cc-type-insight_card) {
  --component-ground: var(--ui-conclusion);
  --component-edge: var(--ui-conclusion);
  --component-heading: var(--ui-conclusion-ink);
  --component-stripe: none;
}
:global(html[data-theme="warm-paper"] .reader-shell .cc-type-insight_card > .cc-head) {
  border: 0;
  padding-bottom: 0;
}
:global(html[data-theme="warm-paper"] .reader-shell .cc-type-insight_card > :is(.cc-intro, .cc-fallback)) {
  color: var(--ui-conclusion-ink);
}
</style>
