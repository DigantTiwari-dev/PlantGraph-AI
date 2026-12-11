import React, { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Archive,
  ArrowRight,
  Bot,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  FileText,
  GitBranch,
  History,
  Loader2,
  MessageSquarePlus,
  Network,
  RotateCcw,
  Send,
  ShieldAlert,
  Sparkles,
  Trash2,
  Wrench,
  X,
  XCircle,
} from 'lucide-react'
import {
  confirmAgentAction,
  deleteAgentThread,
  deleteMemory,
  fetchAgentStatus,
  fetchAgentThreads,
  fetchMemories,
  fetchThreadHistory,
  queryAgent,
  updateMemory,
} from '../services/api'
import GraphCanvas from '../components/GraphCanvas'
import MarkdownRenderer from '../components/MarkdownRenderer'

const ERROR_CATEGORY_LABELS = {
  no_records_found: { label: 'No Records Found', cls: 'bg-slate-800 border-slate-700 text-slate-300' },
  insufficient_evidence: { label: 'Insufficient Evidence', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  conflicting_specifications: { label: 'Conflicting Specs', cls: 'bg-rose-500/15 border-rose-500/40 text-rose-300' },
  incomplete_history: { label: 'Incomplete Revision History', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  tool_failure: { label: 'Tool Execution Failure', cls: 'bg-rose-500/20 border-rose-500/50 text-rose-300' },
  authorization_failure: { label: 'Authorization Failure', cls: 'bg-rose-500/20 border-rose-500/50 text-rose-300' },
  ambiguous_query: { label: 'Ambiguous Query', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  invalid_api_key: { label: 'LLM Auth Error (Fallback Active)', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  quota_exceeded: { label: 'LLM Quota Exceeded (Fallback Active)', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  model_unavailable: { label: 'LLM Model Unavailable', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  network_error: { label: 'LLM Network Error (Fallback Active)', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  malformed_response: { label: 'LLM Response Error', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
  provider_error: { label: 'LLM Provider Error', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
}

const TIER_STYLES = {
  verified_graph: { label: 'Verified Graph', cls: 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300' },
  extracted_document: { label: 'Extracted Doc', cls: 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300' },
  agent_memory: { label: 'Agent Memory', cls: 'bg-violet-500/15 border-violet-500/40 text-violet-300' },
  unverified: { label: 'Unverified', cls: 'bg-amber-500/15 border-amber-500/40 text-amber-300' },
}

function StepStatusBadge({ status }) {
  if (status === 'failed') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/40 text-rose-300">
        <XCircle className="w-3 h-3" />
        failed
      </span>
    )
  }
  if (status === 'planned') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300">
        <Clock className="w-3 h-3" />
        planned
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/35 text-emerald-300">
      <CheckCircle2 className="w-3 h-3" />
      {status || 'succeeded'}
    </span>
  )
}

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
  const [pendingUserMsg, setPendingUserMsg] = useState(null)
  const [lastFailedQuestion, setLastFailedQuestion] = useState(null)
  const [agentStatus, setAgentStatus] = useState(null)
  const [error, setError] = useState(null)
  const [history, setHistory] = useState([])
  const [expandedSteps, setExpandedSteps] = useState({})
  const [expandedTechCypher, setExpandedTechCypher] = useState({})
  const [activeTabByIdx, setActiveTabByIdx] = useState({})
  const [threads, setThreads] = useState([])
  const [activeThreadId, setActiveThreadId] = useState(null)
  const [showMemories, setShowMemories] = useState(false)
  const [memories, setMemories] = useState([])
  const [selectedEvidence, setSelectedEvidence] = useState(null)

  const refreshThreadsAndMemories = async () => {
    try {
      const [thrList, memList, statusRes] = await Promise.all([
        fetchAgentThreads(),
        fetchMemories(),
        fetchAgentStatus().catch(() => null),
      ])
      setThreads(Array.isArray(thrList) ? thrList : [])
      setMemories(Array.isArray(memList) ? memList : [])
      if (statusRes) setAgentStatus(statusRes)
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
    setLastFailedQuestion(null)
    setPendingUserMsg(trimmed)
    try {
      const result = await queryAgent(trimmed, activeThreadId)
      if (!result?.answer || !String(result.answer).trim()) {
        throw new Error('The AI Assistant returned an empty response. Please retry.')
      }
      if (result.thread_id) {
        setActiveThreadId(result.thread_id)
      }
      setQuestion('')
      setHistory((prev) => [result, ...prev])
      await refreshThreadsAndMemories()
    } catch (err) {
      setLastFailedQuestion(trimmed)
      setError(err.response?.data?.detail || err.message || 'Agent query failed. Please retry.')
    } finally {
      setPendingUserMsg(null)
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
        <div className="flex flex-wrap items-center gap-2">
          {agentStatus && (
            <span
              className={`text-[11px] font-mono px-2.5 py-1 rounded border ${
                agentStatus.llm_configured
                  ? 'bg-emerald-500/10 border-emerald-500/40 text-emerald-300'
                  : 'bg-slate-800 border-slate-700 text-slate-300'
              }`}
            >
              {agentStatus.llm_configured
                ? `${agentStatus.provider}: ${agentStatus.model}`
                : 'Mode: Offline Relate + Router'}
            </span>
          )}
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
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200 flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="font-semibold text-rose-100">Unable to complete AI Assistant request</div>
            <div className="text-xs text-rose-200/90">{error}</div>
          </div>
          {lastFailedQuestion && (
            <button
              type="button"
              disabled={loading}
              onClick={() => submitQuestion(lastFailedQuestion)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-xs font-semibold text-white cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span>Retry</span>
            </button>
          )}
        </div>
      )}

      {loading && pendingUserMsg && (
        <div className="rounded-xl bg-[#111827] border border-cyan-500/40 p-5 space-y-3">
          <div>
            <span className="text-[10px] uppercase tracking-wider text-cyan-400 font-semibold">
              You
            </span>
            <h3 className="text-sm font-semibold text-slate-100 mt-0.5">{pendingUserMsg}</h3>
          </div>
          <div className="flex items-center gap-2.5 text-xs text-cyan-300 font-mono">
            <Loader2 className="w-4 h-4 animate-spin" />
            <span>PlantGraph AI is thinking and verifying Relate evidence...</span>
          </div>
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
              const activeTab = activeTabByIdx[idx] || 'answer'
              const queryCount = item.executed_queries?.length || item.cypher_queries?.length || 0
              const setTab = (tab) => setActiveTabByIdx((prev) => ({ ...prev, [idx]: tab }))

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
                    <div className="flex flex-wrap items-center gap-2">
                      {item.confidence && (
                        <span
                          className={`shrink-0 text-[10px] font-mono px-2 py-0.5 rounded border ${
                            item.confidence.overall_status === 'verified'
                              ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                              : item.confidence.overall_status === 'partial_evidence'
                                ? 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300'
                                : 'bg-amber-500/15 border-amber-500/40 text-amber-300'
                          }`}
                        >
                          {item.confidence.overall_status}
                        </span>
                      )}
                      {item.error_category && ERROR_CATEGORY_LABELS[item.error_category] && (
                        <span
                          className={`shrink-0 inline-flex items-center gap-1 text-[10px] font-mono px-2 py-0.5 rounded border ${ERROR_CATEGORY_LABELS[item.error_category].cls}`}
                        >
                          <AlertTriangle className="w-3 h-3" />
                          {ERROR_CATEGORY_LABELS[item.error_category].label}
                        </span>
                      )}
                      {item.needs_clarification && (
                        <span className="shrink-0 text-[10px] font-mono px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/40 text-amber-300">
                          Clarification Needed
                        </span>
                      )}
                      <span className="shrink-0 text-[10px] font-mono px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300">
                        {item.mode?.startsWith('gemini:')
                          ? `Gemini (${item.mode.slice(7)})`
                          : item.mode === 'llm'
                            ? 'LangGraph + LLM'
                            : 'LangGraph + Relate'}
                      </span>
                    </div>
                  </div>

                  {/* 3-Tab Explainable Investigation Selector */}
                  <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-800 pb-2.5">
                    <button
                      type="button"
                      onClick={() => setTab('answer')}
                      className={`px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer transition-colors ${
                        activeTab === 'answer'
                          ? 'bg-cyan-500/20 border border-cyan-500/40 text-cyan-200'
                          : 'bg-[#0d1424] border border-slate-800 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      1. Answer
                    </button>
                    <button
                      type="button"
                      onClick={() => setTab('investigation')}
                      className={`px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer transition-colors ${
                        activeTab === 'investigation'
                          ? 'bg-cyan-500/20 border border-cyan-500/40 text-cyan-200'
                          : 'bg-[#0d1424] border border-slate-800 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      2. Investigation ({item.steps?.length || 0})
                    </button>
                    <button
                      type="button"
                      onClick={() => setTab('evidence')}
                      className={`px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer transition-colors ${
                        activeTab === 'evidence'
                          ? 'bg-cyan-500/20 border border-cyan-500/40 text-cyan-200'
                          : 'bg-[#0d1424] border border-slate-800 text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      3. Evidence & Query ({(item.evidence?.length || 0) + queryCount})
                    </button>
                  </div>

                  {activeTab === 'answer' && (
                    <div className="space-y-3">
                      <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4">
                        <MarkdownRenderer content={item.answer || 'No response received.'} />
                      </div>

                      {item.confidence?.uncertainty_notes?.length > 0 && (
                        <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-3 text-xs text-amber-200 space-y-1">
                          <div className="font-semibold text-[11px] uppercase tracking-wider">
                            Uncertainty & Verification Notice
                          </div>
                          {item.confidence.uncertainty_notes.map((un, uIdx) => (
                            <div key={uIdx}>• {un}</div>
                          ))}
                        </div>
                      )}

                      {item.missing_information?.length > 0 && (
                        <div className="rounded-lg border border-slate-700 bg-slate-900/70 p-3 text-xs text-slate-300 space-y-1">
                          <div className="font-semibold text-[11px] uppercase tracking-wider text-slate-400">
                            Missing Information
                          </div>
                          {item.missing_information.map((mi, mIdx) => (
                            <div key={mIdx}>• {mi}</div>
                          ))}
                        </div>
                      )}

                      {item.conversation_summary && (
                        <div className="text-[11px] font-mono text-slate-500 bg-[#0d1424] border border-slate-800 rounded px-3 py-1.5">
                          Thread Summary: {item.conversation_summary}
                        </div>
                      )}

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
                    </div>
                  )}

                  {activeTab === 'investigation' && (
                    <div className="space-y-4">
                      {item.plan?.length > 0 && (
                        <div className="text-[11px] font-mono text-slate-400">
                          Planned Stages: {item.plan.join(' → ')}
                        </div>
                      )}

                      {item.graph_paths?.length > 0 && (
                        <div className="rounded-lg bg-[#0d1424] border border-cyan-500/30 p-3 space-y-2">
                          <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-cyan-300">
                            <GitBranch className="w-3.5 h-3.5" />
                            <span>Verified Relate Graph Paths ({item.graph_paths.length})</span>
                          </div>
                          <div className="space-y-1.5">
                            {item.graph_paths.map((gp, pIdx) => (
                              <div
                                key={pIdx}
                                className="flex flex-wrap items-center gap-1.5 text-xs font-mono text-slate-200 bg-[#090e1a] border border-slate-800 rounded px-2.5 py-1.5"
                              >
                                {gp.nodes ? (
                                  gp.nodes.map((nodeLabel, nIdx) => (
                                    <React.Fragment key={`${nodeLabel}-${nIdx}`}>
                                      <span className="px-1.5 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-200">
                                        {nodeLabel}
                                      </span>
                                      {nIdx < gp.nodes.length - 1 && (
                                        <span className="inline-flex items-center gap-1 text-[10px] text-slate-400">
                                          <span>─[{gp.relations?.[nIdx] || 'CONNECTED'}]</span>
                                          <ArrowRight className="w-3 h-3 text-cyan-400" />
                                        </span>
                                      )}
                                    </React.Fragment>
                                  ))
                                ) : (
                                  <span>{gp.summary || JSON.stringify(gp)}</span>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {item.referenced_entities?.length > 0 && (
                        <div className="space-y-1.5">
                          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            Referenced Entities ({item.referenced_entities.length})
                          </div>
                          <div className="flex flex-wrap gap-2">
                            {item.referenced_entities.map((ent) => (
                              <button
                                key={ent.id}
                                type="button"
                                onClick={() => onInspectInGraph?.([ent.id], [])}
                                className="text-left text-xs px-2.5 py-1 rounded-lg bg-[#0d1424] hover:border-cyan-400 border border-slate-800 text-slate-200 cursor-pointer"
                              >
                                <span className="font-mono text-cyan-300">{ent.id}</span> · {ent.name}{' '}
                                <span className="text-[10px] text-slate-500">({ent.equipment_type})</span>
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {item.relationship_details?.length > 0 && (
                        <div className="space-y-1.5">
                          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            Traversed Relationship Details ({item.relationship_details.length})
                          </div>
                          <div className="space-y-1.5 max-h-48 overflow-y-auto">
                            {item.relationship_details.map((rd) => (
                              <div
                                key={rd.edge_key}
                                className="rounded-lg bg-[#0d1424] border border-slate-800 p-2.5 text-xs flex flex-wrap items-center justify-between gap-2"
                              >
                                <div className="font-mono text-slate-200">
                                  {rd.source} ─[{rd.rel_type}{rd.line_tag ? ` · ${rd.line_tag}` : ''}]→ {rd.target}
                                </div>
                                <div className="flex items-center gap-1.5 text-[10px] font-mono">
                                  <span className={`px-1.5 py-0.5 rounded border ${rd.verification_status === 'verified' ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300' : 'bg-amber-500/15 border-amber-500/40 text-amber-300'}`}>
                                    {rd.verification_status}
                                  </span>
                                  <span className="text-slate-400">{rd.evidence_count} source(s)</span>
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {item.impact_report && (
                        <div className="rounded-lg bg-[#0d1424] border border-cyan-500/25 p-3 space-y-2 text-xs">
                          <div className="font-semibold text-cyan-300">
                            Structured Impact Separation (Verified vs Inferred vs Unverified)
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                            <div className="rounded bg-[#090e1a] p-2">
                              <div className="text-[10px] text-emerald-300 font-semibold">Verified Links</div>
                              <div className="font-mono text-slate-100">{item.impact_report.verified_relationships?.length || 0}</div>
                            </div>
                            <div className="rounded bg-[#090e1a] p-2">
                              <div className="text-[10px] text-amber-300 font-semibold">Inferred Potential Impacts</div>
                              <div className="font-mono text-slate-100">{item.impact_report.inferred_potential_impacts?.length || 0}</div>
                            </div>
                            <div className="rounded bg-[#090e1a] p-2">
                              <div className="text-[10px] text-rose-300 font-semibold">Unverified Connections</div>
                              <div className="font-mono text-slate-100">{item.impact_report.unknown_or_unverified_connections?.length || 0}</div>
                            </div>
                          </div>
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
                          {stepsOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                          <span>Investigation Timeline ({item.steps.length})</span>
                        </button>

                        {stepsOpen && (
                          <div className="mt-3 space-y-2.5 border-l-2 border-cyan-500/30 pl-3.5">
                            {item.steps.map((s, sIdx) => (
                              <div
                                key={sIdx}
                                className="rounded-lg bg-[#0d1424] border border-slate-800/80 p-3 space-y-1.5"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="text-xs font-semibold text-slate-200">{s.step}</span>
                                  <div className="flex items-center gap-1.5">
                                    <StepStatusBadge status={s.status} />
                                    {typeof s.duration_ms === 'number' && s.duration_ms > 0 && (
                                      <span className="text-[10px] font-mono text-slate-500">
                                        {s.duration_ms}ms
                                      </span>
                                    )}
                                    <span className="text-[10px] font-mono text-cyan-400 bg-cyan-500/10 px-1.5 py-0.5 rounded">
                                      {s.tool}
                                    </span>
                                  </div>
                                </div>
                                <p className="text-xs text-slate-400">{s.summary}</p>
                                {s.error && (
                                  <p className="text-[11px] font-mono text-rose-300 bg-rose-500/10 border border-rose-500/30 rounded px-2 py-1">
                                    Error: {s.error}
                                  </p>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  )}

                  {activeTab === 'evidence' && (
                    <div className="space-y-4">
                      {item.source_documents?.length > 0 && (
                        <div className="rounded-lg bg-[#0d1424] border border-slate-800 p-3 space-y-1.5">
                          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            Source Documents & Page References
                          </div>
                          <div className="flex flex-wrap gap-2">
                            {item.source_documents.map((sd) => (
                              <span
                                key={sd.filename}
                                className="text-xs font-mono px-2.5 py-1 rounded bg-[#090e1a] border border-slate-700 text-cyan-300"
                              >
                                {sd.filename}
                                {sd.pages?.length ? ` · p.${sd.pages.join(', ')}` : ''}
                              </span>
                            ))}
                          </div>
                        </div>
                      )}

                      {item.evidence.length > 0 ? (
                        <div className="space-y-2">
                          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                            Supporting Evidence & Verification ({item.evidence.length})
                          </h4>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            {item.evidence.map((ev, eIdx) => {
                              const tier = TIER_STYLES[ev.confidence_tier] || TIER_STYLES.verified_graph
                              return (
                                <button
                                  type="button"
                                  key={`${ev.id}-${eIdx}`}
                                  onClick={() => setSelectedEvidence(ev)}
                                  className="text-left rounded-lg bg-[#0d1424] hover:border-cyan-500/50 border border-slate-800 p-3 space-y-1.5 cursor-pointer transition-colors"
                                >
                                  <div className="flex items-center justify-between gap-2">
                                    <div className="flex items-center gap-2 text-xs font-semibold text-slate-200 min-w-0">
                                      <EvidenceIcon type={ev.type} />
                                      <span className="truncate">{ev.title}</span>
                                    </div>
                                    <span
                                      className={`shrink-0 text-[9px] font-mono px-1.5 py-0.5 rounded border ${tier.cls}`}
                                    >
                                      {tier.label}
                                    </span>
                                  </div>
                                  {(ev.equipment_tag || ev.property_name) && (
                                    <div className="text-[11px] font-mono text-cyan-300 truncate">
                                      {ev.equipment_tag ? `[${ev.equipment_tag}] ` : ''}
                                      {ev.property_name ? `${ev.property_name}: ${ev.value ?? ''}` : ''}
                                    </div>
                                  )}
                                  <p className="text-xs text-slate-400 line-clamp-2">{ev.detail}</p>
                                  {(ev.source_document || ev.revision) && (
                                    <p className="text-[11px] font-mono text-slate-500 truncate">
                                      Source: {ev.source_document || 'Graph Record'}
                                      {ev.page ? ` (p.${ev.page})` : ''}
                                      {ev.revision ? ` · ${ev.revision}` : ''}
                                    </p>
                                  )}
                                </button>
                              )
                            })}
                          </div>
                        </div>
                      ) : (
                        <p className="text-xs text-slate-400">No document evidence items attached to this response.</p>
                      )}

                      {item.recalled_memories?.length > 0 && (
                        <div className="rounded-lg bg-violet-500/5 border border-violet-500/25 p-3 space-y-1.5">
                          <div className="flex items-center justify-between gap-2">
                            <div className="text-[11px] font-semibold text-violet-300 uppercase tracking-wider flex items-center gap-1.5">
                              <Brain className="w-3.5 h-3.5" />
                              Recalled Conversational Memory ({item.recalled_memories.length})
                            </div>
                            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-violet-500/15 border border-violet-500/30 text-violet-300">
                              Conversational Context · Not Verified Engineering Truth
                            </span>
                          </div>
                          {item.recalled_memories.map((rm) => (
                            <div key={rm.id} className="text-xs text-slate-300">
                              <span className="font-mono text-violet-300">[{rm.category}]</span> {rm.summary}
                            </div>
                          ))}
                        </div>
                      )}

                      <div className="space-y-2">
                        <div className="flex items-center justify-between">
                          <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-sky-300">
                            <Code2 className="w-3.5 h-3.5" />
                            <span>Executed Parameterized Cypher Queries ({queryCount})</span>
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedTechCypher((prev) => ({ ...prev, [idx]: !(prev[idx] ?? true) }))
                            }
                            className="text-[11px] font-mono text-slate-400 hover:text-slate-200 cursor-pointer"
                          >
                            {(expandedTechCypher[idx] ?? true) ? 'Collapse' : 'Expand'}
                          </button>
                        </div>
                        {(expandedTechCypher[idx] ?? true) && (
                          <div className="space-y-2 max-h-64 overflow-y-auto">
                            {(item.executed_queries?.length
                              ? item.executed_queries
                              : (item.cypher_queries || []).map((c) => ({ tool: 'relate_graph_query', cypher: c, params: {} }))
                            ).map((eqq, qIdx) => (
                              <div key={qIdx} className="rounded bg-[#070b14] border border-slate-800 p-2.5 space-y-1.5">
                                <div className="flex items-center justify-between text-[10px] font-mono text-slate-400">
                                  <span>tool: {eqq.tool}</span>
                                  {eqq.params && Object.keys(eqq.params).length > 0 && (
                                    <span className="text-cyan-400 truncate max-w-xs">
                                      params: {JSON.stringify(eqq.params)}
                                    </span>
                                  )}
                                </div>
                                <pre className="text-[10px] font-mono text-sky-300 overflow-x-auto">
                                  {eqq.cypher}
                                </pre>
                              </div>
                            ))}
                            {queryCount === 0 && (
                              <div className="text-xs text-slate-500">No Relate Cypher query was required for this conversational turn.</div>
                            )}
                          </div>
                        )}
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
              {selectedEvidence.confidence_tier && (
                <div>Tier: {TIER_STYLES[selectedEvidence.confidence_tier]?.label || selectedEvidence.confidence_tier}</div>
              )}
              {selectedEvidence.verification_status && (
                <div>Verification Status: {selectedEvidence.verification_status}</div>
              )}
              {selectedEvidence.equipment_tag && (
                <div>Equipment Tag: {selectedEvidence.equipment_tag}</div>
              )}
              {selectedEvidence.property_name && (
                <div>
                  Property: {selectedEvidence.property_name} = {selectedEvidence.value ?? 'N/A'}
                </div>
              )}
              {selectedEvidence.source_document && (
                <div>
                  Source Document: {selectedEvidence.source_document}
                  {selectedEvidence.page ? ` · Page ${selectedEvidence.page}` : ''}
                  {selectedEvidence.revision ? ` · ${selectedEvidence.revision}` : ''}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
