import React from 'react'
import {
  Activity,
  Award,
  Bot,
  Database,
  FileUp,
  FolderCog,
  Layers,
  LayoutDashboard,
  LogOut,
  Network,
  Radio,
  ShieldCheck,
  Users,
  Wrench,
} from 'lucide-react'

const NAV_ITEMS = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'assistant', label: 'AI Assistant', icon: Bot },
  { id: 'graph', label: 'Graph Explorer', icon: Network },
  { id: 'knowledge', label: 'Knowledge Health', icon: ShieldCheck },
  { id: 'ingestion', label: 'Document Ingestion', icon: FileUp },
  { id: 'batches', label: 'Batch Review', icon: Layers },
  { id: 'telemetry', label: 'Telemetry', icon: Radio },
  { id: 'maintenance', label: 'Maintenance', icon: Wrench },
  { id: 'records', label: 'Data & Records', icon: FolderCog },
  { id: 'team', label: 'Team & RBAC', icon: Users },
  { id: 'judge', label: 'Judge Mode', icon: Award },
]

export default function Sidebar({
  activePage,
  onNavigate,
  health,
  user,
  workspaces = [],
  onSwitchWorkspace,
  onLogout,
}) {
  const isConnected = health?.status === 'connected'

  return (
    <aside className="w-64 shrink-0 bg-[#0d1424] border-r border-slate-800/90 flex flex-col">
      <div className="px-5 py-5 border-b border-slate-800/90">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-lg bg-cyan-500/15 border border-cyan-500/40 flex items-center justify-center text-cyan-400">
            <Network className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-sm font-semibold tracking-wide text-slate-100">
              PlantGraph AI
            </h1>
            <p className="text-[11px] text-slate-400">Industrial Graph Intelligence</p>
          </div>
        </div>
      </div>

      <nav className="flex-1 p-3 space-y-1">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon
          const active = activePage === item.id
          return (
            <button
              key={item.id}
              onClick={() => onNavigate(item.id)}
              className={`w-full flex items-center gap-3 px-3.5 py-2.5 rounded-lg text-sm font-medium transition-colors cursor-pointer ${
                active
                  ? 'bg-cyan-500/15 text-cyan-300 border border-cyan-500/30'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent'
              }`}
            >
              <Icon className={`w-4 h-4 ${active ? 'text-cyan-400' : 'text-slate-400'}`} />
              <span>{item.label}</span>
            </button>
          )
        })}
      </nav>

      <div className="p-4 border-t border-slate-800/90 space-y-3">
        {user && (
          <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-2">
            <div className="min-w-0 space-y-1">
              <div className="flex items-center justify-between gap-1">
                <div className="text-xs font-semibold text-slate-200 truncate">{user.full_name}</div>
                <span className="text-[9px] font-mono uppercase px-1.5 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/40 text-cyan-300">
                  {user.workspace_role || 'admin'}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 truncate">{user.email}</div>
              {workspaces.length > 1 ? (
                <select
                  value={user.workspace_id}
                  onChange={(e) => onSwitchWorkspace?.(e.target.value)}
                  className="mt-1 w-full rounded bg-[#111827] border border-cyan-500/30 px-2 py-1 text-[10px] font-mono text-cyan-300"
                >
                  {workspaces.map((ws) => (
                    <option key={ws.id} value={ws.id}>
                      {ws.name} ({ws.role})
                    </option>
                  ))}
                </select>
              ) : (
                <div className="mt-1 inline-block text-[10px] font-mono px-1.5 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-300 truncate max-w-full">
                  {user.workspace_name}
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={onLogout}
              className="w-full flex items-center justify-center gap-1.5 py-1.5 rounded-md border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>Logout</span>
            </button>
          </div>
        )}

        <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-medium text-slate-300">
              <Database className="w-3.5 h-3.5 text-cyan-400" />
              <span>Relate Graph DB</span>
            </div>
            <span
              className={`inline-flex items-center gap-1 text-[11px] font-medium ${
                isConnected ? 'text-emerald-400' : 'text-rose-400'
              }`}
            >
              <Activity className="w-3 h-3" />
              {isConnected ? 'Live' : 'Offline'}
            </span>
          </div>
          {health ? (
            <div className="text-[11px] text-slate-400 space-y-0.5">
              <div className="flex justify-between">
                <span>Nodes</span>
                <span className="font-mono text-slate-200">{health.node_count}</span>
              </div>
              <div className="flex justify-between">
                <span>Relationships</span>
                <span className="font-mono text-slate-200">{health.relationship_count}</span>
              </div>
              <div className="truncate text-[10px] text-slate-500 pt-1" title={health.database}>
                plantgraph.rl
              </div>
            </div>
          ) : (
            <p className="text-[11px] text-slate-500">Connecting to Relate...</p>
          )}
        </div>
      </div>
    </aside>
  )
}
