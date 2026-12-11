import axios from 'axios'

const baseURL = import.meta.env.VITE_API_BASE_URL || ''
const TOKEN_KEY = 'plantgraph_access_token'

export function getStoredToken() {
  return localStorage.getItem(TOKEN_KEY)
}

export function setStoredToken(token) {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token)
  } else {
    localStorage.removeItem(TOKEN_KEY)
  }
}

let unauthorizedHandler = null
export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler
}

const api = axios.create({
  baseURL,
  timeout: 30000,
})

api.interceptors.request.use((config) => {
  const token = getStoredToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const reqUrl = error.config?.url || ''
    if (
      error.response?.status === 401 &&
      !reqUrl.includes('/api/auth/login') &&
      !reqUrl.includes('/api/auth/register')
    ) {
      setStoredToken(null)
      unauthorizedHandler?.()
    }
    return Promise.reject(error)
  }
)

export async function registerUser(payload) {
  const { data } = await api.post('/api/auth/register', payload)
  setStoredToken(data.access_token)
  return data
}

export async function loginUser(payload) {
  const { data } = await api.post('/api/auth/login', payload)
  setStoredToken(data.access_token)
  return data
}

export async function logoutUser() {
  try {
    await api.post('/api/auth/logout')
  } finally {
    setStoredToken(null)
  }
}

export async function fetchMe() {
  const { data } = await api.get('/api/auth/me')
  return data
}

export async function fetchHealth() {
  const { data } = await api.get('/api/health')
  return data
}

export async function fetchDashboardStats() {
  const { data } = await api.get('/api/dashboard/stats')
  return data
}

export async function seedDemoDataset() {
  const { data } = await api.post('/api/workspace/seed-demo')
  return data
}

export async function fetchEquipment(equipmentType) {
  const params = equipmentType ? { equipment_type: equipmentType } : {}
  const { data } = await api.get('/api/equipment', { params })
  return data
}

export async function fetchEquipmentDetail(equipmentId) {
  const { data } = await api.get(`/api/equipment/${encodeURIComponent(equipmentId)}`)
  return data
}

export async function fetchEquipmentConnections(equipmentId, depth = 1) {
  const { data } = await api.get(
    `/api/equipment/${encodeURIComponent(equipmentId)}/connections`,
    { params: { depth } }
  )
  return data
}

export async function fetchGraph(options = {}) {
  const {
    include_documents = true,
    include_maintenance = true,
    include_pipelines = false,
    include_safety = true,
    limit = null,
    search = null,
    focus_id = null,
    depth = 2,
  } = options
  const params = { include_documents, include_maintenance, include_pipelines, include_safety }
  if (limit) params.limit = limit
  if (search) params.search = search
  if (focus_id) {
    params.focus_id = focus_id
    params.depth = depth
  }
  const { data } = await api.get('/api/graph', { params })
  return data
}

export async function fetchGraphPath(source, target) {
  const { data } = await api.get('/api/graph/path', {
    params: { source, target },
  })
  return data
}

export async function fetchAgentStatus() {
  const { data } = await api.get('/api/agent/status')
  return data
}

export async function queryAgent(question, threadId = null) {
  const payload = threadId ? { question, thread_id: threadId } : { question }
  try {
    const { data } = await api.post('/api/agent/query', payload, { timeout: 45000 })
    if (!data || typeof data.answer !== 'string' || !data.answer.trim()) {
      throw new Error('The assistant returned an empty response. Please retry.')
    }
    return data
  } catch (err) {
    if (err.code === 'ECONNABORTED') {
      throw new Error('AI Assistant request timed out waiting for a response. Please retry.')
    }
    if (!err.response && err.request) {
      throw new Error('Unable to reach the PlantGraph AI backend server. Ensure the backend is running on port 8000 and retry.')
    }
    throw err
  }
}

export async function fetchAgentThreads() {
  const { data } = await api.get('/api/agent/threads')
  return data
}

export async function fetchThreadHistory(threadId) {
  const { data } = await api.get(`/api/agent/threads/${encodeURIComponent(threadId)}`)
  return data
}

export async function deleteAgentThread(threadId) {
  const { data } = await api.delete(`/api/agent/threads/${encodeURIComponent(threadId)}`)
  return data
}

export async function reclassifyDocument(documentId, documentType) {
  const { data } = await api.post(
    `/api/documents/${encodeURIComponent(documentId)}/reclassify`,
    null,
    { params: { document_type: documentType } }
  )
  return data
}

export async function fetchMemories(filters = {}) {
  const { data } = await api.get('/api/memory', { params: filters })
  return data
}

export async function createMemory(payload) {
  const { data } = await api.post('/api/memory', payload)
  return data
}

export async function updateMemory(memoryId, payload) {
  const { data } = await api.patch(`/api/memory/${encodeURIComponent(memoryId)}`, payload)
  return data
}

export async function deleteMemory(memoryId) {
  const { data } = await api.delete(`/api/memory/${encodeURIComponent(memoryId)}`)
  return data
}

