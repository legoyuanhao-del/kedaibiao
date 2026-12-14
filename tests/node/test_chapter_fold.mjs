import { test } from 'node:test'
import assert from 'node:assert/strict'
import { setChapterExpanded, resetChapterFold } from '../../web/src/utils/chapterFold.js'
function fixture() {
  const classes = new Set(), attrs = new Map(), icon = {textContent:''}
  const button = { dataset:{foldTitle:'试验章节'}, setAttribute:(k,v)=>attrs.set(k,v), querySelector:()=>icon }
  const target = { classList:{add:k=>classes.add(k),remove:k=>classes.delete(k)} }
  return {button,target,classes,attrs,icon}
}
test('折起后立刻跳读会取消待隐藏动作，避免到达目标后又被折掉', async () => {
  const saved=globalThis.matchMedia;globalThis.matchMedia=()=>({matches:false})
  const f=fixture()
  try {
    setChapterExpanded(f.button,[f.target],false)
    assert.equal(f.attrs.get('aria-expanded'),'false')
    setChapterExpanded(f.button,[f.target],true)
    await new Promise(resolve=>setTimeout(resolve,155))
    assert.equal(f.classes.size,0)
    assert.equal(f.attrs.get('aria-expanded'),'true')
    assert.equal(f.icon.textContent,'−')
    assert.equal(f.attrs.get('aria-label'),'收起本节：试验章节')
  } finally {resetChapterFold(f.button);globalThis.matchMedia=saved}
})
test('减少动态效果下直接改变可见性，不等待动效',()=>{
  const saved=globalThis.matchMedia;globalThis.matchMedia=()=>({matches:true})
  const f=fixture()
  try {
    setChapterExpanded(f.button,[f.target],false)
    assert.ok(f.classes.has('analysis-fold-hidden'))
    setChapterExpanded(f.button,[f.target],true)
    assert.equal(f.classes.size,0)
  } finally {resetChapterFold(f.button);globalThis.matchMedia=saved}
})
