// 检查预期由源码入口/视觉主体定义；不是根据当前渲染结果反推“通过”。
export const LEGACY_CLASSES={
 'legacy.logic-ring':['logic-card','lc-claim','lc-mech','lc-evid','lc-nature'],
 'legacy.viewpoint-support':['viewpoint-card-light','vp-bands','vp-band'],
 'legacy.viewpoint-chain':['viewpoint-parent','logic-chain-nested'],
 'legacy.interview-light':['interview-card','interview-card-light','interview-band'],
 'legacy.interview-full':['interview-card','interview-band'],
 'legacy.steps-marker':['step-card','step-num','step-body'],
 'legacy.steps-numbered':['step-card','step-num','step-body'],
 'legacy.timeline':['timeline-vertical','tl-item','tl-marker','tl-content'],
 'legacy.fact-check':['fact-check-row','fact-check-cell'],
 'legacy.asset-grid':['asset-analysis-card','asset-card-field'],
 'legacy.evidence-grid':['evidence-grade-block','evidence-card-grid','ev-badge','ev-confidence'],
 'legacy.evidence-rows':['evidence-grade-block','evidence-row-list','ev-badge','ev-source'],
 'legacy.glossary':['glossary-item','glossary-def'],
 'legacy.glossary-rev':['glossary-item','glossary-def'],
 'legacy.section-h2':['sa-section','sa-section-head'],
 'legacy.section-h3-h4':['ts-level-3','ts-level-4'],
 'legacy.markdown-table':['md-table'],
 'legacy.finance-inline':['finance-up','finance-down'],
}
export function classNames(html){return new Set([...String(html).matchAll(/class="([^"]*)"/g)].flatMap(m=>m[1].split(/\s+/)))}
export function missingLegacyClasses(id,html){const classes=classNames(html);return(LEGACY_CLASSES[id]||[]).filter(c=>!classes.has(c))}
export const BASE_SELECTORS={
 'base.paragraph':['p'],'base.heading':['h2','h3','h4'],'base.table':['table','th','td'],
 'base.lists':['li'],'base.quote':['blockquote'],'base.code':['pre.code-block','code'],
 'base.inline':['strong'],'base.timestamp':['[data-seek]'],'base.link-fallback':['p'],
 'base.media-fallback':['p'],'base.summary-image':['img'],
 'base.summary-seven':['[data-summary-field="主题"]','[data-summary-field="背景"]','[data-summary-field="视频结构"]','[data-summary-field="逻辑来源"]','[data-summary-field="核心论点"]','[data-summary-field="例子细节"]','[data-summary-field="视频关键论点"]'],
 'base.paragraph-outline':['.paragraph-outline h3','.outline-part'],'base.transcript':['.transcript-row [data-seek]','.transcript-row p'],
 'base.opinion-reading':['.opinion-reading blockquote'],'base.content-review':['.review-comparison','.review-analysis','.review-material','.review-votes'],
}
export function auditRenderedBranch(root,state){
 const id=state.entry.id,group=state.entry.group,out=[],add=(name,ok)=>out.push({name,ok:!!ok})
 if(group==='legacy')for(const c of LEGACY_CLASSES[id]||[])add('legacy-body.'+c,root.querySelector('.'+c))
 if(group==='base')for(const selector of BASE_SELECTORS[id]||[])add('base-body.'+selector,root.querySelector(selector))
 if(group==='dispatcher'){
  const p=state.result.plan,components=p?.segments?.filter(s=>s.kind==='component')||[],md=p?.segments?.filter(s=>s.kind==='md').map(s=>s.text).join('\n')||'', fallback=()=>root.querySelector('.unresolved-fallback')
  const source=state.result.source
  switch(id){
   case'content_json.missing_or_invalid':add('invalid-json-legacy',p===null&&root.querySelector('.sa-section'));break
   case'markdown.empty':add('empty-reading-state',p===null&&root.querySelector('.reading-empty'));break
   case'hash.stale':add('stale-body-only',p?.bodyOnly&&!root.querySelector('.component-card'));break
   case'quotes.only':add('quote-visible',root.querySelector('.analysis-inline-quote'));add('quote-subsequent-heading',[...root.querySelectorAll('h2')].some(h=>h.textContent==='后续检查'));add('quote-not-literal-marker',!root.textContent.includes('=='));break
   case'tail.fixed':add('fixed-tail',p?.tail?.length===1&&root.querySelector('.cc-type-concept_collection'));break
   case'coverage.valid':add('coverage-replaced-once',components.length===1&&!md.includes('这是需要核对的原文段落。'));break
   case'coverage.conflict':add('coverage-conflict-fallback',components.length===1&&p?.fallbacks?.length===1&&fallback());break
   case'coverage.full_pipeline.hide':add('uncovered-hidden-original-kept',components.length===0&&md===source.content_markdown&&!root.querySelector('.component-card'));break
   case'anchor.resolve':add('anchor-mounted-original-kept',components.length===1&&md.includes('这是需要核对的原文段落。')&&root.querySelector('.cc-type-causal_chain'));break
   case'anchor.unresolved':add('unresolved-fallback-text',p?.fallbacks?.length===1&&fallback()?.textContent.includes('原文降级'));break
   case'card.unknown_or_invalid':add('unknown-card-fallback',root.querySelector('[data-render-path="fallback"]'));break
   case'nested.dynamic':add('nested-parent-child',root.querySelector('[data-depth="1"]')&&root.querySelector('.cc-child-label'));break
  }
 }
 return out
}