export async function uploadDocuments(files, onUploadProgress) {
  const formData = new FormData()
  for (const file of files) {
    formData.append('files', file)
  }
  const { data } = await api.post('/api/documents/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    onUploadProgress,
  })
  return data
}

export async function previewIngestion(file, onUploadProgress) {
  const formData = new FormData()
  formData.append('file', file)
  const { data } = await api.post('/api/ingestion/preview', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    onUploadProgress,
  })
  return data
}

export async function confirmIngestion(payload) {
  const { data } = await api.post('/api/ingestion/confirm', payload)
  return data
}

export async function fetchDocuments() {
  const { data } = await api.get('/api/documents')
  return data
}

export async function fetchDocumentDetail(documentId) {
  const { data } = await api.get(`/api/documents/${encodeURIComponent(documentId)}`)
  return data
}

export async function deleteDocument(documentId) {
  const { data } = await api.delete(`/api/documents/${encodeURIComponent(documentId)}`)
  return data
}

export async function rejectDocument(documentId) {
  const { data } = await api.post(`/api/documents/${encodeURIComponent(documentId)}/reject`)
  return data
}

export async function fetchMaintenance(filters = {}) {
  const { data } = await api.get('/api/maintenance', { params: filters })
  return data
}

export async function fetchRecords(filters = {}) {
  const { data } = await api.get('/api/records', { params: filters })
  return data
}

export async function analyzeRecordsImpact(payload) {
  const { data } = await api.post('/api/records/impact', payload)
  return data
}

export async function stageRecordAction(payload) {
  const { data } = await api.post('/api/records/stage-action', payload)
  return data
}

export async function executeRecordAction(payload) {
  const { data } = await api.post('/api/records/execute-action', payload)
  return data
}

export async function confirmAgentAction(payload) {
  const { data } = await api.post('/api/agent/actions/confirm', payload)
  return data
}

export async function fetchAuditLogs(limit = 100) {
  const { data } = await api.get('/api/audit', { params: { limit } })
  return data
}

// Edit 5 — Batch Processing, AI Review & Bulk Approval
export async function fetchBatchConfig() {
  const { data } = await api.get('/api/batches/config')
  return data
}

export async function fetchBatchQueueStatus() {
  const { data } = await api.get('/api/batches/queue/status')
  return data
}

export async function createBatchJob() {
  const { data } = await api.post('/api/batches/create')
  return data
}

export async function appendBatchFiles(batchId, files, options = {}) {
  const opts = typeof options === 'function' ? { onUploadProgress: options } : options || {}
  const formData = new FormData()
  for (const file of files) {
    formData.append('files', file)
  }
  const params = {}
  if (Array.isArray(opts.idempotencyKeys) && opts.idempotencyKeys.length > 0) {
    params.idempotency_keys = opts.idempotencyKeys.join(',')
  }
  const { data } = await api.post(`/api/batches/${encodeURIComponent(batchId)}/files`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    params,
    timeout: 120000,
    onUploadProgress: opts.onUploadProgress,
  })
  return data
}

export async function fetchBatches() {
  const { data } = await api.get('/api/batches')
  return data
}

export async function fetchBatchDetail(batchId, status = null) {
  const params = status ? { status } : {}
  const { data } = await api.get(`/api/batches/${encodeURIComponent(batchId)}`, { params })
  return data
}

export async function fetchBatchDocument(batchId, docRecordId) {
  const { data } = await api.get(
    `/api/batches/${encodeURIComponent(batchId)}/documents/${encodeURIComponent(docRecordId)}`
  )
  return data
}

export async function resolveBatchDocument(batchId, docRecordId, previewPayload, clearDuplicate = false) {
  const { data } = await api.post(
    `/api/batches/${encodeURIComponent(batchId)}/documents/${encodeURIComponent(docRecordId)}/resolve`,
    previewPayload,
    { params: { clear_duplicate: clearDuplicate } }
  )
  return data
}

export async function previewBatchApproval(batchId, payload) {
  const { data } = await api.post(
    `/api/batches/${encodeURIComponent(batchId)}/approve-preview`,
    payload
  )
  return data
}

export async function approveBatch(batchId, payload) {
  const { data } = await api.post(`/api/batches/${encodeURIComponent(batchId)}/approve`, payload, {
    timeout: 180000,
  })
  return data
}

export async function retryFailedBatch(batchId) {
  const { data } = await api.post(`/api/batches/${encodeURIComponent(batchId)}/retry-failed`)
  return data
}

export async function rejectBatchDocs(batchId, payload) {
  const { data } = await api.post(`/api/batches/${encodeURIComponent(batchId)}/reject`, payload)
  return data
}

export async function resumeBatchJob(batchId) {
  const { data } = await api.post(`/api/batches/${encodeURIComponent(batchId)}/resume`)
  return data
}

export default api

// Edit 8 Part 2 — Multi-User Team Workspaces & RBAC
export async function fetchWorkspaces() {
  const { data } = await api.get('/api/workspaces')
  return data
}

export async function createTeamWorkspace(name) {
  const { data } = await api.post('/api/workspaces', { name })
  setStoredToken(data.access_token)
  return data
}

