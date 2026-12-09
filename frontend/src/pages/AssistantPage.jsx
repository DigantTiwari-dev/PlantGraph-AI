import React, { useEffect, useState } from 'react'
import {
  Archive,
  Bot,
  Brain,
  ChevronDown,
  ChevronRight,
  Code2,
  FileText,
  GitBranch,
  History,
  MessageSquarePlus,
  Network,
  Send,
  ShieldAlert,
  Sparkles,
  Trash2,
  Wrench,
  X,
} from 'lucide-react'
import {
  confirmAgentAction,
  deleteAgentThread,
  deleteMemory,
  fetchAgentThreads,
  fetchMemories,
  fetchThreadHistory,
  queryAgent,
  updateMemory,
} from '../services/api'
import GraphCanvas from '../components/GraphCanvas'

const EXAMPLE_QUESTIONS = [
  'Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.',
  'If Pump P-101 fails, which connected equipment and safeguards could be affected?',
  'Show the path between Tank T-101 and Filter F-101.',
  'Compare the previous datasheet with the latest one.',
  'Show me all previous equipment records.',
  'Show HAZOP hazards for P-101',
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
  const [threads, setThreads] = useState([])
  const [activeThreadId, setActiveThreadId] = useState(null)
  const [showMemories, setShowMemories] = useState(false)
  const [memories, setMemories] = useState([])
  const [selectedEvidence, setSelectedEvidence] = useState(null)

  const refreshThreadsAndMemories = async () => {
    try {
      const [thrList, memList] = await Promise.all([fetchAgentThreads(), fetchMemories()])
      setThreads(Array.isArray(thrList) ? thrList : [])
      setMemories(Array.isArray(memList) ? memList : [])
    } catch {
      // Optional UI sidebar panels fail softly
    }
  }

  useEffect(() => {
    refreshThreadsAndMemories()
  }, [])

  const submitQuestion = async (qText) => {
    const trimmed = qText.trim()
    if (!trimmed || loading) return
    setLoading(true)
    setError(null)
    setQuestion('')
    try {
      const result = await queryAgent(trimmed, activeThreadId)
      if (result.thread_id) {
        setActiveThreadId(result.thread_id)
      }
      setHistory((prev) => [result, ...prev])
      await refreshThreadsAndMemories()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Agent query failed')
    } finally {
      setLoading(false)
    }
  }

  const handleLoadThread = async (threadId) => {
    setError(null)
    try {
      const res = await fetchThreadHistory(threadId)
      setActiveThreadId(threadId)
      const msgs = res.messages || []
      const reconstructed = []
      for (let i = 0; i < msgs.length; i += 2) {
        const u = msgs[i]
        const a = msgs[i + 1]
        if (u && a) {
          reconstructed.unshift({
            question: u.content,
            answer: a.content,
            mode: 'restored_checkpoint',
            thread_id: threadId,
            steps: [],
            cypher_queries: [],
            highlighted_node_ids: a.highlighted_node_ids || [],
            highlighted_edge_ids: [],
            evidence: a.evidence || [],
            recalled_memories: [],
            graph_context: null,
          })
        }
      }
      setHistory(reconstructed)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to restore conversation thread')
    }
  }

  const handleDeleteThread = async (threadId) => {
    try {
      await deleteAgentThread(threadId)
      if (activeThreadId === threadId) {
        setActiveThreadId(null)
        setHistory([])
      }
      await refreshThreadsAndMemories()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to delete thread')
    }
  }

  const handleNewThread = () => {
    setActiveThreadId(null)
    setHistory([])
    setError(null)
  }

  const handleToggleMemoryStatus = async (mem) => {
    const nextStatus = mem.status === 'resolved' ? 'active' : 'resolved'
    try {
      await updateMemory(mem.id, { status: nextStatus })
      await refreshThreadsAndMemories()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to update memory')
    }
  }

  const handleDeleteMemory = async (memId) => {
    try {
      await deleteMemory(memId)
      await refreshThreadsAndMemories()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to delete memory')
    }
  }

  const handleConfirmPendingAction = async (idx, actionToken, confirm, overrideAction = null) => {
    setError(null)
    try {
      const res = await confirmAgentAction({
        action_token: actionToken,
        confirm,
        action_type_override: overrideAction,
      })
      setHistory((prev) =>
        prev.map((item, i) =>
          i === idx
            ? {
                ...item,
                pending_action: {
                  ...item.pending_action,
                  status: res.status,
                  result_message: res.message,
                },
              }
            : item
        )
      )
      await refreshThreadsAndMemories()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Action confirmation failed')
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
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">AI Graph Investigation Assistant</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            LangGraph orchestrates read-only Cypher queries, impact traversals, and long-term engineering memory against Relate.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {activeThreadId && (
            <span className="text-[11px] font-mono px-2.5 py-1 rounded bg-slate-800 border border-slate-700 text-cyan-300">
              Thread: {activeThreadId}
            </span>
          )}
          <button
            type="button"
            onClick={handleNewThread}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
          >
            <MessageSquarePlus className="w-3.5 h-3.5 text-cyan-400" />
            <span>New Thread</span>
          </button>
          <button
            type="button"
            onClick={() => setShowMemories((v) => !v)}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border text-xs cursor-pointer ${
              showMemories
                ? 'bg-violet-500/20 border-violet-500/50 text-violet-200'
                : 'border-slate-700 hover:bg-slate-800 text-slate-200'
            }`}
          >
            <Brain className="w-3.5 h-3.5 text-violet-400" />
            <span>Agent Memory ({memories.length})</span>
          </button>
        </div>
      </div>

      {threads.length > 0 && (
        <div className="rounded-xl bg-[#0d1424] border border-slate-800 p-3 flex items-center gap-2 overflow-x-auto">
          <History className="w-3.5 h-3.5 text-slate-400 shrink-0" />
          <span className="text-[11px] text-slate-400 uppercase tracking-wider shrink-0">Saved Threads:</span>
          {threads.map((thr) => (
            <div
              key={thr.thread_id}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-xs shrink-0 ${
                activeThreadId === thr.thread_id
                  ? 'bg-cyan-500/15 border-cyan-500/40 text-cyan-200'
                  : 'bg-slate-900 border-slate-800 text-slate-300'
              }`}
            >
              <button
                type="button"
                onClick={() => handleLoadThread(thr.thread_id)}
                className="truncate max-w-[190px] cursor-pointer hover:text-cyan-300"
                title={thr.title}
              >
                {thr.title || thr.thread_id}
              </button>
              <button
                type="button"
                onClick={() => handleDeleteThread(thr.thread_id)}
                className="text-slate-500 hover:text-rose-400 cursor-pointer"
                title="Delete thread"
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </div>
          ))}
        </div>
      )}

      {showMemories && (
        <div className="rounded-xl bg-[#111827] border border-violet-500/30 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Brain className="w-4 h-4 text-violet-400" />
              <h3 className="text-sm font-semibold text-slate-100">
                Long-Term Agent Memory Graph (Relate)
              </h3>
            </div>
            <button
              type="button"
              onClick={() => setShowMemories(false)}
              className="text-slate-400 hover:text-slate-200 cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          {memories.length === 0 ? (
            <p className="text-xs text-slate-400">
              No long-term engineering memories recorded yet. Decisions, tasks, and key failure findings are stored selectively here.
            </p>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 max-h-60 overflow-y-auto">
              {memories.map((m) => (
                <div
                  key={m.id}
                  className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-1.5 text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="px-1.5 py-0.5 rounded bg-violet-500/20 text-violet-300 font-mono text-[10px] uppercase">
                        {m.category}
                      </span>
                      <span className="text-[10px] font-mono text-slate-500">
                        x{m.consolidated_count}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleToggleMemoryStatus(m)}
                        className={`text-[10px] px-1.5 py-0.5 rounded border cursor-pointer ${
                          m.status === 'resolved'
                            ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                            : 'bg-slate-800 border-slate-700 text-slate-300'
                        }`}
                      >
                        {m.status}
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDeleteMemory(m.id)}
                        className="text-slate-500 hover:text-rose-400 cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                  <p className="text-slate-200">{m.summary}</p>
                  {m.equipment_ids?.length > 0 && (
                    <div className="text-[11px] font-mono text-cyan-400">
                      Equipment: {m.equipment_ids.join(', ')}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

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
                    <div className="flex items-center gap-2">
                      {item.needs_clarification && (
                        <span className="shrink-0 text-[10px] font-mono px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/40 text-amber-300">
                          Clarification Needed
                        </span>
                      )}
                      <span className="shrink-0 text-[10px] font-mono px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300">
                        {item.mode === 'llm' ? 'LangGraph + LLM' : 'LangGraph + Relate'}
                      </span>
                    </div>
                  </div>

                  {item.plan?.length > 0 && (
                    <div className="text-[11px] font-mono text-slate-400">
                      Plan: {item.plan.join(' → ')}
                    </div>
                  )}

                  <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4 text-sm text-slate-200 whitespace-pre-line leading-relaxed">
                    {item.answer}
                  </div>

                  {item.pending_action && (
                    <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 space-y-3 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 font-semibold text-amber-200">
                          <ShieldAlert className="w-4 h-4 text-amber-400" />
                          <span>
                            Staged Safe Action: {item.pending_action.action_type.toUpperCase()} ({item.pending_action.scope_description})
                          </span>
                        </div>
                        <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-slate-900 border border-slate-700 text-cyan-300">
                          {item.pending_action.status}
                        </span>
                      </div>

                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                        <div className="rounded bg-[#090e1a] p-2">
                          <div className="text-[10px] text-slate-400">Targeted</div>
                          <div className="font-mono text-slate-100">{item.pending_action.total_targeted}</div>
                        </div>
                        <div className="rounded bg-[#090e1a] p-2">
                          <div className="text-[10px] text-slate-400">Direct Deps</div>
                          <div className="font-mono text-amber-300">{item.pending_action.direct_dependencies}</div>
                        </div>
                        <div className="rounded bg-[#090e1a] p-2">
                          <div className="text-[10px] text-slate-400">Relationships</div>
                          <div className="font-mono text-orange-300">{item.pending_action.affected_relationships}</div>
                        </div>
                        <div className="rounded bg-[#090e1a] p-2">
                          <div className="text-[10px] text-slate-400">Memories</div>
                          <div className="font-mono text-violet-300">{item.pending_action.affected_memories}</div>
                        </div>
                      </div>

                      {item.pending_action.result_message ? (
                        <div className="rounded bg-[#090e1a] border border-emerald-500/30 p-2.5 text-emerald-200">
                          {item.pending_action.result_message}
                        </div>
                      ) : (
                        item.pending_action.status === 'pending_confirmation' && (
                          <div className="flex flex-wrap items-center gap-2 pt-1">
                            <button
                              type="button"
                              onClick={() =>
                                handleConfirmPendingAction(idx, item.pending_action.action_token, true)
                              }
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-semibold cursor-pointer"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                              <span>Confirm {item.pending_action.action_type}</span>
                            </button>
                            {item.pending_action.action_type === 'delete' && (
                              <button
                                type="button"
                                onClick={() =>
                                  handleConfirmPendingAction(idx, item.pending_action.action_token, true, 'archive')
                                }
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-amber-500/50 bg-amber-500/20 hover:bg-amber-500/30 text-amber-200 font-semibold cursor-pointer"
                              >
                                <Archive className="w-3.5 h-3.5" />
                                <span>Archive Instead</span>
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() =>
                                handleConfirmPendingAction(idx, item.pending_action.action_token, false)
                              }
                              className="px-3 py-1.5 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 cursor-pointer"
                            >
                              Cancel
                            </button>
                          </div>
                        )
                      )}
                    </div>
                  )}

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
                          <button
                            type="button"
                            key={`${ev.id}-${eIdx}`}
                            onClick={() => setSelectedEvidence(ev)}
                            className="text-left rounded-lg bg-[#0d1424] hover:border-cyan-500/50 border border-slate-800 p-3 space-y-1 cursor-pointer transition-colors"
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
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {item.recalled_memories?.length > 0 && (
                    <div className="rounded-lg bg-violet-500/5 border border-violet-500/25 p-3 space-y-1">
                      <div className="text-[11px] font-semibold text-violet-300 uppercase tracking-wider flex items-center gap-1.5">
                        <Brain className="w-3.5 h-3.5" />
                        Recalled Workspace Memories ({item.recalled_memories.length})
                      </div>
                      {item.recalled_memories.map((rm) => (
                        <div key={rm.id} className="text-xs text-slate-300">
                          <span className="font-mono text-violet-300">[{rm.category}]</span> {rm.summary}
                        </div>
                      ))}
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

      {selectedEvidence && (
        <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
          <div className="max-w-lg w-full rounded-xl bg-[#111827] border border-slate-700 p-5 space-y-3 shadow-2xl">
            <div className="flex items-start justify-between gap-2">
              <div>
                <span className="text-[10px] uppercase tracking-wider font-mono text-cyan-400">
                  Evidence Inspector · {selectedEvidence.type}
                </span>
                <h3 className="text-base font-semibold text-slate-100 mt-0.5">
                  {selectedEvidence.title}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setSelectedEvidence(null)}
                className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs text-slate-200 whitespace-pre-wrap">
              {selectedEvidence.detail || 'No excerpt stored.'}
            </div>
            <div className="text-xs font-mono text-slate-400 space-y-1">
              <div>Evidence ID: {selectedEvidence.id}</div>
              {selectedEvidence.source_document && (
                <div>
                  Source Document: {selectedEvidence.source_document}
                  {selectedEvidence.page ? ` · Page ${selectedEvidence.page}` : ''}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
