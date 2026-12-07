// 旧站结构化类型化分析渲染器（app_detail.js 中提取，适配 Vue v2）
// 输入：markdown 字符串；输出：HTML 字符串，供 StructuredAnalysis.vue v-html 使用。

function escapeHtml(value = '') {
  return String(value).replace(/[&<>"']/g, (char) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' }[char]),
  )
}

function stripCodeFences(md) {
  const s = String(md || '').trim()
  const m = s.match(/^```[a-zA-Z]*\s*\n([\s\S]*?)\n```$/)
  return m ? m[1].trim() : s
}

function formatTimestamp(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds || 0) || 0))
  const hours = Math.floor(value / 3600)
  const minutes = Math.floor((value % 3600) / 60)
  const sec = value % 60
  const pad = (item) => String(item).padStart(2, '0')
  return hours ? `${pad(hours)}:${pad(minutes)}:${pad(sec)}` : `${pad(minutes)}:${pad(sec)}`
}

function parseTimestampText(text) {
  const parts = String(text || '').split(':').map((item) => Number(item))
  if (parts.some((item) => Number.isNaN(item))) return null
  if (parts.length === 2) return parts[0] * 60 + parts[1]
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2]
  return null
}

export function renderMarkdownLite(markdown) {
  const lines = String(markdown || '').split(/\r?\n/)
  const html = []
  let i = 0
  let listMode = null

  const closeList = () => {
    if (listMode) {
      html.push(`</${listMode}>`)
      listMode = null
    }
  }
  const openList = (mode) => {
    if (listMode === mode) return
    closeList()
    html.push(`<${mode}>`)
    listMode = mode
  }

  function parseMarkdownTableRow(row) {
    const trimmed = String(row || '').trim()
    const cells = trimmed.split('|').map((c) => c.trim())
    if (trimmed.startsWith('|')) cells.shift()
    if (trimmed.endsWith('|')) cells.pop()
    return cells
  }

  function inlineFormat(text) {
    let t = escapeHtml(text)
    t = t.replace(/`([^`]+)`/g, '<code>$1</code>')
    // 写作 pass 用 ==句子== 表示段落内金句。它是受控 Markdown 记号，渲染后不向读者展示等号。
    t = t.replace(/==([^=\n]+?)==/g, '<span class="analysis-inline-quote">$1</span>')
    t = t.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    t = t.replace(/(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)/g, '<em>$1</em>')
    t = t.replace(/(^|[^\d])((?:\d{1,2}:)?\d{1,2}:\d{2})(?=\s|[：:]|$)/g, (match, prefix, timestamp) => {
      const seconds = parseTimestampText(timestamp)
      if (seconds === null) return match
      return `${prefix}<button class="summary-time-link" data-action="jump-transcript" data-seek="${seconds}">${timestamp}</button>`
    })
    t = t
      .replace(/(上涨|涨幅|涨停|涨|反弹|回升|盈利|增持|高股息|红利)/g, '<span class="finance-up">$1</span>')
      .replace(/(下跌|跌幅|跌停|跌|回撤|亏损|减持|杀估值|破净|绿色)/g, '<span class="finance-down">$1</span>')
    return t
  }

  while (i < lines.length) {
    const line = lines[i]
    const text = line.trim()

    if (!text) {
      closeList()
      i++
      continue
    }

    if (text.startsWith('```')) {
      closeList()
      const lang = text.slice(3).trim()
      i++
      const codeLines = []
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i])
        i++
      }
      i++
      html.push(`<pre class="code-block"><code class="language-${escapeHtml(lang)}">${escapeHtml(codeLines.join('\n'))}</code></pre>`)
      continue
    }

    if (/^[-*_]{3,}$/.test(text)) {
      closeList()
      html.push('<hr>')
      i++
      continue
    }

    if (
      text.includes('|') &&
      i + 1 < lines.length &&
      /^\|?[-: |]*-[-: |]*\|?$/.test(lines[i + 1].trim()) &&
      lines[i + 1].trim().includes('-')
    ) {
      closeList()
      const headerRow = text
      const sepRow = lines[i + 1].trim()
      i += 2
      const bodyRows = []
      while (i < lines.length && lines[i].trim().includes('|')) {
        const bodyLine = lines[i].trim()
        if ((bodyLine.match(/\|/g) || []).length < 2) break
        bodyRows.push(bodyLine)
        i++
      }
      const headers = parseMarkdownTableRow(headerRow)
      const aligns = parseMarkdownTableRow(sepRow)
        .map((c) => {
          const s = c.trim()
          if (s.startsWith(':') && s.endsWith(':')) return 'center'
          if (s.endsWith(':')) return 'right'
          return 'left'
        })
        .slice(0, headers.length)
      let tableHtml = '<table class="md-table"><thead><tr>'
      headers.forEach((h, idx) => {
        tableHtml += `<th style="text-align:${aligns[idx] || 'left'}">${inlineFormat(h)}</th>`
      })
      tableHtml += '</tr></thead><tbody>'
      bodyRows.forEach((row) => {
        let cells = parseMarkdownTableRow(row)
        while (cells.length < headers.length) cells.push('')
        tableHtml += '<tr>'
        cells.slice(0, headers.length).forEach((cell, idx) => {
          tableHtml += `<td style="text-align:${aligns[idx] || 'left'}">${inlineFormat(cell)}</td>`
        })
        tableHtml += '</tr>'
      })
      tableHtml += '</tbody></table>'
      html.push(tableHtml)
      continue
    }

    if (text.startsWith('> ')) {
      closeList()
      const quoteLines = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i++
      }
      html.push(`<blockquote><p>${quoteLines.map((l) => inlineFormat(l)).join('<br>')}</p></blockquote>`)
      continue
    }

    if (text.startsWith('### ')) {
      closeList()
      html.push(`<h3>${inlineFormat(text.slice(4))}</h3>`)
      i++
      continue
    }
    if (text.startsWith('## ')) {
      closeList()
      html.push(`<h2>${inlineFormat(text.slice(3))}</h2>`)
      i++
      continue
    }
    if (text.startsWith('# ')) {
      closeList()
      html.push(`<h1>${inlineFormat(text.slice(2))}</h1>`)
      i++
      continue
    }

    if (/^\d+[.)]\s+/.test(text)) {
      openList('ol')
      html.push(`<li>${inlineFormat(text.replace(/^\d+[.)]\s+/, ''))}</li>`)
      i++
      continue
    }

    if (/^[-*]\s+/.test(text)) {
      openList('ul')
      html.push(`<li>${inlineFormat(text.slice(2))}</li>`)
      i++
      continue
    }

    closeList()
    html.push(`<p>${inlineFormat(text)}</p>`)
    i++
  }

  closeList()
  return html.join('')
}

