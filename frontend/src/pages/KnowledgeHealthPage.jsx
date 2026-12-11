import React, { useEffect, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  FileWarning,
  GitBranch,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react'
import {
  backfillEvidence,
  fetchConflicts,
  fetchKnowledgeHealth,
  fetchKnowledgeHealthMetric,
  resolveConflict,
} from '../services/api'

const GAP_CARDS = [
  { key: 'total_entities', label: 'Total Entities', accent: 'text-cyan-300 border-cyan-500/30', clickable: false },
  { key: 'verified_relationships', label: 'Verified Relationships', accent: 'text-emerald-300 border-emerald-500/30', clickable: false },
  { key: 'relationships_with_evidence', label: 'Rels With Evidence', accent: 'text-sky-300 border-sky-500/30', clickable: true },
  { key: 'relationships_missing_evidence', label: 'Rels Missing Evidence', accent: 'text-rose-300 border-rose-500/35', clickable: true },
  { key: 'unverified_relationships', label: 'Unverified Links', accent: 'text-amber-300 border-amber-500/35', clickable: true },
  { key: 'equipment_without_specifications', label: 'Missing Specs', accent: 'text-amber-300 border-amber-500/35', clickable: true },
  { key: 'duplicate_equipment_tags', label: 'Duplicate Tags', accent: 'text-rose-300 border-rose-500/35', clickable: true },
  { key: 'ambiguous_entity_matches', label: 'Ambiguous Matches', accent: 'text-amber-300 border-amber-500/35', clickable: true },
  { key: 'missing_maintenance_records', label: 'No Maintenance Logs', accent: 'text-slate-300 border-slate-700', clickable: true },
  { key: 'incomplete_document_extractions', label: 'Incomplete Extracts', accent: 'text-amber-300 border-amber-500/35', clickable: true },
  { key: 'missing_required_properties', label: 'Missing Properties', accent: 'text-amber-300 border-amber-500/35', clickable: true },
  { key: 'orphaned_nodes', label: 'Orphaned Nodes', accent: 'text-rose-300 border-rose-500/35', clickable: true },
  { key: 'missing_source_documents', label: 'Missing Source Docs', accent: 'text-rose-300 border-rose-500/35', clickable: true },
  { key: 'unresolved_review_items', label: 'Unresolved Reviews', accent: 'text-cyan-300 border-cyan-500/35', clickable: true },
  { key: 'unresolved_conflicts', label: 'Unresolved Conflicts', accent: 'text-rose-300 border-rose-500/35', clickable: true },
]

export default function KnowledgeHealthPage({ user, onInspectEquipment }) {
  const [health, setHealth] = useState(null)
  const [conflicts, setConflicts] = useState([])
  const [selectedMetric, setSelectedMetric] = useState(null)
  const [drillItems, setDrillItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState(null)
  const [backfilling, setBackfilling] = useState(false)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)

  const canReview = ['reviewer', 'admin'].includes((user?.workspace_role || 'viewer').toLowerCase())

  const loadAll = async () => {
    setLoading(true)
    setError(null)
    try {
      const [kh, confs] = await Promise.all([fetchKnowledgeHealth(), fetchConflicts()])
      setHealth(kh)
      setConflicts(Array.isArray(confs) ? confs : [])
      if (selectedMetric) {
        const res = await fetchKnowledgeHealthMetric(selectedMetric).catch(() => null)
        if (res) setDrillItems(res.items || [])
      }
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to compute Knowledge Health.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadAll()
  }, [])

  const handleSelectMetric = async (metricKey, label) => {
    setSelectedMetric(metricKey)
    try {
      const res = await fetchKnowledgeHealthMetric(metricKey)
      setDrillItems(res.items || [])
      setNotice(`Showing ${(res.items || []).length} record(s) under "${label}".`)
    } catch (err) {
      setError(err.response?.data?.detail || 'Unable to load metric drill-down.')
    }
  }

  const handleBackfill = async () => {
    setBackfilling(true)
    setError(null)
    try {
      const res = await backfillEvidence()
      setNotice(`Backfilled ${res.statements_applied || 0} provenance statement(s) in Relate.`)
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Provenance backfill failed.')
    } finally {
      setBackfilling(false)
    }
  }

  const handleResolveConflict = async (conflictId, resolution) => {
    setBusyId(conflictId)
    setError(null)
    try {
      await resolveConflict(conflictId, { resolution })
      setNotice(`Conflict ${conflictId} resolved (${resolution}).`)
      await loadAll()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Conflict resolution failed.')
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="p-6 lg:p-8 space-y-6 max-w-7xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-cyan-400" />
            <h2 className="text-xl font-semibold text-slate-100">
              Plant Knowledge Integrity & Contradictions
            </h2>
          </div>
          <p className="text-sm text-slate-400 mt-0.5">
            Live database-derived gap analysis, transparent coverage formulas, and human conflict resolution
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {canReview && (
            <button
              type="button"
              onClick={handleBackfill}
              disabled={backfilling}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-cyan-500/40 bg-cyan-500/10 hover:bg-cyan-500/20 text-xs font-medium text-cyan-300 cursor-pointer"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>{backfilling ? 'Indexing...' : 'Index Legacy Evidence'}</span>
            </button>
          )}
          <button
            type="button"
            onClick={loadAll}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-4 py-2.5 text-xs text-cyan-200">
          {notice}
        </div>
      )}

      {health && (
        <>
          {/* Transparent Calculated Integrity Metrics */}
          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Calculated Integrity Metrics (Real Relate Counts & Explicit Formulas)
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {health.integrity_metrics.map((m) => (
                <button
                  type="button"
                  key={m.key}
                  onClick={() => handleSelectMetric(m.key, m.label)}
                  className={`text-left rounded-xl bg-[#111827] border p-4 space-y-2 transition-colors cursor-pointer ${
                    selectedMetric === m.key
                      ? 'border-cyan-400 bg-cyan-500/5'
                      : 'border-slate-800 hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-200">{m.label}</span>
                    <span className="text-lg font-mono font-bold text-cyan-300">{m.value_pct}%</span>
                  </div>
                  <div className="w-full h-1.5 rounded-full bg-slate-800 overflow-hidden">
                    <div
                      className={`h-full ${
                        m.key === 'unresolved_conflict_rate'
                          ? m.value_pct > 0 ? 'bg-rose-400' : 'bg-emerald-400'
                          : m.value_pct >= 80 ? 'bg-emerald-400' : m.value_pct >= 40 ? 'bg-amber-400' : 'bg-rose-400'
                      }`}
                      style={{ width: `${Math.min(100, Math.max(0, m.value_pct))}%` }}
                    />
                  </div>
                  <div className="text-[11px] font-mono text-slate-400">
                    Count: {m.numerator} / {m.denominator}
                  </div>
                  <div className="text-[10px] font-mono text-slate-500 truncate" title={m.formula}>
                    {m.formula}
                  </div>
                  <p className="text-xs text-slate-400">{m.definition}</p>
                </button>
              ))}
            </div>
          </div>

          {/* Clickable Knowledge Gap Counters */}
          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Knowledge Gap Detectors (Click Any Detector to Inspect Affected Items)
            </h3>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
              {GAP_CARDS.map((card) => {
                const val = health.counts?.[card.key] ?? 0
                const isActive = selectedMetric === card.key
                return (
                  <button
                    key={card.key}
                    type="button"
                    disabled={!card.clickable}
                    onClick={() => card.clickable && handleSelectMetric(card.key, card.label)}
                    className={`rounded-xl bg-[#111827] border p-3.5 text-left space-y-1 transition-all ${
                      card.clickable ? 'cursor-pointer hover:border-cyan-400/60' : 'cursor-default opacity-90'
                    } ${isActive ? 'ring-1 ring-cyan-400 border-cyan-400' : card.accent}`}
                  >
                    <div className="text-[11px] text-slate-400 truncate">{card.label}</div>
                    <div className="text-2xl font-mono font-semibold text-slate-100">{val}</div>
                    <div className="text-[10px] text-slate-500">
                      {card.clickable ? 'Click to inspect' : 'Relate summary'}
                    </div>
                  </button>
                )
              })}
            </div>
          </div>

          {/* Affected Entities / Gaps Drill-Down Drawer */}
          {selectedMetric && (
            <div className="rounded-xl bg-[#111827] border border-cyan-500/35 p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Database className="w-4 h-4 text-cyan-400" />
                  <h3 className="text-sm font-semibold text-slate-100">
                    Affected Items: {selectedMetric} ({drillItems.length})
                  </h3>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedMetric(null)}
                  className="text-xs text-slate-400 hover:text-slate-200 cursor-pointer"
                >
                  Close
                </button>
              </div>
              {drillItems.length === 0 ? (
                <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4 text-xs text-emerald-300 flex items-center gap-2">
                  <CheckCircle2 className="w-4 h-4" />
                  <span>Zero gaps detected for this metric in the active workspace.</span>
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 max-h-72 overflow-y-auto">
                  {drillItems.map((it) => (
                    <div
                      key={`${it.category}-${it.id}`}
                      className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 flex items-start justify-between gap-3"
                    >
                      <div className="space-y-1 min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-semibold text-slate-100 truncate">
                            {it.title}
                          </span>
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                            {it.item_type}
                          </span>
                        </div>
                        <p className="text-xs text-slate-400">{it.detail}</p>
                        {it.source_document && (
                          <div className="text-[10px] font-mono text-slate-500">
                            Source: {it.source_document}
                          </div>
                        )}
                      </div>
                      {it.item_type === 'equipment' && onInspectEquipment && (
                        <button
                          type="button"
                          onClick={() => onInspectEquipment(it.id)}
                          className="shrink-0 px-2 py-1 rounded bg-cyan-500/15 border border-cyan-500/40 text-[10px] font-mono text-cyan-300 hover:bg-cyan-500/25 cursor-pointer"
                        >
                          Graph
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}

      {/* Contradiction & Document Change Detection Workbench */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileWarning className="w-4 h-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-slate-100">
              Contradiction & Version Change Workbench ({conflicts.length})
            </h3>
          </div>
          {!canReview && (
            <span className="text-[11px] font-mono text-amber-300">
              Viewer role: read-only (Reviewer/Admin required to resolve)
            </span>
          )}
        </div>

        {conflicts.length === 0 ? (
          <p className="text-xs text-slate-400">
            No conflicting specifications or contradictory relationship claims detected across documents.
          </p>
        ) : (
          <div className="space-y-3">
            {conflicts.map((c) => (
              <div
                key={c.id}
                className="rounded-lg bg-[#090e1a] border border-slate-800 p-4 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-mono font-semibold text-cyan-300">
                      {c.equipment_id} · {c.property_name}
                    </span>
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                      {c.conflict_kind}
                    </span>
                  </div>
                  <span
                    className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                      c.conflict_status === 'unresolved'
                        ? 'bg-rose-500/15 border-rose-500/40 text-rose-300'
                        : 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                    }`}
                  >
                    {c.conflict_status}
                  </span>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                  <div className="rounded bg-[#111827] border border-slate-800 p-2.5 space-y-1">
                    <div className="text-[10px] uppercase tracking-wider text-slate-400">
                      Previous / Baseline (v{c.previous_version})
                    </div>
                    <div className="font-mono text-slate-100">{c.previous_value || 'N/A'}</div>
                    <div className="text-[10px] font-mono text-slate-500 truncate">
                      {c.previous_source || 'Verified Baseline'}
                    </div>
                  </div>
                  <div className="rounded bg-[#111827] border border-amber-500/30 p-2.5 space-y-1">
                    <div className="text-[10px] uppercase tracking-wider text-amber-300">
                      Incoming / Challenging (v{c.new_version})
                    </div>
                    <div className="font-mono text-amber-200">{c.new_value}</div>
                    <div className="text-[10px] font-mono text-slate-400 truncate">
                      {c.new_source || 'Uploaded Document'}
                      {c.page_number ? ` · p.${c.page_number}` : ''}
                    </div>
                  </div>
                </div>

                {c.evidence && (
                  <p className="text-xs text-slate-400">Evidence: {c.evidence}</p>
                )}

                {canReview && c.conflict_status === 'unresolved' && (
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    <button
                      type="button"
                      disabled={busyId === c.id}
                      onClick={() => handleResolveConflict(c.id, 'keep_existing')}
                      className="px-3 py-1.5 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
                    >
                      Keep Existing Value
                    </button>
                    <button
                      type="button"
                      disabled={busyId === c.id}
                      onClick={() => handleResolveConflict(c.id, 'accept_incoming')}
                      className="px-3 py-1.5 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold cursor-pointer"
                    >
                      Accept Incoming Value
                    </button>
                    <button
                      type="button"
                      disabled={busyId === c.id}
                      onClick={() => handleResolveConflict(c.id, 'mark_superseded')}
                      className="px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-xs text-amber-200 cursor-pointer"
                    >
                      Mark Superseded
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
