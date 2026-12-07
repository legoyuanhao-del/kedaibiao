<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useJobStore } from '@/stores/jobs.js'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'
import { listVideos } from '@/api/videos.js'
import { listPromptTemplates } from '@/api/promptTemplates.js'
import { getPublicConfig } from '@/api/config.js'
import { setVideoSubCategory } from '@/api/videos.js'
import {
  listCompareRuns,
  getCompareRun,
  createCompareRun,
  annotateCompareRun,
  listCompareDrafts,
  promoteCompareDraft,
  deleteCompareDraft,
  listSubCategoryUnclassified,
  generateSubCategory,
  listSubCategoryDrafts,
  promoteSubCategoryDraft,
  deleteSubCategoryDraft,
} from '@/api/admin.js'

const jobStore = useJobStore()

const draftsRaw = ref([])
const videos = ref([])
const templates = ref([])
const config = ref({})
const runs = ref([])
const currentRun = ref(null)
const unclassified = ref([])
const autoDrafts = ref([])
const minClusterSize = ref(3)
const loading = ref(false)
const status = ref('')

const selectedCategory = ref('')
const selectedDraftId = ref('')
const selectedCreator = ref('')
const selectedVideoId = ref('')
const rightKind = ref('existing_analysis')
const rightTemplateId = ref('')
const leftModel = ref('')
const rightModel = ref('')
const historyCategory = ref('')
const classifyName = ref('')

const annotationForms = ref({ left: { snippet: '', comment: '' }, right: { snippet: '', comment: '' } })

function draftKey(d) {
  return [String(d.sub_category || '').trim(), String(d.content || '').replace(/\r\n/g, '\n').trim()].join('\n---\n')
}

const visibleDrafts = computed(() => {
  const grouped = new Map()
  for (const d of draftsRaw.value) {
    const key = draftKey(d)
    if (!grouped.has(key)) grouped.set(key, [])
    grouped.get(key).push(d)
  }
  const out = []
  for (const group of grouped.values()) {
    group.sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
    const keep = { ...group[0] }
    keep._duplicate_ids = group.map((item) => Number(item.id)).filter(Boolean).sort((a, b) => a - b)
    keep._duplicate_count = group.length
    out.push(keep)
  }
  return out.sort((a, b) => Number(b.id || 0) - Number(a.id || 0))
})

const categories = computed(() => {
  const set = new Set(visibleDrafts.value.map((d) => d.sub_category).filter(Boolean))
  return Array.from(set)
})

const filteredDrafts = computed(() => {
  if (!selectedCategory.value) return visibleDrafts.value
  return visibleDrafts.value.filter((d) => d.sub_category === selectedCategory.value)
})

const filteredVideos = computed(() => {
  if (!selectedCreator.value) return videos.value
  return videos.value.filter((v) => (v.creator_name || '未知UP主') === selectedCreator.value)
})

const creators = computed(() => {
  const set = new Set(videos.value.map((v) => v.creator_name || '未知UP主'))
  return Array.from(set)
})

const models = computed(() => {
  const cfg = config.value || {}
  const task = (cfg.tasks || {}).deep_analysis || {}
  const providerId = task.provider || cfg.active_provider
  const vendor = (cfg.vendors || {})[providerId] || {}
  const list = (vendor.models || []).slice()
  const selected = task.model || vendor.model || list[0] || ''
  if (selected && !list.includes(selected)) list.unshift(selected)
  return { list, selected }
})

const selectedDraft = computed(() => visibleDrafts.value.find((d) => String(d.id) === String(selectedDraftId.value)))

watch(models, (m) => {
  if (!leftModel.value && m.list.length) leftModel.value = m.selected || m.list[0]
  if (!rightModel.value && m.list.length) rightModel.value = m.selected || m.list[0]
}, { immediate: true })

watch(selectedCategory, () => {
  const first = filteredDrafts.value[0]
  selectedDraftId.value = first ? String(first.id) : ''
})

watch(filteredDrafts, (list) => {
  if (!selectedDraftId.value && list.length) selectedDraftId.value = String(list[0].id)
})

watch(selectedDraft, (d) => {
  classifyName.value = d ? d.sub_category : ''
})