// ---- 论证环 ----
const RING_HEAD_RE = /^\s*(?:[-*]\s*)?#{0,4}\s*\**\s*(第?\s*[一二三四五六七八九十百零\d]+\s*环[^*\n]*?)\**\s*$/
const RING_FIELDS = [
  ['主张', /^(?:作者)?\s*(?:主张|论点|核心主张)\s*[：:]/],
  ['机制', /^(?:机制|逻辑|运作机制)\s*[：:]/],
  ['证据', /^(?:证据|论据|数据|关键证据)\s*[：:]/],
  ['性质', /^性质\s*[：:]/],
]

function renderRingCard(title, bodyLines) {
  const fields = {}
  const order = []
  const intro = []
  let cur = null
  bodyLines.forEach((raw) => {
    const t = raw.replace(/\*\*/g, '').replace(/^\s*[-*]\s*/, '').trim()
    let hit = null
    let rest = t
    for (const [name, re] of RING_FIELDS) {
      if (re.test(t)) {
        hit = name
        rest = t.replace(re, '').trim()
        break
      }
    }
    if (hit) {
      cur = hit
      if (!fields[cur]) {
        fields[cur] = []
        order.push(cur)
      }
      if (rest) fields[cur].push(rest)
    } else if (cur) {
      fields[cur].push(raw)
    } else if (raw.trim()) {
      intro.push(raw)
    }
  })

  let isSpeculative = false
  order.forEach((name) => {
    if (name === '性质' && fields[name] && fields[name].length) {
      const natureText = fields[name].join('').trim()
      if (/推测|假说|可能|待验|间接|不够充分|尚无定论|有待/.test(natureText)) isSpeculative = true
    }
  })

  const inner = order
    .map((name) => {
      const cssClass =
        'lc-field lc-' + (name === '主张' ? 'claim' : name === '机制' ? 'mech' : name === '性质' ? 'nature' : 'evid')
      return `<div class="${cssClass}"><span class="lc-label">${name}</span><div class="lc-text">${renderMarkdownLite(fields[name].join('\n'))}</div></div>`
    })
    .join('')

  const introHtml = intro.length ? `<div class="lc-intro">${renderMarkdownLite(intro.join('\n'))}</div>` : ''
  return `<div class="logic-card${isSpeculative ? ' speculative' : ''}"><div class="lc-title">${escapeHtml(title)}</div>${introHtml}${inner}</div>`
}

