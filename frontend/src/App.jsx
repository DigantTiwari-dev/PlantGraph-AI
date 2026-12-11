import React, { useEffect, useState } from 'react'
import Sidebar from './components/Sidebar'
import DashboardPage from './pages/DashboardPage'
import AssistantPage from './pages/AssistantPage'
import GraphExplorerPage from './pages/GraphExplorerPage'
import IngestionPage from './pages/IngestionPage'
import BatchReviewPage from './pages/BatchReviewPage'
import MaintenancePage from './pages/MaintenancePage'
import RecordsManagerPage from './pages/RecordsManagerPage'
import AuthPage from './pages/AuthPage'
import {
  fetchHealth,
  fetchMe,
  getStoredToken,
  logoutUser,
  setUnauthorizedHandler,
} from './services/api'

export default function App() {
  const [user, setUser] = useState(null)
  const [authChecking, setAuthChecking] = useState(true)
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
    setUnauthorizedHandler(() => {
      setUser(null)
    })

    const initAuth = async () => {
      const token = getStoredToken()
      if (!token) {
        setAuthChecking(false)
        return
      }
      try {
        const profile = await fetchMe()
        setUser(profile)
      } catch {
        setUser(null)
      } finally {
        setAuthChecking(false)
      }
    }

    initAuth()
    refreshHealth()
  }, [])

  const handleLogout = async () => {
    await logoutUser()
    setUser(null)
    setActivePage('dashboard')
    setHighlightedNodeIds([])
    setHighlightedEdgeIds([])
  }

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

  if (authChecking) {
    return (
      <div className="min-h-screen bg-[#090e1a] flex items-center justify-center text-sm text-slate-400">
        Verifying session...
      </div>
    )
  }

  if (!user) {
    return (
      <AuthPage
        onAuthenticated={(loggedUser) => {
          setUser(loggedUser)
          refreshHealth()
        }}
      />
    )
  }

  return (
    <div className="min-h-screen flex bg-[#090e1a] text-slate-100">
      <Sidebar
        activePage={activePage}
        onNavigate={setActivePage}
        health={health}
        user={user}
        onLogout={handleLogout}
      />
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
        {activePage === 'batches' && <BatchReviewPage onGraphUpdated={refreshHealth} />}
        {activePage === 'maintenance' && (
          <MaintenancePage onInspectEquipment={handleInspectEquipment} />
        )}
        {activePage === 'records' && <RecordsManagerPage onGraphUpdated={refreshHealth} />}
      </main>
    </div>
  )
}
