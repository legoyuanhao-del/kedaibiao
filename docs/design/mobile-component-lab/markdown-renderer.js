// 从正式MarkdownRenderer script只读提取；仅把computed输入改成函数参数。
function escapeHtml(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function inlineFormat(text) {
  let t = escapeHtml(text)
  // inline code
  t = t.replace(/`([^`]+)`/g, '<code>$1</code>')
  // 第二遍识别出的段落金句以受控 ==...== 标记传入；读者不看到等号。
  t = t.replace(/==([^=\n]+?)==/g, '<span class="analysis-inline-quote">$1</span>')
  // bold
  t = t.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  // italic (avoid list markers)
  t = t.replace(/(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)/g, '<em>$1</em>')
  // timestamp links
  t = t.replace(/(^|[^\d])((?:\d{1,2}:)?\d{1,2}:\d{2})(?=\s|[：:]|$)/g, (match, prefix, ts) => {
    const parts = ts.split(':').map(Number)
    let seconds = 0
    if (parts.length === 3) {
      seconds = parts[0] * 3600 + parts[1] * 60 + parts[2]
    } else if (parts.length === 2) {
      seconds = parts[0] * 60 + parts[1]
    }
    return `${prefix}<span class="time-link" data-seek="${seconds}">${ts}</span>`
  })
  return t
}

function parseTableRow(row) {
  const trimmed = String(row || '').trim()
  const cells = trimmed.split('|').map((c) => c.trim())
  if (trimmed.startsWith('|')) cells.shift()
  if (trimmed.endsWith('|')) cells.pop()
  return cells
}

export function renderMarkdown(source = '') {
  const raw = String(source || '')
  if (!raw.trim()) return ''

  const lines = raw.split(/\r?\n/)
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

  while (i < lines.length) {
    const line = lines[i]
    const text = line.trim()

    if (!text) {
      closeList()
      i++
      continue
    }

    // code block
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

    // horizontal rule
    if (/^[-*_]{3,}$/.test(text)) {
      closeList()
      html.push('<hr>')
      i++
      continue
    }

    // table
    if (text.includes('|') && i + 1 < lines.length && /^\|?[-: |]*-[-: |]*\|?$/.test(lines[i + 1].trim()) && lines[i + 1].trim().includes('-')) {
      closeList()
      const headers = parseTableRow(text)
      i += 2
      const bodyRows = []
      while (i < lines.length && lines[i].trim().includes('|')) {
        const bodyLine = lines[i].trim()
        if ((bodyLine.match(/\|/g) || []).length < 2) break
        bodyRows.push(parseTableRow(bodyLine))
        i++
      }
      let tableHtml = '<table class="md-table"><thead><tr>'
      headers.forEach((h) => {
        tableHtml += `<th>${inlineFormat(h)}</th>`
      })
      tableHtml += '</tr></thead><tbody>'
      bodyRows.forEach((row) => {
        tableHtml += '<tr>'
        row.slice(0, headers.length).forEach((cell, idx) => {
          while (row.length < headers.length) row.push('')
          tableHtml += `<td>${inlineFormat(cell)}</td>`
        })
        tableHtml += '</tr>'
      })
      tableHtml += '</tbody></table>'
      html.push(tableHtml)
      continue
    }

    // blockquote
    if (text.startsWith('> ')) {
      closeList()
      const quoteLines = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i++
      }
      html.push(`<blockquote>${inlineFormat(quoteLines.join('<br>'))}</blockquote>`)
      continue
    }

    // headings（目录收折支持到五级）
    if (text.startsWith('##### ')) {
      closeList()
      html.push(`<h5>${inlineFormat(text.slice(6))}</h5>`)
      i++
      continue
    }
    if (text.startsWith('#### ')) {
      closeList()
      html.push(`<h4>${inlineFormat(text.slice(5))}</h4>`)
      i++
      continue
    }
    // headings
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

    // ordered list
    if (/^\d+[.)]\s+/.test(text)) {
      openList('ol')
      html.push(`<li>${inlineFormat(text.replace(/^\d+[.)]\s+/, ''))}</li>`)
      i++
      continue
    }

    // unordered list
    if (/^[-*]\s+/.test(text)) {
      openList('ul')
      html.push(`<li>${inlineFormat(text.slice(2))}</li>`)
      i++
      continue
    }

    // paragraph
    closeList()
    html.push(`<p>${inlineFormat(text)}</p>`)
    i++
  }

  closeList()
  return html.join('')
}
