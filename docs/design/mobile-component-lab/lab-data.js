import {renderAnalysisRichBody} from './legacy-renderer.js'
import {suggestedLegacyText} from './structure-samples.js'
import {missingLegacyClasses} from './branch-contracts.js'
export const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
let cache
const sentence = '这里按原有顺序说明条件、作用过程和结果。较长内容仍保持完整，读者可以逐项核对，不省略任何字段。'
const expanded = size => size === 'long' ? Array(6).fill(sentence).join('') : '先记录条件，再核对结果。'
const legacyCases = (id, size) => {
 const t=expanded(size), ring='第一环：记录条件\n主张：先确认输入。\n机制：'+t+'\n证据：记录表中的具体条目。\n性质：待核验，不能把推测当成确证。\n\n第二环：检查结果\n主张：再检查输出。\n机制：'+t+'\n证据：重复检查得到的记录。\n性质：有支撑但仍有边界。'
 const interview='【观点一】记录与判断\n核心观点：先区分记录和推测。\n支撑依据：'+t+'\n数据/例子：一张清楚的记录表。\n风险/待核验：仍有未检查的情况。\n\n【观点二】检查边界\n核心观点：不能只检查最常见的一条路。\n支撑依据：'+t+'\n数据/例子：空记录与多条记录。\n风险/待核验：来源有时间边界。'
 return {
  'legacy.logic-ring':'## 推理过程\n\n'+ring,
  'legacy.viewpoint-support':'### 核心观点\n\n核心观点：明确条件后再下判断。\n支撑依据：'+t+'\n数据/例子：对照两份记录。\n风险/待核验：样本并不等于全部情况。',
  'legacy.viewpoint-chain':'### 核心观点\n\n核心观点：判断需要说明过程。\n支撑依据：'+t+'\n\n'+ring,
  'legacy.interview-light':'### 讨论记录\n\n'+interview,
  'legacy.interview-full':interview,
  'legacy.steps-marker':'【步骤一】整理资料\n'+t+'\n\n【步骤二】核对记录\n'+t,
  'legacy.steps-numbered':'1. **整理资料**\n'+t+'\n\n2. **核对记录**\n'+t,
  'legacy.timeline':'【阶段一】准备（起点）\n'+t+'\n\n【阶段二】核对（后续）\n'+t,
  'legacy.fact-check':'| 作者说法 | 公开事实 |\n|---|---|\n| 记录已经齐全 | '+t+' |\n| 每种情况都相同 | 需要分别检查空记录与多记录。 |',
  'legacy.asset-grid':'| 标的名称 | 代码 | 行业 | 逻辑与估值 |\n|---|---|---|---|\n| 结构示例资产A | DEMO-A | 结构示例 | '+t+' |\n| 结构示例资产B | DEMO-B | 结构示例 | 仅验证字段布局，不是投资建议。 |',
  'legacy.evidence-grid':'| 论断 | 证据等级 |\n|---|---|\n| 条件已经确认 | 确证（逐条记录） |\n| 结果可能相同 | 推测（'+t+'） |',
  'legacy.evidence-rows':'| 论断 | 证据等级 | 来源 |\n|---|---|---|\n| 条件已经确认 | 确证（逐条记录） | '+t+' |\n| 结果可能相同 | 推测（需要进一步核对） | 当前记录 |',
  'legacy.glossary':'| 术语 | 定义 |\n|---|---|\n| 输入条件 | '+t+' |\n| 结果边界 | 表示当前结论适用的范围。 |',
  'legacy.glossary-rev':'| 定义 | 术语 |\n|---|---|\n| '+t+' | 输入条件 |\n| 表示当前结论适用的范围。 | 结果边界 |',
  'legacy.section-h2':'## 第一部分\n\n'+t+'\n\n## 第二部分\n\n'+t,
  'legacy.section-h3-h4':'### 子章节\n\n'+t+'\n\n#### 更细的一节\n\n'+t,
  'legacy.markdown-table':'| 项目 | 状态 | 详细说明 |\n|---|---|---|\n| 条目一 | 已检查 | '+t+' |\n| 条目二 | 待检查 | 不遗漏后续字段 |',
  'legacy.finance-inline':'上涨与下跌是原文用词。'+t+'回撤与反弹仍需保留文字，不能只靠颜色。',
 }[id] || t
}
function structural(type, size) {
 const text=expanded(size), id='structure-'+type+'-'+size
 if(type.startsWith('legacy.'))return {key:id,type,size,source:{kind:'structure'},payload:suggestedLegacyText(type,size)??legacyCases(type,size),note:'手工结构例；用于触发现有解析分支，不是站内文章。'}
 const generic='这里是结构示例正文，用来检查布局与完整可达。'+text
 const payloads={
  'base.paragraph':generic+'\n\n'+(size==='long'?'VeryLongContinuousEnglishIdentifier'.repeat(18):'ShortEnglishIdentifier'),
  'base.heading':'# 一级标题\n\n正文。\n\n## 第二级标题\n\n'+text+'\n\n### 第三级标题\n\n'+text+'\n\n#### 第四级标题\n\n'+text,
  'base.table':'| 对象 | 字段一 | 字段二 | 字段三 | 字段四 | 字段五 |\n|---|---|---|---|---|---|\n| 对象A | '+text+' | 未删字段 | 同一行对应 | 全部可达 | 尾列 |\n| 对象B | 条件不同 | 另一值 | 同一行对应 | 全部可达 | 尾列二 |',
  'base.lists':'1. 第一项\n2. 第二项：'+text+'\n\n- 并列项目A\n- 并列项目B：'+text,
  'base.quote':'> '+text+'\n> 引用仍有明确边界，不与作者正文混淆。',
  'base.code':'```javascript\nconst originalText = "'+(size==='long'?'LongUnbrokenValue'.repeat(25):'sample')+'";\nfunction readRecord(record) {\n  return record.value;\n}\n```\n\n行内代码 `originalText` 仍可阅读。',
  'base.inline':'普通正文、**加粗**、*斜体*与==完整金句重点==。\n\n'+text+'\n\n---\n\n分隔后的段落。',
  'base.timestamp':'## 时间定位\n\n01:20 核对条件。\n\n03:10 '+text,
  'base.link-fallback':'原文链接：[资料说明](https://example.invalid/reading/'+('LongSegment/'.repeat(size==='long'?20:1))+')\n\n原始HTML保持安全文字：<button onclick="alert(1)">不能执行</button>',
  'base.media-fallback':'原始图片语法不伪造图片：![原图说明](https://example.invalid/diagram.png)\n\n'+text,
  'base.summary-image':{src:'assets/structure-diagram-'+size+'.svg',alt:'逻辑图结构示例，非站内生成产物；'+(size==='long'?'六阶段长图':'三阶段短图')},
  'base.summary-seven':{'主题':text,'背景':text,'视频结构':['第一部分：记录条件','第二部分：检查结果'],'逻辑来源':{'观察':'已有记录','推测':'仍需核对'},'核心论点':text,'例子细节':size==='long'?[text,text,text]:[],'视频关键论点':[text]},
  'base.paragraph-outline':[{timestamp:0,title:'第一章：记录条件',part_outline:[{timestamp:0,content:text},{timestamp:80,content:'逐项核对，不跳过缺少内容的情况。'}]},{timestamp:190,title:'第二章：检查结果',part_outline:[{timestamp:190,content:text}]}],
  'base.transcript':[{start:0,text},{start:80,text},{start:190,text}],
  'base.opinion-reading':{claim:text,source_quote:'原始话语的引用。',timestamp_start:80,issue:'核对边界',stance_label:'原作者观点'},
  'base.content-review':{feature_enabled:true,items:(size==='long'?['numeric_claim_unmatched','summary_conflict_suspected','unsupported_fact_suspected','external_citation_suspected','quote_not_verbatim','term_binding_mismatch','unknown_example']:['numeric_claim_unmatched']).map((issue_type,i)=>({issue_type,material_source:i%2?'formal_summary':'subtitle',analysis_section_title:'条件记录 第'+(i+1)+'项',analysis_context:'分析示例：记录已经全部确认。'+text,material_context:'材料示例：当前只确认了部分记录。'+text,material_match_note:'仅作结构配对示例',material_timestamp_seconds:i*80+15,votes:{A:0,B:0,C:0}}))},
 }
 return {key:id,type,size,source:{kind:'structure'},payload:payloads[type] ?? generic,note:'手工结构例，不是站内生成结果。'}
}
const baseAliases={'base.code':'markdown_inline_code','base.timestamp':'paragraph_outline','base.summary-seven':'formal_summary','base.paragraph-outline':'paragraph_outline','base.transcript':'transcript_segments','base.opinion-reading':'public_opinion_card'}
export async function loadLab(){
 if(cache)return cache
 const [catalog,inventory,matrix,contexts,readingSamples]=await Promise.all(['samples.json','inventory.json','layout-matrix.json','opinion-contexts.json','reading-samples.json'].map(async p=>(await fetch(p)).json()))
 const groups=[['canonical_types','canonical','结构组件'],['legacy_heuristic_variants','legacy','旧版阅读结构'],['base_reading_variants','base','基础阅读'],['dispatcher_branches','dispatcher','分发与边界']]
 const entries=groups.flatMap(([key,group,groupLabel])=>inventory[key].map(x=>({...x,group,groupLabel,label:x.label||x.id,design:matrix.items.find(m=>m.id===x.id),excluded:x.id==='base.overview-cards'})))
 const edges=[['edge.nested','父子嵌套'],['edge.empty','空数组'],['edge.missing','缺必需字段'],['edge.unknown','未知类型降级'],['edge.concept-states','概念三种资料状态'],['edge.long-token','长英文与长标签']].map(([id,label])=>({id,label,group:'edge',groupLabel:'结构边界',kind:'structure'}))
 cache={catalog,inventory,matrix,contexts,readingSamples,entries:[...entries,...edges]};return cache
}
export function selectSample(lab,entry,size='short',number=0){
 if(entry.group==='edge')return edgeSample(entry.id,size)
 if(entry.id==='base.heading')return structural(entry.id,size)
 if(['base.paragraph-outline','base.transcript','base.timestamp'].includes(entry.id))return lab.readingSamples.find(x=>x.type===entry.id&&x.size===size)
 if(entry.group==='dispatcher')return {key:'structure-'+entry.id+'-'+size,type:entry.id,size,source:{kind:'structure'},payload:null,note:'分发条件结构例，由同源buildComponentPlan实际执行。'}
 const list=entry.group==='canonical'?lab.catalog.samples:lab.catalog.extras
 let matches=list.filter(s=>s.type===entry.id&&(s.size===size||s.size==='excerpt'||(entry.group==='canonical'&&size==='long'&&['wide','edge'].includes(s.size))))
 if(!matches.length&&baseAliases[entry.id]&&entry.id!=='base.code')matches=lab.catalog.extras.filter(s=>s.type===baseAliases[entry.id]&&(s.size===size||s.size==='excerpt'||s.size==='full'))
 if(matches.length){
  if(['base.paragraph-outline','base.transcript','base.timestamp'].includes(entry.id)){
   matches.sort((a,b)=>JSON.stringify(a.payload).length-JSON.stringify(b.payload).length)
   return size==='short'?matches[0]:matches[matches.length-1]
  }
  const selected=matches[Math.min(number,matches.length-1)]
  if(entry.id==='base.opinion-reading'){const raw=lab.contexts[String(selected.record_id)];return {...selected,context:raw?{...raw.selected.metadata,parent:raw.parent?{...raw.parent.payload,parent_id:raw.parent.metadata.parent_id}:null,ring_index:raw.public_ring_children?.findIndex(x=>x.metadata.id===selected.record_id)+1,ring_count:raw.public_ring_children?.length}:null}}
  if(entry.group==='legacy'&&missingLegacyClasses(entry.id,renderAnalysisRichBody(selected.payload)).length){const result=structural(entry.id,size);result.reference_source={key:selected.key,record_table:selected.record_table,record_id:selected.record_id,source:selected.source};result.note='视觉主体使用明确结构例；合成片段 '+selected.record_table+' #'+selected.record_id+' 不含该主体完整字段，仅作来源参考，不冒充完整覆盖。';return result}
  return selected
 }
 return structural(entry.id,size)
}
export function edgeSample(id,size){
 const long=expanded(size), evidence={type:'evidence_check',title:'核对依据',items:[{claim:'记录仍有边界。',status:'uncertain',explanation:long}]}
 const role={type:'role_relation',title:'负责角色',items:[{role_name:'记录者',function:'整理输入条件',relations:[{target_role:'复核者',relation:'提交记录以供核对'}],children:[evidence]}]}
 const timeNode=(name,child)=>({type:'timeline',title:name,items:[{time_or_stage:'阶段1',title:name+'的阶段',description:long,...(child?{children:[child]}:{})}]})
 const timelineSteps=timeNode('时间线父层',{type:'process_steps',title:'这一阶段的步骤',items:[{step_no:1,title:'核对步骤',action:long,children:[timeNode('步骤内的时间线')]}]})
 const tripleTime=timeNode('外层时间线',timeNode('中层时间线',timeNode('内层时间线')))
 const parent={type:'causal_chain',title:'判断过程',items:[{label:'先记录再复核',input_or_cause:long,mechanism:'按同一字段逐项检查',result:'得到可追溯的判断',children:[role]},{label:'时间线中的步骤',input_or_cause:'保留阶段归属',mechanism:'步骤内仍有子时间线',result:'子层退出父轨道扣宽栏',children:[timelineSteps]},{label:'连续三层时间线',input_or_cause:'三层阶段',mechanism:'每层明确标识父阶段',result:'正文不逐层扣窄',children:[tripleTime]}]}
 const examples={
  'edge.nested':parent,
  'edge.empty':{type:'causal_chain',title:'空内容的降级',items:[],fallback_markdown:'当前没有可用的关系条目，保留原来的说明文字。'},
  'edge.missing':{type:'causal_chain',title:'字段不完整的降级',items:[{label:'缺机制',input_or_cause:long,result:'已有结果'}],fallback_markdown:'结构字段不足时阅读原文：'+long},
  'edge.unknown':{type:'not_registered',title:'未知类型的原文',items:[{text:'不支持的结构'}],fallback_markdown:'**原文仍然可读。**\n\n'+long},
  'edge.concept-states':{type:'concept_collection',title:'关键概念',items:[{canonical_name:'已有资料',context:long,importance_reason:'说明当前语境',definition_snapshot:'这是完整定义。'+long,definition_source:'https://example.invalid/source'},{canonical_name:'资料加载中',context:'原文语境仍保留',importance_reason:'不能把加载当空内容',definition_status:'loading'},{canonical_name:'尚无资料',context:long,importance_reason:'保留原文中的名称，不编造解释'}]},
  'edge.long-token':{type:'generic_parallel',title:'很长的字段与英文',items:[{object_name:'第一个名称完整且可换行的对象',fields:[{label:'一个特别长但不应该挤窄正文的字段标签',content:'LongUnbrokenIdentifier'.repeat(size==='long'?35:8)}]},{object_name:'第二个对象',fields:[{label:'同级说明',content:long}]}]},
 }
 return {key:'structure-'+id+'-'+size,type:id,size,source:{kind:'structure'},payload:examples[id],note:'手工构造的渲染边界样例。'}
}
export const isCatalogSample = sample => ['synthetic','synthetic_excerpt'].includes(sample.source?.kind)
export function sourceLabel(sample){return isCatalogSample(sample)?`${sample.source.kind==='synthetic_excerpt'?'合成片段':'合成样例'} · ${sample.record_table} #${sample.record_id} · 视频 #${sample.video_id}`:'结构示例 · 非站内文章'}
