import React, { useEffect, useState } from 'react'
import {
  Award,
  CheckCircle2,
  Code2,
  Database,
  FileText,
  GitBranch,
  Loader2,
  Network,
  Play,
  RotateCcw,
} from 'lucide-react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import {
  fetchJudgeScenarios,
  runJudgeScenario,
  setupJudgeMode,
} from '../services/api'

export default function JudgeModePage({ onInspectInGraph }) {
  const [scenarios, setScenarios] = useState([])
  const [setupInfo, setSetupInfo] = useState(null)
  const [runningId, setRunningId] = useState(null)
  const [settingUp, setSettingUp] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)

  const loadScenarios = async () => {
    try {
      const list = await fetchJudgeScenarios()
      setScenarios(Array.isArray(list) ? list : [])
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load Judge scenarios.')
    }
  }

  useEffect(() => {
    loadScenarios()
  }, [])

  const handleSetup = async () => {
    setSettingUp(true)
    setError(null)
    try {
      const res = await setupJudgeMode()
      setSetupInfo(res)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Judge sandbox initialization failed.')
    } finally {
      setSettingUp(false)
    }
  }

  const handleRun = async (scenarioId) => {
    setRunningId(scenarioId)
    setError(null)
    try {
      const res = await runJudgeScenario(scenarioId)
      setResult(res)
      if (!setupInfo) {
        setSetupInfo({ judge_workspace_id: res.judge_workspace_id, status: 'ready' })
      }
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to execute benchmark scenario.')
    } finally {
      setRunningId(null)
    }
  }

  const ag = result?.agent_result

  return (
    <div className="p-6 lg:p-8 space-y-6 max-w-7xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <Award className="w-5 h-5 text-amber-400" />
            <h2 className="text-xl font-semibold text-slate-100">
              Hackathon Judge Mode (Isolated Live Benchmark)
            </h2>
          </div>
          <p className="text-sm text-slate-400 mt-0.5">
            Executes 5 reproducible scenarios live against an isolated Relate sandbox—zero mocked responses
          </p>
        </div>

        <button
          type="button"
          onClick={handleSetup}
          disabled={settingUp}
          className="inline-flex items-center gap-2 px-4 py-2 rounded-lg border border-amber-500/40 bg-amber-500/15 hover:bg-amber-500/25 text-xs font-semibold text-amber-200 cursor-pointer"
        >
          {settingUp ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
          <span>{setupInfo ? 'Reset Isolated Judge Sandbox' : 'Initialize Judge Sandbox'}</span>
        </button>
      </div>

      {setupInfo && (
        <div className="rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200 flex items-center justify-between gap-3">
          <span>
            Isolated Judge Workspace ready: <strong className="font-mono">{setupInfo.judge_workspace_id}</strong> (separate from personal/team workspaces).
          </span>
          <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-400" />
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-5 gap-3">
        {scenarios.map((sc) => {
          const active = result?.scenario?.id === sc.id
          const busy = runningId === sc.id
          return (
            <div
              key={sc.id}
              className={`rounded-xl bg-[#111827] border p-4 flex flex-col justify-between gap-3 ${
                active ? 'border-cyan-400 bg-cyan-500/5' : 'border-slate-800'
              }`}
            >
              <div className="space-y-1.5">
                <span className="text-[10px] font-mono uppercase text-cyan-400">{sc.category}</span>
                <h3 className="text-sm font-semibold text-slate-100">{sc.title}</h3>
                <p className="text-xs text-slate-400">{sc.description}</p>
              </div>
              <button
                type="button"
                disabled={busy || Boolean(runningId)}
                onClick={() => handleRun(sc.id)}
                className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 text-xs font-semibold cursor-pointer"
              >
                {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5" />}
                <span>{busy ? 'Executing...' : 'Run Live'}</span>
              </button>
            </div>
          )
        })}
      </div>

      {result && ag && (
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-6 space-y-5">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-4">
            <div className="space-y-1">
              <div className="text-[10px] font-mono uppercase tracking-wider text-amber-300">
                {result.scenario.title} · Workspace {result.judge_workspace_id}
              </div>
              <h3 className="text-base font-semibold text-slate-100">{ag.question}</h3>
            </div>
            {ag.highlighted_node_ids?.length > 0 && onInspectInGraph && (
              <button
                type="button"
                onClick={() => onInspectInGraph(ag.highlighted_node_ids, ag.highlighted_edge_ids)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 hover:bg-cyan-500/20 text-xs text-cyan-300 cursor-pointer"
              >
                <Network className="w-3.5 h-3.5" />
                <span>Inspect Highlighted Nodes ({ag.highlighted_node_ids.length})</span>
              </button>
            )}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            <div className="lg:col-span-7 space-y-4">
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4">
                <div className="text-[11px] font-mono uppercase tracking-wider text-cyan-400 mb-2">
                  Live Agent Answer
                </div>
                <MarkdownRenderer content={ag.answer} />
              </div>

              {ag.graph_paths?.length > 0 && (
                <div className="rounded-lg bg-[#090e1a] border border-cyan-500/30 p-3.5 space-y-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
                    <GitBranch className="w-3.5 h-3.5" />
                    <span>Traversed Graph Paths ({ag.graph_paths.length})</span>
                  </div>
                  {ag.graph_paths.map((gp, idx) => (
                    <div key={idx} className="text-xs font-mono text-slate-200 bg-[#111827] rounded px-2.5 py-1.5">
                      {gp.path_text || (gp.nodes || []).join(' -> ')}
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="lg:col-span-5 space-y-4">
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3.5 space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-200">
                  <FileText className="w-3.5 h-3.5 text-violet-400" />
                  <span>Sources, Pages & Confidence</span>
                </div>
                {ag.confidence && (
                  <div className="text-xs font-mono text-emerald-300">
                    Status: {ag.confidence.overall_status} ({ag.confidence.verified_facts_count} verified, {ag.confidence.unverified_count} unverified)
                  </div>
                )}
                <div className="space-y-1">
                  {(ag.source_documents || []).map((sd) => (
                    <div key={sd.filename} className="text-xs font-mono text-slate-300">
                      • {sd.filename} {sd.pages?.length ? `(p.${sd.pages.join(', ')})` : ''}
                    </div>
                  ))}
                </div>
              </div>

              {result.conflicts?.length > 0 && (
                <div className="rounded-lg bg-[#090e1a] border border-amber-500/35 p-3.5 space-y-1.5">
                  <div className="text-xs font-semibold text-amber-300">
                    Detected Conflicts ({result.conflicts.length})
                  </div>
                  {result.conflicts.map((c) => (
                    <div key={c.id} className="text-xs font-mono text-slate-300">
                      {c.equipment_id}.{c.property_name}: {c.previous_value} vs {c.new_value} [{c.conflict_status}]
                    </div>
                  ))}
                </div>
              )}

              {result.evidence_samples?.length > 0 && (
                <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3.5 space-y-1.5 max-h-48 overflow-y-auto">
                  <div className="text-xs font-semibold text-cyan-300">
                    (:Evidence) Provenance Records ({result.evidence_samples.length})
                  </div>
                  {result.evidence_samples.slice(0, 6).map((ev) => (
                    <div key={ev.id} className="text-[11px] font-mono text-slate-300 border-b border-slate-800 pb-1">
                      [{ev.verification_status}] {ev.target_type}:{ev.target_id} ← {ev.source_document} v{ev.document_version}
                    </div>
                  ))}
                </div>
              )}

              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3.5 space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-sky-300">
                  <Code2 className="w-3.5 h-3.5" />
                  <span>Executed Cypher Queries ({ag.executed_queries?.length || ag.cypher_queries?.length || 0})</span>
                </div>
                {(ag.executed_queries?.length ? ag.executed_queries : (ag.cypher_queries || []).map((c) => ({ cypher: c, params: {} }))).slice(0, 4).map((q, idx) => (
                  <pre key={idx} className="rounded bg-[#070b14] border border-slate-800 p-2 text-[10px] font-mono text-sky-300 overflow-x-auto">
                    {q.cypher}
                  </pre>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