export async function switchWorkspace(workspaceId) {
  const { data } = await api.post(`/api/workspaces/${encodeURIComponent(workspaceId)}/switch`)
  setStoredToken(data.access_token)
  return data
}

export async function fetchWorkspaceMembers(workspaceId) {
  const { data } = await api.get(`/api/workspaces/${encodeURIComponent(workspaceId)}/members`)
  return data
}

export async function inviteWorkspaceMember(workspaceId, email, role) {
  const { data } = await api.post(`/api/workspaces/${encodeURIComponent(workspaceId)}/invite`, { email, role })
  return data
}

export async function updateWorkspaceMemberRole(workspaceId, userId, role) {
  const { data } = await api.patch(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`,
    { role }
  )
  return data
}

export async function removeWorkspaceMember(workspaceId, userId) {
  const { data } = await api.delete(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`
  )
  return data
}

export async function leaveWorkspace(workspaceId) {
  const { data } = await api.delete(`/api/workspaces/${encodeURIComponent(workspaceId)}/leave`)
  return data
}

export async function transferWorkspaceOwnership(workspaceId, newOwnerUserId) {
  const { data } = await api.post(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/transfer-ownership`,
    { new_owner_user_id: newOwnerUserId }
  )
  return data
}

export async function deleteTeamWorkspace(workspaceId) {
  const { data } = await api.delete(`/api/workspaces/${encodeURIComponent(workspaceId)}`)
  return data
}

// Edit 8 Part 3 — Streaming Telemetry & Anomaly Alerts
export async function fetchTelemetrySummary(params = {}) {
  const { data } = await api.get('/api/telemetry/summary', { params })
  return data
}

export async function fetchTelemetryConnectors() {
  const { data } = await api.get('/api/telemetry/connectors')
  return data
}

export async function createTelemetryConnector(payload) {
  const { data } = await api.post('/api/telemetry/connectors', payload)
  return data
}

export async function pollTelemetryConnector(connectorId) {
  const { data } = await api.post(`/api/telemetry/connectors/${encodeURIComponent(connectorId)}/poll`)
  return data
}

export async function ingestTelemetryEvent(payload) {
  const { data } = await api.post('/api/telemetry/events', payload)
  return data
}

export async function importTelemetryCsv(file) {
  const formData = new FormData()
  formData.append('file', file)
  const { data } = await api.post('/api/telemetry/import-csv', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return data
}

export async function fetchTelemetryMappings() {
  const { data } = await api.get('/api/telemetry/mappings')
  return data
}

export async function reviewTelemetryMapping(payload) {
  const { data } = await api.post('/api/telemetry/mappings/review', payload)
  return data
}

export async function fetchTelemetryRules() {
  const { data } = await api.get('/api/telemetry/rules')
  return data
}

export async function createTelemetryRule(payload) {
  const { data } = await api.post('/api/telemetry/rules', payload)
  return data
}

export async function fetchTelemetryAlerts(params = {}) {
  const { data } = await api.get('/api/telemetry/alerts', { params })
  return data
}

export async function acknowledgeTelemetryAlert(alertId, payload) {
  const { data } = await api.post(
    `/api/telemetry/alerts/${encodeURIComponent(alertId)}/acknowledge`,
    payload
  )
  return data
}

// Evidence & Provenance Engine
export async function fetchEvidence(params = {}) {
  const { data } = await api.get('/api/evidence', { params })
  return data
}

export async function backfillEvidence() {
  const { data } = await api.post('/api/evidence/backfill')
  return data
}

export async function updateEvidenceStatus(evidenceId, payload) {
  const { data } = await api.post(`/api/evidence/${encodeURIComponent(evidenceId)}/status`, payload)
  return data
}

// Impact Intelligence, Knowledge Health & Conflicts
export async function fetchEquipmentImpact(equipmentId, maxDepth = 3) {
  const { data } = await api.get(`/api/impact/${encodeURIComponent(equipmentId)}`, {
    params: { max_depth: maxDepth },
  })
  return data
}

export async function fetchKnowledgeHealth() {
  const { data } = await api.get('/api/knowledge-health')
  return data
}

export async function fetchKnowledgeHealthMetric(metricKey) {
  const { data } = await api.get(`/api/knowledge-health/metric/${encodeURIComponent(metricKey)}`)
  return data
}

export async function fetchConflicts() {
  const { data } = await api.get('/api/conflicts')
  return data
}

export async function resolveConflict(conflictId, payload) {
  const { data } = await api.post(`/api/conflicts/${encodeURIComponent(conflictId)}/resolve`, payload)
  return data
}

// Judge Mode Benchmark Runner
export async function setupJudgeMode() {
  const { data } = await api.post('/api/judge/setup')
  return data
}

export async function fetchJudgeScenarios() {
  const { data } = await api.get('/api/judge/scenarios')
  return data
}

export async function runJudgeScenario(scenarioId) {
  const { data } = await api.post(`/api/judge/run/${encodeURIComponent(scenarioId)}`)
  return data
}
