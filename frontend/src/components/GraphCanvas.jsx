import React, { useMemo, useState } from 'react'
import ReactFlow, {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
} from 'reactflow'
import 'reactflow/dist/style.css'
import {
  Activity,
  AlertTriangle,
  ClipboardCheck,
  Cog,
  Cylinder,
  FileText,
  Filter,
  GitCommitHorizontal,
  Layers,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Wrench,
} from 'lucide-react'

const TYPE_ICONS = {
  Tank: Cylinder,
  Pump: Cog,
  Filter: Filter,
  Valve: SlidersHorizontal,
  Pipeline: GitCommitHorizontal,
  Instrument: Activity,
  ProcessUnit: Layers,
  MaintenanceRecord: Wrench,
  SafetyNote: ShieldAlert,
  HazopHazard: AlertTriangle,
  SafetySafeguard: ShieldCheck,
  InspectionRecord: ClipboardCheck,
  Document: FileText,
}

const TYPE_COLORS = {
  Tank: 'text-sky-400 bg-sky-500/15 border-sky-500/30',
  Pump: 'text-cyan-400 bg-cyan-500/15 border-cyan-500/30',
  Filter: 'text-indigo-400 bg-indigo-500/15 border-indigo-500/30',
  Valve: 'text-teal-400 bg-teal-500/15 border-teal-500/30',
  Pipeline: 'text-slate-300 bg-slate-700/50 border-slate-600',
  Instrument: 'text-emerald-300 bg-emerald-500/15 border-emerald-500/30',
  ProcessUnit: 'text-blue-300 bg-blue-500/15 border-blue-500/30',
  MaintenanceRecord: 'text-amber-300 bg-amber-500/15 border-amber-500/30',
  SafetyNote: 'text-orange-300 bg-orange-500/15 border-orange-500/30',
  HazopHazard: 'text-rose-300 bg-rose-500/15 border-rose-500/30',
  SafetySafeguard: 'text-emerald-300 bg-emerald-500/15 border-emerald-500/30',
  InspectionRecord: 'text-yellow-300 bg-yellow-500/15 border-yellow-500/30',
  Document: 'text-violet-300 bg-violet-500/15 border-violet-500/30',
}

