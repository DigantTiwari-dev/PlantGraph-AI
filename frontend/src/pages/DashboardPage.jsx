import React, { useEffect, useState } from 'react'
import {
  Activity,
  AlertCircle,
  ArrowRight,
  Bot,
  Cpu,
  Database,
  FileText,
  FileUp,
  GitBranch,
  RefreshCw,
  Wrench,
} from 'lucide-react'
import { fetchDashboardStats, seedDemoDataset } from '../services/api'
import { SeverityBadge, StatusBadge } from '../components/StatusBadge'

export default function DashboardPage({ onNavigate, onAskDemo }) {
  const [stats, setStats] = useState(null)
  const [loading, setLoading] = useState(true)
  const [seeding, setSeeding] = useState(false)
  const [error, setError] = useState(null)

  const loadStats = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await fetchDashboardStats()
      setStats(data)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load dashboard stats')
    } finally {
      setLoading(false)
    }
  }

  const handleLoadDemo = async () => {
    setSeeding(true)
    setError(null)
    try {
      await seedDemoDataset()
      await loadStats()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load demo dataset')
    } finally {
      setSeeding(false)
    }
  }

  useEffect(() => {
    loadStats()
  }, [])

  if (loading) {
    return (
      <div className="p-8 text-slate-400 flex items-center gap-3">
        <RefreshCw className="w-4 h-4 animate-spin text-cyan-400" />
        <span>Loading live Relate graph metrics...</span>
      </div>
    )
  }

  if (error) {
    return (
      <div className="p-8">
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-5 text-rose-200 space-y-2">
          <div className="flex items-center gap-2 font-semibold">
            <AlertCircle className="w-5 h-5 text-rose-400" />
            <span>Relate Backend Error</span>
          </div>
          <p className="text-sm text-rose-200/80">{error}</p>
          <button
            onClick={loadStats}
            className="mt-2 px-3 py-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 text-xs font-medium cursor-pointer"
          >
            Retry
          </button>
        </div>
      </div>
    )
  }

  const kpis = [
    {
      label: 'Total Equipment',
      value: stats.total_equipment,
      sub: 'Indexed in Relate',
      icon: Cpu,
      accent: 'text-cyan-400 bg-cyan-500/15 border-cyan-500/30',
    },
    {
      label: 'Graph Relationships',
      value: stats.total_relationships,
      sub: 'Process connections',
      icon: GitBranch,
      accent: 'text-sky-400 bg-sky-500/15 border-sky-500/30',
    },
    {
      label: 'Active Maintenance Issues',
      value: stats.active_maintenance_issues,
      sub: `of ${stats.total_maintenance_records} total records`,
      icon: Wrench,
      accent:
        stats.active_maintenance_issues > 0
          ? 'text-rose-400 bg-rose-500/15 border-rose-500/30'
          : 'text-emerald-400 bg-emerald-500/15 border-emerald-500/30',
    },
    {
      label: 'Uploaded Documents',
      value: stats.uploaded_documents,
      sub: 'Verified source provenance',
      icon: FileText,
      accent: 'text-violet-400 bg-violet-500/15 border-violet-500/30',
    },
  ]

  const typeEntries = Object.entries(stats.equipment_by_type || {})
  const maxTypeCount = Math.max(1, ...typeEntries.map(([, c]) => c))

  return (
    <div className="p-6 lg:p-8 space-y-6 max-w-7xl mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Plant Intelligence Overview</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Live knowledge graph state persisted in Relate (`plantgraph.rl`)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            onClick={loadStats}
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs font-medium text-slate-200 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
          <button
            onClick={handleLoadDemo}
            disabled={seeding}
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-lg border border-cyan-500/40 bg-cyan-500/10 hover:bg-cyan-500/20 text-xs font-medium text-cyan-300 cursor-pointer"
          >
            <Database className="w-3.5 h-3.5" />
            <span>{seeding ? 'Loading Demo...' : 'Load Demo Dataset'}</span>
          </button>
          <button
            onClick={() =>
              onAskDemo(
                'Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.'
              )
            }
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold cursor-pointer"
          >
            <Bot className="w-4 h-4" />
            Run Demo Investigation
          </button>
        </div>
      </div>

      {stats.total_equipment === 0 && (
        <div className="rounded-xl border border-dashed border-slate-700 bg-[#111827] p-6 flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <h3 className="text-sm font-semibold text-slate-100">
              Your workspace is currently empty
            </h3>
            <p className="text-xs text-slate-400">
              Upload your own P&IDs, datasheets, and maintenance reports, or load the synthetic water-treatment plant dataset into your isolated workspace.
            </p>
          </div>
          <div className="flex items-center gap-2.5">
            <button
              onClick={() => onNavigate('ingestion')}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 text-xs font-semibold cursor-pointer"
            >
              <FileUp className="w-3.5 h-3.5" />
              Upload Documents
            </button>
            <button
              onClick={handleLoadDemo}
              disabled={seeding}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs font-medium text-slate-200 cursor-pointer"
            >
              <Database className="w-3.5 h-3.5 text-cyan-400" />
              Load Demo Dataset
            </button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {kpis.map((kpi) => {
          const Icon = kpi.icon
          return (
            <div
              key={kpi.label}
              className="rounded-xl bg-[#111827] border border-slate-800 p-5 flex items-start justify-between"
            >
              <div>
                <p className="text-xs font-medium text-slate-400">{kpi.label}</p>
                <p className="text-3xl font-semibold text-slate-100 mt-2 font-mono">{kpi.value}</p>
                <p className="text-xs text-slate-500 mt-1">{kpi.sub}</p>
              </div>
              <div className={`w-10 h-10 rounded-lg border flex items-center justify-center ${kpi.accent}`}>
                <Icon className="w-5 h-5" />
              </div>
            </div>
          )
        })}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-800 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Activity className="w-4 h-4 text-cyan-400" />
              <h3 className="text-sm font-semibold text-slate-100">Equipment Health Overview</h3>
            </div>
            <button
              onClick={() => onNavigate('graph')}
              className="inline-flex items-center gap-1 text-xs text-cyan-400 hover:text-cyan-300 cursor-pointer"
            >
              <span>Open Graph Explorer</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-[#0d1424] text-xs uppercase tracking-wider text-slate-400 border-b border-slate-800">
                <tr>
                  <th className="px-5 py-3">Tag</th>
                  <th className="px-5 py-3">Name</th>
                  <th className="px-5 py-3">Type</th>
                  <th className="px-5 py-3">Area</th>
                  <th className="px-5 py-3">Status</th>
                  <th className="px-5 py-3">Health</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {stats.equipment_health.map((eq) => (
                  <tr key={eq.id} className="hover:bg-slate-800/40">
                    <td className="px-5 py-3 font-mono font-semibold text-cyan-300">{eq.id}</td>
                    <td className="px-5 py-3 text-slate-200">{eq.name}</td>
                    <td className="px-5 py-3 text-slate-400">{eq.equipment_type}</td>
                    <td className="px-5 py-3 text-slate-400">{eq.location || '—'}</td>
                    <td className="px-5 py-3">
                      <StatusBadge status={eq.status} />
                    </td>
                    <td className="px-5 py-3">
                      {eq.open_maintenance_count > 0 ? (
                        <div className="flex items-center gap-2">
                          <SeverityBadge severity={eq.highest_severity} />
                          <span className="text-xs text-rose-300">
                            {eq.open_maintenance_count} open
                          </span>
                        </div>
                      ) : (
                        <span className="text-xs text-emerald-400">Healthy</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="space-y-6">
          <div className="rounded-xl bg-[#111827] border border-slate-800 p-5">
            <h3 className="text-sm font-semibold text-slate-100 mb-4">Equipment Distribution</h3>
            <div className="space-y-3">
              {typeEntries.map(([type, count]) => (
                <div key={type} className="space-y-1">
                  <div className="flex justify-between text-xs">
                    <span className="text-slate-300">{type}</span>
                    <span className="font-mono text-slate-400">{count}</span>
                  </div>
                  <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-blue-500"
                      style={{ width: `${Math.round((count / maxTypeCount) * 100)}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="rounded-xl bg-[#111827] border border-slate-800 p-5">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-sm font-semibold text-slate-100">Recent Ingestion Activity</h3>
              <button
                onClick={() => onNavigate('ingestion')}
                className="text-xs text-cyan-400 hover:text-cyan-300 cursor-pointer"
              >
                Upload
              </button>
            </div>
            {stats.recent_ingestion_activity.length === 0 ? (
              <p className="text-xs text-slate-500">No documents ingested yet.</p>
            ) : (
              <ul className="space-y-2.5">
                {stats.recent_ingestion_activity.map((doc) => (
                  <li
                    key={doc.id}
                    className="rounded-lg bg-[#0d1424] border border-slate-800/80 px-3 py-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-medium text-slate-200 truncate">
                        {doc.filename}
                      </span>
                      <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-slate-800 text-cyan-300">
                        {doc.document_type}
                      </span>
                    </div>
                    {doc.mentioned_equipment?.length > 0 && (
                      <div className="mt-1 text-[11px] text-slate-400 truncate">
                        Tags: {doc.mentioned_equipment.join(', ')}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