async function loadAll() {
  loading.value = true
  status.value = ''
  try {
    const [draftsRes, videosRes, tplRes, cfgRes, runsRes, unclRes, autoRes] = await Promise.all([
      listCompareDrafts(),
      listVideos({ sort: 'imported' }),
      listPromptTemplates(),
      getPublicConfig(),
      listCompareRuns(),
      listSubCategoryUnclassified(),
      listSubCategoryDrafts(),
    ])
    draftsRaw.value = draftsRes.items || []
    videos.value = Array.isArray(videosRes) ? videosRes : videosRes.items || []
    templates.value = tplRes || []
    config.value = cfgRes || {}
    runs.value = runsRes.items || []
    unclassified.value = unclRes.items || []
    minClusterSize.value = unclRes.min_cluster_size || 3
    autoDrafts.value = autoRes.items || []
    if (!selectedDraftId.value && visibleDrafts.value.length) {
      selectedDraftId.value = String(visibleDrafts.value[0].id)
    }
  } catch (e) {
    status.value = '加载失败：' + (e.message || '未知错误')
  } finally {
    loading.value = false
  }
}

async function loadHistory() {
  try {
    const params = historyCategory.value ? { sub_category: historyCategory.value } : {}
    const res = await listCompareRuns(params)
    runs.value = res.items || []
  } catch (e) {
    console.error(e)
  }
}

async function loadRun(id) {
  try {
    currentRun.value = await getCompareRun(id)
  } catch (e) {
    alert('读取对比详情失败：' + e.message)
  }
}

async function runCompare() {
  if (!selectedDraftId.value || !selectedVideoId.value) return alert('请选择待测 framework 和视频')
  status.value = '正在提交对比任务…'
  try {
    const payload = {
      draft_id: Number(selectedDraftId.value),
      video_id: Number(selectedVideoId.value),
      right_kind: rightKind.value,
      right_template_id: rightKind.value === 'template' ? rightTemplateId.value : undefined,
      left_model: leftModel.value,
      right_model: rightModel.value,
    }
    const res = await createCompareRun(payload)
    jobStore.startJob(res.job_id, {
      label: 'compare',
      onDone: async (job) => {
        const runId = job.result?.run_id
        if (runId) {
          await loadRun(runId)
          await loadHistory()
          status.value = '对比已完成并留痕 ✓'
        } else {
          status.value = '任务完成但未返回 run_id'
        }
      },
    })
    status.value = '任务已提交，正在运行…'
  } catch (e) {
    status.value = '运行失败：' + (e.message || '未知错误')
  }
}

async function promoteDraft() {
  const d = selectedDraft.value
  if (!d) return
  if (!window.confirm(`确认把「${d.sub_category}」草稿#${d.id} 录入为官方 prompt？同小分类旧官方版会被替换。`)) return
  status.value = '正在录入…'
  try {
    const res = await promoteCompareDraft(d.id)
    status.value = '已录入：' + (res.template?.name || '') + ' · ' + (res.template?.version || '')
    await loadAll()
  } catch (e) {
    status.value = '录入失败：' + e.message
  }
}

async function removeDraft() {
  const d = selectedDraft.value
  if (!d) return
  if (!window.confirm(`确认删除「${d.sub_category}」draft${d.id}？历史对比记录不会删除。`)) return
  status.value = '正在删除…'
  try {
    await deleteCompareDraft(d.id)
    status.value = `已删除 draft${d.id}`
    await loadAll()
  } catch (e) {
    status.value = '删除失败：' + e.message
  }
}

async function saveAnnotation(side) {
  if (!currentRun.value?.run?.id) return
  const form = annotationForms.value[side]
  if (!form.comment.trim()) return alert('请先填写批注意见')
  try {
    await annotateCompareRun(currentRun.value.run.id, {
      side,
      snippet: form.snippet,
      comment: form.comment,
    })
    form.snippet = ''
    form.comment = ''
    await loadRun(currentRun.value.run.id)
    await loadHistory()
  } catch (e) {
    alert('批注保存失败：' + e.message)
  }
}

async function classifyVideo() {
  if (!classifyName.value.trim() || !selectedVideoId.value) return
  try {
    await setVideoSubCategory(selectedVideoId.value, classifyName.value.trim())
    alert('已把所选视频归为「' + classifyName.value.trim() + '」')
  } catch (e) {
    alert('归类失败：' + e.message)
  }
}

