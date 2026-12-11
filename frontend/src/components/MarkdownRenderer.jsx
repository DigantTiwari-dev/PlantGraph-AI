import React from 'react'

function renderInline(text) {
  if (!text) return null
  const tokens = []
  let rest = String(text)
  let key = 0

  const pattern = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[([^\]]+)\]\(([^)]+)\))/
  while (rest.length > 0) {
    const m = pattern.exec(rest)
    if (!m) {
      tokens.push(<React.Fragment key={key++}>{rest}</React.Fragment>)
      break
    }
    if (m.index > 0) {
      tokens.push(<React.Fragment key={key++}>{rest.slice(0, m.index)}</React.Fragment>)
    }
    const raw = m[0]
    if (raw.startsWith('`') && raw.endsWith('`')) {
      tokens.push(
        <code
          key={key++}
          className="px-1.5 py-0.5 rounded bg-slate-800/90 border border-slate-700/80 text-cyan-300 font-mono text-[12px]"
        >
          {raw.slice(1, -1)}
        </code>
      )
    } else if (raw.startsWith('**') && raw.endsWith('**')) {
      tokens.push(
        <strong key={key++} className="font-semibold text-slate-100">
          {renderInline(raw.slice(2, -2))}
        </strong>
      )
    } else if (raw.startsWith('*') && raw.endsWith('*')) {
      tokens.push(
        <em key={key++} className="italic text-slate-300">
          {renderInline(raw.slice(1, -1))}
        </em>
      )
    } else if (raw.startsWith('[')) {
      const label = m[2]
      const href = (m[3] || '').trim()
      const safeHref = /^https?:\/\//i.test(href) ? href : null
      if (safeHref) {
        tokens.push(
          <a
            key={key++}
            href={safeHref}
            target="_blank"
            rel="noopener noreferrer"
            className="text-cyan-400 underline hover:text-cyan-300"
          >
            {label}
          </a>
        )
      } else {
        tokens.push(<span key={key++}>{label}</span>)
      }
    }
    rest = rest.slice(m.index + raw.length)
  }
  return tokens
}

function parseTableRow(line) {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim())
}

function isSeparatorRow(line) {
  const cells = parseTableRow(line)
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c))
}

export default function MarkdownRenderer({ content }) {
  if (!content) return null
  const lines = String(content).replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  let i = 0
  let k = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    // Fenced code block
    if (trimmed.startsWith('```')) {
      const codeLines = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i])
        i += 1
      }
      i += 1
      blocks.push(
        <pre
          key={k++}
          className="rounded-lg bg-[#070b14] border border-slate-800 p-3 text-xs font-mono text-sky-300 overflow-x-auto my-2"
        >
          <code>{codeLines.join('\n')}</code>
        </pre>
      )
      continue
    }

    // Markdown table
    if (trimmed.includes('|') && i + 1 < lines.length && isSeparatorRow(lines[i + 1])) {
      const headers = parseTableRow(trimmed)
      i += 2
      const rows = []
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim().startsWith('|')) {
        rows.push(parseTableRow(lines[i]))
        i += 1
      }
      blocks.push(
        <div key={k++} className="my-3 overflow-x-auto rounded-lg border border-slate-800">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-[#0d1424] border-b border-slate-800 text-slate-300">
              <tr>
                {headers.map((h, hi) => (
                  <th key={hi} className="px-3 py-2 font-semibold">
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 bg-[#090e1a]">
              {rows.map((r, ri) => (
                <tr key={ri} className="hover:bg-slate-800/30">
                  {headers.map((_, ci) => (
                    <td key={ci} className="px-3 py-2 text-slate-200">
                      {renderInline(r[ci] || '')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
      continue
    }

    // Headings
    if (trimmed.startsWith('### ')) {
      blocks.push(
        <h4 key={k++} className="text-sm font-semibold text-cyan-300 mt-3 mb-1.5">
          {renderInline(trimmed.slice(4))}
        </h4>
      )
      i += 1
      continue
    }
    if (trimmed.startsWith('## ')) {
      blocks.push(
        <h3 key={k++} className="text-base font-semibold text-slate-100 mt-3 mb-1.5">
          {renderInline(trimmed.slice(3))}
        </h3>
      )
      i += 1
      continue
    }
    if (trimmed.startsWith('# ')) {
      blocks.push(
        <h2 key={k++} className="text-lg font-bold text-slate-100 mt-3 mb-2">
          {renderInline(trimmed.slice(2))}
        </h2>
      )
      i += 1
      continue
    }

    // Unordered list
    if (/^[-*]\s+/.test(trimmed)) {
      const items = []
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*]\s+/, ''))
        i += 1
      }
      blocks.push(
        <ul key={k++} className="list-disc pl-5 space-y-1 my-1.5 text-slate-200">
          {items.map((it, idx) => (
            <li key={idx}>{renderInline(it)}</li>
          ))}
        </ul>
      )
      continue
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = []
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ''))
        i += 1
      }
      blocks.push(
        <ol key={k++} className="list-decimal pl-5 space-y-1 my-1.5 text-slate-200">
          {items.map((it, idx) => (
            <li key={idx}>{renderInline(it)}</li>
          ))}
        </ol>
      )
      continue
    }

    // Normal paragraph
    const paraLines = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith('#') &&
      !lines[i].trim().startsWith('```') &&
      !/^[-*]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim()) &&
      !(lines[i].trim().includes('|') && i + 1 < lines.length && isSeparatorRow(lines[i + 1]))
    ) {
      paraLines.push(lines[i].trim())
      i += 1
    }
    blocks.push(
      <p key={k++} className="my-1.5 text-slate-200 leading-relaxed">
        {renderInline(paraLines.join(' '))}
      </p>
    )
  }

  return <div className="text-sm space-y-1">{blocks}</div>
}
