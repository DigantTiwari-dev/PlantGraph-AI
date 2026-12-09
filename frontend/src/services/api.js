import axios from 'axios'

const baseURL = import.meta.env.VITE_API_BASE_URL || ''

const api = axios.create({
  baseURL,
  timeout: 30000,
})

export async function fetchHealth() {
  const { data } = await api.get('/api/health')
  return data
}

export async function fetchDashboardStats() {
  const { data } = await api.get('/api/dashboard/stats')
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

export async function fetchGraph(options = {}) {
  const {
    include_documents = true,
    include_maintenance = true,
    include_pipelines = false,
  } = options
  const { data } = await api.get('/api/graph', {
    params: { include_documents, include_maintenance, include_pipelines },
  })
  return data
}

export async function fetchGraphPath(source, target) {
  const { data } = await api.get('/api/graph/path', {
    params: { source, target },
  })
  return data
}

export async function queryAgent(question) {
  const { data } = await api.post('/api/agent/query', { question })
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

export async function fetchMaintenance(filters = {}) {
  const { data } = await api.get('/api/maintenance', { params: filters })
  return data
}

export default api
