import assert from 'node:assert/strict'
import test from 'node:test'
import { sourceVideoUrl } from '../../web/src/utils/videoLinks.js'
import { groupTranscript, readingChapters, searchTranscript, storedReadingChapters, transcriptOriginal, transcriptTime } from '../../web/src/utils/transcriptReading.js'

test('按章节或分钟分组，未知时间和重复时间都保留原话', () => {
  const segments = [
    { from: 0, text: '  开头 ' }, { start: 59.999, text: '分钟内' },
    { timestamp: '01:00.125', content: '跨分钟' }, { start: 60.125, text: '跨分钟' },
    { start: ' ', text: '没有时间，但保留文字' }, { start: 67.987, text: '新章节\n原话' },
  ]
  const chapters = readingChapters([{ timestamp: '01:07', title: '短标题' }])
  const groups = groupTranscript(segments, chapters)
  assert.deepEqual(groups.map(group => group.title), ['第 1 分钟', '第 2 分钟', '无时间标记的字幕', '短标题'])
  assert.deepEqual(groups.flatMap(group => group.rows.map(row => row.time)), [0, 59.999, 60.125, 60.125, null, 67.987])
  assert.deepEqual(groups.flatMap(group => group.rows.map(row => row.text)), segments.map(row => row.text ?? row.content))
  assert.equal(transcriptTime('1:02:03.750'), 3723.75)
  assert.equal(transcriptTime('01:99'), null)
})

test('重复原分 P 的四个截取片段依序保留，跨边界按真实源视频定位', () => {
  const bvid = 'BV1A12345678'
  const cuts = [
    { page_number: 2, src_from_sec: 47, src_to_sec: 67, time_offset_sec: 0 },
    { page_number: 1, src_from_sec: 120, src_to_sec: 150, time_offset_sec: 20 },
    { page_number: 2, src_from_sec: 203, src_to_sec: 213, time_offset_sec: 50 },
    { page_number: 3, src_from_sec: 0, src_to_sec: 15, time_offset_sec: 60 },
  ].map(cut => ({ ...cut, source_bvid: bvid }))
  const chapters = readingChapters([{ timestamp: 0, title: '前文' }, { timestamp: 50, title: '后文' }])
  const groups = groupTranscript([1.25, 20, 20.25, 50, 60.5].map((start, index) => ({ start, text: `原句 ${index}` })), chapters, cuts)
  assert.deepEqual(groups.map(group => group.title), ['前文', '第 3 分钟', '后文', '第 1 分钟'])
  assert.deepEqual(groups.map(group => group.partLabel), ['原 P2', '原 P1', '原 P2', '原 P3'])
  const rows = groups.flatMap(group => group.rows)
  assert.deepEqual(rows.map(row => row.sourceTime), [48.25, 120, 120.25, 203, 0.5])
  assert.deepEqual(rows.map(row => sourceVideoUrl({}, row.time, cuts)), ['2:48', '1:120', '1:120', '2:203', '3:0'].map(pair => {
    const [page, time] = pair.split(':')
    return `https://www.bilibili.com/video/${bvid}?p=${page}&t=${time}`
  }))
})

test('搜索可找到重复行和独立保存的完整版原话；清空恢复全部', () => {
  const groups = groupTranscript([{ from: 2, text: 'ABC 第一处' }, { from: 65, text: 'abc 第二处' }, { from: 68, text: '其他内容' }])
  const text = 'ABC 第一处\nabc 第二处\n其他内容'
  assert.equal(transcriptOriginal(groups, text), '')
  const original = transcriptOriginal(groups, `${text}\n归档还有一句 XYZ`)
  assert.equal(searchTranscript(groups, original, ' aBc ').count, 2)
  assert.equal(searchTranscript(groups, original, 'xyz').original, '归档还有一句 XYZ')
  assert.equal(searchTranscript(groups, original, '没有').count, 0)
  assert.equal(searchTranscript(groups, original, '').count, 3)
  assert.equal(searchTranscript([], '纯文本旧字幕\n末行对应关键词', '关键词').original, '末行对应关键词')
})

test('兼容已保存的旧章节形状，首选当前章节合同', () => {
  const outline = [{ timestamp: 0, title: '当前章节' }]
  const quick = { content_json: '{"raw":{"model_result":{"outline":[{"timestamp":"00:15","title":"历史章节"}]}}}' }
  assert.equal(storedReadingChapters({ outline }, quick)[0].title, '当前章节')
  assert.deepEqual(storedReadingChapters({ outline: [] }, quick), [{ timestamp: 15, title: '历史章节' }])
})

test('七小时字幕完整可搜，大范围命中时等用户展开具体时间段', () => {
  const rows = Array.from({ length: 10073 }, (_, i) => ({ start: i * 2.5, text: `字幕原话 ${i + 1}` }))
  const groups = groupTranscript(rows)
  assert.equal(groups.length, 420)
  assert.equal(groups.flatMap(group => group.rows).length, 10073)
  const wide = searchTranscript(groups, '', '字幕原话')
  assert.equal(wide.count, 10073)
  assert.equal(wide.expand, false)
  const narrow = searchTranscript(groups, '', '字幕原话 9372')
  assert.equal(narrow.count, 1)
  assert.equal(narrow.expand, true)
  assert.equal(narrow.groups[0].rows[0].time, 23427.5)
})

test('首章慢一秒时开头原话归入首章，时间与搜索仍在原位，缺章节才按分钟', () => {
  const rows = [0, 1, 59, 61, 601].map(from => ({ from, text: '原话' + from }))
  assert.deepEqual(groupTranscript(rows).map(g => g.title), ['第 1 分钟', '第 2 分钟', '第 11 分钟'])
  const groups = groupTranscript(rows, readingChapters([{timestamp: 1, title: '观点'}, {timestamp: 601, title: '论证'}]))
  assert.deepEqual(groups.map(g => g.title), ['观点', '论证'])
  assert.deepEqual(groups[0].rows.map(r => r.time), [0, 1, 59, 61])
  assert.equal(groups[0].start, 0)
  assert.equal(searchTranscript(groups, '', '原话0').count, 1)
})
