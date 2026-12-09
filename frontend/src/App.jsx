import React, { useEffect, useState } from 'react'
import Sidebar from './components/Sidebar'
import DashboardPage from './pages/DashboardPage'
import AssistantPage from './pages/AssistantPage'
import GraphExplorerPage from './pages/GraphExplorerPage'
import IngestionPage from './pages/IngestionPage'
import MaintenancePage from './pages/MaintenancePage'
import { fetchHealth } from './services/api'

export default function App() {
  const [activePage, setActivePage] = useState('dashboard')
  const [health, setHealth] = useState(null)
  const [pendingQuestion, setPendingQuestion] = useState(null)
  const [highlightedNodeIds, setHighlightedNodeIds] = useState([])
  const [highlightedEdgeIds, setHighlightedEdgeIds] = useState([])

  const refreshHealth = async () => {
    try {
      const data = await fetchHealth()
      setHealth(data)
    } catch {
      setHealth({ status: 'offline' })
    }
  }

  useEffect(() => {
    refreshHealth()
  }, [])

  const handleAskDemo = (q) => {
    setPendingQuestion(q)
    setActivePage('assistant')
  }

  const handleInspectInGraph = (nodeIds, edgeIds) => {
    setHighlightedNodeIds(nodeIds || [])
    setHighlightedEdgeIds(edgeIds || [])
    setActivePage('graph')
  }

  const handleInspectEquipment = (eqId) => {
    setHighlightedNodeIds([eqId])
    setHighlightedEdgeIds([])
    setActivePage('graph')
  }

  return (
    <div className="min-h-screen flex bg-[#090e1a] text-slate-100">
      <Sidebar activePage={activePage} onNavigate={setActivePage} health={health} />
      <main className="flex-1 min-w-0 overflow-y-auto">
        {activePage === 'dashboard' && (
          <DashboardPage onNavigate={setActivePage} onAskDemo={handleAskDemo} />
        )}
        {activePage === 'assistant' && (
          <AssistantPage
            initialQuestion={pendingQuestion}
            onClearInitialQuestion={() => setPendingQuestion(null)}
            onInspectInGraph={handleInspectInGraph}
          />
        )}
        {activePage === 'graph' && (
          <GraphExplorerPage
            highlightedNodeIds={highlightedNodeIds}
            highlightedEdgeIds={highlightedEdgeIds}
            onClearHighlights={() => {
              setHighlightedNodeIds([])
              setHighlightedEdgeIds([])
            }}
          />
        )}
        {activePage === 'ingestion' && <IngestionPage onGraphUpdated={refreshHealth} />}
        {activePage === 'maintenance' && (
          <MaintenancePage onInspectEquipment={handleInspectEquipment} />
        )}
      </main>
    </div>
  )
}