async function generateSubCat(parent) {
  if (!window.confirm(`确认对「${parent}」待归类池运行元分析？这会调用一次模型并生成待审小分类。`)) return
  status.value = '正在运行元分析…'
  try {
    const res = await generateSubCategory(parent)
    if (res.job_id) {
      jobStore.startJob(res.job_id, {
        label: 'subcat',
        onDone: () => {
          status.value = '元分析已完成'
          loadAll()
        },
      })
    } else {
      status.value = res.reason || res.status || '未创建任务'
    }
  } catch (e) {
    status.value = '触发失败：' + e.message
  }
}

async function promoteAutoDraft(id) {
  if (!window.confirm('确认把这个自动生成的小分类转正为官方默认？')) return
  try {
    await promoteSubCategoryDraft(id)
    alert('已转正')
    await loadAll()
  } catch (e) {
    alert('转正失败：' + e.message)
  }
}

async function rejectAutoDraft(id) {
  if (!window.confirm('确认驳回并删除这个待审小分类？')) return
  try {
    await deleteSubCategoryDraft(id)
    alert('已驳回')
    await loadAll()
  } catch (e) {
    alert('驳回失败：' + e.message)
  }
}

function formatDate(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('zh-CN')
}

onMounted(loadAll)
</script>

<template>
  <div class="lab">
    <div v-if="loading" class="empty">正在加载对比台…</div>
    <div v-else-if="status && !currentRun" class="status">{{ status }}</div>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>对比台连接工具</h2>
          <p class="hint">选择待测 framework 和基线，一次运行两栏并自动留痕。</p>
        </div>
      </div>

      <div class="form-row">
        <label>
          待测小分类
          <select v-model="selectedCategory">
            <option value="">全部小分类</option>
            <option v-for="c in categories" :key="c" :value="c">{{ c }}</option>
          </select>
        </label>
        <label>
          待测 framework
          <select v-model="selectedDraftId">
            <option v-for="d in filteredDrafts" :key="d.id" :value="String(d.id)">
              {{ d.sub_category }} · draft{{ d.id }}{{ d._duplicate_count > 1 ? ` · 已折叠${d._duplicate_count}份重复` : '' }}
            </option>
          </select>
        </label>
      </div>

      <div v-if="selectedDraft" class="draft-info">
        <div class="draft-head">
          <b>{{ selectedDraft.sub_category || '未命名小分类' }}</b>
          <span class="meta">draft{{ selectedDraft.id }}</span>
        </div>
        <div v-if="selectedDraft._duplicate_count > 1" class="meta">
          折叠重复草稿：{{ selectedDraft._duplicate_ids.map((id) => 'draft' + id).join('、') }}
        </div>
        <div class="meta">设计依据：{{ selectedDraft.sample_basis || '未填写' }} · 备注：{{ selectedDraft.note || '无' }}</div>
        <pre class="draft-content">{{ selectedDraft.content }}</pre>
      </div>

      <div class="form-row">
        <label>
          UP主
          <select v-model="selectedCreator">
            <option value="">全部 UP主</option>
            <option v-for="c in creators" :key="c" :value="c">{{ c }}</option>
          </select>
        </label>
        <label>
          视频
          <select v-model="selectedVideoId">
            <option v-for="v in filteredVideos" :key="v.id" :value="String(v.id)">
              {{ v.creator_name || '未知UP主' }} · {{ v.title || v.bvid }}
            </option>
          </select>
        </label>
      </div>

      <div class="form-row">
        <label>
          右栏基线
          <select v-model="rightKind">
            <option value="existing_analysis">该视频现有专题解读</option>
            <option value="general">重新生成通用版解读</option>
            <option value="template">重新跑指定模板</option>
          </select>
        </label>
        <label v-if="rightKind === 'template'">
          指定模板
          <select v-model="rightTemplateId">
            <option v-for="t in templates.filter((x) => x.enabled)" :key="t.id" :value="t.id">
              {{ t.video_type }} · {{ t.name }} · {{ t.version }}
            </option>
          </select>
        </label>
      </div>

      <div class="form-row">
        <label>
          左栏模型
          <select v-model="leftModel">
            <option v-for="m in models.list" :key="m" :value="m">{{ m }}</option>
          </select>
        </label>
        <label>
          右栏模型
          <select v-model="rightModel">
            <option v-for="m in models.list" :key="m" :value="m">{{ m }}</option>
          </select>
        </label>
        <button class="btn primary" @click="runCompare">运行两栏对比</button>
        <span class="meta">{{ status }}</span>
      </div>

      <div class="classify-row">
        <b>手动给所选视频归小分类</b>
        <div class="form-row">
          <label>
            小分类名
            <input v-model="classifyName" placeholder="例如：时政·国际局势复盘" />
          </label>
          <button class="btn ghost" @click="classifyVideo">保存归类</button>
        </div>
      </div>

      <div class="draft-actions">
        <button class="btn ghost" @click="promoteDraft">录入为该小分类官方 prompt</button>
        <button class="btn ghost danger" @click="removeDraft">删除当前草稿</button>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>自动小分类 · 待归类池</h2>
          <p class="hint">满 {{ minClusterSize }} 条后管理员可手动跑元分析，生成待审小分类。</p>
        </div>
      </div>
      <h4>待归类池</h4>
      <div v-if="!unclassified.length" class="empty-sm">暂无待归类视频：已有全文梳理但内容分类为空的视频会出现在这里。</div>
      <div v-for="pool in unclassified" :key="pool.parent_category" class="pool-card">
        <div class="pool-head">
          <b>{{ pool.parent_category || '通用类型' }}</b>
          <span class="meta">待归类 {{ pool.count || 0 }}/{{ minClusterSize }}</span>
          <button
            class="btn sm"
            :class="Number(pool.count || 0) >= minClusterSize ? 'primary' : 'ghost'"
            :disabled="Number(pool.count || 0) < minClusterSize"
            @click="generateSubCat(pool.parent_category)"
          >对这簇跑元分析</button>
        </div>
        <ul>
          <li v-for="v in (pool.items || []).slice(0, 6)" :key="v.id">
            <b>{{ v.title || v.bvid }}</b>
            <span class="meta"> · {{ v.creator_name || '未知UP主' }} · video{{ v.id }}</span>
          </li>
        </ul>
      </div>
      <h4>待审小分类</h4>
      <div v-if="!autoDrafts.length" class="empty-sm">暂无待审小分类。</div>
      <div v-for="t in autoDrafts" :key="t.id" class="pool-card">
        <div class="pool-head">
          <b>{{ t.video_type || t.name || t.id }}</b>
          <span class="meta">{{ t.parent_category }} · {{ t.version }}</span>
          <div class="pool-actions">
            <button class="btn primary sm" @click="promoteAutoDraft(t.id)">转正</button>
            <button class="btn ghost sm danger" @click="rejectAutoDraft(t.id)">驳回</button>
          </div>
        </div>
        <pre class="draft-content">{{ t.prompt_text }}</pre>
      </div>
    </section>

    <section v-if="currentRun?.run" class="card result-card">
      <div class="card-head">
        <div>
          <h2>对比 #{{ currentRun.run.id }}</h2>
          <p class="hint">
            {{ currentRun.run.video_title }} · {{ currentRun.run.sub_category }} · {{ formatDate(currentRun.run.created_at) }}
          </p>
        </div>
      </div>
      <div class="result-columns">
        <section v-for="side in ['left', 'right']" :key="side" class="result-col">
          <h3>{{ currentRun.run[side + '_label'] || side }}</h3>
          <div class="meta">模型：{{ currentRun.run[side + '_model'] || '未知模型' }}</div>
          <div class="markdown-body">
            <MarkdownRenderer :source="currentRun.run[side + '_markdown'] || ''" />
          </div>
          <div class="annotation-box">
            <b>给这一栏加批注</b>
            <p class="hint">把有问题的原句复制到片段框，再写你希望怎么改。</p>
            <textarea v-model="annotationForms[side].snippet" rows="2" placeholder="有问题的片段（可不填）" />
            <textarea v-model="annotationForms[side].comment" rows="3" placeholder="批注意见（必填）" />
            <button class="btn ghost sm" @click="saveAnnotation(side)">保存批注</button>
            <div v-for="ann in (currentRun.annotations || []).filter((a) => a.side === side)" :key="ann.id" class="annotation">
              <div v-if="ann.snippet" class="meta">引用：{{ ann.snippet }}</div>
              <div>{{ ann.comment }}</div>
              <small class="meta">{{ formatDate(ann.created_at) }}</small>
            </div>
          </div>
        </section>
      </div>
    </section>

    <section class="card">
      <div class="card-head history-head">
        <div>
          <h2>历史对比</h2>
          <p class="hint">按小分类回看每一版效果和批注。</p>
        </div>
        <select v-model="historyCategory" @change="loadHistory">
          <option value="">全部小分类</option>
          <option v-for="c in categories" :key="c" :value="c">{{ c }}</option>
        </select>
      </div>
      <div v-if="!runs.length" class="empty-sm">还没有对比记录。</div>
      <div v-else class="history-list">
        <button v-for="r in runs" :key="r.id" class="history-row" @click="loadRun(r.id)">
          #{{ r.id }} · {{ r.sub_category }} · {{ r.video_title }}
          <span class="meta"> · {{ r.left_model }} vs {{ r.right_model }} · 批注 {{ r.annotation_count || 0 }}</span>
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.lab {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.card {
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 16px;
  background: #fff;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 12px;
}
.card-head h2 {
  margin: 0 0 4px;
  font-size: 1.0rem;
}
.hint {
  margin: 0;
  font-size: 0.75rem;
  color: #9499a0;
}
.form-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
  margin: 10px 0;
}
.form-row label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 0.75rem;
  color: #61666d;
  flex: 1 1 220px;
}
.form-row select,
.form-row input {
  padding: 7px 10px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.8125rem;
  background: #fff;
}
.btn {
  padding: 7px 12px;
  border-radius: 6px;
  border: 1px solid #e3e5e7;
  background: #fff;
  font-size: 0.8125rem;
  cursor: pointer;
}
.btn.primary {
  background: #fb7299;
  border-color: #fb7299;
  color: #fff;
}
.btn.ghost {
  background: #f6f7f8;
  border-color: #e3e5e7;
}
.btn.danger {
  color: #f85f4e;
}
.meta {
  font-size: 0.75rem;
  color: #9499a0;
}
.draft-info {
  margin: 10px 0 14px;
  padding: 12px;
  border: 1px dashed #e3e5e7;
  border-radius: 8px;
}
.draft-head {
  display: flex;
  gap: 10px;
  align-items: center;
  margin-bottom: 6px;
}
.draft-content {
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 260px;
  overflow: auto;
  margin: 8px 0 0;
  padding: 10px;
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  background: #f6f7f8;
  font-size: 0.75rem;
}
.classify-row {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid #e3e5e7;
}
.draft-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid #e3e5e7;
  align-items: center;
}
.pool-card {
  border: 1px solid #e3e5e7;
  border-radius: 8px;
  padding: 12px;
  margin: 10px 0;
}
.pool-head {
  display: flex;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
}
.pool-actions {
  display: flex;
  gap: 8px;
}
.empty,
.empty-sm {
  color: #9499a0;
  text-align: center;
  padding: 20px 0;
}
.empty-sm {
  padding: 10px 0;
  font-size: 0.75rem;
}
.result-card {
  background: #fafafa;
}
.result-columns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 16px;
}
.result-col {
  min-width: 0;
  border: 1px solid #e3e5e7;
  border-radius: 10px;
  padding: 14px;
  background: #fff;
}
.result-col h3 {
  margin: 0 0 6px;
  font-size: 0.9375rem;
}
.markdown-body {
  margin-top: 12px;
}
.annotation-box {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid #e3e5e7;
}
.annotation-box textarea {
  width: 100%;
  margin: 6px 0;
  padding: 8px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  font-size: 0.75rem;
  box-sizing: border-box;
}
.annotation {
  padding: 10px;
  margin: 8px 0;
  background: #f6f7f8;
  border-radius: 8px;
  font-size: 0.75rem;
}
.history-head {
  align-items: center;
}
.history-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.history-row {
  text-align: left;
  padding: 10px 12px;
  border: 1px solid #e3e5e7;
  border-radius: 6px;
  background: #fff;
  cursor: pointer;
  font-size: 0.8125rem;
}
.history-row:hover {
  border-color: #fb7299;
}
.status {
  padding: 10px;
  color: #f85f4e;
  font-size: 0.8125rem;
}
</style>
