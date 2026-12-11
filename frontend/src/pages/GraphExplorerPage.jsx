import React, { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Box,
  Expand,
  FileText,
  Filter,
  GitBranch,
  History,
  Network,
  RefreshCw,
  Search,
  X,
} from 'lucide-react'
import { fetchEquipmentConnections, fetchEquipmentDetail, fetchGraph } from '../services/api'
import GraphCanvas from '../components/GraphCanvas'
import GraphCanvas3D from '../components/GraphCanvas3D'
import { SeverityBadge, StatusBadge } from '../components/StatusBadge'

const TYPE_FILTERS = [
  'All',
  'Tank',
  'Pump',
  'Filter',
  'Valve',
  'Instrument',
  'ProcessUnit',
  'MaintenanceRecord',
  'InspectionRecord',
  'HazopHazard',
  'SafetySafeguard',
  'SafetyNote',
  'Document',
]

export default function GraphExplorerPage({
  highlightedNodeIds = [],
  highlightedEdgeIds = [],
  onClearHighlights,
}) {
  const [graphData, setGraphData] = useState(null)
  const [viewMode, setViewMode] = useState('2d') // '2d' | '3d'
  const [nodeLimit, setNodeLimit] = useState(180)
  const [focusId, setFocusId] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [searchTerm, setSearchTerm] = useState('')
  const [typeFilter, setTypeFilter] = useState('All')
  const [includeDocs, setIncludeDocs] = useState(true)
  const [includeMaint, setIncludeMaint] = useState(true)
  const [includeSafety, setIncludeSafety] = useState(true)
  const [highlightIssues, setHighlightIssues] = useState(true)
  const [selectedNode, setSelectedNode] = useState(null)
  const [selectedNodeDetail, setSelectedNodeDetail] = useState(null)
  const [selectedEdge, setSelectedEdge] = useState(null)
  const [expandedConnections, setExpandedConnections] = useState(null)

  const handleExpandConnections = async (eqId) => {
    try {
      const conn = await fetchEquipmentConnections(eqId, 1)
      setExpandedConnections(conn)
      if (conn?.connections?.length) {
        const ids = Array.from(
          new Set([
            eqId,
            ...conn.connections.map((c) => c.target_id || c.connected_id).filter(Boolean),
          ])
        )
        setSearchTerm('')
        setTypeFilter('All')
        setExpandedConnections({ ...conn, neighborIds: ids })
      }
    } catch {
      setExpandedConnections(null)
    }
  }

  const loadGraph = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await fetchGraph({
        include_documents: includeDocs,
        include_maintenance: includeMaint,
        include_safety: includeSafety,
        limit: nodeLimit,
        focus_id: focusId || undefined,
        depth: 2,
      })
      setGraphData(data)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load Relate graph')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadGraph()
  }, [includeDocs, includeMaint, includeSafety, nodeLimit, focusId])

  const handleSelectNode = async (node) => {
    setSelectedEdge(null)
    setSelectedNode(node)
    setSelectedNodeDetail(null)
    if (node?.node_category === 'Equipment') {
      try {
        const detail = await fetchEquipmentDetail(node.id)
        setSelectedNodeDetail(detail)
      } catch {
        setSelectedNodeDetail(null)
      }
    }
  }

  const handleSelectEdge = (edge) => {
    setSelectedNode(null)
    setSelectedNodeDetail(null)
    setSelectedEdge(edge)
  }

  const filteredGraph = useMemo(() => {
    if (!graphData) return { nodes: [], edges: [] }
    const q = searchTerm.trim().toLowerCase()

    const matchingNodes = graphData.nodes.filter((n) => {
      const typeMatch =
        typeFilter === 'All' ||
        n.equipment_type === typeFilter ||
        n.node_category === typeFilter
      const searchMatch =
        !q ||
        n.id.toLowerCase().includes(q) ||
        n.label.toLowerCase().includes(q) ||
        JSON.stringify(n.properties || {}).toLowerCase().includes(q)
      return typeMatch && searchMatch
    })

    const visibleIds = new Set(matchingNodes.map((n) => n.id))
    const visibleEdges = graphData.edges.filter(
      (e) => visibleIds.has(e.source) && visibleIds.has(e.target)
    )
    return { nodes: matchingNodes, edges: visibleEdges }
  }, [graphData, searchTerm, typeFilter])

  return (
    <div className="p-6 lg:p-8 max-w-7xl mx-auto space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">Interactive Relate Graph Explorer</h2>
          <p className="text-sm text-slate-400 mt-0.5">
            Explore live equipment topology, maintenance records, and document provenance from Relate.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* Synchronized 2D / 3D View Toggle */}
          <div className="inline-flex rounded-lg bg-[#090e1a] border border-slate-700 p-0.5">
            <button
              type="button"
              onClick={() => setViewMode('2d')}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium cursor-pointer transition-colors ${
                viewMode === '2d'
                  ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/40'
                  : 'text-slate-400 hover:text-slate-200 border border-transparent'
              }`}
            >
              <Network className="w-3.5 h-3.5" />
              <span>2D View</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode('3d')}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium cursor-pointer transition-colors ${
                viewMode === '3d'
                  ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/40'
                  : 'text-slate-400 hover:text-slate-200 border border-transparent'
              }`}
            >
              <Box className="w-3.5 h-3.5" />
              <span>3D View</span>
            </button>
          </div>

          {focusId && (
            <button
              type="button"
              onClick={() => setFocusId(null)}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-amber-500/15 border border-amber-500/40 text-xs font-medium text-amber-300 cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
              Exit Neighborhood ({focusId})
            </button>
          )}

          {(highlightedNodeIds.length > 0 || highlightedEdgeIds.length > 0) && (
            <button
              onClick={onClearHighlights}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-cyan-500/15 border border-cyan-500/40 text-xs font-medium text-cyan-300 cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
              Clear AI Path Highlight
            </button>
          )}
          <button
            onClick={loadGraph}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs font-medium text-slate-200 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Reload Graph
          </button>
        </div>
      </div>

      <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2.5" />
          <input
            type="text"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            placeholder="Search by tag, name, or property..."
            className="w-full rounded-lg bg-[#090e1a] border border-slate-700 pl-9 pr-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:outline-none focus:border-cyan-400"
          />
        </div>

        <div className="flex items-center gap-1.5 flex-wrap">
          <Filter className="w-3.5 h-3.5 text-slate-400 mr-1" />
          {TYPE_FILTERS.map((t) => (
            <button
              key={t}
              onClick={() => setTypeFilter(t)}
              className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border cursor-pointer ${
                typeFilter === t
                  ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40'
                  : 'bg-[#090e1a] text-slate-400 border-slate-800 hover:text-slate-200'
              }`}
            >
              {t}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-4 text-xs text-slate-300 ml-auto">
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={includeMaint}
              onChange={(e) => setIncludeMaint(e.target.checked)}
              className="accent-cyan-400"
            />
            Maintenance
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={includeSafety}
              onChange={(e) => setIncludeSafety(e.target.checked)}
              className="accent-orange-400"
            />
            Safety
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={includeDocs}
              onChange={(e) => setIncludeDocs(e.target.checked)}
              className="accent-cyan-400"
            />
            Documents
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={highlightIssues}
              onChange={(e) => setHighlightIssues(e.target.checked)}
              className="accent-rose-400"
            />
            Active Issues
          </label>
          <label className="flex items-center gap-1.5 text-slate-400">
            <span>Cap:</span>
            <select
              value={nodeLimit}
              onChange={(e) => setNodeLimit(Number(e.target.value))}
              className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1 text-xs text-slate-200"
            >
              <option value={80}>80 nodes</option>
              <option value={180}>180 nodes</option>
              <option value={400}>400 nodes</option>
            </select>
          </label>
        </div>
      </div>

      {graphData?.metadata?.truncated && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200 flex flex-wrap items-center justify-between gap-2">
          <span>
            Large graph safeguard active: displaying {graphData.metadata.node_count} of{' '}
            {graphData.metadata.total_nodes} workspace nodes. Increase the node cap, filter by type, or click a node and choose &quot;Focus Neighborhood&quot;.
          </span>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className={selectedNode || selectedEdge ? 'lg:col-span-8' : 'lg:col-span-12'}>
          {loading ? (
            <div className="h-[600px] rounded-xl border border-slate-800 bg-[#070b14] flex items-center justify-center text-slate-400 text-sm">
              Loading graph from Relate...
            </div>
          ) : viewMode === '3d' ? (
            <GraphCanvas3D
              graphData={filteredGraph}
              highlightedNodeIds={highlightedNodeIds}
              highlightedEdgeIds={highlightedEdgeIds}
              highlightActiveIssues={highlightIssues}
              selectedNodeId={selectedNode?.id}
              selectedEdgeId={selectedEdge?.id}
              onSelectNode={handleSelectNode}
              onSelectEdge={handleSelectEdge}
              heightClass="h-[600px]"
            />
          ) : (
            <GraphCanvas
              graphData={filteredGraph}
              highlightedNodeIds={highlightedNodeIds}
              highlightedEdgeIds={highlightedEdgeIds}
              highlightActiveIssues={highlightIssues}
              selectedNodeId={selectedNode?.id}
              selectedEdgeId={selectedEdge?.id}
              onSelectNode={handleSelectNode}
              onSelectEdge={handleSelectEdge}
              heightClass="h-[600px]"
            />
          )}
        </div>

        {(selectedNode || selectedEdge) && (
          <div className="lg:col-span-4 rounded-xl bg-[#111827] border border-slate-800 p-5 space-y-4 max-h-[600px] overflow-y-auto">
            {selectedNode && (
              <>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="text-[10px] uppercase tracking-wider text-cyan-400 font-semibold">
                      {selectedNode.node_category}
                    </span>
                    <h3 className="text-base font-semibold text-slate-100 font-mono">
                      {selectedNode.id}
                    </h3>
                    <p className="text-xs text-slate-400">
                      {selectedNode.properties?.name || selectedNode.label}
                    </p>
                  </div>
                  <button
                    onClick={() => setSelectedNode(null)}
                    className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {selectedNode.labels?.map((lbl) => (
                    <span
                      key={lbl}
                      className="text-[10px] font-mono px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700"
                    >
                      :{lbl}
                    </span>
                  ))}
                  {selectedNode.node_category === 'Equipment' && (
                    <div className="ml-auto flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleExpandConnections(selectedNode.id)}
                        className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/40 text-cyan-300 hover:bg-cyan-500/25 cursor-pointer"
                      >
                        <Expand className="w-3 h-3" />
                        <span>Expand Connected</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setFocusId(selectedNode.id)}
                        className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-200 hover:border-cyan-500/50 cursor-pointer"
                      >
                        <GitBranch className="w-3 h-3" />
                        <span>2-Hop Subgraph</span>
                      </button>
                    </div>
                  )}
                </div>

                {expandedConnections?.connections?.length > 0 && expandedConnections?.equipment_id === selectedNode.id && (
                  <div className="rounded-lg bg-cyan-500/5 border border-cyan-500/25 p-3 space-y-1.5 text-xs">
                    <div className="font-semibold text-cyan-300 text-[11px] uppercase tracking-wider">
                      1-Hop Relate Connections ({expandedConnections.connections.length})
                    </div>
                    {expandedConnections.connections.map((c, idx) => (
                      <div key={idx} className="font-mono text-[11px] text-slate-300">
                        {c.source} -[{c.type}]→ {c.target}
                      </div>
                    ))}
                  </div>
                )}

                <div className="space-y-2 text-xs">
                  <h4 className="font-semibold text-slate-300 uppercase tracking-wider text-[11px]">
                    Node Properties
                  </h4>
                  <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-1.5">
                    {Object.entries(selectedNode.properties || {}).map(([k, v]) => {
                      if (k === 'specifications' && typeof v === 'object' && v !== null) {
                        return Object.entries(v).map(([sk, sv]) => (
                          <div key={sk} className="flex justify-between gap-2">
                            <span className="text-slate-400">{sk}</span>
                            <span className="font-mono text-slate-200 text-right">{String(sv)}</span>
                          </div>
                        ))
                      }
                      if (v === '' || v === null || v === undefined) return null
                      return (
                        <div key={k} className="flex justify-between gap-2">
                          <span className="text-slate-400">{k}</span>
                          <span className="font-mono text-slate-200 text-right break-all">
                            {String(v)}
                          </span>
                        </div>
                      )
                    })}
                  </div>
                </div>

                {selectedNodeDetail?.maintenance_records?.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="font-semibold text-slate-300 uppercase tracking-wider text-[11px] flex items-center gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5 text-amber-400" />
                      Maintenance Records ({selectedNodeDetail.maintenance_records.length})
                    </h4>
                    {selectedNodeDetail.maintenance_records.map((m) => (
                      <div
                        key={m.id}
                        className="rounded-lg bg-[#0d1424] border border-slate-800 p-3 space-y-1.5 text-xs"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-mono font-semibold text-slate-200">{m.id}</span>
                          <div className="flex items-center gap-1.5">
                            <SeverityBadge severity={m.severity} />
                            <StatusBadge status={m.status} />
                          </div>
                        </div>
                        <p className="text-slate-300">{m.issue}</p>
                        {m.recommended_action && (
                          <p className="text-[11px] text-slate-400">
                            Action: {m.recommended_action}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {selectedNodeDetail?.spec_history?.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="font-semibold text-slate-300 uppercase tracking-wider text-[11px] flex items-center gap-1.5">
                      <History className="w-3.5 h-3.5 text-sky-400" />
                      Specification Version History ({selectedNodeDetail.spec_history.length})
                    </h4>
                    <div className="space-y-1.5">
                      {selectedNodeDetail.spec_history.map((sp) => (
                        <div
                          key={sp.id}
                          className="rounded-lg bg-[#0d1424] border border-slate-800 px-3 py-2 text-xs space-y-0.5"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono text-slate-200">{sp.spec_key}: {sp.value}</span>
                            <span
                              className={`text-[10px] font-mono px-1.5 py-0.5 rounded ${
                                sp.status === 'active'
                                  ? 'bg-emerald-500/20 text-emerald-300'
                                  : 'bg-slate-800 text-slate-400'
                              }`}
                            >
                              v{sp.version} · {sp.status}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500 font-mono">
                            {sp.source_document}{sp.page ? ` (p.${sp.page})` : ''}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {selectedNodeDetail?.documents?.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="font-semibold text-slate-300 uppercase tracking-wider text-[11px] flex items-center gap-1.5">
                      <FileText className="w-3.5 h-3.5 text-violet-400" />
                      Linked Documents ({selectedNodeDetail.documents.length})
                    </h4>
                    <div className="space-y-1.5">
                      {selectedNodeDetail.documents.map((d) => (
                        <div
                          key={d.id}
                          className="rounded-lg bg-[#0d1424] border border-slate-800 px-3 py-2 text-xs text-slate-200"
                        >
                          <div className="font-medium">{d.filename}</div>
                          <div className="text-[11px] text-slate-500">{d.document_type}</div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}

            {selectedEdge && (
              <>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="text-[10px] uppercase tracking-wider text-cyan-400 font-semibold flex items-center gap-1">
                      <GitBranch className="w-3 h-3" />
                      Relationship
                    </span>
                    <h3 className="text-base font-semibold text-slate-100 font-mono mt-0.5">
                      {selectedEdge.type}
                    </h3>
                    <p className="text-xs text-slate-400 font-mono">
                      {selectedEdge.source} → {selectedEdge.target}
                    </p>
                  </div>
                  <button
                    onClick={() => setSelectedEdge(null)}
                    className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-2 text-xs">
                  {Object.entries(selectedEdge.properties || {}).map(([k, v]) => {
                    if (v === '' || v === null || v === undefined) return null
                    return (
                      <div key={k} className="flex justify-between gap-2">
                        <span className="text-slate-400">{k}</span>
                        <span className="font-mono text-slate-200 text-right break-all">
                          {String(v)}
                        </span>
                      </div>
                    )
                  })}
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
