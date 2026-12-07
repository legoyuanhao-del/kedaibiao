import {renderComponent,bindComponentInteractions} from './component-renderer.js'
import {renderMarkdownLite,renderAnalysisRichBody} from './legacy-renderer.js'
import {renderMarkdown} from './markdown-renderer.js'
import {buildComponentPlan} from './component-plan.js'
import {escapeHtml as e} from './lab-data.js'
const summaryFields=['主题','背景','视频结构','逻辑来源','核心论点','例子细节','视频关键论点']
export const timestamp = value => {const n=Math.max(0,Number(value)||0);return `${Math.floor(n/60)}:${String(Math.floor(n%60)).padStart(2,'0')}`}
const lines = value => Array.isArray(value)?value.filter(Boolean):typeof value==='string'?value.split('\n').map(x=>x.trim()).filter(Boolean):value&&typeof value==='object'?Object.entries(value).map(([k,v])=>`${k}：${typeof v==='string'?v:JSON.stringify(v)}`):[]
export function renderSummary(payload){let obj=payload?.content_json??payload;try{if(typeof obj==='string')obj=JSON.parse(obj)}catch{obj={}}obj=obj?.['标准总结']||obj||{};return `<div class="summary-seven">${summaryFields.map(k=>`<details ${lines(obj[k]).length?'open':''} data-summary-field="${k}"><summary>${k}</summary>${lines(obj[k]).length?lines(obj[k]).map(v=>`<p>${e(v)}</p>`).join(''):`<p class="reading-muted">暂无${k}</p>`}</details>`).join('')}</div>`}
export function renderTranscript(payload){const rows=Array.isArray(payload)?payload:[];return `<div class="transcript-rows">${rows.map((x,i)=>`<div class="transcript-row" id="transcript-${i}" data-start="${Number(x.start??x.from??x.timestamp)||0}"><button class="time-control" data-seek="${Number(x.start??x.from??x.timestamp)||0}">${timestamp(x.start??x.from??x.timestamp)}</button><p>${e(x.text||x.content||'')}</p></div>`).join('')}</div>`}
export function renderOutline(payload){const chapters=Array.isArray(payload)?payload:payload?.outline||[];return `<div class="paragraph-outline">${chapters.map((x,i)=>`<section><h3><button class="time-control" data-seek="${Number(x.timestamp)||0}">${timestamp(x.timestamp)}</button><span>${e(x.title)}</span></h3>${(x.part_outline||[]).map(p=>`<div class="outline-part"><button class="time-control" data-seek="${Number(p.timestamp)||0}">${timestamp(p.timestamp)}</button><p>${e(p.content)}</p></div>`).join('')}</section>`).join('')}</div>`}
export async function renderPlan(source){const plan=await buildComponentPlan(source);let html;if(!plan)html=String(source?.content_markdown||'').trim()?renderAnalysisRichBody(source.content_markdown):'<p class="reading-empty">暂无可读内容</p>';else if(plan.bodyOnly)html=renderMarkdown(plan.markdown||source.content_markdown);else html=(plan.segments||[]).map(s=>s.kind==='md'?`<div class="markdown-region">${renderMarkdown(s.text)}</div>`:renderComponent(s.component)).join('')+(plan.tail||[]).map(c=>renderComponent(c)).join('')+(plan.fallbacks||[]).map(f=>`<section class="unresolved-fallback">${f.title?`<p class="fallback-title">${e(f.title)}</p>`:''}${f.html}</section>`).join('');return {html,plan}}
export function dispatcherSource(id,size='short'){
 const quote='这是需要核对的原文段落。'
 const md='## 条件记录\n\n这是需要核对的原文段落。\n\n## 后续检查\n\n保留全部后续文字。'+(size==='long'?'长内容仍逐段保留，不用截断隐藏结构问题。'.repeat(30):'')
 const component={component_id:'demo-cause',type:'causal_chain',title:'因果过程',items:[{label:'从记录到判断',input_or_cause:'先确认条件',mechanism:'逐项核对记录',result:'得到有边界的结论'}],fallback_markdown:'原文降级：保留这段完整说明。'}
 const source={content_markdown:md,content_json:{structure:{status:'completed',components:[component]}}}
 const structure=source.content_json.structure
 if(id==='content_json.missing_or_invalid')source.content_json='{broken'
 if(id==='markdown.empty')source.content_markdown=''
 if(id==='hash.stale')component.anchor={article_sha256:'0'.repeat(64),excerpt:'这是需要核对的原文段落。'}
 if(id==='quotes.only'){structure.components=[];const start=md.indexOf('这是需要核对的原文段落。');structure.inline_quotes=[{start_offset:start,end_offset:start+quote.length,excerpt:md.slice(start,start+quote.length)}]}
 if(id==='tail.fixed')structure.components=[{type:'concept_collection',title:'关键概念',items:[{canonical_name:'边界',context:'当前结论的适用范围',importance_reason:'不能误用结论'}]}]
 if(id==='coverage.valid'||id==='coverage.conflict'){const start=md.indexOf('这是需要核对的原文段落。');component.coverage={schema_version:'article-coverage-v1',mode:'replace',start_offset:start,end_offset:start+quote.length,excerpt:md.slice(start,start+quote.length)};if(id==='coverage.conflict')structure.components.push({...component,component_id:'conflict',title:'重叠范围的降级',anchor:{excerpt:'不存在的定位文字'}})}
 if(id==='coverage.full_pipeline.hide')structure.mode='full_pipeline'
 if(id==='anchor.resolve')component.anchor={excerpt:'这是需要核对的原文段落。'}
 if(id==='anchor.unresolved')component.anchor={excerpt:'找不到的定位文字'}
 if(id==='card.unknown_or_invalid'){component.type='unknown_type';component.anchor={excerpt:'这是需要核对的原文段落。'}}
 if(id==='nested.dynamic'){component.anchor={excerpt:'这是需要核对的原文段落。'};component.items[0].children=[{type:'insight_card',title:'从属说明',items:[{statement:'这句话属于上一环，不是新的平级结论。'}]}]}
 return source
}
export async function renderCase(entry,sample){
 const p=sample.payload
 if(entry.group==='canonical'||entry.group==='edge')return {html:renderComponent(p),expected:visibleComponentValues(p),kind:'canonical'}
 if(entry.group==='dispatcher'){const source=dispatcherSource(entry.id,sample.size),result=await renderPlan(source);return {...result,expected:[],kind:'dispatcher',source}}
 if(entry.group==='legacy')return {html:renderAnalysisRichBody(p)+`<details class="original-material"><summary>完整原文对照</summary><div class="original-source">${e(p)}</div></details>`,expected:readingValues(p),kind:'legacy'}
 let html=''
 switch(entry.id){
 case 'base.summary-seven':html=renderSummary(p);break
 case 'base.paragraph-outline':case 'base.timestamp':html=Array.isArray(p)?renderOutline(p):p?.outline?renderParagraph(p):renderMarkdown(p);break
 case 'base.transcript':html=renderTranscript(p);break
 case 'base.summary-image':html=`<figure class="summary-image"><img src="${e(p.src)}" alt="${e(p.alt)}"><figcaption>${e(p.alt)} <a href="${e(p.src)}" target="_blank" rel="noopener">查看原图</a></figcaption></figure>`;break
 case 'base.content-review':html=renderReviews(p);break
 case 'base.opinion-reading':html=renderOpinion(p,sample);break
 case 'base.overview-cards':html='<p class="reading-empty">现有概览只纳入盘点。本轮新手机阅读使用资料、梳理、解读，不呈现概览。</p>';break
 default:html=renderMarkdown(typeof p==='string'?p:JSON.stringify(p));
 }
 return {html,expected:baseValues(entry.id,p),kind:'base'}
}
export function visibleComponentValues(component){
 const required={insight_card:['statement','explanation','conditions'],causal_chain:['label','input_or_cause','mechanism','result','conditions'],timeline:['time_or_stage','title','description','background','turning_point','impact'],process_steps:['step_no','title','action','goal','result','cautions'],role_relation:['role_name','identity','function','inputs','outputs'],evidence_check:['claim','explanation','evidence','source','limitations'],paired_cards:['left_label','left_content','right_label','right_content','relation'],generic_contrast:['left_label','left_content','right_label','right_content','relation'],generic_progression:['title','content'],stock_holdings_summary:['stock_name','stock_code','sector','investment_logic','period_change','outlook_risk'],concept_collection:['canonical_name','context','importance_reason','definition_snapshot']}
 const out=[];for(const item of component?.items||[]){for(const key of required[component.type]||[])if(item[key]!==undefined&&item[key]!==null&&String(item[key]).trim())out.push(String(item[key]));if(component.type==='attribute_matrix'){out.push(String(item.object_name));for(const col of component.columns||[]){out.push(String(col.label));const val=Array.isArray(item.attributes)?item.attributes.find(a=>a.key===col.key):null;const text=Array.isArray(item.attributes)?val?.value??val?.content??val?.text:item.attributes?.[col.key];if(text!=null&&String(text).trim())out.push(typeof text==='object'?JSON.stringify(text):String(text))}}if(component.type==='generic_parallel'){out.push(String(item.object_name));for(const f of item.fields||[])out.push(String(f.label),String(f.content))}if(component.type==='role_relation'&&Array.isArray(item.relations))for(const r of item.relations)out.push(String(r.target_role),String(r.relation));if(['insight_card','causal_chain','timeline','process_steps','attribute_matrix','role_relation','evidence_check','paired_cards'].includes(component.type))for(const child of item.children||[])out.push(...visibleComponentValues(child))}return out
}
export function enhanceContent(root){
 bindComponentInteractions(root)
 root.querySelectorAll('span[data-seek]').forEach(span=>{const button=document.createElement('button');button.type='button';button.className=span.className;button.dataset.seek=span.dataset.seek;button.textContent=span.textContent;span.replaceWith(button)})
 root.querySelectorAll('table.md-table').forEach(t=>{if(!t.parentElement.classList.contains('table-scroll')){const wrap=document.createElement('div');wrap.className='table-scroll';wrap.tabIndex=0;wrap.setAttribute('role','region');wrap.setAttribute('aria-label','完整表格，可左右滑动');t.before(wrap);wrap.append(t)}})
 root.querySelectorAll('pre.code-block').forEach(p=>{p.tabIndex=0;p.setAttribute('aria-label','完整代码，可左右滑动')})
 root.querySelectorAll('.glossary-info').forEach(e=>e.remove())
 root.querySelectorAll('h1,h2,h3,h4,h5').forEach((h,i)=>{if(!h.id)h.id='section-'+i;h.style.scrollMarginTop='var(--reading-anchor-offset, 126px)'})
}