// ---- 主入口 ----
export function renderAnalysisRichBody(content) {
  const md = stripCodeFences(content || '')
  const lines = md.split(/\r?\n/)
  const segments = [{ type: 'pre', lines: [] }]
  let current = segments[0]
  for (let index = 0; index < lines.length; index++) {
    const ringMatch = lines[index].match(RING_HEAD_RE)
    if (ringMatch) {
      current = { type: 'ring', title: ringMatch[1].trim(), lines: [] }
      segments.push(current)
      continue
    }
    if (current.type === 'ring' && /^\s*#{1,4}\s+\S/.test(lines[index])) {
      current = { type: 'post', lines: [] }
      segments.push(current)
    }
    current.lines.push(lines[index])
  }

  const rings = segments.filter((segment) => segment.type === 'ring')
  if (!rings.length) return renderStructuredMarkdownSegment(md)

  const preLines = (segments.find((s) => s.type === 'pre') || {}).lines || []
  const preText = preLines.join('\n').trim()
  let preLastHeading = null
  for (let i = preLines.length - 1; i >= 0; i--) {
    const hm = preLines[i].match(/^\s*#{3,4}\s+(\S.*)/)
    if (hm) {
      preLastHeading = hm[1].trim()
      break
    }
  }
  const ringsAfterViewpoint =
    preLastHeading &&
    (/核心观点|观点判断|主要观点|核心主张|立场判断/.test(preLastHeading) || /核心观点|观点[：:]/.test(preText.slice(-300)))

  if (ringsAfterViewpoint) {
    const combinedLines = preLines.concat()
    rings.forEach((r) => {
      combinedLines.push(r.title)
      combinedLines.push(...r.lines)
    })
    const postSeg = segments.find((s) => s.type === 'post')
    if (postSeg && postSeg.lines.length) combinedLines.push(...postSeg.lines)
    return renderStructuredMarkdownSegment(combinedLines.join('\n'))
  }

  const output = []
  segments.forEach((segment) => {
    if (segment.type === 'ring') return
    const text = segment.lines.join('\n').trim()
    if (text) output.push(renderStructuredMarkdownSegment(text))
    if (segment.type === 'pre') {
      output.push(
        `<div class="logic-chain">${rings.map((ring) => renderRingCard(ring.title, ring.lines)).join('<div class="logic-arrow" aria-hidden="true">↓</div>')}</div>`,
      )
    }
  })
  return output.join('')
}

// ---- section 切分与渲染 ----
function renderStructuredMarkdownSegment(markdown) {
  const lines = String(markdown || '').split(/\r?\n/)
  const sections = []
  let preSectionLines = []
  let currentSection = null

  for (let i = 0; i < lines.length; i++) {
    const headingMatch = lines[i].match(/^\s*(#{2,4})\s+(\S.*)/)
    if (headingMatch) {
      const level = headingMatch[1].length
      const headingText = headingMatch[2].trim()
      if (currentSection) sections.push(currentSection)
      currentSection = { heading: { level, text: headingText, lineIdx: i }, bodyLines: [] }
    } else if (currentSection) {
      currentSection.bodyLines.push(lines[i])
    } else {
      preSectionLines.push(lines[i])
    }
  }
  if (currentSection) sections.push(currentSection)

  const output = []
  if (preSectionLines.length) output.push(renderStructuredBody(preSectionLines))
  for (const sec of sections) output.push(renderTsUnit(sec))
  return output.join('')
}

function renderTsUnit(sec) {
  const heading = sec.heading
  const bodyLines = sec.bodyLines
  const bodyText = bodyLines.join('\n').trim()
  const structType = detectSectionStructType(heading.text, bodyLines)

  let bodyHtml = ''
  if (structType === 'viewpoint+chain') bodyHtml = renderViewpointWithChain(bodyLines)
  else if (structType === 'viewpoint+support') bodyHtml = renderViewpointWithSupport(bodyLines)
  else if (structType === 'evidence-grade') bodyHtml = renderStructuredBody(bodyLines)
  else if (structType === 'timeline') bodyHtml = renderStructuredBody(bodyLines)
  else if (structType === 'glossary') bodyHtml = renderStructuredBody(bodyLines)
  else bodyHtml = renderStructuredBodyLight(bodyLines)

  // 一级标题（##）用回 Vue 早期简洁的卡片风格
  const safeType = structType.replace(/\+/g, '-')
  if (heading.level === 2) {
    if (!bodyText) return `<section class="sa-section sa-heading-only sa-type-${safeType}"><div class="sa-section-head"><h2>${escapeHtml(heading.text)}</h2></div></section>`
    return `<section class="sa-section sa-type-${safeType}"><div class="sa-section-head"><h2>${escapeHtml(heading.text)}</h2></div><div class="sa-section-body">${bodyHtml}</div></section>`
  }

  let extraClass = ''
  if (!bodyText) extraClass += ' ts-heading-only'
  if (heading.level === 3) extraClass += ' ts-level-3'
  else if (heading.level === 4) extraClass += ' ts-level-4'

  const headHtml = `<div class="ts-unit-head"><h${heading.level}>${escapeHtml(heading.text)}</h${heading.level}></div>`
  if (!bodyText) return `<section class="ts-unit ts-${structType}${extraClass}">${headHtml}</section>`
  return `<section class="ts-unit ts-${structType}${extraClass}">${headHtml}<div class="ts-unit-body">${bodyHtml}</div></section>`
}

function detectSectionStructType(headingText, bodyLines) {
  const heading = String(headingText || '')
  const preview = bodyLines.slice(0, 8).join('\n')

  let hasViewpoint = /核心观点|观点判断|主要观点|核心主张|立场判断|核心判断|主要判断/.test(heading)
  if (!hasViewpoint && /观点|判断|看法|立场|主张|认为|表态|结论|答案|反思|预测|态度/.test(heading)) {
    if (
      /核心观点|观点判断|核心判断|主要判断|核心主张|主张\s*[：:]|判断\s*[：:]|认为\s*[：:]|结论\s*[：:]|表态\s*[：:]|支撑依据|数据\/例子|数据|例子|风险|待核验/.test(
        preview,
      )
    ) {
      hasViewpoint = true
    }
  }
  if (!hasViewpoint) {
    if (
      /^\s*(?:[-*]\s*)?\*{0,2}\s*(?:核心观点|观点判断|核心主张|核心判断|主要判断|主张|判断|结论|看法|立场)\*{0,2}\s*[：:]/m.test(
        preview,
      )
    ) {
      hasViewpoint = true
    }
  }

  let ringCount = 0
  for (const line of bodyLines) if (RING_HEAD_RE.test(line)) ringCount++
  const hasLogicChain = ringCount >= 1

  if (hasViewpoint && hasLogicChain) return 'viewpoint+chain'
  if (hasViewpoint) return 'viewpoint+support'

  for (let i = 0; i < bodyLines.length; i++) {
    const table = parseStructuredMarkdownTable(bodyLines, i)
    if (table) {
      const kind = classifyStructuredTable(table.headers)
      if (kind === 'evidence-grade') return 'evidence-grade'
      if (kind === 'glossary' || kind === 'glossary-rev') return 'glossary'
      break
    }
  }

  for (let i = 0; i < bodyLines.length; i++) if (TIMELINE_PHASE_RE.test(bodyLines[i])) return 'timeline'

  return 'general'
}

function renderViewpointWithChain(bodyLines) {
  const viewLines = []
  const chainLines = []
  let inChain = false
  for (const line of bodyLines) {
    if (RING_HEAD_RE.test(line)) inChain = true
    if (inChain) chainLines.push(line)
    else viewLines.push(line)
  }
  const viewHtml = renderViewpointCardLight(viewLines)
  const chainHtml = renderLogicChainFromLines(chainLines)
  return `<div class="viewpoint-parent">${viewHtml}<div class="viewpoint-children">${chainHtml}</div></div>`
}

function renderViewpointWithSupport(bodyLines) {
  return `<div class="viewpoint-parent">${renderViewpointCardLight(bodyLines)}</div>`
}

function renderViewpointCardLight(bodyLines) {
  const text = bodyLines.join('\n').trim()
  if (!text) return ''
  const groups = splitInterviewLineGroups(text)
  let claim = groups.claim.join('\n')
  let support = groups.support.join('\n')
  let data = groups.data.join('\n')
  let risk = groups.risk.join('\n')
  let other = groups.other.join('\n')

  if (!claim && other) {
    const fallbackLines = other.split(/\n/).map((line) => line.trim()).filter(Boolean)
    claim = fallbackLines.shift() || ''
    support = support || fallbackLines.join('\n')
  }
  if (!claim) return renderStructuredBodyLight(bodyLines)

  const bandItems = []
  if (shouldRenderVpBand(support)) {
    bandItems.push(`<div class="vp-band support"><b>支撑依据</b><div>${renderMarkdownLite(support)}</div></div>`)
  }
  if (shouldRenderVpBand(data)) {
    bandItems.push(`<div class="vp-band data"><b>数据/例子</b><div>${renderMarkdownLite(data)}</div></div>`)
  }
  if (shouldRenderVpBand(risk)) {
    bandItems.push(`<div class="vp-band risk"><b>风险/待核验</b><div>${renderMarkdownLite(risk)}</div></div>`)
  }
  const bandsHtml = bandItems.length ? `<div class="vp-bands">${bandItems.join('')}</div>` : ''
  return `<div class="viewpoint-card-light"><blockquote class="vp-claim">${renderMarkdownLite(claim)}</blockquote>${bandsHtml}</div>`
}

function shouldRenderVpBand(text) {
  const clean = String(text || '')
    .replace(/\*\*/g, '')
    .replace(/^\s*[-*]\s*/gm, '')
    .replace(/(?:支撑依据|依据|数据\/例子|数据|例子|案例|风险\/待核验|风险|待核验)\s*[：:]/g, '')
    .replace(/[，,。.;；:：\s]/g, '')
    .trim()
  if (!clean) return false
  if (/^(无|暂无|没有|未提及|未说明|不详|待补充|无明确|无直接)$/.test(clean)) return false
  return clean.length >= 6
}

function splitInterviewLineGroups(text) {
  const groups = { claim: [], support: [], data: [], risk: [], other: [] }
  String(text || '')
    .split(/\n/)
    .forEach((line) => {
      const clean = String(line || '').trim()
      if (!clean) return
      if (/核心观点|观点|主张|判断|认为|看法|立场|表态|结论|答案|态度/.test(clean)) groups.claim.push(clean)
      else if (/支撑|依据|原因|行动|具体行动|逻辑|因为|所以|解释|前提/.test(clean)) groups.support.push(clean)
      else if (/数据|例子|案例|研发投入|资金|团队|比例|目标|时间|交付/.test(clean)) groups.data.push(clean)
      else if (/风险|待核验|局限|问题|反面|不确定|争议/.test(clean)) groups.risk.push(clean)
      else groups.other.push(clean)
    })
  if (!groups.claim.length && groups.other.length) groups.claim.push(groups.other.shift())
  if (!groups.support.length && groups.other.length) groups.support = groups.other.splice(0, Math.ceil(groups.other.length / 2))
  if (!groups.data.length && groups.other.length) groups.data = groups.other.splice(0)
  return groups
}

function renderLogicChainFromLines(lines) {
  const segs = [{ type: 'pre', lines: [] }]
  let cur = segs[0]
  for (const line of lines) {
    const rm = line.match(RING_HEAD_RE)
    if (rm) {
      cur = { type: 'ring', title: rm[1].trim(), lines: [] }
      segs.push(cur)
      continue
    }
    if (cur.type === 'ring' && /^\s*#{1,4}\s+\S/.test(line)) {
      cur = { type: 'post', lines: [] }
      segs.push(cur)
    }
    cur.lines.push(line)
  }
  const rings = segs.filter((s) => s.type === 'ring')
  if (!rings.length) return renderStructuredBody(lines)
  return `<div class="logic-chain-frame"><div class="logic-chain logic-chain-nested">${rings
    .map((r) => renderRingCard(r.title, r.lines))
    .join('<div class="logic-arrow" aria-hidden="true">↓</div>')}</div></div>`
}

function renderStructuredBodyLight(bodyLines) {
  const output = []
  let plainLines = []
  const flushPlain = () => {
    const text = plainLines.join('\n').trim()
    if (text) output.push(renderMarkdownLite(text))
    plainLines = []
  }

  let index = 0
  while (index < bodyLines.length) {
    const table = parseStructuredMarkdownTable(bodyLines, index)
    if (table) {
      const kind = classifyStructuredTable(table.headers)
      if (kind === 'table') {
        plainLines.push(...table.sourceLines)
      } else {
        flushPlain()
        if (kind === 'fact-check') output.push(renderFactCheckBlock(table))
        else if (kind === 'asset-grid') output.push(renderAssetCardGrid(table))
        else if (kind === 'evidence-grade') output.push(renderEvidenceGradeTable(table))
        else if (kind === 'glossary' || kind === 'glossary-rev') output.push(renderGlossaryCards(table, kind))
        else plainLines.push(...table.sourceLines)
      }
      index = table.nextIndex
      continue
    }

    if (INTERVIEW_BLOCK_RE.test(bodyLines[index])) {
      flushPlain()
      const iv = parseInterviewBlocks(bodyLines, index)
      if (iv) {
        output.push(renderInterviewCardsLight(iv.blocks))
        index = iv.endIndex
        continue
      }
    }
    if (STEP_BLOCK_RE.test(bodyLines[index])) {
      flushPlain()
      const st = parseStepBlocks(bodyLines, index)
      if (st) {
        output.push(renderStepCards(st.steps))
        index = st.endIndex
        continue
      }
    }
    if (TIMELINE_PHASE_RE.test(bodyLines[index])) {
      flushPlain()
      const tl = parseTimelineSections(bodyLines, index)
      if (tl) {
        output.push(renderTimeline(tl.sections))
        index = tl.endIndex
        continue
      }
    }

    plainLines.push(bodyLines[index])
    index++
  }
  flushPlain()
  return output.join('')
}

function renderStructuredBody(bodyLines) {
  const output = []
  let plainLines = []
  const flushPlain = () => {
    const text = plainLines.join('\n').trim()
    if (text) output.push(renderMarkdownLite(text))
    plainLines = []
  }

  let index = 0
  while (index < bodyLines.length) {
    const table = parseStructuredMarkdownTable(bodyLines, index)
    if (table) {
      const kind = classifyStructuredTable(table.headers)
      if (kind === 'table') {
        plainLines.push(...table.sourceLines)
      } else {
        flushPlain()
        if (kind === 'fact-check') output.push(renderFactCheckBlock(table))
        else if (kind === 'asset-grid') output.push(renderAssetCardGrid(table))
        else if (kind === 'evidence-grade') output.push(renderEvidenceGradeTable(table))
        else if (kind === 'glossary' || kind === 'glossary-rev') output.push(renderGlossaryCards(table, kind))
        else plainLines.push(...table.sourceLines)
      }
      index = table.nextIndex
      continue
    }

    if (INTERVIEW_BLOCK_RE.test(bodyLines[index])) {
      flushPlain()
      const iv = parseInterviewBlocks(bodyLines, index)
      if (iv) {
        output.push(renderInterviewCards(iv.blocks))
        index = iv.endIndex
        continue
      }
    }
    if (STEP_BLOCK_RE.test(bodyLines[index])) {
      flushPlain()
      const st = parseStepBlocks(bodyLines, index)
      if (st) {
        output.push(renderStepCards(st.steps))
        index = st.endIndex
        continue
      }
    }
    if (/关键步骤|步骤拆解|操作流程|实操流程/.test(bodyLines[index] || '')) {
      const numberedSteps = parseNumberedStepList(bodyLines, index)
      if (numberedSteps) {
        flushPlain()
        output.push(renderStepCards(numberedSteps.steps))
        index = numberedSteps.endIndex
        continue
      }
    }
    if (TIMELINE_PHASE_RE.test(bodyLines[index])) {
      flushPlain()
      const tl = parseTimelineSections(bodyLines, index)
      if (tl) {
        output.push(renderTimeline(tl.sections))
        index = tl.endIndex
        continue
      }
    }
    if (/^\s*#{3,4}\s+\S/.test(bodyLines[index] || '')) {
      const headingInterview = parseInterviewHeadingBlocks(bodyLines, index)
      if (headingInterview) {
        flushPlain()
        output.push(renderInterviewCards(headingInterview.blocks))
        index = headingInterview.endIndex
        continue
      }
    }

    plainLines.push(bodyLines[index])
    index++
  }
  flushPlain()
  return output.join('')
}

// ---- 访谈 / 观点块 ----
const INTERVIEW_BLOCK_RE = /^[\s>*-]*【(受访者|观点|访谈)[^】]*】\s*(.*)/
const INTERVIEW_HEADING_RE = /^\s*#{1,4}\s+.*(受访者|观点|访谈|看法|立场|表态)/

function parseInterviewBlocks(lines, startIndex) {
  const blocks = []
  let i = startIndex
  while (i < lines.length) {
    const m = lines[i].match(INTERVIEW_BLOCK_RE)
    if (m) {
      blocks.push({ title: m[2] || m[1], lines: [], startLine: i })
      i++
      while (i < lines.length) {
        if (INTERVIEW_BLOCK_RE.test(lines[i])) break
        if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break
        blocks[blocks.length - 1].lines.push(lines[i])
        i++
      }
    } else if (blocks.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) {
      break
    } else {
      break
    }
  }
  return blocks.length >= 1 ? { blocks, endIndex: i } : null
}

function parseInterviewHeadingBlocks(lines, startIndex) {
  const blocks = []
  let i = startIndex
  while (i < lines.length && /^\s*#{3,4}\s+\S/.test(lines[i])) {
    const title = stripMdLabel(String(lines[i]).replace(/^\s*#{3,4}\s+/, ''))
    const sectionLines = []
    i++
    while (i < lines.length) {
      if (/^\s*#{3,4}\s+\S/.test(lines[i])) break
      if (/^\s*#{1,2}\s+\S/.test(lines[i])) break
      sectionLines.push(lines[i])
      i++
    }
    const text = sectionLines.join('\n')
    if (/(核心观点|支撑依据|数据|例子|待核验|风险)/.test(text)) {
      blocks.push({ title, lines: sectionLines, startLine: i })
    } else if (blocks.length) {
      break
    } else {
      return null
    }
  }
  return blocks.length ? { blocks, endIndex: i } : null
}

function renderInterviewCardsLight(blocks) {
  const cards = blocks
    .map((blk) => {
      const text = blk.lines.join('\n').trim()
      const groups = splitInterviewLineGroups(text)
      const claim = groups.claim.join('\n') || blk.title
      const band = (label, values, kind) => {
        if (!values || !values.length) return ''
        return `<section class="interview-band ${kind}"><b>${label}</b><div>${renderMarkdownLite(values.join('\n'))}</div></section>`
      }
      return (
        `<article class="interview-card interview-card-light">` +
        `<blockquote>${renderMarkdownLite(claim)}</blockquote>` +
        `<h4>${escapeHtml(blk.title)}</h4>` +
        `<div class="interview-bands">${band('支撑依据', groups.support, 'support')}${band('数据/例子', groups.data, 'data')}${band('风险/待核验', groups.risk, 'risk')}</div>` +
        `</article>`
      )
    })
    .join('')
  return `<div class="interview-cards-block">${cards}</div>`
}

function renderInterviewCards(blocks) {
  const cards = blocks
    .map((blk) => {
      const text = blk.lines.join('\n').trim()
      const groups = splitInterviewLineGroups(text)
      const claim = groups.claim.join('\n') || blk.title
      const band = (label, values, kind) => {
        if (!values || !values.length) return ''
        return `<section class="interview-band ${kind}"><b>${label}</b><div>${renderMarkdownLite(values.join('\n'))}</div></section>`
      }
      return (
        `<article class="interview-card">` +
        `<div class="interview-kicker">观点块</div>` +
        `<blockquote>${renderMarkdownLite(claim)}</blockquote>` +
        `<h4>${escapeHtml(blk.title)}</h4>` +
        `<div class="interview-bands">${band('支撑依据', groups.support, 'support')}${band('数据/例子', groups.data, 'data')}${band('风险/待核验', groups.risk, 'risk')}</div>` +
        `</article>`
      )
    })
    .join('')
  return `<div class="interview-cards-block">${cards}</div>`
}

// ---- 步骤卡 ----
const STEP_BLOCK_RE = /^[\s>*-]*【(步骤[一二三四五六七八九十百零\d]+|第[一二三四五六七八九十百零\d]+步|操作[一二三四五六七八九十百零\d]+)[^】]*】\s*(.*)/
const STEP_HEADING_RE = /^\s*#{1,4}\s+.*(步骤|操作|演示|教程|指南|实操)/

function parseStepBlocks(lines, startIndex) {
  const steps = []
  let i = startIndex
  while (i < lines.length) {
    const m = lines[i].match(STEP_BLOCK_RE)
    if (m) {
      steps.push({ marker: m[1], title: m[2] || m[1], lines: [], startLine: i })
      i++
      while (i < lines.length) {
        if (STEP_BLOCK_RE.test(lines[i])) break
        if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break
        steps[steps.length - 1].lines.push(lines[i])
        i++
      }
    } else if (steps.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) {
      break
    } else {
      break
    }
  }
  return steps.length >= 2 ? { steps, endIndex: i } : null
}

function parseNumberedStepList(lines, startIndex) {
  const intro = []
  const steps = []
  let i = startIndex
  while (i < lines.length) {
    const line = String(lines[i] || '')
    const numbered = line.match(/^\s*(?:[-*]\s*)?(\d+)[\.、]\s+\*\*([^*]+)\*\*[：:：]?\s*(.*)/)
    if (numbered) {
      const step = { marker: '步骤' + numbered[1], title: stripMdLabel(numbered[2]), lines: [], startLine: i }
      if (numbered[3]) step.lines.push(numbered[3])
      i++
      while (i < lines.length) {
        if (/^\s*(?:[-*]\s*)?\d+[\.、]\s+\*\*[^*]+\*\*/.test(lines[i])) break
        if (/^\s*#{1,3}\s+\S/.test(lines[i])) break
        step.lines.push(lines[i])
        i++
      }
      steps.push(step)
    } else {
      if (steps.length) break
      intro.push(lines[i])
      i++
    }
  }
  return steps.length >= 2 ? { intro, steps, endIndex: i } : null
}

function renderStepCards(steps) {
  const items = steps
    .map((step, idx) => {
      const body = renderMarkdownLite(step.lines.join('\n').trim())
      return (
        `<article class="step-card">` +
        `<div class="step-num">${idx + 1}</div>` +
        `<div class="step-main"><h4>${escapeHtml(step.title)}</h4>${body ? `<div class="step-body">${body}</div>` : ''}</div>` +
        `</article>`
      )
    })
    .join('')
  return `<div class="step-cards-block">${items}</div>`
}

// ---- 时间线 ----
const TIMELINE_PHASE_RE = /^[\s>*-]*【((?:阶段[一二三四五六七八九十百零\d]+|第[一二三四五六七八九十百零\d]+阶段|(?:时期|纪元|朝代)[^】]{0,20}))】\s*(.*)/
const TIMELINE_HEADING_RE = /^\s*#{1,4}\s+.*(阶段|进程|时期|纪元|朝代|战役|演化|脉络|历程|发展)/
const STRUCTURED_BLOCK_BOUNDARY_RE = /^\s*#{1,2}\s+\S/

function parseTimelineSections(lines, startIndex) {
  const sections = []
  let i = startIndex
  while (i < lines.length) {
    const m = lines[i].match(TIMELINE_PHASE_RE)
    if (m) {
      sections.push({ marker: m[1], title: m[2] || m[1], lines: [], startLine: i })
      i++
      while (i < lines.length) {
        if (TIMELINE_PHASE_RE.test(lines[i])) break
        if (/^\s*#{1,3}\s+\S/.test(lines[i]) && !/^\s*#{4}/.test(lines[i])) break
        sections[sections.length - 1].lines.push(lines[i])
        i++
      }
    } else if (sections.length && STRUCTURED_BLOCK_BOUNDARY_RE.test(lines[i])) {
      break
    } else {
      break
    }
  }
  return sections.length >= 2 ? { sections, endIndex: i } : null
}

function extractParentheticalMeta(value) {
  const text = String(value || '')
  const match = text.match(/[（(]([^）)]+)[）)]/)
  if (!match) return { title: text.trim(), meta: '' }
  return { title: text.replace(match[0], '').trim(), meta: match[1].trim() }
}

function renderTimeline(sections) {
  const items = sections
    .map((sec, idx) => {
      const body = renderMarkdownLite(sec.lines.join('\n').trim())
      const meta = extractParentheticalMeta(sec.title)
      const title = meta.title || sec.title || sec.marker
      const metaChip = meta.meta ? `<span class="tl-date">${escapeHtml(meta.meta)}</span>` : ''
      return (
        `<article class="tl-item">` +
        `<div class="tl-rail"><span class="tl-dot" aria-hidden="true"></span></div>` +
        `<div class="tl-content"><header><span class="tl-marker">${escapeHtml(sec.marker)}</span>${metaChip}</header><h4>${escapeHtml(title)}</h4>${body ? `<div class="tl-body">${body}</div>` : ''}</div>` +
        `</article>`
      )
    })
    .join('')
  return `<div class="timeline-block timeline-vertical">${items}</div>`
}

// ---- 表格识别 ----
function normalizeStructuredHeader(value) {
  return String(value || '')
    .replace(/[*_`#]/g, '')
    .replace(/[\s（）()【】\[\]：:、，,/\\·-]+/g, '')
    .toLowerCase()
}

function classifyStructuredTable(headers) {
  const normalized = (headers || []).map(normalizeStructuredHeader)
  if (normalized.length === 2) {
    const authorSide = /(作者|视频|原文).*(说法|判断|观点|主张)|(说法|判断|观点|主张).*(作者|视频|原文)/
    const factSide = /(公开|客观|核查|事实|实际|出入|差异|证据|查证)/
    if (authorSide.test(normalized[0]) && factSide.test(normalized[1])) return 'fact-check'
  }

  const assetSignals = normalized.filter((header) =>
    /(股票名称|证券名称|标的名称|股票代码|证券代码|标的代码|^股票$|^标的$|^代码$|板块|行业|逻辑|估值|涨跌|涨幅|跌幅|pe|市盈率|成交额|市值)/.test(header),
  )
  const hasIdentity = normalized.some((header) => /(股票名称|证券名称|标的名称|股票代码|证券代码|标的代码|^股票$|^标的$|^代码$)/.test(header))
  if (hasIdentity && assetSignals.length >= 3) return 'asset-grid'

  if (classifyEvidenceTable(headers)) return 'evidence-grade'

  const glossaryKind = parseGlossaryTable({ headers, rows: [] })
  if (glossaryKind) return glossaryKind

  return 'table'
}

function parseStructuredMarkdownTable(lines, startIndex) {
  const headerLine = String(lines[startIndex] || '').trim()
  const separatorLine = String(lines[startIndex + 1] || '').trim()
  if (!headerLine.includes('|') || !/^\|?[-: |]*-[-: |]*\|?$/.test(separatorLine) || !separatorLine.includes('-')) return null

  const parseRow = (row) => {
    const trimmed = String(row || '').trim()
    const cells = trimmed.split('|').map((cell) => cell.trim())
    if (trimmed.startsWith('|')) cells.shift()
    if (trimmed.endsWith('|')) cells.pop()
    return cells
  }
  const headers = parseRow(headerLine)
  const rows = []
  let nextIndex = startIndex + 2
  while (nextIndex < lines.length && String(lines[nextIndex] || '').trim().includes('|')) {
    const bodyLine = String(lines[nextIndex] || '').trim()
    if ((bodyLine.match(/\|/g) || []).length < 2) break
    let cells = parseRow(lines[nextIndex])
    while (cells.length < headers.length) cells.push('')
    rows.push(cells.slice(0, headers.length))
    nextIndex++
  }
  return { headers, rows, nextIndex, sourceLines: lines.slice(startIndex, nextIndex) }
}

function renderStructuredCell(value) {
  return renderMarkdownLite(String(value || ''))
}

function stripMdLabel(value) {
  return String(value || '').replace(/^[-*\s]+/, '').replace(/\*\*/g, '').replace(/[：:]\s*$/, '').trim()
}

function compactPlainText(value, limit) {
  let text = stripMdLabel(value || '')
    .replace(/<[^>]+>/g, '')
    .replace(/[`*_>#-]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  if (!limit || text.length <= limit) return text
  return text.slice(0, limit).trim() + '…'
}

// ---- 证据分级 ----
function classifyEvidenceTable(headers) {
  const normalized = (headers || []).map(normalizeStructuredHeader)
  const evidenceSignals = normalized.filter((h) => /(说法|论点|声称|主张|陈述|观点)/.test(h))
  const levelSignals = normalized.filter((h) =>
    /(证据类型|证据|来源|确证|推测|分级|可信度|可靠性|可靠|证实|证伪|支持|反对|充分|不足)/.test(h),
  )
  if (evidenceSignals.length >= 1 && levelSignals.length >= 1 && normalized.length >= 2) return 'evidence-grade'
  return null
}

function guessEvidenceLevel(cellText) {
  const t = String(cellText || '').toLowerCase()
  if (/确[定证认]|充分|强证|直接证据|已证实|科学共识|实验验证/.test(t)) return { level: 'confirmed', label: '确证' }
  if (/推测|假说|可能|待验|间接|不够充分|尚无定论|有待/.test(t)) return { level: 'speculated', label: '推测' }
  if (/争议|分歧|有争议|两面|矛盾/.test(t)) return { level: 'debated', label: '有争议' }
  if (/反对|反驳|证伪|不可靠|缺乏|不足/.test(t)) return { level: 'weak', label: '薄弱' }
  return { level: 'unknown', label: '待核验' }
}

function splitEvidenceConfidence(cellText, fallbackLabel) {
  const text = stripMdLabel(cellText || '')
  let label = fallbackLabel || ''
  let reason = text
  const match = text.match(/^(确证|推测\/假说|推测|假说|有争议|争议|薄弱|待核验)[（(]([^）)]+)[）)]$/)
  if (match) {
    label = match[1]
    reason = match[2]
  } else if (label && text.indexOf(label) === 0) {
    reason = text.slice(label.length).replace(/^[：:，,、\s]+/, '').replace(/^[（(]|[）)]$/g, '')
  }
  return { label, reason }
}

function renderEvidenceGradeTable(table) {
  const normalized = table.headers.map(normalizeStructuredHeader)
  let levelColIndex = normalized.findIndex((h) => /(确证|推测|可信度|可靠性|确定性|结论等级|证据等级|分级)/.test(h))
  if (levelColIndex < 0) levelColIndex = normalized.findIndex((h) => /(证据类型|证据|来源)/.test(h))
  const claimIndex = normalized.findIndex((h) => /(说法|论点|声称|主张|陈述|观点|证据事项)/.test(h))
  const primaryIndex = claimIndex >= 0 ? claimIndex : 0
  const extraColCount = table.headers.filter((_, i) => i !== primaryIndex && i !== levelColIndex).length
  const layoutClass = extraColCount >= 1 ? 'evidence-row-list' : 'evidence-card-grid'
  const rows = table.rows
    .map((row) => {
      const levelCell = levelColIndex >= 0 ? row[levelColIndex] : ''
      const level = guessEvidenceLevel(levelCell)
      const claim = row[primaryIndex] || ''
      const confidence = splitEvidenceConfidence(levelCell, level.label)
      const cells = table.headers
        .map((header, i) => {
          if (i === primaryIndex || i === levelColIndex) return ''
          return `<div class="ev-source"><b>${escapeHtml(header)}</b><div>${renderStructuredCell(row[i])}</div></div>`
        })
        .filter(Boolean)
        .join('')
      return (
        `<article class="ev-row ev-${level.level}">` +
        `<div class="ev-main"><span class="ev-badge">${escapeHtml(confidence.label)}</span><strong>${renderStructuredCell(claim)}</strong></div>` +
        `<div class="ev-meta">${cells}${confidence.reason ? `<div class="ev-source ev-confidence"><b>可信度</b><div>${escapeHtml(confidence.reason)}</div></div>` : ''}</div>` +
        `</article>`
      )
    })
    .join('')
  return `<div class="evidence-grade-block ${layoutClass}">${rows}</div>`
}

function renderFactCheckBlock(table) {
  const rows = table.rows
    .map((row) => {
      return (
        `<div class="fact-check-row">` +
        `<section class="fact-check-cell claim"><div class="fact-check-label">${escapeHtml(table.headers[0])}</div>${renderStructuredCell(row[0])}</section>` +
        `<section class="fact-check-cell fact"><div class="fact-check-label">${escapeHtml(table.headers[1])}</div>${renderStructuredCell(row[1])}</section>` +
        `</div>`
      )
    })
    .join('')
  return `<div class="fact-check-block">${rows}</div>`
}

function renderAssetCardGrid(table) {
  const normalized = table.headers.map(normalizeStructuredHeader)
  const titleIndex = normalized.findIndex((header) => /(股票名称|证券名称|标的名称|^股票$|^标的$)/.test(header))
  const codeIndex = normalized.findIndex((header) => /(股票代码|证券代码|标的代码|^代码$)/.test(header))
  const cards = table.rows
    .map((row) => {
      const title = row[titleIndex >= 0 ? titleIndex : codeIndex >= 0 ? codeIndex : 0] || '未命名标的'
      const code = codeIndex >= 0 && codeIndex !== titleIndex ? row[codeIndex] : ''
      const fields = table.headers
        .map((header, index) => {
          if (index === titleIndex || index === codeIndex) return ''
          return `<div class="asset-card-field"><span>${escapeHtml(header)}</span><div>${renderStructuredCell(row[index])}</div></div>`
        })
        .join('')
      return `<article class="asset-analysis-card"><header><strong>${escapeHtml(title)}</strong>${code ? `<code>${escapeHtml(code)}</code>` : ''}</header>${fields}</article>`
    })
    .join('')
  return `<div class="asset-card-grid">${cards}</div>`
}

// ---- 概念词典 ----
function parseGlossaryTable(table) {
  const normalized = table.headers.map(normalizeStructuredHeader)
  if (normalized.length !== 2) return null
  const termSignal = /(术语|概念|名词|名称|关键词)/
  const defSignal = /(释义|定义|解释|含义|说明)/
  if (termSignal.test(normalized[0]) && defSignal.test(normalized[1])) return 'glossary'
  if (defSignal.test(normalized[0]) && termSignal.test(normalized[1])) return 'glossary-rev'
  return null
}

function renderGlossaryCards(table, direction) {
  const termIdx = direction === 'glossary' ? 0 : 1
  const defIdx = direction === 'glossary' ? 1 : 0
  const items = table.rows
    .map((row) => {
      const term = row[termIdx] || ''
      const definition = row[defIdx] || ''
      return (
        `<details class="glossary-item">` +
        `<summary>` +
        `<span class="glossary-title-row"><span class="glossary-term">${escapeHtml(term)}</span><span class="glossary-info">ⓘ</span></span>` +
        `<span class="glossary-preview">${escapeHtml(compactPlainText(definition, 44))}</span>` +
        `<span class="glossary-toggle">展开</span>` +
        `</summary>` +
        `<div class="glossary-def">${renderStructuredCell(definition)}</div>` +
        `</details>`
      )
    })
    .join('')
  return `<div class="glossary-block">${items}</div>`
}
