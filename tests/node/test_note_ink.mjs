import test from 'node:test'
import assert from 'node:assert/strict'
import {resolveNoteInk} from '../../web/src/utils/noteInk.js'

const text = '要在**资源有限**时保留余地。另一段话。另一段话。'
const components = [{type:'concept_collection', items:[{canonical_name:'资源有限'}, {canonical_name:'外部术语'}]}]
function build(note_marks, status='completed') {
  return resolveNoteInk({content_json:JSON.stringify({structure:{note_marks, status}})}, text, components)
}
test('段落按正文原话定位，重复标注只保留最重要的一种', () => {
  const excerpt = '在资源有限时保留余地'
  assert.deepEqual(build([{kind:'key',excerpt}, {kind:'thesis',excerpt}, {kind:'summary',excerpt:'另一段话。另一段话。内容错误'}]),
    [{kind:'thesis',excerpt},{kind:'term',excerpt:'资源有限'}])
})
test('旧数据、失败、错误输入和未知颜色不注入标记', () => {
  assert.deepEqual(build(undefined), [])
  assert.deepEqual(build([], 'failed'), [])
  assert.deepEqual(resolveNoteInk({content_json:'bad'},text,components), [])
  assert.deepEqual(build([null, {kind:'"onclick=',excerpt:'在资源有限时保留余地'}]), [{kind:'term',excerpt:'资源有限'}])
})