// 逐字段oracle来自输入；不使用输出HTML生成“应当出现”的文本。
export function readingValues(value){
 if(typeof value!=='string')return []
 return value.split('\n').flatMap(line=>{
  const t=line.trim();if(!t||/^```/.test(t)||/^\|?[\s:|-]+\|?$/.test(t)||/^[-*_]{3,}$/.test(t))return []
  return(t.includes('|')?t.split('|'):t.split(/(?<=】)/u)).map(v=>v.trim().replace(/^#{1,6}\s*/,'').replace(/^[-*]\s+|^\d+\.\s+/,'').replace(/^(?:核心观点|支撑依据|数据\/例子|风险\/待核验|主张|机制|证据|性质)[：:]\s*/,''))
   .flatMap(v=>{const confidence=v.match(/^(确证|推测\/假说|推测|假说|有争议|争议|薄弱|待核验)[（(](.*)[）)]$/);return confidence?[confidence[1],confidence[2]]:[v]}).filter(Boolean)
 })
}
export function baseValues(id,p){
 if(['base.paragraph-outline','base.timestamp'].includes(id)&&p?.outline)return [...readingValues(typeof p.overview==='object'?p.overview.content_markdown:p.overview),...baseValues(id,p.outline)].filter(Boolean)
 if(['base.paragraph-outline','base.timestamp'].includes(id)&&Array.isArray(p))return p.flatMap(c=>[c.title,...(c.part_outline||[]).map(x=>x.content)])
 if(id==='base.transcript')return (p||[]).map(x=>x.text||x.content||'')
 if(id==='base.summary-seven'){let obj=p?.content_json??p;try{if(typeof obj==='string')obj=JSON.parse(obj)}catch{obj={}}obj=obj?.['标准总结']||obj||{};return summaryFields.flatMap(k=>lines(obj[k]))}
 if(id==='base.opinion-reading')return [p.claim,p.source_quote,p.issue,p.subject,p.stance,p.framework,p.mechanism,p.evidence,p.ring_nature].filter(Boolean)
 if(id==='base.content-review')return (p.items||[]).flatMap(x=>[x.analysis_context,x.material_context,x.analysis_section_title,x.material_match_note]).filter(Boolean)
 if(id==='base.summary-image')return []
 return readingValues(p)
}

export function renderParagraph(p){const source=x=>x==='bilibili'?'B站官方':x==='project'?'项目生成':'已有材料';let overview=p.overview;if(typeof overview==='object')overview=overview.content_markdown||overview.content||'';const raw=String(overview||'');const match=raw.match(/(?:^|\n)#{1,3}\s*(?:概要|摘要|总结)\s*\n([\s\S]*?)(?=\n#{1,3}\s|$)/);const excerpt=match?match[1].trim():raw;return `<section class="paragraph-overview"><h3>总体概要</h3><p class="reading-muted">${source(p.overview_source?.provider||p.overview?.source?.provider||p.outline_source?.provider)}</p>${renderMarkdown(excerpt)}</section><section><h3>分段概要</h3><p class="reading-muted">${source(p.outline_source?.provider)}</p>${renderOutline(p.outline||[])}</section>${raw?`<details class="original-material"><summary>查看原始摘要全文</summary>${renderMarkdown(raw)}</details>`:''}`}
const ISSUES={numeric_claim_unmatched:['无来源数字','分析中的这一数字未在原始材料中找到直接对应的出处，请结合上下文判断。'],summary_conflict_suspected:['总结与材料冲突','正式总结中的这一内容与字幕或发布时间推算结果不一致（正式总结仅作防漏索引，不是一手事实来源），请结合上下文判断。'],unsupported_fact_suspected:['字幕外知识','这一表述包含原始材料中未出现的信息，可能来自模型自身知识，请结合上下文判断。'],external_citation_suspected:['疑似虚构引用','这一引用在原始材料中未找到对应出处，请结合上下文判断。'],quote_not_verbatim:['引用不逐字','这一引用与原始材料的文字不完全一致，可能存在转述或改写，请结合上下文判断。'],term_binding_mismatch:['术语绑定不一致','相同数值绑定了不同专业术语，可能不是同一含义，请结合上下文判断。']}
export function renderReviews(p){if(p.feature_enabled===false||p.error||!p.items?.length)return '<p class="reading-empty">无核查项时不出现核查区；当前展示其不挂载状态。</p>';return `<section class="review-note"><h3>内容核查提示</h3><p class="reading-muted">以下表述与原始材料可能存在差异，不代表分析一定有误。</p>${p.items.map(x=>{const issue=ISSUES[x.issue_type]||[x.issue_type||'其他','分析表述与原始材料可能存在差异，请结合上下文判断。'];const source={subtitle:'字幕',description:'视频简介',published_at:'发布时间',formal_summary:'正式总结'}[x.material_source]||x.material_source||'原始材料';return `<article class="review-comparison" data-issue-type="${e(x.issue_type)}"><header><strong>${e(issue[0])}</strong><span>材料来源：${e(source)}</span></header><section class="review-analysis"><span class="reading-field-label">分析中的相关表述</span>${x.analysis_section_title?`<p class="reading-muted">章节：${e(x.analysis_section_title)}</p>`:''}<p>${e(x.analysis_context||x.analysis_excerpt||'未能定位到分析正文中的完整句子。')}</p></section><section class="review-material"><span class="reading-field-label">对应原始材料${x.material_match_note?' · '+e(x.material_match_note):''}</span><p>${x.material_timestamp_seconds!=null?`<button class="time-control" data-seek="${Number(x.material_timestamp_seconds)||0}">${timestamp(x.material_timestamp_seconds)}</button> `:''}${e(x.material_context||x.material_excerpt||'未在可定位的原始材料中找到对应表述，需结合视频自行核查。')}</p></section><p class="reading-muted">${e(issue[1])}</p><div class="review-votes">${[['A','分析正确'],['B','原始材料正确'],['C','都不对，需管理员核查']].map(([k,v])=>`<button disabled>${k}. ${v} · ${Number(x.votes?.[k])||0}</button>`).join('')}</div><p class="reading-muted">未登录：可查看当前票数，登录后可投票。</p></article>`}).join('')}</section>`}
export function renderOpinion(p,sample={}){const context=sample.context||{},parent=context.parent;const field=(label,value)=>value?`<p><span class="reading-field-label">${e(label)}</span>${e(value)}</p>`:'';const card=x=>`<article class="opinion-reading"><header><span>${e(x.card_kind||'观点')}</span>${x.status==='legacy'?'<span>旧版／资料卡</span>':''}${x.importance?`<span>${e(x.importance)}</span>`:''}</header>${x.parent_id?`<p class="opinion-parent">从属论证环${context.ring_index?' '+context.ring_index+' / '+context.ring_count:''} · ${e(parent?.claim||'所属上级观点')}</p>`:''}<h3>${e(x.claim||x.title||x.stance_label||x.issue||x.subject||'未命名')}</h3>${(x.concepts||[]).length?`<p class="opinion-concepts">${x.concepts.map(c=>`<span>${e(c)}</span>`).join('')}</p>`:''}${field('议题',x.issue)}${field('对象',x.subject)}${field('立场',x.stance)}${field('框架',x.framework)}${x.content_text||x.content_markdown?`<p>${e(x.content_text||x.content_markdown)}</p>`:''}${field('机制',x.mechanism)}${field('证据',x.evidence)}${field('性质',x.ring_nature)}${x.source_quote?`<blockquote>${e(x.source_quote)}</blockquote>`:''}${(x.ring_items||x.composite_children||[]).map((r,i)=>`<section class="opinion-ring"><strong>环${i+1} · ${e(r.claim||r.主张||'（无主张）')}</strong>${field('性质',r.nature||r.性质)}</section>`).join('')}<p class="reading-muted">${e(context.creator_name||sample.creator_name||'')}${context.video_title||sample.video_title?' · '+e(context.video_title||sample.video_title):''}${context.bvid?` <a href="https://www.bilibili.com/video/${e(context.bvid)}" target="_blank" rel="noopener">来源视频</a>`:''}</p>${x.timestamp_start!=null?`<button class="time-control" data-seek="${Number(x.timestamp_start)||0}">${timestamp(x.timestamp_start)}</button>`:''}</article>`;return parent?`<section class="opinion-family"><p class="opinion-family-label">上级观点</p>${card(parent)}<section class="opinion-child"><p class="opinion-family-label">属于上级观点的论证环</p>${card(p)}</section></section>`:card(p)}
