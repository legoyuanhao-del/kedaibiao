// Synthetic API responses for the extension's offline reading tests.
const segments = Array.from({ length: 676 }, (_, index) => ({
  start: index * 2,
  text: `测试字幕第 ${index + 1} 段`,
}))

export const materialDetail = {
  video: { bvid: 'BV1A12345678', cid: 11, page_number: 1, title: '离线测试视频' },
  transcript: {
    content_text: segments.map(segment => segment.text).join('\n'),
    segments_json: JSON.stringify(segments),
  },
  paragraph_summary: {
    overview: '测试用概要，包含三章。',
    overview_source: 'bilibili',
    outline_source: 'bilibili',
    has_outline: true,
    outline: [0, 120, 240].map((timestamp, index) => ({
      timestamp,
      title: `测试章节 ${index + 1}`,
      part_outline: [{ timestamp: timestamp + 12, content: '测试章节正文' }],
    })),
  },
  formal_summary: null,
  analyses: [],
  artifacts: [],
}

export const unclassifiedDetail = {
  ...materialDetail,
  paragraph_summary: {
    ...materialDetail.paragraph_summary,
    outline: [
      { timestamp: 1, title: '起点', part_outline: [101, 144, 305, 601, 601].map(timestamp => ({ timestamp, content: '模拟时间节点' })) },
      { timestamp: 756, title: '中段', part_outline: [794, 1201, 1201, 1292, 1470].map(timestamp => ({ timestamp, content: '模拟时间节点' })) },
    ],
  },
}

function analyzedDetail(index) {
  const content = { 主题: `测试主题 ${index}`, 核心论点: ['仅供测试'] }
  const structure = {
    status: 'completed',
    components: [{
      type: 'causal_chain',
      items: [{ label: `模拟因果环 ${index}`, input_or_cause: '原因', mechanism: '过程', result: '结果' }],
    }],
  }
  return {
    ...materialDetail,
    video: { ...materialDetail.video, bvid: `BV1A1234567${index}` },
    analyses: [{
      id: index,
      content_markdown: `# 模拟专题解读 ${index}\n\n仅供测试的段落。`,
      content_json: JSON.stringify({ ...content, structure }),
      video_type: `测试类型 ${index}`,
      created_by_display: '模拟署名',
      model_name: '模拟模型',
    }],
    formal_summary: {
      content_markdown: '# 模拟全文梳理\n\n仅供测试的正文。',
      content_json: content,
    },
  }
}

export const analyzedDetails = {
  '266': analyzedDetail(1),
  '273': analyzedDetail(2),
  '66': analyzedDetail(3),
  '289': { ...materialDetail, classification: { knowledge_status: 'non_knowledge' } },
}

export const longAnalysisDetail = analyzedDetail(4)
const firstAnalysis = longAnalysisDetail.analyses[0]
firstAnalysis.id = 104
firstAnalysis.content_markdown = Array.from({ length: 120 }, (_, index) =>
  `## 模拟段落 ${index + 1}\n\n这是专用于离线回归的大段正文示例，用于验证身份读取失败时仍可访问完整的站内解读。`
).join('\n\n')
