import React, { useEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { Crosshair, Maximize2, RefreshCw } from 'lucide-react'

const TYPE_HEX = {
  Tank: 0x0ea5e9,
  Pump: 0x06b6d4,
  Filter: 0x6366f1,
  Valve: 0x14b8a6,
  Pipeline: 0x64748b,
  Instrument: 0x10b981,
  ProcessUnit: 0x3b82f6,
  MaintenanceRecord: 0xf59e0b,
  InspectionRecord: 0xeab308,
  HazopHazard: 0xf43f5e,
  SafetySafeguard: 0x10b981,
  SafetyNote: 0xf97316,
  Document: 0x8b5cf6,
}

function createGeometryForType(typeName) {
  switch (typeName) {
    case 'Tank':
    case 'ProcessUnit':
      return new THREE.CylinderGeometry(2.1, 2.1, 4.2, 18)
    case 'Filter':
      return new THREE.OctahedronGeometry(2.2, 0)
    case 'Valve':
      return new THREE.ConeGeometry(2.0, 3.6, 12)
    case 'Pipeline':
      return new THREE.BoxGeometry(3.4, 1.8, 1.8)
    case 'Document':
      return new THREE.BoxGeometry(2.6, 3.2, 0.7)
    case 'MaintenanceRecord':
    case 'InspectionRecord':
      return new THREE.DodecahedronGeometry(1.75, 0)
    case 'HazopHazard':
    case 'SafetyNote':
    case 'SafetySafeguard':
      return new THREE.TetrahedronGeometry(2.1, 0)
    case 'Pump':
    default:
      return new THREE.SphereGeometry(2.05, 20, 16)
  }
}

function makeLabelSprite(text, color = '#e2e8f0') {
  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d')
  canvas.width = 256
  canvas.height = 64
  ctx.clearRect(0, 0, canvas.width, canvas.height)

  ctx.fillStyle = 'rgba(7, 11, 20, 0.82)'
  ctx.strokeStyle = 'rgba(56, 189, 248, 0.35)'
  ctx.lineWidth = 2
  ctx.beginPath()
  ctx.roundRect(12, 12, canvas.width - 24, 38, 10)
  ctx.fill()
  ctx.stroke()

  ctx.fillStyle = color
  ctx.font = 'bold 20px ui-monospace, SFMono-Regular, Menlo, monospace'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  const clipped = text.length > 18 ? `${text.slice(0, 17)}…` : text
  ctx.fillText(clipped, canvas.width / 2, 31)

  const texture = new THREE.CanvasTexture(canvas)
  texture.needsUpdate = true
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false })
  const sprite = new THREE.Sprite(material)
  sprite.scale.set(13, 3.25, 1)
  return { sprite, texture, material }
}

function compute3DForceLayout(nodes, edges, seedOffset = 0) {
  const coords = new Map()
  const count = Math.max(1, nodes.length)
  const goldenAngle = Math.PI * (3 - Math.sqrt(5))

  nodes.forEach((node, i) => {
    const idx = i + seedOffset * 0.37
    const y = 1 - (i / Math.max(1, count - 1)) * 2
    const radius = Math.sqrt(Math.max(0.05, 1 - y * y))
    const theta = goldenAngle * idx
    const spread = 24 + Math.min(40, count * 0.6)
    coords.set(node.id, new THREE.Vector3(Math.cos(theta) * radius * spread, y * spread * 0.75, Math.sin(theta) * radius * spread))
  })

  const iterations = count > 180 ? 45 : 90
  const nodeIds = nodes.map((n) => n.id)
  const repulseStrength = 220
  const springLength = 20

  for (let step = 0; step < iterations; step += 1) {
    const forces = new Map(nodeIds.map((id) => [id, new THREE.Vector3()]))

    // Repulsion (capped O(N^2) safely up to ~400 nodes)
    for (let i = 0; i < nodeIds.length; i += 1) {
      const aId = nodeIds[i]
      const aPos = coords.get(aId)
      for (let j = i + 1; j < nodeIds.length; j += 1) {
        const bId = nodeIds[j]
        const bPos = coords.get(bId)
        const delta = new THREE.Vector3().subVectors(aPos, bPos)
        const distSq = Math.max(4, delta.lengthSq())
        const mag = repulseStrength / distSq
        delta.normalize().multiplyScalar(mag)
        forces.get(aId).add(delta)
        forces.get(bId).sub(delta)
      }
    }

    // Spring attraction along edges
    for (let eIdx = 0; eIdx < edges.length; eIdx += 1) {
      const e = edges[eIdx]
      const sPos = coords.get(e.source)
      const tPos = coords.get(e.target)
      if (!sPos || !tPos) continue
      const delta = new THREE.Vector3().subVectors(tPos, sPos)
      const dist = Math.max(0.1, delta.length())
      const pull = (dist - springLength) * 0.045
      delta.normalize().multiplyScalar(pull)
      forces.get(e.source).add(delta)
      forces.get(e.target).sub(delta)
    }

    // Mild gravity toward origin
    for (let i = 0; i < nodeIds.length; i += 1) {
      const id = nodeIds[i]
      const pos = coords.get(id)
      const f = forces.get(id).addScaledVector(pos, -0.02)
      pos.addScaledVector(f, 0.35)
    }
  }

  return coords
}

