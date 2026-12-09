import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  ClipboardList,
  Database,
  Eye,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  Trash2,
  X,
} from 'lucide-react'
import {
  analyzeRecordsImpact,
  executeRecordAction,
  fetchAuditLogs,
  fetchRecords,
  stageRecordAction,
} from '../services/api'
import { StatusBadge } from '../components/StatusBadge'

const RECORD_CATEGORIES = [
  { id: 'all', label: 'All Categories' },
  { id: 'equipment', label: 'Equipment' },
  { id: 'relationship', label: 'Graph Relationships' },
  { id: 'pipeline', label: 'Pipelines' },
  { id: 'document', label: 'Documents' },
  { id: 'extraction_draft', label: 'Extraction Drafts' },
  { id: 'approved_extraction', label: 'Approved Extractions' },
  { id: 'maintenance', label: 'Maintenance' },
  { id: 'inspection', label: 'Inspections' },
  { id: 'hazop', label: 'HAZOP Hazards' },
  { id: 'safety_note', label: 'Safety Notes' },
  { id: 'specification', label: 'Specifications' },
  { id: 'agent_memory', label: 'Agent Memories' },
  { id: 'conversation_thread', label: 'Conversation Threads' },
]

export default function RecordsManagerPage({ onGraphUpdated }) {
  const [records, setRecords] = useState([])
  const [auditLogs, setAuditLogs] = useState([])
  const [activeTab, setActiveTab] = useState('records') // 'records' | 'audit'
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [actionBanner, setActionBanner] = useState(null)

  // Filters
  const [category, setCategory] = useState('all')
  const [search, setSearch] = useState('')
  const [entityTypeFilter, setEntityTypeFilter] = useState('')
  const [documentFilter, setDocumentFilter] = useState('')
  const [reviewStatusFilter, setReviewStatusFilter] = useState('')
  const [archivedMode, setArchivedMode] = useState('all') // 'all' | 'active' | 'archived'
  const [dateFrom, setDateFrom] = useState('')

  // Selection & Detail / Impact modals
  const [selectedKeys, setSelectedKeys] = useState({})
  const [detailRecord, setDetailRecord] = useState(null)
  const [detailImpact, setDetailImpact] = useState(null)
  const [stagedModal, setStagedModal] = useState(null)
  const [cascadeDeps, setCascadeDeps] = useState(false)
  const [executing, setExecuting] = useState(false)

  const recordKey = (r) => `${r.category}::${r.id}`

  const loadData = async () => {
    setLoading(true)
    setError(null)
    try {
      const params = {}
      if (category !== 'all') params.category = category
      if (search.trim()) params.search = search.trim()
      if (entityTypeFilter.trim()) params.entity_type = entityTypeFilter.trim()
      if (documentFilter.trim()) params.document = documentFilter.trim()
      if (reviewStatusFilter.trim()) params.review_status = reviewStatusFilter.trim()
      if (dateFrom) params.date_from = dateFrom
      if (archivedMode === 'active') {
        params.include_archived = false
      } else if (archivedMode === 'archived') {
        params.only_archived = true
      }
      const [recList, logs] = await Promise.all([fetchRecords(params), fetchAuditLogs(100)])
      setRecords(Array.isArray(recList) ? recList : [])
      setAuditLogs(Array.isArray(logs) ? logs : [])
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load workspace records')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadData()
  }, [category, archivedMode])

  const selectedRecords = useMemo(
    () => records.filter((r) => Boolean(selectedKeys[recordKey(r)])),
    [records, selectedKeys]
  )

  const categoryCounts = useMemo(() => {
    const counts = { total: records.length, archived: 0, active: 0 }
    for (const r of records) {
      if (r.archived) counts.archived += 1
      else counts.active += 1
      counts[r.category] = (counts[r.category] || 0) + 1
    }
    return counts
  }, [records])

  const toggleOne = (rec) => {
    const key = recordKey(rec)
    setSelectedKeys((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  const toggleAllVisible = () => {
    const allSelected = records.length > 0 && records.every((r) => selectedKeys[recordKey(r)])
    if (allSelected) {
      setSelectedKeys({})
    } else {
      const next = {}
      for (const r of records) next[recordKey(r)] = true
      setSelectedKeys(next)
    }
  }

  const openDetails = async (rec) => {
    setDetailRecord(rec)
    setDetailImpact(null)
    try {
      const imp = await analyzeRecordsImpact({
        category: rec.category,
        target_ids: [rec.id],
        scope: 'specific',
        action_type: rec.archived ? 'restore' : 'delete',
      })
      setDetailImpact(imp)
    } catch {
      setDetailImpact(null)
    }
  }

  const handleStageSpecific = async (actionType, explicitList = null) => {
    const chosen = explicitList || selectedRecords
    if (!chosen.length) return
    setError(null)
    setCascadeDeps(false)
    const cats = Array.from(new Set(chosen.map((r) => r.category)))
    const reqCat = cats.length === 1 ? cats[0] : 'all'
    const reqScope = cats.length === 1 ? 'specific' : 'workspace'
    try {
      const res = await stageRecordAction({
        category: reqCat,
        target_ids: chosen.map((r) => r.id),
        scope: reqScope,
        action_type: actionType,
      })
      setStagedModal(res)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to calculate impact preview')
    }
  }

  const handleStageAllInScope = async (actionType) => {
    setError(null)
    setCascadeDeps(false)
    const isWorkspaceScope = category === 'all'
    try {
      const res = await stageRecordAction({
        category,
        target_ids: [],
        scope: isWorkspaceScope ? 'workspace' : 'category',
        action_type: actionType,
      })
      setStagedModal(res)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to stage category/workspace scope')
    }
  }

  const handleExecuteModal = async (confirm, overrideAction = null) => {
    if (!stagedModal || executing) return
    setExecuting(true)
    setError(null)
    try {
      const res = await executeRecordAction({
        action_token: stagedModal.action_token,
        confirm,
        action_type_override: overrideAction,
        cascade_dependents: cascadeDeps,
      })
      setActionBanner(res)
      setStagedModal(null)
      setSelectedKeys({})
      setDetailRecord(null)
      await loadData()
      onGraphUpdated?.()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to execute action')
    } finally {
      setExecuting(false)
    }
  }

  return (
    <div className="p-6 lg:p-8 max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Data & Records Manager</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Centralized record governance, dependency impact analysis, soft archiving, and audited deletion across your workspace.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('records')}
            className={`px-3 py-2 rounded-lg text-xs font-medium border cursor-pointer ${
              activeTab === 'records'
                ? 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300'
                : 'border-slate-700 text-slate-300 hover:bg-slate-800'
            }`}
          >
            Records ({records.length})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('audit')}
            className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium border cursor-pointer ${
              activeTab === 'audit'
                ? 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300'
                : 'border-slate-700 text-slate-300 hover:bg-slate-800'
            }`}
          >
            <ClipboardList className="w-3.5 h-3.5" />
            <span>Audit Log ({auditLogs.length})</span>
          </button>
          <button
            type="button"
            onClick={loadData}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5 text-cyan-400" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {/* KPI Row */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-4">
          <div className="text-xs text-slate-400">Visible Records</div>
          <div className="text-2xl font-semibold text-slate-100 mt-1">{categoryCounts.total}</div>
        </div>
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-4">
          <div className="text-xs text-slate-400">Active Records</div>
          <div className="text-2xl font-semibold text-emerald-400 mt-1">{categoryCounts.active}</div>
        </div>
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-4">
          <div className="text-xs text-slate-400">Archived (Restorable)</div>
          <div className="text-2xl font-semibold text-amber-300 mt-1">{categoryCounts.archived}</div>
        </div>
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-4">
          <div className="text-xs text-slate-400">Selected Rows</div>
          <div className="text-2xl font-semibold text-cyan-400 mt-1">{selectedRecords.length}</div>
        </div>
      </div>

      {actionBanner && (
        <div
          className={`rounded-xl border p-4 flex items-start justify-between gap-3 text-sm ${
            actionBanner.status === 'executed'
              ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
              : 'border-slate-700 bg-slate-900 text-slate-200'
          }`}
        >
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{actionBanner.message}</span>
          </div>
          <button
            type="button"
            onClick={() => setActionBanner(null)}
            className="text-slate-400 hover:text-slate-200 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {activeTab === 'records' ? (
        <>
          {/* Filters & Actions Toolbar */}
          <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5">
              <select
                value={category}
                onChange={(e) => {
                  setCategory(e.target.value)
                  setSelectedKeys({})
                }}
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-200"
              >
                {RECORD_CATEGORIES.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                  </option>
                ))}
              </select>

              <div className="relative lg:col-span-2">
                <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-2.5" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && loadData()}
                  placeholder="Search ID, name, or type..."
                  className="w-full rounded-lg bg-[#090e1a] border border-slate-700 pl-8 pr-3 py-2 text-xs text-slate-200"
                />
              </div>

              <input
                type="text"
                value={documentFilter}
                onChange={(e) => setDocumentFilter(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && loadData()}
                placeholder="Filter by source document..."
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-200"
              />

              <select
                value={archivedMode}
                onChange={(e) => setArchivedMode(e.target.value)}
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-200"
              >
                <option value="all">Active + Archived</option>
                <option value="active">Active Only</option>
                <option value="archived">Archived Only</option>
              </select>

              <button
                type="button"
                onClick={loadData}
                className="rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 px-3 py-2 text-xs font-medium text-slate-100 cursor-pointer"
              >
                Apply Filters
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <input
                type="text"
                value={entityTypeFilter}
                onChange={(e) => setEntityTypeFilter(e.target.value)}
                placeholder="Entity type (e.g., Pump, HAZOP)..."
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-xs text-slate-200"
              />
              <input
                type="text"
                value={reviewStatusFilter}
                onChange={(e) => setReviewStatusFilter(e.target.value)}
                placeholder="Review/status (approved, open, archived)..."
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-xs text-slate-200"
              />
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-xs text-slate-200"
                title="Created after date"
              />
            </div>

            {/* Distinct Action Buttons: Delete Specific Records vs Scoped Delete All Records */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-800">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={!selectedRecords.length}
                  onClick={() => handleStageSpecific('archive')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 disabled:opacity-40 text-xs text-amber-200 cursor-pointer"
                >
                  <Archive className="w-3.5 h-3.5" />
                  <span>Archive Selected ({selectedRecords.length})</span>
                </button>
                <button
                  type="button"
                  disabled={!selectedRecords.some((r) => r.archived)}
                  onClick={() => handleStageSpecific('restore', selectedRecords.filter((r) => r.archived))}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 hover:bg-emerald-500/20 disabled:opacity-40 text-xs text-emerald-200 cursor-pointer"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  <span>Restore Selected</span>
                </button>
                <button
                  type="button"
                  disabled={!selectedRecords.length}
                  onClick={() => handleStageSpecific('delete')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 hover:bg-rose-500/25 disabled:opacity-40 text-xs font-semibold text-rose-200 cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Delete Specific Records ({selectedRecords.length})</span>
                </button>
              </div>

              <button
                type="button"
                disabled={records.length === 0}
                onClick={() => handleStageAllInScope('delete')}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-rose-500/60 bg-rose-950/60 hover:bg-rose-900/60 disabled:opacity-40 text-xs font-semibold text-rose-200 cursor-pointer"
              >
                <ShieldAlert className="w-3.5 h-3.5" />
                <span>
                  {category === 'all'
                    ? 'Delete All Records (Workspace Scope)'
                    : `Delete All Records (${category})`}
                </span>
              </button>
            </div>
          </div>

          {/* Records Table + Details Panel */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            <div className={detailRecord ? 'lg:col-span-8' : 'lg:col-span-12'}>
              <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-x-auto">
                {loading ? (
                  <div className="p-8 text-center text-xs text-slate-400">Loading workspace records...</div>
                ) : records.length === 0 ? (
                  <div className="p-8 text-center text-xs text-slate-500">No workspace records matched your filters.</div>
                ) : (
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400 bg-[#0d1424]">
                        <th className="p-3 w-9">
                          <input
                            type="checkbox"
                            checked={records.length > 0 && records.every((r) => selectedKeys[recordKey(r)])}
                            onChange={toggleAllVisible}
                            className="accent-cyan-400"
                          />
                        </th>
                        <th className="p-3">ID</th>
                        <th className="p-3">Name</th>
                        <th className="p-3">Category / Type</th>
                        <th className="p-3">Source</th>
                        <th className="p-3">Status</th>
                        <th className="p-3 text-right">Deps</th>
                        <th className="p-3 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                      {records.map((rec) => {
                        const checked = Boolean(selectedKeys[recordKey(rec)])
                        return (
                          <tr
                            key={recordKey(rec)}
                            className={`hover:bg-slate-800/40 ${rec.archived ? 'opacity-65' : ''}`}
                          >
                            <td className="p-3">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleOne(rec)}
                                className="accent-cyan-400"
                              />
                            </td>
                            <td className="p-3 font-mono text-cyan-300 max-w-[140px] truncate">{rec.id}</td>
                            <td className="p-3 text-slate-200 max-w-[220px] truncate">{rec.name}</td>
                            <td className="p-3">
                              <div className="font-mono text-slate-300">{rec.category}</div>
                              <div className="text-[11px] text-slate-500">{rec.entity_type}</div>
                            </td>
                            <td className="p-3 text-slate-400 max-w-[150px] truncate">
                              {rec.source_document || '—'}
                            </td>
                            <td className="p-3">
                              {rec.archived ? (
                                <span className="px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 font-mono text-[10px]">
                                  archived
                                </span>
                              ) : (
                                <StatusBadge status={rec.review_status} />
                              )}
                            </td>
                            <td className="p-3 text-right font-mono text-slate-300">{rec.dependency_count}</td>
                            <td className="p-3 text-right">
                              <div className="inline-flex items-center gap-1">
                                <button
                                  type="button"
                                  onClick={() => openDetails(rec)}
                                  className="p-1.5 rounded hover:bg-slate-700 text-slate-300 cursor-pointer"
                                  title="Inspect & Impact Analysis"
                                >
                                  <Eye className="w-3.5 h-3.5" />
                                </button>
                                {rec.archived ? (
                                  <button
                                    type="button"
                                    onClick={() => handleStageSpecific('restore', [rec])}
                                    className="p-1.5 rounded hover:bg-emerald-500/20 text-emerald-300 cursor-pointer"
                                    title="Restore"
                                  >
                                    <RotateCcw className="w-3.5 h-3.5" />
                                  </button>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() => handleStageSpecific('archive', [rec])}
                                    className="p-1.5 rounded hover:bg-amber-500/20 text-amber-300 cursor-pointer"
                                    title="Archive"
                                  >
                                    <Archive className="w-3.5 h-3.5" />
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={() => handleStageSpecific('delete', [rec])}
                                  className="p-1.5 rounded hover:bg-rose-500/20 text-rose-300 cursor-pointer"
                                  title="Delete (Impact Preview)"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>

            {detailRecord && (
              <div className="lg:col-span-4 rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-3 h-fit">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-[10px] uppercase font-mono text-cyan-400">{detailRecord.category}</div>
                    <h3 className="text-sm font-semibold font-mono text-slate-100">{detailRecord.id}</h3>
                    <p className="text-xs text-slate-300 mt-0.5">{detailRecord.name}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setDetailRecord(null)}
                    className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs space-y-1">
                  <div>Type: <span className="font-mono text-slate-200">{detailRecord.entity_type}</span></div>
                  <div>Source: <span className="font-mono text-slate-200">{detailRecord.source_document || 'N/A'}</span></div>
                  <div>Status: <span className="font-mono text-slate-200">{detailRecord.archived ? 'archived' : detailRecord.review_status}</span></div>
                  {detailRecord.created_at && (
                    <div>Created: <span className="font-mono text-slate-400">{detailRecord.created_at}</span></div>
                  )}
                </div>

                {detailImpact && (
                  <div className="rounded-lg bg-[#0d1424] border border-slate-800 p-3 space-y-2 text-xs">
                    <div className="font-semibold text-amber-300 flex items-center gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5" />
                      <span>Dependency & Impact Preview</span>
                    </div>
                    <p className="text-slate-300">{detailImpact.summary_text}</p>
                    {detailImpact.direct_dependencies?.length > 0 && (
                      <div>
                        <div className="text-[10px] uppercase text-slate-400 mb-1">Direct Dependencies</div>
                        <div className="max-h-32 overflow-y-auto space-y-1">
                          {detailImpact.direct_dependencies.map((d, i) => (
                            <div key={i} className="font-mono text-[11px] text-slate-300">
                              [{d.relation}] {d.label}
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                    {detailImpact.preserved_records?.length > 0 && (
                      <div className="text-[11px] text-emerald-300/90">
                        Preserved: {detailImpact.preserved_records.join(' ')}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </>
      ) : (
        <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-x-auto">
          {auditLogs.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500">No record management audit events logged yet.</div>
          ) : (
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400 bg-[#0d1424]">
                  <th className="p-3">Audit ID</th>
                  <th className="p-3">Action</th>
                  <th className="p-3">Category / Scope</th>
                  <th className="p-3">Affected / Verified Left</th>
                  <th className="p-3">Status</th>
                  <th className="p-3">Details</th>
                  <th className="p-3">Timestamp</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {auditLogs.map((log) => (
                  <tr key={log.id} className="hover:bg-slate-800/30">
                    <td className="p-3 font-mono text-cyan-300">{log.id}</td>
                    <td className="p-3 font-mono text-slate-200">{log.action_type}</td>
                    <td className="p-3 font-mono text-slate-300">{log.category} ({log.scope})</td>
                    <td className="p-3 font-mono text-slate-300">
                      {log.affected_count} / {log.verified_remaining} left
                    </td>
                    <td className="p-3"><StatusBadge status={log.status} /></td>
                    <td className="p-3 text-slate-400 max-w-xs truncate">{log.details}</td>
                    <td className="p-3 font-mono text-slate-500">{log.created_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* Explicit Confirmation & Deletion Impact Modal */}
      {stagedModal && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="max-w-2xl w-full rounded-xl bg-[#111827] border border-slate-700 p-6 space-y-4 shadow-2xl max-h-[90vh] overflow-y-auto">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2">
                <ShieldAlert className="w-5 h-5 text-amber-400" />
                <div>
                  <h3 className="text-base font-semibold text-slate-100">
                    Confirm {stagedModal.preview.action_type.toUpperCase()} — {stagedModal.preview.scope_description}
                  </h3>
                  <div className="text-[11px] font-mono text-slate-400">
                    Confirmation Token: {stagedModal.action_token} · Scope: {stagedModal.impact.scope}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => handleExecuteModal(false)}
                className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-4 text-xs text-slate-200 space-y-2">
              <p>{stagedModal.impact.summary_text}</p>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-2">
                <div className="rounded bg-slate-900 p-2">
                  <div className="text-[10px] text-slate-400">Selected</div>
                  <div className="font-mono text-sm text-cyan-300">{stagedModal.impact.total_selected}</div>
                </div>
                <div className="rounded bg-slate-900 p-2">
                  <div className="text-[10px] text-slate-400">Direct Deps</div>
                  <div className="font-mono text-sm text-amber-300">{stagedModal.impact.direct_dependencies.length}</div>
                </div>
                <div className="rounded bg-slate-900 p-2">
                  <div className="text-[10px] text-slate-400">Indirect Deps</div>
                  <div className="font-mono text-sm text-orange-300">{stagedModal.impact.indirect_dependencies.length}</div>
                </div>
                <div className="rounded bg-slate-900 p-2">
                  <div className="text-[10px] text-slate-400">Restorable</div>
                  <div className="font-mono text-sm text-slate-200">
                    {stagedModal.impact.restorable ? 'Yes (Soft)' : 'No (Permanent)'}
                  </div>
                </div>
              </div>
            </div>

            {stagedModal.impact.preserved_records?.length > 0 && (
              <div className="rounded-lg bg-emerald-500/10 border border-emerald-500/30 p-3 text-xs text-emerald-200 space-y-1">
                <div className="font-semibold">Records Preserved (No Automatic Cascade):</div>
                {stagedModal.impact.preserved_records.map((p, i) => (
                  <div key={i}>• {p}</div>
                ))}
              </div>
            )}

            {stagedModal.impact.warnings?.length > 0 && (
              <div className="rounded-lg bg-amber-500/10 border border-amber-500/30 p-3 text-xs text-amber-200 space-y-1">
                {stagedModal.impact.warnings.map((w, i) => (
                  <div key={i}>• {w}</div>
                ))}
              </div>
            )}

            {stagedModal.preview.action_type === 'delete' && stagedModal.impact.category === 'equipment' && (
              <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={cascadeDeps}
                  onChange={(e) => setCascadeDeps(e.target.checked)}
                  className="accent-rose-400"
                />
                <span>
                  Also delete child Maintenance / Inspection / HAZOP / Specification nodes attached exclusively to selected equipment (source documents remain preserved)
                </span>
              </label>
            )}

            <div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-slate-800">
              <button
                type="button"
                disabled={executing}
                onClick={() => handleExecuteModal(false)}
                className="px-4 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-200 cursor-pointer"
              >
                Cancel
              </button>
              {stagedModal.preview.action_type === 'delete' && (
                <button
                  type="button"
                  disabled={executing}
                  onClick={() => handleExecuteModal(true, 'archive')}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg border border-amber-500/50 bg-amber-500/15 hover:bg-amber-500/25 text-xs font-semibold text-amber-200 cursor-pointer"
                >
                  <Archive className="w-3.5 h-3.5" />
                  <span>Archive Instead (Safe)</span>
                </button>
              )}
              <button
                type="button"
                disabled={executing}
                onClick={() => handleExecuteModal(true)}
                className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold cursor-pointer ${
                  stagedModal.preview.action_type === 'delete'
                    ? 'bg-rose-600 hover:bg-rose-500 text-white'
                    : 'bg-cyan-500 hover:bg-cyan-400 text-slate-950'
                }`}
              >
                <Database className="w-3.5 h-3.5" />
                <span>
                  {executing
                    ? 'Executing...'
                    : stagedModal.preview.action_type === 'delete'
                    ? 'Confirm Permanent Delete'
                    : `Confirm ${stagedModal.preview.action_type}`}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
