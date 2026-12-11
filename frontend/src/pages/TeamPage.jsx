import React, { useCallback, useEffect, useState } from 'react'
import {
  ArrowRightLeft,
  Crown,
  LogOut,
  Plus,
  Shield,
  Trash2,
  UserPlus,
  Users,
  X,
} from 'lucide-react'
import {
  createTeamWorkspace,
  deleteTeamWorkspace,
  fetchWorkspaceMembers,
  fetchWorkspaces,
  inviteWorkspaceMember,
  leaveWorkspace,
  removeWorkspaceMember,
  switchWorkspace,
  transferWorkspaceOwnership,
  updateWorkspaceMemberRole,
} from '../services/api'

const ROLE_STYLES = {
  admin: 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300',
  reviewer: 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300',
  viewer: 'bg-slate-800 border-slate-700 text-slate-300',
}

export default function TeamPage({ user, onWorkspaceChanged }) {
  const [workspaces, setWorkspaces] = useState([])
  const [members, setMembers] = useState([])
  const [newTeamName, setNewTeamName] = useState('')
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState('reviewer')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [banner, setBanner] = useState(null)

  const isAdmin = user?.workspace_role === 'admin'

  const loadData = useCallback(async () => {
    try {
      const [wsList, memList] = await Promise.all([
        fetchWorkspaces(),
        user?.workspace_id ? fetchWorkspaceMembers(user.workspace_id) : Promise.resolve([]),
      ])
      setWorkspaces(wsList)
      setMembers(memList)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to load workspace membership details')
    }
  }, [user?.workspace_id])

  useEffect(() => {
    loadData()
  }, [loadData])

  const handleCreateTeam = async (e) => {
    e.preventDefault()
    if (!newTeamName.trim()) return
    setLoading(true)
    setError(null)
    try {
      const res = await createTeamWorkspace(newTeamName.trim())
      setNewTeamName('')
      setBanner(`Created and switched to team workspace "${res.user.workspace_name}".`)
      onWorkspaceChanged?.(res.user, workspaces)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to create team workspace')
    } finally {
      setLoading(false)
    }
  }

  const handleSwitchWorkspace = async (workspaceId) => {
    if (!workspaceId || workspaceId === user?.workspace_id) return
    setLoading(true)
    setError(null)
    try {
      const res = await switchWorkspace(workspaceId)
      setBanner(`Switched active workspace to "${res.user.workspace_name}" (role: ${res.user.workspace_role}).`)
      onWorkspaceChanged?.(res.user)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to switch workspace')
    } finally {
      setLoading(false)
    }
  }

  const handleInvite = async (e) => {
    e.preventDefault()
    if (!inviteEmail.trim() || !user?.workspace_id) return
    setLoading(true)
    setError(null)
    try {
      await inviteWorkspaceMember(user.workspace_id, inviteEmail.trim(), inviteRole)
      setInviteEmail('')
      setBanner(`Added member ${inviteEmail.trim()} as ${inviteRole}.`)
      await loadData()
    } catch (err) {
      setError(err.response?.data?.detail || 'Invitation failed (verify user is registered and you are Admin)')
    } finally {
      setLoading(false)
    }
  }

  const handleRoleChange = async (memberId, nextRole) => {
    setLoading(true)
    setError(null)
    try {
      await updateWorkspaceMemberRole(user.workspace_id, memberId, nextRole)
      setBanner(`Updated member role to ${nextRole}.`)
      await loadData()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to update member role')
    } finally {
      setLoading(false)
    }
  }

  const handleRemoveMember = async (memberId) => {
    setLoading(true)
    setError(null)
    try {
      await removeWorkspaceMember(user.workspace_id, memberId)
      setBanner('Removed member from workspace.')
      await loadData()
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to remove member')
    } finally {
      setLoading(false)
    }
  }

  const handleTransferOwnership = async (newOwnerId) => {
    setLoading(true)
    setError(null)
    try {
      await transferWorkspaceOwnership(user.workspace_id, newOwnerId)
      setBanner('Workspace ownership transferred.')
      await loadData()
    } catch (err) {
      setError(err.response?.data?.detail || 'Ownership transfer failed')
    } finally {
      setLoading(false)
    }
  }

  const handleLeaveTeam = async () => {
    setLoading(true)
    setError(null)
    try {
      await leaveWorkspace(user.workspace_id)
      const remaining = workspaces.find((w) => w.id !== user.workspace_id)
      if (remaining) {
        const res = await switchWorkspace(remaining.id)
        onWorkspaceChanged?.(res.user)
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Cannot leave workspace')
    } finally {
      setLoading(false)
    }
  }

  const handleDeleteWorkspace = async () => {
    setLoading(true)
    setError(null)
    try {
      await deleteTeamWorkspace(user.workspace_id)
      const fallback = workspaces.find((w) => w.id !== user.workspace_id)
      if (fallback) {
        const res = await switchWorkspace(fallback.id)
        onWorkspaceChanged?.(res.user)
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to delete team workspace')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Team Workspaces & RBAC Governance</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Switch between isolated personal and shared team workspaces, invite engineers, and enforce backend Viewer / Reviewer / Admin permissions.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`text-xs font-mono px-2.5 py-1 rounded border ${
              ROLE_STYLES[user?.workspace_role] || ROLE_STYLES.viewer
            }`}
          >
            Role: {user?.workspace_role?.toUpperCase()}
          </span>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {banner && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3.5 text-xs text-emerald-200 flex items-center justify-between">
          <span>{banner}</span>
          <button type="button" onClick={() => setBanner(null)} className="cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Workspace Selector + Create Team Workspace */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Users className="w-4 h-4 text-cyan-400" />
            <span>Your Authorized Workspaces ({workspaces.length})</span>
          </div>
          <div className="space-y-2 max-h-60 overflow-y-auto">
            {workspaces.map((ws) => {
              const active = ws.id === user?.workspace_id
              return (
                <div
                  key={ws.id}
                  className={`rounded-lg border p-3 flex items-center justify-between gap-2 ${
                    active
                      ? 'bg-cyan-500/10 border-cyan-500/40'
                      : 'bg-[#090e1a] border-slate-800'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 text-xs font-semibold text-slate-100">
                      <span className="truncate">{ws.name}</span>
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-400">
                        {ws.workspace_type}
                      </span>
                    </div>
                    <div className="text-[11px] font-mono text-slate-400 mt-0.5">
                      {ws.id} · {ws.member_count} member(s) · role: {ws.role}
                    </div>
                  </div>
                  {active ? (
                    <span className="text-[11px] font-mono text-cyan-300 px-2 py-1 rounded bg-cyan-500/15">
                      Active
                    </span>
                  ) : (
                    <button
                      type="button"
                      disabled={loading}
                      onClick={() => handleSwitchWorkspace(ws.id)}
                      className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-slate-200 cursor-pointer"
                    >
                      Switch
                    </button>
                  )}
                </div>
              )
            })}
          </div>
        </div>

        <div className="rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Plus className="w-4 h-4 text-cyan-400" />
            <span>Create Shared Team Workspace</span>
          </div>
          <form onSubmit={handleCreateTeam} className="flex gap-2">
            <input
              type="text"
              value={newTeamName}
              onChange={(e) => setNewTeamName(e.target.value)}
              placeholder="e.g., Unit-4 Operations & Reliability Team"
              required
              minLength={2}
              className="flex-1 rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:outline-none focus:border-cyan-500"
            />
            <button
              type="submit"
              disabled={loading || !newTeamName.trim()}
              className="px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-40 text-xs font-semibold text-white cursor-pointer"
            >
              Create Team
            </button>
          </form>

          <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-[11px] text-slate-400 space-y-1">
            <div className="font-semibold text-slate-200 flex items-center gap-1.5">
              <Shield className="w-3.5 h-3.5 text-cyan-400" />
              <span>RBAC Permission Matrix (Enforced by Backend)</span>
            </div>
            <div>• <strong>Viewer:</strong> View Relate graphs, documents, alerts, and ask read-only AI Assistant questions.</div>
            <div>• <strong>Reviewer:</strong> Viewer + upload/ingest documents, review P&amp;IDs, approve batches, acknowledge alerts.</div>
            <div>• <strong>Admin:</strong> Reviewer + manage team members/roles, telemetry rules, delete/archive records, audit logs.</div>
          </div>
        </div>
      </div>

      {/* Invite & Members Table */}
      <div className="rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">
              Members of {user?.workspace_name}
            </h3>
            <p className="text-xs text-slate-400">
              Membership and role changes apply immediately across API requests, LangGraph tools, and batch workers.
            </p>
          </div>
          <div className="flex items-center gap-2">
            {!user?.is_workspace_owner && user?.workspace_type === 'team' && (
              <button
                type="button"
                onClick={handleLeaveTeam}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 text-xs text-amber-200 cursor-pointer"
              >
                <LogOut className="w-3.5 h-3.5" />
                <span>Leave Team</span>
              </button>
            )}
            {user?.is_workspace_owner && user?.workspace_type === 'team' && (
              <button
                type="button"
                onClick={handleDeleteWorkspace}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 text-xs text-rose-200 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>Delete Team Workspace</span>
              </button>
            )}
          </div>
        </div>

        {isAdmin ? (
          <form onSubmit={handleInvite} className="flex flex-wrap gap-2">
            <input
              type="email"
              required
              value={inviteEmail}
              onChange={(e) => setInviteEmail(e.target.value)}
              placeholder="Invite registered user by email..."
              className="flex-1 min-w-[220px] rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-100 focus:outline-none focus:border-cyan-500"
            />
            <select
              value={inviteRole}
              onChange={(e) => setInviteRole(e.target.value)}
              className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-2 text-xs text-slate-200"
            >
              <option value="viewer">Viewer</option>
              <option value="reviewer">Reviewer</option>
              <option value="admin">Admin</option>
            </select>
            <button
              type="submit"
              disabled={loading || !inviteEmail.trim()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white cursor-pointer"
            >
              <UserPlus className="w-3.5 h-3.5" />
              <span>Add Member</span>
            </button>
          </form>
        ) : (
          <div className="rounded-lg bg-amber-500/10 border border-amber-500/30 p-3 text-xs text-amber-200">
            You have <strong>{user?.workspace_role}</strong> permissions in this workspace. Only an <strong>Admin</strong> can invite members, change roles, or remove users.
          </div>
        )}

        <div className="overflow-x-auto border border-slate-800 rounded-lg">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#0d1424] text-[11px] uppercase tracking-wider text-slate-400 border-b border-slate-800">
              <tr>
                <th className="p-3">Engineer</th>
                <th className="p-3">Email</th>
                <th className="p-3">Role</th>
                <th className="p-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {members.map((m) => (
                <tr key={m.user_id} className="hover:bg-slate-800/30">
                  <td className="p-3 font-medium text-slate-100 flex items-center gap-1.5">
                    <span>{m.full_name}</span>
                    {m.is_owner && (
                      <span className="inline-flex items-center gap-1 text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-300">
                        <Crown className="w-2.5 h-2.5" />
                        Owner
                      </span>
                    )}
                  </td>
                  <td className="p-3 font-mono text-slate-300">{m.email}</td>
                  <td className="p-3">
                    {isAdmin && !m.is_owner ? (
                      <select
                        value={m.role}
                        onChange={(e) => handleRoleChange(m.user_id, e.target.value)}
                        className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1 text-xs text-slate-200"
                      >
                        <option value="viewer">viewer</option>
                        <option value="reviewer">reviewer</option>
                        <option value="admin">admin</option>
                      </select>
                    ) : (
                      <span className={`text-[10px] font-mono px-2 py-0.5 rounded border ${ROLE_STYLES[m.role] || ROLE_STYLES.viewer}`}>
                        {m.role}
                      </span>
                    )}
                  </td>
                  <td className="p-3 text-right space-x-2">
                    {isAdmin && user?.is_workspace_owner && !m.is_owner && (
                      <button
                        type="button"
                        onClick={() => handleTransferOwnership(m.user_id)}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-700 hover:border-amber-500/40 text-slate-300 cursor-pointer"
                      >
                        <ArrowRightLeft className="w-3 h-3" />
                        <span>Make Owner</span>
                      </button>
                    )}
                    {isAdmin && !m.is_owner && (
                      <button
                        type="button"
                        onClick={() => handleRemoveMember(m.user_id)}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded border border-rose-500/40 text-rose-300 hover:bg-rose-500/15 cursor-pointer"
                      >
                        <Trash2 className="w-3 h-3" />
                        <span>Remove</span>
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
