import assert from 'node:assert/strict'
import { test } from 'node:test'
import { submitVideoFeedback } from './feedback.js'
import { isNonKnowledge } from '../utils/videoClassification.js'

test('留言走既有匿名入口，保留视频 BV 号和准确分 P', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, id: 1 }))
  const video = { bvid: 'BV1F31Xz1EwE', page_number: 2 }
  assert.equal((await submitVideoFeedback(video, ' 请复核 ', ' 联系方式 ')).id, 1)
  const [path, request] = fetch.mock.calls[0].arguments
  assert.equal(path, '/api/feedback')
  assert.equal(request.credentials, 'omit')
  assert.equal(request.method, 'POST')
  assert.deepEqual(request.headers, { 'Content-Type': 'application/json' })
  assert.deepEqual(JSON.parse(request.body), {
    video_key: 'BV1F31Xz1EwE_p2', message: '请复核', contact: '联系方式', source: 'web',
  })
  await assert.rejects(submitVideoFeedback({ bvid: video.bvid }, '请复核', ''), /未能确认/)
  assert.equal(fetch.mock.callCount(), 1)
})

test('接口限流或返回无效回执时，留言不算发送成功', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json(
    { detail: { message: '每小时最多发送3条留言，请稍后再试。' } }, { status: 429 },
  ))
  await assert.rejects(submitVideoFeedback({ video_key: 'BV1F31Xz1EwE_p1' }, '请复核', ''), /每小时最多/)
  globalThis.fetch.mock.mockImplementation(async () => new Response('unavailable'))
  await assert.rejects(submitVideoFeedback({ video_key: 'BV1F31Xz1EwE_p1' }, '请复核', ''), /未确认送达/)
})

test('卡片与详情共用非知识判断，保留权威投影和历史兼容', () => {
  const legacy = { sub_category: '非知识类', sub_category_status: 'not_recommended' }
  assert.equal(isNonKnowledge({ ...legacy, classification: { knowledge_status: 'knowledge' } }), false)
  assert.equal(isNonKnowledge({ classification: { knowledge_status: 'non_knowledge' } }), true)
  assert.equal(isNonKnowledge({ knowledge_status: 'non_knowledge' }), true)
  assert.equal(isNonKnowledge({ ...legacy, classification: { synthesized: true } }), true)
  assert.equal(isNonKnowledge({ ...legacy, knowledge_status: 'knowledge' }), false)
})
