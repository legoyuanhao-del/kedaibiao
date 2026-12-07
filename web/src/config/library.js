// 与旧站 app_core.js 保持一致的视频分类常量
export const ASSIGNABLE_VIDEO_TYPES = [
  '时政分析',
  '金融投资',
  '政治经济学',
  '历史文明研究',
  '自然科学',
  '计算机AI类',
  '社会分析',
  '心理哲学',
  '文化类',
  '法律',
  '医学健康',
  '商业管理',
  '科技数码',
]

export const VIDEO_TYPES = ['全部', ...ASSIGNABLE_VIDEO_TYPES, '通用类型']

// 全站卡片的五个内容状态：固定两字标签，独立配色。
export const STATUS_LABELS = [
  { key: 'quick', label: '段落', color: '#64748b', background: '#f1f5f9', has: v => v.has_quick_summary },
  { key: 'transcript', label: '字幕', color: '#009bd3', background: '#eefaff', has: v => v.has_transcript },
  { key: 'formal', label: '梳理', color: '#f59f00', background: '#fff9eb', has: v => v.has_formal_summary },
  { key: 'analysis', label: '专题', color: '#ef5b8d', background: '#fff1f6', has: v => v.has_analysis },
  { key: 'motion', label: '动画', color: '#b45309', background: '#fff7ed', has: v => v.has_motion },
]
export function statusStyle(label) {
  return {
    '--status-color': `var(--status-${label.key}-ink, ${label.color})`,
    '--status-background': `var(--status-${label.key}-bg, ${label.background})`,
  }
}
