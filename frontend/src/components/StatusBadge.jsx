import React from 'react'

export function SeverityBadge({ severity }) {
  const s = (severity || '').toLowerCase()
  const styles =
    s === 'high' || s === 'critical'
      ? 'bg-rose-500/15 text-rose-300 border-rose-500/40'
      : s === 'medium'
        ? 'bg-amber-500/15 text-amber-300 border-amber-500/40'
        : 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'

  return (
    <span className={`inline-flex items-center px-2 py-0.5 text-xs font-medium rounded border ${styles}`}>
      {severity || 'Low'}
    </span>
  )
}

export function StatusBadge({ status }) {
  const s = (status || '').toLowerCase()
  const styles =
    s === 'open' || s === 'rejected'
      ? 'bg-rose-500/15 text-rose-300 border-rose-500/40'
      : s === 'pending_review' || s === 'uncertain'
        ? 'bg-amber-500/15 text-amber-300 border-amber-500/40'
        : s === 'closed' || s === 'operational' || s === 'connected' || s === 'ingested' || s === 'approved'
          ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40'
          : 'bg-slate-700/60 text-slate-300 border-slate-600'

  return (
    <span className={`inline-flex items-center px-2 py-0.5 text-xs font-medium rounded border ${styles}`}>
      {status}
    </span>
  )
}
