import React, { useEffect, useState } from 'react'
import {
  Bot,
  ChevronDown,
  ChevronRight,
  Code2,
  FileText,
  GitBranch,
  Network,
  Send,
  ShieldAlert,
  Sparkles,
  Wrench,
} from 'lucide-react'
import { queryAgent } from '../services/api'
import GraphCanvas from '../components/GraphCanvas'

const EXAMPLE_QUESTIONS = [
  'Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.',
  'Which pumps are connected to Tank T-101?',
  'Show the path between Tank T-101 and Filter F-101.',
  'Find equipment associated with open high-severity maintenance records.',
  'Which documents mention Pump P-101?',
  'What safety requirements or hazards apply in this plant?',
]

function EvidenceIcon({ type }) {
  if (type === 'maintenance') return <Wrench className="w-3.5 h-3.5 text-amber-400" />
  if (type === 'safety') return <ShieldAlert className="w-3.5 h-3.5 text-orange-400" />
  if (type === 'document') return <FileText className="w-3.5 h-3.5 text-violet-400" />
  return <GitBranch className="w-3.5 h-3.5 text-cyan-400" />
}

export default function AssistantPage({ initialQuestion, onClearInitialQuestion, onInspectInGraph }) {
  const [question, setQuestion] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [history, setHistory] = useState([])
  const [expandedSteps, setExpandedSteps] = useState({})

  const submitQuestion = async (qText) => {
    const trimmed = qText.trim()
    if (!trimmed || loading) return
    setLoading(true)
    setError(null)
    setQuestion('')
    try {
      const result = await queryAgent(trimmed)
      setHistory((prev) => [result, ...prev])
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Agent query failed')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (initialQuestion) {
      submitQuestion(initialQuestion)
      onClearInitialQuestion?.()
    }
  }, [initialQuestion])

  const latest = history[0] || null

  return (
    <div className="p-6 lg:p-8 max-w-7xl mx-auto space-y-6">
      <div>
        <h2 className="text-xl font-semibold text-slate-100">AI Graph Investigation Assistant</h2>
        <p className="text-sm text-slate-400 mt-0.5">
          LangGraph orchestrates read-only Cypher queries and traversals against Relate to deliver evidence-backed answers.
        </p>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault()
          submitQuestion(question)
        }}
        className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3"
      >
        <div className="flex gap-3">
          <input
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask about plant equipment, flow paths, maintenance issues, or source documents..."
            className="flex-1 rounded-lg bg-[#090e1a] border border-slate-700 px-4 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-cyan-400"
          />
          <button
            type="submit"
            disabled={loading || !question.trim()}
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 text-sm font-semibold cursor-pointer"
          >
            <Send className="w-4 h-4" />
            <span>{loading ? 'Investigating...' : 'Ask Agent'}</span>
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <span className="text-[11px] uppercase tracking-wider text-slate-500 flex items-center gap-1">
            <Sparkles className="w-3 h-3 text-cyan-400" />
            Try:
          </span>
          {EXAMPLE_QUESTIONS.map((q) => (
            <button
              key={q}
              type="button"
              onClick={() => submitQuestion(q)}
              disabled={loading}
              className="text-left text-xs px-2.5 py-1 rounded-md bg-slate-800/80 hover:bg-slate-800 border border-slate-700/80 text-slate-300 hover:text-cyan-300 transition-colors cursor-pointer"
            >
              {q}
            </button>
          ))}
        </div>
      </form>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {!latest && !loading && (
        <div className="rounded-xl border border-dashed border-slate-800 bg-[#0d1424]/50 p-10 text-center space-y-2">
          <Bot className="w-8 h-8 text-cyan-400 mx-auto" />
          <h3 className="text-sm font-semibold text-slate-200">Ready to investigate PlantGraph</h3>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Select an example question above or ask your own natural-language question to trace equipment relationships and maintenance evidence in Relate.
          </p>
        </div>
      )}

      {latest && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-7 space-y-4">
            {history.map((item, idx) => {
              const stepsOpen = expandedSteps[idx] ?? idx === 0
              return (
                <div
                  key={`${item.question}-${idx}`}
                  className="rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-4"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <span className="text-[10px] uppercase tracking-wider text-cyan-400 font-semibold">
                        Question
                      </span>
                      <h3 className="text-sm font-semibold text-slate-100 mt-0.5">{item.question}</h3>
                    </div>
                    <span className="shrink-0 text-[10px] font-mono px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300">
                      {item.mode === 'llm' ? 'LangGraph + LLM' : 'LangGraph + Relate'}
                    </span>
                  </div>

                  <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4 text-sm text-slate-200 whitespace-pre-line leading-relaxed">
                    {item.answer}
                  </div>

                  <div>
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedSteps((prev) => ({ ...prev, [idx]: !stepsOpen }))
                      }
                      className="flex items-center gap-1.5 text-xs font-semibold text-slate-300 hover:text-cyan-300 cursor-pointer"
                    >
                      {stepsOpen ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      )}
                      <span>Agent Investigation Steps ({item.steps.length})</span>
                    </button>

                    {stepsOpen && (
                      <div className="mt-3 space-y-2.5 border-l-2 border-cyan-500/30 pl-3.5">
                        {item.steps.map((s, sIdx) => (
                          <div
                            key={sIdx}
                            className="rounded-lg bg-[#0d1424] border border-slate-800/80 p-3 space-y-1.5"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-slate-200">{s.step}</span>
                              <span className="text-[10px] font-mono text-cyan-400 bg-cyan-500/10 px-1.5 py-0.5 rounded">
                                {s.tool}
                              </span>
                            </div>
                            <p className="text-xs text-slate-400">{s.summary}</p>
                            {s.cypher && (
                              <pre className="mt-1.5 rounded bg-[#070b14] border border-slate-800 p-2 text-[11px] font-mono text-sky-300 overflow-x-auto">
                                {s.cypher}
                              </pre>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  {item.evidence.length > 0 && (
                    <div className="space-y-2">
                      <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                        Verified Relate Evidence ({item.evidence.length})
                      </h4>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                        {item.evidence.map((ev, eIdx) => (
                          <div
                            key={`${ev.id}-${eIdx}`}
                            className="rounded-lg bg-[#0d1424] border border-slate-800 p-3 space-y-1"
                          >
                            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
                              <EvidenceIcon type={ev.type} />
                              <span className="truncate">{ev.title}</span>
                            </div>
                            <p className="text-xs text-slate-400 line-clamp-2">{ev.detail}</p>
                            {ev.source_document && (
                              <p className="text-[11px] font-mono text-slate-500">
                                Source: {ev.source_document}
                                {ev.page ? ` (p.${ev.page})` : ''}
                              </p>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>

          <div className="lg:col-span-5 space-y-4">
            <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3 sticky top-6">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Network className="w-4 h-4 text-cyan-400" />
                  <h3 className="text-sm font-semibold text-slate-100">Highlighted Graph Path</h3>
                </div>
                <button
                  onClick={() =>
                    onInspectInGraph?.(
                      latest.highlighted_node_ids,
                      latest.highlighted_edge_ids
                    )
                  }
                  className="text-xs text-cyan-400 hover:text-cyan-300 font-medium cursor-pointer"
                >
                  Open in Explorer
                </button>
              </div>
              <p className="text-xs text-slate-400">
                Highlighted nodes: {latest.highlighted_node_ids.join(', ') || 'None'}
              </p>
              {latest.graph_context && (
                <GraphCanvas
                  graphData={latest.graph_context}
                  highlightedNodeIds={latest.highlighted_node_ids}
                  highlightedEdgeIds={latest.highlighted_edge_ids}
                  heightClass="h-[430px]"
                />
              )}
              {latest.cypher_queries?.length > 0 && (
                <div className="space-y-1.5 pt-1">
                  <div className="flex items-center gap-1.5 text-xs font-medium text-slate-400">
                    <Code2 className="w-3.5 h-3.5 text-cyan-400" />
                    <span>Executed Read-Only Cypher ({latest.cypher_queries.length})</span>
                  </div>
                  <div className="max-h-36 overflow-y-auto space-y-1.5">
                    {latest.cypher_queries.map((q, i) => (
                      <pre
                        key={i}
                        className="rounded bg-[#070b14] border border-slate-800 p-2 text-[10px] font-mono text-cyan-300 overflow-x-auto"
                      >
                        {q}
                      </pre>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