function PlantNode({ data }) {
  const Icon = TYPE_ICONS[data.equipmentType] || Cog
  const badgeStyle = TYPE_COLORS[data.equipmentType] || TYPE_COLORS.Pump
  const isHighlighted = data.isHighlighted
  const isSelected = data.isSelected
  const hasActiveIssue = data.hasActiveIssue
  const isDimmed = data.isDimmed

  let borderClass = 'border-slate-700/90 hover:border-slate-500'
  if (isSelected) {
    borderClass = 'border-cyan-400 ring-2 ring-cyan-400/40'
  } else if (isHighlighted) {
    borderClass = 'border-cyan-400 ring-2 ring-cyan-500/30'
  } else if (hasActiveIssue) {
    borderClass =
      data.highestSeverity === 'High'
        ? 'border-rose-500/80 ring-2 ring-rose-500/25'
        : 'border-amber-500/80 ring-1 ring-amber-500/25'
  }

  return (
    <div
      className={`min-w-[205px] max-w-[235px] rounded-xl bg-[#111827] border ${borderClass} px-3.5 py-2.5 shadow-lg transition-opacity ${
        isDimmed ? 'opacity-35' : 'opacity-100'
      }`}
    >
      <Handle type="target" position={Position.Left} className="!bg-cyan-400 !w-2.5 !h-2.5 !border-slate-900" />
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <div className={`w-7 h-7 rounded-lg border flex items-center justify-center shrink-0 ${badgeStyle}`}>
            <Icon className="w-3.5 h-3.5" />
          </div>
          <div className="min-w-0">
            <div className="text-xs font-mono font-semibold text-slate-100 truncate">{data.id}</div>
            <div className="text-[10px] uppercase tracking-wider text-slate-400">
              {data.equipmentType}
            </div>
          </div>
        </div>
        {hasActiveIssue && (
          <span
            title={`Active ${data.highestSeverity || ''} maintenance issue`}
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium border ${
              data.highestSeverity === 'High'
                ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                : 'bg-amber-500/20 text-amber-300 border-amber-500/40'
            }`}
          >
            <AlertTriangle className="w-2.5 h-2.5" />
            {data.highestSeverity || 'Open'}
          </span>
        )}
      </div>
      <div className="mt-2 text-xs text-slate-300 font-medium leading-snug line-clamp-2">
        {data.displayTitle}
      </div>
      {data.subtext && (
        <div className="mt-1 text-[10px] text-slate-400 truncate">{data.subtext}</div>
      )}
      <Handle type="source" position={Position.Right} className="!bg-cyan-400 !w-2.5 !h-2.5 !border-slate-900" />
    </div>
  )
}

const nodeTypes = { plantNode: PlantNode }

function computeLayout(rawNodes, rawEdges) {
  const equipmentNodes = rawNodes.filter((n) => n.node_category === 'Equipment')
  const maintNodes = rawNodes.filter((n) => n.node_category === 'MaintenanceRecord')
  const safetyNodes = rawNodes.filter((n) => n.node_category === 'SafetyNote')
  const docNodes = rawNodes.filter((n) => n.node_category === 'Document')
  const otherNodes = rawNodes.filter(
    (n) => !['Equipment', 'MaintenanceRecord', 'SafetyNote', 'Document'].includes(n.node_category)
  )

  const rankByType = {
    Tank: 0,
    Pump: 1,
    Filter: 2,
    Valve: 3,
    Compressor: 1,
    HeatExchanger: 2,
    Pipeline: 2,
    Equipment: 2,
  }

  // Group equipment by topological/type column
  const columns = new Map()
  equipmentNodes.forEach((n) => {
    const col = rankByType[n.equipment_type] ?? 2
    if (!columns.has(col)) columns.set(col, [])
    columns.get(col).push(n)
  })

  const positions = {}
  const X_GAP = 290
  const Y_GAP = 140

  Array.from(columns.keys())
    .sort((a, b) => a - b)
    .forEach((col) => {
      const colNodes = columns.get(col)
      colNodes.sort((a, b) => a.id.localeCompare(b.id))
      colNodes.forEach((n, idx) => {
        positions[n.id] = { x: col * X_GAP, y: idx * Y_GAP }
      })
    })

  // Place MaintenanceRecord nodes right below their linked equipment
  const maintEdgeByTarget = {}
  rawEdges.forEach((e) => {
    if (e.type === 'HAS_MAINTENANCE_RECORD') {
      maintEdgeByTarget[e.target] = e.source
    }
  })

  maintNodes.forEach((m, idx) => {
    const eqPos = positions[maintEdgeByTarget[m.id]]
    if (eqPos) {
      positions[m.id] = { x: eqPos.x + 25, y: eqPos.y + 390 }
    } else {
      positions[m.id] = { x: idx * 250, y: 420 }
    }
  })

  // Place SafetyNote nodes neatly above/to the side
  safetyNodes.forEach((s, idx) => {
    positions[s.id] = { x: idx * 255, y: -165 }
  })

  // Place Document nodes in a neat bottom row
  docNodes.forEach((d, idx) => {
    positions[d.id] = { x: idx * 255, y: 560 }
  })

  otherNodes.forEach((o, idx) => {
    positions[o.id] = { x: idx * 250, y: -150 }
  })

  return positions
}

export default function GraphCanvas({
  graphData,
  highlightedNodeIds = [],
  highlightedEdgeIds = [],
  highlightActiveIssues = false,
  selectedNodeId = null,
  selectedEdgeId = null,
  onSelectNode,
  onSelectEdge,
  heightClass = 'h-[620px]',
}) {
  const hasHighlightFilter = highlightedNodeIds.length > 0 || highlightedEdgeIds.length > 0
  const [rfInstance, setRfInstance] = useState(null)
  const [layoutOffset, setLayoutOffset] = useState(0)

  const { nodes, edges } = useMemo(() => {
    const rawNodes = graphData?.nodes || []
    const rawEdges = graphData?.edges || []
    const positions = computeLayout(rawNodes, rawEdges)
    const hlNodeSet = new Set(highlightedNodeIds)
    const hlEdgeSet = new Set(highlightedEdgeIds)

    const flowNodes = rawNodes.map((n) => {
      const isEq = n.node_category === 'Equipment'
      const isDoc = n.node_category === 'Document'
      const isMaint = n.node_category === 'MaintenanceRecord'
      const isSafety = n.node_category === 'SafetyNote'

      let displayTitle = n.properties?.name || n.label
      let subtext = n.properties?.location || ''
      if (isMaint) {
        displayTitle = n.properties?.issue || n.label
        subtext = `${n.properties?.equipment_id || ''} · ${n.properties?.status || ''}`
      } else if (isSafety) {
        displayTitle = n.properties?.requirement || n.label
        subtext = `${n.properties?.equipment_id || 'Plant'} · ${n.properties?.severity || ''}`
      } else if (isDoc) {
        displayTitle = n.properties?.filename || n.id
        subtext = n.properties?.document_type || 'document'
      }

      const isHl = hlNodeSet.has(n.id)
      const isIssueHl = highlightActiveIssues && n.has_active_issue

      return {
        id: n.id,
        type: 'plantNode',
        position: positions[n.id]
          ? { x: positions[n.id].x + layoutOffset, y: positions[n.id].y }
          : { x: 0, y: 0 },
        data: {
          id: n.id,
          equipmentType: isEq ? n.equipment_type : n.node_category,
          displayTitle,
          subtext,
          hasActiveIssue: n.has_active_issue,
          highestSeverity: n.highest_severity,
          isHighlighted: isHl || isIssueHl,
          isSelected: selectedNodeId === n.id,
          isDimmed: hasHighlightFilter && !isHl,
          raw: n,
        },
      }
    })

    const flowEdges = rawEdges.map((e) => {
      const isHl = hlEdgeSet.has(e.id)
      const isSelected = selectedEdgeId === e.id
      const isProcessEdge = ['FEEDS', 'DISCHARGES_TO', 'CONNECTED_TO'].includes(e.type)
      const lineTag = e.properties?.line_tag
      const label = lineTag ? `${e.type} (${lineTag})` : e.type

      const stroke = isSelected
        ? '#38bdf8'
        : isHl
          ? '#22d3ee'
          : isProcessEdge
            ? '#64748b'
            : '#334155'

      return {
        id: e.id,
        source: e.source,
        target: e.target,
        label,
        animated: isHl,
        style: {
          stroke,
          strokeWidth: isHl || isSelected ? 2.6 : isProcessEdge ? 1.8 : 1.2,
          opacity: hasHighlightFilter && !isHl ? 0.22 : 1,
          strokeDasharray: isProcessEdge ? undefined : '4 4',
        },
        labelStyle: {
          fill: isHl ? '#67e8f9' : '#94a3b8',
          fontSize: 10,
          fontWeight: isHl ? 600 : 500,
        },
        labelBgStyle: {
          fill: '#0f172a',
          fillOpacity: 0.9,
        },
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: stroke,
        },
        data: { raw: e },
      }
    })

    return { nodes: flowNodes, edges: flowEdges }
  }, [
    graphData,
    highlightedNodeIds,
    highlightedEdgeIds,
    highlightActiveIssues,
    selectedNodeId,
    selectedEdgeId,
    hasHighlightFilter,
    layoutOffset,
  ])

  const handleFocusSelected = () => {
    if (!rfInstance || !selectedNodeId) return
    const targetNode = nodes.find((n) => n.id === selectedNodeId)
    if (targetNode) {
      rfInstance.setCenter(targetNode.position.x + 110, targetNode.position.y + 45, {
        zoom: 1.15,
        duration: 450,
      })
    }
  }

  return (
    <div className={`w-full ${heightClass} rounded-xl border border-slate-800 bg-[#070b14] overflow-hidden`}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onInit={setRfInstance}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        minZoom={0.25}
        maxZoom={2}
        onNodeClick={(_, node) => onSelectNode && onSelectNode(node.data.raw)}
        onEdgeClick={(_, edge) => onSelectEdge && onSelectEdge(edge.data.raw)}
      >
        <Panel position="top-right" className="flex items-center gap-1.5">
          {selectedNodeId && (
            <button
              type="button"
              onClick={handleFocusSelected}
              className="px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-cyan-500/40 text-[11px] font-medium text-cyan-300 hover:bg-slate-800 cursor-pointer"
            >
              Focus {selectedNodeId}
            </button>
          )}
          <button
            type="button"
            onClick={() => rfInstance?.fitView({ padding: 0.2, duration: 400 })}
            className="px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-slate-700 text-[11px] font-medium text-slate-200 hover:bg-slate-800 cursor-pointer"
          >
            Reset View
          </button>
          <button
            type="button"
            onClick={() => {
              setLayoutOffset((prev) => (prev === 0 ? 0.5 : 0))
              setTimeout(() => rfInstance?.fitView({ padding: 0.2, duration: 350 }), 40)
            }}
            className="px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-slate-700 text-[11px] font-medium text-slate-200 hover:bg-slate-800 cursor-pointer"
          >
            Re-Layout
          </button>
        </Panel>
        <Background color="#1e293b" gap={22} size={1} />
        <Controls />
        <MiniMap
          nodeColor={(node) => {
            if (node.data?.isHighlighted) return '#22d3ee'
            if (node.data?.hasActiveIssue) return '#f43f5e'
            return '#334155'
          }}
          maskColor="rgba(9, 14, 26, 0.7)"
        />
      </ReactFlow>
    </div>
  )
}
