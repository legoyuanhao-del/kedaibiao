<script setup>
import '@/styles/mobile-reading.css'
import { computed } from 'vue'

const props = defineProps({
  source: {
    type: String,
    default: '',
  },
})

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

const rendered = computed(() => {
  const raw = String(props.source || '')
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
})
</script>

<template>
  <div class="markdown-body" v-html="rendered" />
</template>

<style scoped>
.markdown-body {
  font-size: 0.9375rem;
  line-height: 1.9;
  color: var(--ui-text);
}
.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  margin: 20px 0 10px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ui-text);
}
.markdown-body :deep(h4),
.markdown-body :deep(h5) {
  margin: 14px 0 8px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ui-text);
}
.markdown-body :deep(h1) { font-size: 1.625rem; }
.markdown-body :deep(h2) { font-size: 1.5rem; }
.markdown-body :deep(h3) { font-size: 1.0625rem; }
.markdown-body :deep(h4) { font-size: 0.9375rem; }
.markdown-body :deep(h5) { font-size: 0.875rem; }
.markdown-body :deep(p) {
  margin: 0 0 12px;
  font-size: 0.9375rem;
  line-height: 1.9;
}
.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  margin: 0 0 12px 18px;
  padding: 0;
}
.markdown-body :deep(li) {
  margin-bottom: 6px;
}
.markdown-body :deep(blockquote) {
  margin: 0 0 12px;
  padding: 10px 14px;
  border-left: 3px solid var(--ui-note-rule);
  background: var(--paper-note, #f6f7f8);
  border-radius: 0 8px 8px 0;
  color: var(--ui-secondary);
}
.markdown-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.75rem;
  padding: 2px 5px;
  background: var(--paper-soft, #f1f2f3);
  border-radius: 4px;
}
.markdown-body :deep(pre.code-block) {
  background: var(--ui-soft);
  padding: 14px;
  border-radius: 8px;
  overflow: auto;
  margin: 0 0 14px;
}
.markdown-body :deep(pre.code-block code) {
  background: transparent;
  padding: 0;
}
.markdown-body :deep(hr) {
  border: none;
  border-top: 1px solid var(--ui-line);
  margin: 16px 0;
}
.markdown-body :deep(table.md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8125rem;
  margin-bottom: 14px;
}
.markdown-body :deep(table.md-table th),
.markdown-body :deep(table.md-table td) {
  border: 1px solid var(--ui-line);
  padding: 8px 10px;
  text-align: left;
  vertical-align: top;
}
.markdown-body :deep(table.md-table th) {
  background: var(--ui-soft);
  font-weight: 600;
}
.markdown-body :deep(.time-link) {
  color: var(--ui-second);
  cursor: pointer;
  text-decoration: underline;
}
</style>