export default function GraphCanvas3D({
  graphData,
  highlightedNodeIds = [],
  highlightedEdgeIds = [],
  highlightActiveIssues = false,
  selectedNodeId = null,
  selectedEdgeId = null,
  onSelectNode,
  onSelectEdge,
  heightClass = 'h-[600px]',
}) {
  const mountRef = useRef(null)
  const sceneCtxRef = useRef(null)
  const [layoutSeed, setLayoutSeed] = useState(0)
  const [hoverInfo, setHoverInfo] = useState(null)
  const [webglError, setWebglError] = useState(null)

  const onSelectNodeRef = useRef(onSelectNode)
  const onSelectEdgeRef = useRef(onSelectEdge)
  onSelectNodeRef.current = onSelectNode
  onSelectEdgeRef.current = onSelectEdge

  const rawNodes = graphData?.nodes || []
  const rawEdges = graphData?.edges || []

  const positionsMap = useMemo(
    () => compute3DForceLayout(rawNodes, rawEdges, layoutSeed),
    [rawNodes, rawEdges, layoutSeed]
  )

  // Initialize Three.js WebGL scene once
  useEffect(() => {
    const container = mountRef.current
    if (!container) return undefined

    let renderer
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
    } catch (err) {
      setWebglError(err?.message || 'WebGL unavailable in this browser context.')
      return undefined
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.setSize(container.clientWidth || 800, container.clientHeight || 600)
    renderer.setClearColor(0x070b14, 1)
    container.innerHTML = ''
    container.appendChild(renderer.domElement)

    const scene = new THREE.Scene()
    scene.fog = new THREE.FogExp2(0x070b14, 0.0028)

    const camera = new THREE.PerspectiveCamera(
      52,
      (container.clientWidth || 800) / Math.max(1, container.clientHeight || 600),
      0.5,
      1200
    )
    camera.position.set(0, 32, 95)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.08
    controls.minDistance = 12
    controls.maxDistance = 380

    const ambient = new THREE.AmbientLight(0xffffff, 0.8)
    scene.add(ambient)
    const dirLight1 = new THREE.DirectionalLight(0x7dd3fc, 1.1)
    dirLight1.position.set(45, 70, 60)
    scene.add(dirLight1)
    const dirLight2 = new THREE.DirectionalLight(0x818cf8, 0.6)
    dirLight2.position.set(-55, -35, -40)
    scene.add(dirLight2)

    const grid = new THREE.GridHelper(160, 24, 0x1e293b, 0x0f172a)
    grid.position.y = -44
    scene.add(grid)

    const graphGroup = new THREE.Group()
    scene.add(graphGroup)

    const raycaster = new THREE.Raycaster()
    raycaster.params.Line.threshold = 1.6
    const pointer = new THREE.Vector2()
    let downPos = { x: 0, y: 0 }

    const handlePointerDown = (e) => {
      downPos = { x: e.clientX, y: e.clientY }
    }

    const handlePointerMove = (e) => {
      const ctx = sceneCtxRef.current
      if (!ctx) return
      const rect = renderer.domElement.getBoundingClientRect()
      pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
      pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(pointer, camera)

      const nodeHits = raycaster.intersectObjects(ctx.nodeMeshes, false)
      if (nodeHits.length > 0) {
        const hit = nodeHits[0].object.userData.rawNode
        renderer.domElement.style.cursor = 'pointer'
        setHoverInfo({
          kind: 'node',
          title: hit.id,
          subtitle: `${hit.equipment_type || hit.node_category} · ${hit.properties?.name || hit.label}`,
        })
        return
      }
      const edgeHits = raycaster.intersectObjects(ctx.edgeLines, false)
      if (edgeHits.length > 0) {
        const hit = edgeHits[0].object.userData.rawEdge
        renderer.domElement.style.cursor = 'pointer'
        setHoverInfo({
          kind: 'edge',
          title: `${hit.source} ─[${hit.type}]→ ${hit.target}`,
          subtitle: hit.properties?.line_tag ? `Line: ${hit.properties.line_tag}` : 'Graph Relationship',
        })
        return
      }
      renderer.domElement.style.cursor = 'grab'
      setHoverInfo(null)
    }

    const handlePointerUp = (e) => {
      const dist = Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y)
      if (dist > 5) return
      const ctx = sceneCtxRef.current
      if (!ctx) return

      const rect = renderer.domElement.getBoundingClientRect()
      pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
      pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(pointer, camera)

      const nodeHits = raycaster.intersectObjects(ctx.nodeMeshes, false)
      if (nodeHits.length > 0) {
        const raw = nodeHits[0].object.userData.rawNode
        onSelectNodeRef.current?.(raw)
        return
      }
      const edgeHits = raycaster.intersectObjects(ctx.edgeLines, false)
      if (edgeHits.length > 0) {
        const raw = edgeHits[0].object.userData.rawEdge
        onSelectEdgeRef.current?.(raw)
      }
    }

    renderer.domElement.addEventListener('pointerdown', handlePointerDown)
    renderer.domElement.addEventListener('pointermove', handlePointerMove)
    renderer.domElement.addEventListener('pointerup', handlePointerUp)

    const resizeObserver = new ResizeObserver(() => {
      if (!container) return
      const w = container.clientWidth || 800
      const h = Math.max(1, container.clientHeight || 600)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
      renderer.setSize(w, h)
    })
    resizeObserver.observe(container)

    let rafId = 0
    const animate = () => {
      rafId = requestAnimationFrame(animate)
      controls.update()
      renderer.render(scene, camera)
    }
    animate()

    sceneCtxRef.current = {
      renderer,
      scene,
      camera,
      controls,
      graphGroup,
      nodeMeshes: [],
      edgeLines: [],
      disposables: [],
      nodePositions: new Map(),
    }

    return () => {
      cancelAnimationFrame(rafId)
      resizeObserver.disconnect()
      renderer.domElement.removeEventListener('pointerdown', handlePointerDown)
      renderer.domElement.removeEventListener('pointermove', handlePointerMove)
      renderer.domElement.removeEventListener('pointerup', handlePointerUp)
      controls.dispose()
      sceneCtxRef.current?.disposables?.forEach((d) => d.dispose?.())
      renderer.dispose()
      sceneCtxRef.current = null
    }
  }, [])

  // Rebuild 3D meshes & highlights whenever graph data, layout, selection, or highlights change
  useEffect(() => {
    const ctx = sceneCtxRef.current
    if (!ctx) return

    const { graphGroup } = ctx
    while (graphGroup.children.length > 0) {
      graphGroup.remove(graphGroup.children[0])
    }
    ctx.disposables.forEach((d) => d.dispose?.())
    ctx.disposables = []
    ctx.nodeMeshes = []
    ctx.edgeLines = []
    ctx.nodePositions = new Map()

    const hlNodeSet = new Set(highlightedNodeIds)
    const hlEdgeSet = new Set(highlightedEdgeIds)
    const hasHl = hlNodeSet.size > 0 || hlEdgeSet.size > 0

    // Neighbor set for selected node
    const selectedNeighbors = new Set()
    if (selectedNodeId) {
      selectedNeighbors.add(selectedNodeId)
      rawEdges.forEach((e) => {
        if (e.source === selectedNodeId) selectedNeighbors.add(e.target)
        if (e.target === selectedNodeId) selectedNeighbors.add(e.source)
      })
    }

    const showLabels = rawNodes.length <= 220

    rawNodes.forEach((n) => {
      const pos = positionsMap.get(n.id) || new THREE.Vector3(0, 0, 0)
      ctx.nodePositions.set(n.id, pos)

      const categoryKey = n.node_category === 'Equipment' ? n.equipment_type : n.node_category
      const isSelected = selectedNodeId === n.id
      const isHighlighted = hlNodeSet.has(n.id)
      const isNeighbor = selectedNodeId && selectedNeighbors.has(n.id)
      const isIssue = highlightActiveIssues && n.has_active_issue
      const isDimmed = (hasHl && !isHighlighted && !isSelected) || (selectedNodeId && !isNeighbor && !isHighlighted)

      let baseHex = TYPE_HEX[categoryKey] || 0x38bdf8
      if (isSelected) baseHex = 0x22d3ee
      else if (isIssue && n.highest_severity === 'High') baseHex = 0xf43f5e
      else if (isIssue) baseHex = 0xf59e0b

      const geo = createGeometryForType(categoryKey)
      const mat = new THREE.MeshStandardMaterial({
        color: baseHex,
        emissive: isSelected || isHighlighted ? 0x0e7490 : isIssue ? 0x450a0a : 0x09111f,
        emissiveIntensity: isSelected ? 0.9 : isHighlighted ? 0.65 : 0.25,
        roughness: 0.35,
        metalness: 0.25,
        transparent: isDimmed,
        opacity: isDimmed ? 0.25 : 0.96,
      })
      const mesh = new THREE.Mesh(geo, mat)
      mesh.position.copy(pos)
      if (isSelected || isHighlighted) mesh.scale.setScalar(1.28)
      mesh.userData = { rawNode: n }

      graphGroup.add(mesh)
      ctx.nodeMeshes.push(mesh)
      ctx.disposables.push(geo, mat)

      if (isSelected || isHighlighted) {
        const ringGeo = new THREE.RingGeometry(2.8, 3.3, 28)
        const ringMat = new THREE.MeshBasicMaterial({
          color: isSelected ? 0x67e8f9 : 0x22d3ee,
          side: THREE.DoubleSide,
          transparent: true,
          opacity: 0.85,
        })
        const ring = new THREE.Mesh(ringGeo, ringMat)
        ring.position.copy(pos)
        ring.lookAt(ctx.camera.position)
        graphGroup.add(ring)
        ctx.disposables.push(ringGeo, ringMat)
      }

      if (showLabels || isSelected || isHighlighted || isNeighbor) {
        const labelColor = isSelected ? '#67e8f9' : isIssue ? '#fda4af' : '#e2e8f0'
        const { sprite, texture, material } = makeLabelSprite(n.id, labelColor)
        sprite.position.set(pos.x, pos.y + 4.0, pos.z)
        if (isDimmed) material.opacity = 0.25
        graphGroup.add(sprite)
        ctx.disposables.push(texture, material)
      }
    })

    rawEdges.forEach((e) => {
      const sPos = positionsMap.get(e.source)
      const tPos = positionsMap.get(e.target)
      if (!sPos || !tPos) return

      const isHl = hlEdgeSet.has(e.id)
      const isSel = selectedEdgeId === e.id
      const touchesSelected = selectedNodeId && (e.source === selectedNodeId || e.target === selectedNodeId)
      const isDimmed = (hasHl && !isHl && !isSel) || (selectedNodeId && !touchesSelected && !isHl)

      const color = isSel ? 0x38bdf8 : isHl || touchesSelected ? 0x22d3ee : 0x475569
      const lineGeo = new THREE.BufferGeometry().setFromPoints([sPos, tPos])
      const lineMat = new THREE.LineBasicMaterial({
        color,
        transparent: true,
        opacity: isDimmed ? 0.16 : isHl || isSel || touchesSelected ? 0.95 : 0.55,
      })
      const line = new THREE.Line(lineGeo, lineMat)
      line.userData = { rawEdge: e }
      graphGroup.add(line)
      ctx.edgeLines.push(line)
      ctx.disposables.push(lineGeo, lineMat)

      // Directional arrow cone for highlighted or process edges
      const isProcessEdge = ['FEEDS', 'DISCHARGES_TO', 'CONNECTED_TO'].includes(e.type)
      if (isHl || isSel || touchesSelected || (isProcessEdge && rawEdges.length <= 160)) {
        const dir = new THREE.Vector3().subVectors(tPos, sPos)
        const len = dir.length()
        if (len > 4) {
          dir.normalize()
          const arrowGeo = new THREE.ConeGeometry(0.65, 1.9, 8)
          const arrowMat = new THREE.MeshBasicMaterial({
            color,
            transparent: true,
            opacity: isDimmed ? 0.2 : 0.9,
          })
          const arrow = new THREE.Mesh(arrowGeo, arrowMat)
          arrow.position.copy(sPos).addScaledVector(dir, len * 0.72)
          arrow.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir)
          graphGroup.add(arrow)
          ctx.disposables.push(arrowGeo, arrowMat)
        }
      }
    })
  }, [
    rawNodes,
    rawEdges,
    positionsMap,
    highlightedNodeIds,
    highlightedEdgeIds,
    highlightActiveIssues,
    selectedNodeId,
    selectedEdgeId,
  ])

  const focusNode = (targetId) => {
    const ctx = sceneCtxRef.current
    if (!ctx || !targetId) return
    const pos = ctx.nodePositions.get(targetId)
    if (!pos) return
    ctx.controls.target.copy(pos)
    ctx.camera.position.set(pos.x + 22, pos.y + 14, pos.z + 28)
    ctx.controls.update()
  }

  const resetCamera = () => {
    const ctx = sceneCtxRef.current
    if (!ctx) return
    ctx.controls.target.set(0, 0, 0)
    ctx.camera.position.set(0, 32, 95)
    ctx.controls.update()
  }

  // Smoothly focus camera when external selection changes to a visible node
  useEffect(() => {
    if (selectedNodeId) {
      focusNode(selectedNodeId)
    }
  }, [selectedNodeId])

  if (webglError) {
    return (
      <div
        className={`w-full ${heightClass} rounded-xl border border-slate-800 bg-[#070b14] flex flex-col items-center justify-center p-6 text-center space-y-2`}
      >
        <p className="text-sm font-semibold text-amber-300">3D WebGL Renderer Unavailable</p>
        <p className="text-xs text-slate-400 max-w-md">{webglError}</p>
      </div>
    )
  }

  return (
    <div className={`relative w-full ${heightClass} rounded-xl border border-slate-800 bg-[#070b14] overflow-hidden`}>
      <div ref={mountRef} className="w-full h-full" />

      {/* 3D Camera & Layout Toolbar */}
      <div className="absolute top-3 right-3 flex items-center gap-1.5 z-10">
        {selectedNodeId && (
          <button
            type="button"
            onClick={() => focusNode(selectedNodeId)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-cyan-500/40 text-[11px] font-medium text-cyan-300 hover:bg-slate-800 cursor-pointer"
          >
            <Crosshair className="w-3.5 h-3.5" />
            <span>Focus {selectedNodeId}</span>
          </button>
        )}
        <button
          type="button"
          onClick={resetCamera}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-slate-700 text-[11px] font-medium text-slate-200 hover:bg-slate-800 cursor-pointer"
        >
          <Maximize2 className="w-3.5 h-3.5" />
          <span>Reset Camera</span>
        </button>
        <button
          type="button"
          onClick={() => setLayoutSeed((s) => s + 1)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-[#111827]/90 border border-slate-700 text-[11px] font-medium text-slate-200 hover:bg-slate-800 cursor-pointer"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          <span>Re-Layout</span>
        </button>
      </div>

      {/* Controls Legend + Hover Tooltip */}
      <div className="absolute bottom-3 left-3 z-10 pointer-events-none space-y-1.5">
        {hoverInfo && (
          <div className="rounded-lg bg-[#111827]/95 border border-cyan-500/40 px-3 py-1.5 text-xs shadow-xl">
            <div className="font-mono font-semibold text-cyan-300">{hoverInfo.title}</div>
            <div className="text-[11px] text-slate-300">{hoverInfo.subtitle}</div>
          </div>
        )}
        <div className="rounded-lg bg-[#0d1424]/85 border border-slate-800 px-2.5 py-1 text-[10px] font-mono text-slate-400">
          3D Three.js · Drag: Rotate · Right-Drag: Pan · Scroll: Zoom · Click: Select Node/Edge ({rawNodes.length} nodes / {rawEdges.length} edges)
        </div>
      </div>
    </div>
  )
}
