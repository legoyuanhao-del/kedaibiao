import test from 'node:test'
import assert from 'node:assert/strict'
import { legacyArticleSections, legacySections, legacyClaimTargets } from '../../web/src/utils/legacyReading.js'
import { renderMarkdown } from '../../web/src/utils/renderMarkdown.js'

function element(tagName, textContent, children = [], code = false) {
  return {
    tagName, textContent, children,
    matches: selector => selector.split(', ').includes(tagName.toLowerCase()),
    querySelector: selector => selector === 'code' && code ? {} : null,
  }
}

const claim = '这句话完整出现在文章实际渲染出来的其中一个段落里面。'
const alt = '这是另一段内容，与前一段的核心论点没有任何字面上的重合。'
const target = (line, sections, fields = {}) => legacyClaimTargets({ ...fields, '核心论点': line }, sections).get(line) ?? null

test('keeps the target position under repeated titles and nested headings after the article title', () => {
  const root = { children: [
    element('H1', '文章总标题'), element('P', '引言'),
    element('H2', '第一章'), element('P', alt), element('H3', '同名小节'), element('P', claim), element('P', '这个章节还解释了论点背后的历史条件以及涉及的主要人物。'),
    element('H2', '第二章'), element('H3', '同名小节'), element('P', alt),
  ] }
  const sections = legacyArticleSections('plain markdown', root)
  assert.deepEqual(sections.map(({ index, title, depth }) => [index, title, depth]), [
    [1, '第一章', 0], [2, '同名小节', 1], [3, '第二章', 0], [4, '同名小节', 1],
  ])
  assert.equal(target(`- **${claim}**`, sections)?.index, 2)
  assert.equal(target(alt, sections), null)
})

test('leaves short, approximate, cross-item and code matches as text', () => {
  const sections = legacySections([
    element('H2', '一'),
    element('UL', '', [element('LI', claim.slice(0, 12)), element('LI', claim.slice(12))]),
    element('P', claim, [], true),
    element('PRE', claim),
    element('H2', '二'), element('P', alt),
  ])
  assert.equal(target(claim, sections), null)
  assert.equal(target(alt.slice(0, 7), sections), null)
  assert.equal(target(alt.replace('前一段', '上一段'), sections), null)
})

test('legacy navigation leaves either type of fence alone and retains Markdown rendering', () => {
  for (const fence of ['```', '~~~']) {
    assert.deepEqual(legacyArticleSections(`${fence}\n## 伪标题\n${fence}`, { children: [element('H2', '伪标题')] }), [])
  }
  const output = renderMarkdown('## **真实标题**\n\n```txt\n## 代码里的标题\n```\n\n09:00 回看')
  assert.equal(output, '<h2><strong>真实标题</strong></h2><pre class="code-block"><code class="language-txt">## 代码里的标题</code></pre><p><span class="time-link" data-seek="540">09:00</span> 回看</p>')
})

test('suppresses recap headings and generic chapters that only repeat overview lines', () => {
  const context = '这个章节还解释了论点背后的历史条件以及涉及的主要人物。'
  for (const title of ['一、核心论点', '2. 视频关键论点（续）', '主题', '逻辑来源', '视频结构：']) {
    const sections = legacySections([element('H2', title), element('P', claim), element('P', context)])
    assert.equal(target(claim, sections), null)
  }
  const sections = legacySections([element('H2', '回顾'), element('P', claim), element('P', alt)])
  assert.equal(target(claim, sections, { '主题': alt }), null)
  assert.equal(target(claim, sections)?.title, '回顾')
  const repeat = legacySections([
    element('H2', '核心论点'), element('P', claim),
    element('H2', '真正章节'), element('P', claim), element('P', context),
  ])
  assert.equal(target(claim, repeat), null)
})
