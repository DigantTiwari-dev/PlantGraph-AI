import React, { useEffect, useState } from 'react'
import { FileText, RefreshCw, Wrench } from 'lucide-react'
import { fetchMaintenance } from '../services/api'
import { SeverityBadge, StatusBadge } from '../components/StatusBadge'

export default function MaintenancePage({ onInspectEquipment }) {
  const [records, setRecords] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [statusFilter, setStatusFilter] = useState('')
  const [severityFilter, setSeverityFilter] = useState('')

  const loadRecords = async () => {
    setLoading(true)
    setError(null)
    try {
      const params = {}
      if (statusFilter) params.status = statusFilter
      if (severityFilter) params.severity = severityFilter
      const data = await fetchMaintenance(params)
      setRecords(data)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load maintenance records')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadRecords()
  }, [statusFilter, severityFilter])

  return (
    <div className="p-6 lg:p-8 max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Maintenance & Reliability Records</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Active and historical equipment issues linked in Relate with document page provenance.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-lg bg-[#111827] border border-slate-700 px-3 py-2 text-xs text-slate-200 focus:outline-none focus:border-cyan-400"
          >
            <option value="">All Statuses</option>
            <option value="Open">Open</option>
            <option value="Closed">Closed</option>
          </select>

          <select
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            className="rounded-lg bg-[#111827] border border-slate-700 px-3 py-2 text-xs text-slate-200 focus:outline-none focus:border-cyan-400"
          >
            <option value="">All Severities</option>
            <option value="High">High</option>
            <option value="Medium">Medium</option>
            <option value="Low">Low</option>
          </select>

          <button
            onClick={loadRecords}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs font-medium text-slate-200 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
        {loading ? (
          <div className="p-8 text-sm text-slate-400">Loading maintenance records from Relate...</div>
        ) : records.length === 0 ? (
          <div className="p-8 text-center text-sm text-slate-400">
            No maintenance records match the selected filters.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-[#0d1424] text-xs uppercase tracking-wider text-slate-400 border-b border-slate-800">
                <tr>
                  <th className="px-5 py-3">Record</th>
                  <th className="px-5 py-3">Equipment</th>
                  <th className="px-5 py-3">Issue & Recommended Action</th>
                  <th className="px-5 py-3">Severity</th>
                  <th className="px-5 py-3">Status</th>
                  <th className="px-5 py-3">Reported</th>
                  <th className="px-5 py-3">Evidence</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {records.map((rec) => (
                  <tr key={rec.id} className="hover:bg-slate-800/40 align-top">
                    <td className="px-5 py-4 font-mono font-semibold text-slate-200 whitespace-nowrap">
                      <div className="flex items-center gap-2">
                        <Wrench className="w-3.5 h-3.5 text-cyan-400" />
                        {rec.id}
                      </div>
                    </td>
                    <td className="px-5 py-4 whitespace-nowrap">
                      <button
                        onClick={() => onInspectEquipment?.(rec.equipment_id)}
                        className="text-left group cursor-pointer"
                      >
                        <div className="font-mono font-semibold text-cyan-300 group-hover:underline">
                          {rec.equipment_id}
                        </div>
                        <div className="text-xs text-slate-400">
                          {rec.equipment_name || rec.equipment_type}
                        </div>
                      </button>
                    </td>
                    <td className="px-5 py-4 max-w-md">
                      <div className="text-slate-200 font-medium">{rec.issue}</div>
                      {rec.recommended_action && (
                        <div className="text-xs text-slate-400 mt-1">
                          Action: {rec.recommended_action}
                        </div>
                      )}
                    </td>
                    <td className="px-5 py-4 whitespace-nowrap">
                      <SeverityBadge severity={rec.severity} />
                    </td>
                    <td className="px-5 py-4 whitespace-nowrap">
                      <StatusBadge status={rec.status} />
                    </td>
                    <td className="px-5 py-4 font-mono text-xs text-slate-400 whitespace-nowrap">
                      {rec.reported_date}
                    </td>
                    <td className="px-5 py-4 text-xs text-slate-400 whitespace-nowrap">
                      {rec.source_document ? (
                        <div className="flex items-center gap-1.5 font-mono">
                          <FileText className="w-3.5 h-3.5 text-violet-400" />
                          <span>
                            {rec.source_document}
                            {rec.page ? ` (p.${rec.page})` : ''}
                          </span>
                        </div>
                      ) : (
                        '—'
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
