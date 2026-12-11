import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Eye,
  FileCheck2,
  FileWarning,
  Layers,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Upload,
  X,
  XCircle,
} from 'lucide-react'
import {
  appendBatchFiles,
  approveBatch,
  createBatchJob,
  fetchBatchConfig,
  fetchBatchDetail,
  fetchBatchDocument,
  fetchBatchQueueStatus,
  fetchBatches,
  previewBatchApproval,
  rejectBatchDocs,
  resolveBatchDocument,
  resumeBatchJob,
  retryFailedBatch,
} from '../services/api'

const DEFAULT_ACCEPTED_EXTS = ['.pdf', '.docx', '.xlsx', '.xls', '.csv', '.txt', '.json', '.dxf', '.svg']
const ACTIVE_BATCH_STORAGE_KEY = 'plantgraph_active_batch_id'

const STATUS_STYLES = {
  Uploaded: 'bg-slate-800 border-slate-700 text-slate-300',
  Queued: 'bg-slate-800 border-slate-700 text-slate-300',
  Processing: 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300',
  'AI Review': 'bg-indigo-500/15 border-indigo-500/40 text-indigo-300',
  'Ready for Approval': 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300',
  'Needs Attention': 'bg-amber-500/15 border-amber-500/40 text-amber-300',
  'Retry Pending': 'bg-amber-500/15 border-amber-500/40 text-amber-300',
  Failed: 'bg-rose-500/15 border-rose-500/40 text-rose-300',
  Approved: 'bg-emerald-600/20 border-emerald-500/50 text-emerald-200',
  Rejected: 'bg-rose-900/30 border-rose-500/40 text-rose-300',
}

function DimensionBadge({ status }) {
  if (status === 'fail') {
    return (
      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-rose-500/15 border border-rose-500/40 text-rose-300">
        FAIL
      </span>
    )
  }
  if (status === 'warn') {
    return (
      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-300">
        WARN
      </span>
    )
  }
  return (
    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/40 text-emerald-300">
      PASS
    </span>
  )
}

export default function BatchReviewPage({ onGraphUpdated }) {
  const fileInputRef = useRef(null)
  const [batches, setBatches] = useState([])
  const [selectedBatchId, setSelectedBatchId] = useState(() => {
    try {
      return localStorage.getItem(ACTIVE_BATCH_STORAGE_KEY) || null
    } catch {
      return null
    }
  })
  const [batchDetail, setBatchDetail] = useState(null)
  const [batchConfig, setBatchConfig] = useState({
    upload_chunk_size: 25,
    max_concurrent_uploads: 3,
    worker_count: 2,
    max_inflight_queue: 1000,
    allowed_extensions: DEFAULT_ACCEPTED_EXTS,
    unlimited_file_count: true,
  })
  const [queueStatus, setQueueStatus] = useState(null)
  const [statusFilter, setStatusFilter] = useState('all')
  const [searchTerm, setSearchTerm] = useState('')
  const [selectedDocIds, setSelectedDocIds] = useState([])

  const [dragActive, setDragActive] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadProgress, setUploadProgress] = useState({
    uploaded: 0,
    total: 0,
    completedChunks: 0,
    chunks: 0,
    activeWorkers: 0,
    backpressureWaits: 0,
  })
  const [interruptedUpload, setInterruptedUpload] = useState(null)
  const [actionLoading, setActionLoading] = useState(false)
  const [error, setError] = useState(null)
  const [banner, setBanner] = useState(null)

  const [approvalModal, setApprovalModal] = useState(null)
  const [approveResult, setApproveResult] = useState(null)
  const [rejectModalOpen, setRejectModalOpen] = useState(false)
  const [rejectReason, setRejectReason] = useState('')
  const [inspectDoc, setInspectDoc] = useState(null)
  const [inspectDraft, setInspectDraft] = useState(null)
  const [clearDupChecked, setClearDupChecked] = useState(false)
  const [showBatchDetailsPanel, setShowBatchDetailsPanel] = useState(false)

  const loadBatches = useCallback(async (keepSelection = true) => {
    try {
      const [list, qStat] = await Promise.all([
        fetchBatches(),
        fetchBatchQueueStatus().catch(() => null),
      ])
      setBatches(list)
      if (qStat) setQueueStatus(qStat)
      const hasSelected = selectedBatchId && list.some((b) => b.batch_id === selectedBatchId)
      if (!keepSelection || !hasSelected) {
        if (list.length > 0) setSelectedBatchId(list[0].batch_id)
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to load batch queue')
    }
  }, [selectedBatchId])

  useEffect(() => {
    fetchBatchConfig()
      .then((cfg) => setBatchConfig(cfg))
      .catch(() => {})
  }, [])

  useEffect(() => {
    try {
      if (selectedBatchId) localStorage.setItem(ACTIVE_BATCH_STORAGE_KEY, selectedBatchId)
    } catch {
      // ignore storage errors
    }
  }, [selectedBatchId])

  const loadBatchDetail = useCallback(async (batchId) => {
    if (!batchId) return
    try {
      const detail = await fetchBatchDetail(batchId)
      setBatchDetail(detail)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to load batch details')
    }
  }, [])

  useEffect(() => {
    loadBatches()
  }, [loadBatches])

  useEffect(() => {
    if (selectedBatchId) {
      setSelectedDocIds([])
      loadBatchDetail(selectedBatchId)
    }
  }, [selectedBatchId, loadBatchDetail])

  // Auto-poll active batch until queued/processing finishes
  useEffect(() => {
    const st = batchDetail?.batch?.status
    if (!selectedBatchId || (st !== 'queued' && st !== 'processing')) return undefined
    const timer = setInterval(() => {
      loadBatchDetail(selectedBatchId)
      loadBatches(true)
    }, 1500)
    return () => clearInterval(timer)
  }, [selectedBatchId, batchDetail?.batch?.status, loadBatchDetail, loadBatches])

  const runChunkedUpload = async (batchId, chunkTasks, totalFilesCount) => {
    const maxConcurrent = Math.max(1, Number(batchConfig.max_concurrent_uploads || 3))
    let nextCursor = 0
    let uploadedFiles = Math.max(0, totalFilesCount - chunkTasks.reduce((acc, t) => acc + t.files.length, 0))
    let completedChunks = Math.max(0, (uploadProgress.chunks || chunkTasks.length) - chunkTasks.length)
    const totalChunks = Math.max(chunkTasks.length, uploadProgress.chunks || chunkTasks.length)
    let activeWorkers = 0
    let backpressureWaits = 0
    const failedTasks = []

    const sendChunkWithBackoff = async (task) => {
      for (let attempt = 0; attempt < 4; attempt += 1) {
        try {
          await appendBatchFiles(batchId, task.files, { idempotencyKeys: task.idemKeys })
          return true
        } catch (err) {
          const status = err.response?.status
          const retryAfterHdr = Number(err.response?.headers?.['retry-after'] || 0)
          if (status === 429 || !err.response || status >= 500) {
            if (status === 429) backpressureWaits += 1
            const waitMs = Math.max(1000, (retryAfterHdr || 2 ** attempt) * 1000)
            setUploadProgress((prev) => ({ ...prev, backpressureWaits }))
            await new Promise((res) => setTimeout(res, waitMs))
            continue
          }
          throw err
        }
      }
      return false
    }

    const worker = async () => {
      while (nextCursor < chunkTasks.length) {
        const myIdx = nextCursor
        nextCursor += 1
        const task = chunkTasks[myIdx]
        activeWorkers += 1
        setUploadProgress({
          uploaded: uploadedFiles,
          total: totalFilesCount,
          completedChunks,
          chunks: totalChunks,
          activeWorkers,
          backpressureWaits,
        })
        try {
          const ok = await sendChunkWithBackoff(task)
          if (ok) {
            uploadedFiles += task.files.length
            completedChunks += 1
          } else {
            failedTasks.push(task)
          }
        } catch {
          failedTasks.push(task)
        } finally {
          activeWorkers -= 1
          setUploadProgress({
            uploaded: uploadedFiles,
            total: totalFilesCount,
            completedChunks,
            chunks: totalChunks,
            activeWorkers,
            backpressureWaits,
          })
        }
      }
    }

    await Promise.all(Array.from({ length: Math.min(maxConcurrent, chunkTasks.length) }, () => worker()))
    return { uploadedFiles, failedTasks }
  }

  const handleUploadFiles = async (fileList) => {
    const files = Array.from(fileList || []).filter(Boolean)
    if (files.length === 0) {
      setError('No files selected for upload.')
      return
    }
    setUploading(true)
    setError(null)
    setBanner(null)
    setApproveResult(null)
    setInterruptedUpload(null)

    const chunkSize = Math.max(1, Number(batchConfig.upload_chunk_size || 25))
    const totalChunks = Math.ceil(files.length / chunkSize)
    setUploadProgress({
      uploaded: 0,
      total: files.length,
      completedChunks: 0,
      chunks: totalChunks,
      activeWorkers: 0,
      backpressureWaits: 0,
    })

    try {
      const created = await createBatchJob()
      const newBatchId = created.batch_id
      setSelectedBatchId(newBatchId)

      const chunkTasks = []
      for (let i = 0; i < totalChunks; i += 1) {
        const slice = files.slice(i * chunkSize, (i + 1) * chunkSize)
        const idemKeys = slice.map(
          (f, idx) => `${newBatchId}:c${i}:i${idx}:${f.name}:${f.size}`
        )
        chunkTasks.push({ chunkIndex: i, files: slice, idemKeys })
      }

      const { uploadedFiles, failedTasks } = await runChunkedUpload(newBatchId, chunkTasks, files.length)
      if (failedTasks.length > 0) {
        setInterruptedUpload({ batchId: newBatchId, failedTasks, totalFiles: files.length })
        setError(
          `Upload interrupted: ${uploadedFiles}/${files.length} files uploaded; ${failedTasks.length} chunk(s) can be resumed without duplicating already-uploaded files.`
        )
      } else {
        setBanner(
          `Streamed all ${uploadedFiles} document(s) across ${totalChunks} chunk(s) into persistent batch ${newBatchId}. Background processing is running.`
        )
      }
      await loadBatches(true)
      await loadBatchDetail(newBatchId)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Batch upload failed')
    } finally {
      setUploading(false)
    }
  }

  const handleResumeInterruptedUpload = async () => {
    if (!interruptedUpload || uploading) return
    setUploading(true)
    setError(null)
    try {
      const { batchId, failedTasks, totalFiles } = interruptedUpload
      const res = await runChunkedUpload(batchId, failedTasks, totalFiles)
      if (res.failedTasks.length === 0) {
        setInterruptedUpload(null)
        setBanner(`Resumed and completed remaining chunks for batch ${batchId}.`)
      } else {
        setInterruptedUpload({ batchId, failedTasks: res.failedTasks, totalFiles })
        setError(`${res.failedTasks.length} chunk(s) still failed. Retry again when connection stabilizes.`)
      }
      await loadBatches(true)
      await loadBatchDetail(batchId)
    } finally {
      setUploading(false)
    }
  }

  const batchSummary = batchDetail?.batch
  const counts = batchSummary?.counts || {}
  const allDocs = batchDetail?.documents || []

  const filteredDocs = useMemo(() => {
    const term = searchTerm.trim().toLowerCase()
    return allDocs.filter((doc) => {
      if (statusFilter === 'exceptions') {
        if (doc.status !== 'Needs Attention' && !doc.is_duplicate && doc.conflict_count === 0) {
          return false
        }
      } else if (statusFilter === 'duplicates') {
        if (!doc.is_duplicate) return false
      } else if (statusFilter !== 'all' && doc.status !== statusFilter) {
        return false
      }
      if (!term) return true
      return (
        doc.filename.toLowerCase().includes(term) ||
        (doc.document_type || '').toLowerCase().includes(term) ||
        (doc.failure_reason || '').toLowerCase().includes(term)
      )
    })
  }, [allDocs, statusFilter, searchTerm])

  const eligibleVisibleDocs = useMemo(
    () => filteredDocs.filter((d) => d.status === 'Ready for Approval' && d.eligible_for_bulk_approval),
    [filteredDocs]
  )

  const toggleDocSelection = (docRecordId) => {
    setSelectedDocIds((prev) =>
      prev.includes(docRecordId) ? prev.filter((id) => id !== docRecordId) : [...prev, docRecordId]
    )
  }

  const handleSelectAllVisible = () => {
    const visibleIds = filteredDocs.map((d) => d.doc_record_id)
    const allSelected = visibleIds.length > 0 && visibleIds.every((id) => selectedDocIds.includes(id))
    setSelectedDocIds(allSelected ? [] : visibleIds)
  }

  const openApprovalConfirmation = async (mode) => {
    if (!selectedBatchId) return
    setActionLoading(true)
    setError(null)
    try {
      const payload =
        mode === 'all_eligible'
          ? { mode: 'all_eligible', doc_record_ids: [] }
          : { mode: 'selected', doc_record_ids: selectedDocIds }
      const preview = await previewBatchApproval(selectedBatchId, payload)
      setApprovalModal({ mode, doc_record_ids: selectedDocIds, preview })
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to compute batch approval scope')
    } finally {
      setActionLoading(false)
    }
  }

  const executeConfirmedApproval = async () => {
    if (!approvalModal || !selectedBatchId) return
    setActionLoading(true)
    setError(null)
    try {
      const res = await approveBatch(selectedBatchId, {
        mode: approvalModal.mode,
        doc_record_ids: approvalModal.doc_record_ids,
        confirm: true,
      })
      setApproveResult(res)
      setApprovalModal(null)
      setSelectedDocIds([])
      setBanner(
        `Batch commit complete: ${res.approved_count} approved, ${res.failed_count} failed, ${res.skipped_count} skipped.`
      )
      await loadBatchDetail(selectedBatchId)
      await loadBatches(true)
      onGraphUpdated?.()
    } catch (err) {
      setError(err.response?.data?.detail || 'Batch approval failed')
    } finally {
      setActionLoading(false)
    }
  }

  const handleRetryFailed = async () => {
    if (!selectedBatchId) return
    setActionLoading(true)
    setError(null)
    try {
      const res = await retryFailedBatch(selectedBatchId)
      setBanner(`Re-queued ${res.requeued} failed document(s) for retry.`)
      await loadBatchDetail(selectedBatchId)
    } catch (err) {
      setError(err.response?.data?.detail || 'Retry failed')
    } finally {
      setActionLoading(false)
    }
  }

  const handleResumeBatch = async () => {
    if (!selectedBatchId) return
    setActionLoading(true)
    setError(null)
    try {
      const res = await resumeBatchJob(selectedBatchId)
      setBanner(`Resumed batch (${res.resumed_documents} pending document(s) re-queued).`)
      await loadBatchDetail(selectedBatchId)
    } catch (err) {
      setError(err.response?.data?.detail || 'Resume failed')
    } finally {
      setActionLoading(false)
    }
  }

  const handleConfirmReject = async (e) => {
    e.preventDefault()
    if (!selectedBatchId || selectedDocIds.length === 0 || rejectReason.trim().length < 3) return
    setActionLoading(true)
    setError(null)
    try {
      const res = await rejectBatchDocs(selectedBatchId, {
        doc_record_ids: selectedDocIds,
        reason: rejectReason.trim(),
      })
      setRejectModalOpen(false)
      setRejectReason('')
      setSelectedDocIds([])
      setBanner(`Rejected ${res.rejected_count} selected document(s).`)
      await loadBatchDetail(selectedBatchId)
    } catch (err) {
      setError(err.response?.data?.detail || 'Reject failed')
    } finally {
      setActionLoading(false)
    }
  }

  const handleOpenInspect = async (docRecordId) => {
    if (!selectedBatchId) return
    setActionLoading(true)
    setError(null)
    try {
      const doc = await fetchBatchDocument(selectedBatchId, docRecordId)
      setInspectDoc(doc)
      setInspectDraft(doc.preview ? JSON.parse(JSON.stringify(doc.preview)) : null)
      setClearDupChecked(false)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to load document review details')
    } finally {
      setActionLoading(false)
    }
  }

  const handleSaveResolution = async () => {
    if (!selectedBatchId || !inspectDoc || !inspectDraft) return
    setActionLoading(true)
    setError(null)
    try {
      const updated = await resolveBatchDocument(
        selectedBatchId,
        inspectDoc.doc_record_id,
        inspectDraft,
        clearDupChecked
      )
      setInspectDoc(updated)
      setInspectDraft(updated.preview ? JSON.parse(JSON.stringify(updated.preview)) : null)
      setBanner(
        `Updated "${updated.filename}" (${updated.status}). Re-evaluated by AI Batch Review Agent.`
      )
      await loadBatchDetail(selectedBatchId)
      await loadBatches(true)
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to save document resolution')
    } finally {
      setActionLoading(false)
    }
  }

  const processingActiveCount = (counts.queued || 0) + (counts.processing || 0)
  const allowedExts = batchConfig.allowed_extensions?.length
    ? batchConfig.allowed_extensions
    : DEFAULT_ACCEPTED_EXTS

  const statTiles = [
    { key: 'all', label: 'Total Uploaded', value: counts.total_uploaded || 0, cls: 'text-slate-100' },
    { key: 'Queued', label: 'Queued', value: counts.queued || 0, cls: 'text-slate-300' },
    { key: 'Processing', label: 'Processing', value: processingActiveCount, cls: 'text-cyan-300' },
    { key: 'completed_ro', label: 'Processed', value: counts.completed || 0, cls: 'text-slate-200', noFilter: true },
    { key: 'Ready for Approval', label: 'Eligible', value: counts.ready_for_approval || 0, cls: 'text-emerald-300' },
    { key: 'Needs Attention', label: 'Awaiting Review', value: counts.needs_attention || 0, cls: 'text-amber-300' },
    { key: 'Failed', label: 'Failed', value: counts.failed || 0, cls: 'text-rose-300' },
    { key: 'duplicates', label: 'Duplicates', value: counts.duplicates || 0, cls: 'text-amber-300' },
    { key: 'Approved', label: 'Approved', value: counts.approved || 0, cls: 'text-emerald-400' },
    { key: 'Rejected', label: 'Rejected', value: counts.rejected || 0, cls: 'text-rose-400' },
  ]

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-slate-100">
            AI Batch Review & Scalable Bulk Upload Dashboard
          </h2>
          <p className="text-sm text-slate-400 mt-0.5">
            No fixed total-file-count cap: stream large batches in configurable chunks with bounded concurrency, persistent background workers, 6-dimension AI review, and Relate approval.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {queueStatus && (
            <div className="rounded-lg bg-[#111827] border border-slate-800 px-3 py-1.5 text-[11px] font-mono text-slate-300 flex items-center gap-2">
              <span>Workers: {queueStatus.inflight_workers}/{queueStatus.worker_count}</span>
              <span>·</span>
              <span>Queue: {queueStatus.global_pending}/{queueStatus.max_inflight_queue}</span>
              {queueStatus.backpressure_active && (
                <span className="text-amber-300 font-semibold">(Backpressure Active)</span>
              )}
            </div>
          )}
          {batches.length > 0 && (
            <select
              value={selectedBatchId || ''}
              onChange={(e) => setSelectedBatchId(e.target.value)}
              className="rounded-lg bg-[#111827] border border-slate-700 px-3 py-2 text-xs text-slate-200"
            >
              {batches.map((b) => (
                <option key={b.batch_id} value={b.batch_id}>
                  {b.batch_id} · {b.status} ({b.counts?.total_uploaded || 0} docs)
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            onClick={() => selectedBatchId && loadBatchDetail(selectedBatchId)}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {/* Multi-file Large Batch Upload Zone */}
      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDragActive(true)
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragActive(false)
          if (e.dataTransfer?.files?.length) handleUploadFiles(e.dataTransfer.files)
        }}
        className={`rounded-xl border-2 border-dashed p-5 transition-colors flex flex-wrap items-center justify-between gap-4 ${
          dragActive
            ? 'border-cyan-400 bg-cyan-500/10'
            : 'border-slate-800 bg-[#111827] hover:border-slate-700'
        }`}
      >
        <div className="flex items-center gap-4">
          <div className="w-11 h-11 rounded-xl bg-cyan-500/15 border border-cyan-500/30 flex items-center justify-center text-cyan-400">
            <Upload className="w-5 h-5" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-slate-100">
              Drop Any Number of Engineering Documents (PDF, DOCX, XLSX, CSV, TXT, JSON, DXF, SVG)
            </h3>
            <p className="text-xs text-slate-400 mt-0.5">
              Configurable chunked upload ({batchConfig.upload_chunk_size} files/chunk, up to {batchConfig.max_concurrent_uploads} concurrent) into persistent SQLite workers ({batchConfig.worker_count} workers).
            </p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={allowedExts.join(',')}
            onChange={(e) => {
              if (e.target.files?.length) handleUploadFiles(e.target.files)
              e.target.value = ''
            }}
            className="hidden"
          />
          {interruptedUpload && (
            <button
              type="button"
              disabled={uploading}
              onClick={handleResumeInterruptedUpload}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-xs font-semibold text-white cursor-pointer"
            >
              <Play className="w-4 h-4" />
              <span>Resume Interrupted Upload ({interruptedUpload.failedTasks.length} chunk(s))</span>
            </button>
          )}
          <button
            type="button"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-50 text-xs font-semibold text-white cursor-pointer"
          >
            {uploading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
            <span>{uploading ? 'Streaming Chunks...' : 'Select Documents (No Total Cap)'}</span>
          </button>
        </div>
      </div>

      {uploading && (
        <div className="rounded-xl bg-[#111827] border border-cyan-500/40 p-4 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
            <span>
              <strong>Upload Progress:</strong> Chunk {uploadProgress.completedChunks}/{uploadProgress.chunks} ·{' '}
              {uploadProgress.uploaded}/{uploadProgress.total} files · {uploadProgress.activeWorkers} active stream(s)
              {uploadProgress.backpressureWaits > 0 ? ` · ${uploadProgress.backpressureWaits} backpressure wait(s)` : ''}
            </span>
            <span className="font-mono text-cyan-300">
              {Math.round((uploadProgress.uploaded / Math.max(1, uploadProgress.total)) * 100)}%
            </span>
          </div>
          <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
            <div
              className="h-full bg-cyan-500 transition-all"
              style={{
                width: `${Math.round((uploadProgress.uploaded / Math.max(1, uploadProgress.total)) * 100)}%`,
              }}
            />
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="text-rose-300 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {banner && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3.5 text-xs text-emerald-200 flex items-center justify-between">
          <span>{banner}</span>
          <button type="button" onClick={() => setBanner(null)} className="text-emerald-300 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {batchSummary && (
        <>
          {/* Progress + Counters */}
          <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                <Layers className="w-4 h-4 text-cyan-400" />
                <span className="text-sm font-semibold text-slate-100 font-mono">
                  {batchSummary.batch_id}
                </span>
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-cyan-300">
                  {batchSummary.status}
                </span>
              </div>
              <div className="flex items-center gap-4 text-xs text-slate-400">
                <span>
                  Progress:{' '}
                  <strong className="text-slate-100 font-mono">{batchSummary.progress_percent}%</strong>
                </span>
                <button
                  type="button"
                  onClick={() => setShowBatchDetailsPanel((p) => !p)}
                  className="text-cyan-400 hover:text-cyan-300 font-medium cursor-pointer"
                >
                  {showBatchDetailsPanel ? 'Hide Batch Details' : 'View Batch Details'}
                </button>
              </div>
            </div>

            <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-gradient-to-r from-cyan-500 to-emerald-500 transition-all"
                style={{ width: `${batchSummary.progress_percent || 0}%` }}
              />
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 lg:grid-cols-10 gap-2">
              {statTiles.map((tile) => {
                const active = !tile.noFilter && statusFilter === tile.key
                return (
                  <button
                    key={tile.key}
                    type="button"
                    disabled={tile.noFilter}
                    onClick={() => !tile.noFilter && setStatusFilter(tile.key)}
                    className={`rounded-lg border p-2.5 text-left transition-colors ${
                      active
                        ? 'bg-cyan-500/10 border-cyan-500/50'
                        : 'bg-[#090e1a] border-slate-800 hover:border-slate-700'
                    } ${tile.noFilter ? 'cursor-default' : 'cursor-pointer'}`}
                  >
                    <div className="text-[10px] text-slate-400 truncate">{tile.label}</div>
                    <div className={`text-lg font-bold font-mono mt-0.5 ${tile.cls}`}>
                      {tile.value}
                    </div>
                  </button>
                )
              })}
            </div>

            {showBatchDetailsPanel && (
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs text-slate-300 grid grid-cols-1 sm:grid-cols-3 gap-3 font-mono">
                <div>Workspace: {batchSummary.workspace_id}</div>
                <div>Created: {batchSummary.created_at}</div>
                <div>Updated: {batchSummary.updated_at}</div>
                <div>Completed: {batchSummary.completed_at || 'In Progress'}</div>
                <div>Last Error: {batchSummary.last_error || 'None'}</div>
                <div>Eligible Right Now: {counts.ready_for_approval || 0}</div>
              </div>
            )}
          </div>

          {/* Bulk Actions Toolbar */}
          <div className="rounded-xl bg-[#111827] border border-slate-800 p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={actionLoading || (counts.ready_for_approval || 0) === 0}
                onClick={() => openApprovalConfirmation('all_eligible')}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-xs font-semibold text-white cursor-pointer"
              >
                <ShieldCheck className="w-4 h-4" />
                <span>ACCEPT ALL ELIGIBLE ({counts.ready_for_approval || 0})</span>
              </button>

              <button
                type="button"
                disabled={actionLoading || selectedDocIds.length === 0}
                onClick={() => openApprovalConfirmation('selected')}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-40 text-xs font-semibold text-white cursor-pointer"
              >
                <FileCheck2 className="w-3.5 h-3.5" />
                <span>ACCEPT SELECTED ({selectedDocIds.length})</span>
              </button>

              <button
                type="button"
                onClick={() => setStatusFilter('exceptions')}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-amber-500/40 bg-amber-500/15 hover:bg-amber-500/25 text-xs font-semibold text-amber-200 cursor-pointer"
              >
                <FileWarning className="w-3.5 h-3.5" />
                <span>REVIEW ALL EXCEPTIONS ({counts.needs_attention || 0})</span>
              </button>

              <button
                type="button"
                disabled={actionLoading || (counts.failed || 0) === 0}
                onClick={handleRetryFailed}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 disabled:opacity-40 text-xs text-slate-200 cursor-pointer"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>RETRY FAILED ({counts.failed || 0})</span>
              </button>

              <button
                type="button"
                disabled={actionLoading || selectedDocIds.length === 0}
                onClick={() => setRejectModalOpen(true)}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-rose-500/40 bg-rose-500/15 hover:bg-rose-500/25 disabled:opacity-40 text-xs font-semibold text-rose-200 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>REJECT SELECTED</span>
              </button>

              {(batchSummary.status === 'processing' || (counts.queued || 0) > 0) && (
                <button
                  type="button"
                  disabled={actionLoading}
                  onClick={handleResumeBatch}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-cyan-500/40 text-xs text-cyan-300 hover:bg-cyan-500/10 cursor-pointer"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>Resume Pending</span>
                </button>
              )}
            </div>

            <div className="flex items-center gap-2">
              <input
                type="text"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                placeholder="Filter filename or error..."
                className="rounded-lg bg-[#090e1a] border border-slate-700 px-3 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:outline-none focus:border-cyan-500"
              />
              {statusFilter !== 'all' && (
                <button
                  type="button"
                  onClick={() => setStatusFilter('all')}
                  className="text-xs text-cyan-400 hover:text-cyan-300 cursor-pointer"
                >
                  Clear filter
                </button>
              )}
            </div>
          </div>

          {approveResult && (
            <div className="rounded-xl bg-[#111827] border border-slate-700 p-4 space-y-2 text-xs">
              <div className="flex items-center justify-between font-semibold text-slate-200">
                <span>
                  Per-Document Relate Commit Report ({approveResult.approved_count} Approved ·{' '}
                  {approveResult.failed_count} Failed · {approveResult.skipped_count} Skipped)
                </span>
                <button
                  type="button"
                  onClick={() => setApproveResult(null)}
                  className="text-slate-400 hover:text-slate-200 cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
              <div className="max-h-40 overflow-y-auto space-y-1">
                {approveResult.results.map((r) => (
                  <div
                    key={r.doc_record_id}
                    className="flex items-center justify-between rounded bg-[#090e1a] px-2.5 py-1.5 font-mono"
                  >
                    <span className="text-slate-200 truncate">{r.filename}</span>
                    <span
                      className={
                        r.status === 'approved'
                          ? 'text-emerald-300'
                          : r.status === 'failed'
                            ? 'text-rose-300'
                            : 'text-amber-300'
                      }
                    >
                      {r.status}
                      {r.status === 'approved'
                        ? ` (+${r.ingested_entities} entities, +${r.ingested_relationships} rels)`
                        : r.error
                          ? `: ${r.error}`
                          : ''}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Batch Documents Table */}
          <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[#0d1424] border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="p-3 w-9">
                      <input
                        type="checkbox"
                        checked={
                          filteredDocs.length > 0 &&
                          filteredDocs.every((d) => selectedDocIds.includes(d.doc_record_id))
                        }
                        onChange={handleSelectAllVisible}
                        className="accent-cyan-500"
                      />
                    </th>
                    <th className="p-3">Document</th>
                    <th className="p-3">Type</th>
                    <th className="p-3">Lifecycle Status</th>
                    <th className="p-3">Entities / Rels / Conflicts</th>
                    <th className="p-3">Execution</th>
                    <th className="p-3">AI Review Finding</th>
                    <th className="p-3 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {filteredDocs.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="p-8 text-center text-slate-500">
                        No documents match the current filter.
                      </td>
                    </tr>
                  ) : (
                    filteredDocs.map((doc) => {
                      const blocking = doc.review?.blocking_reasons || []
                      const reasonText = doc.failure_reason || doc.rejection_reason || blocking[0] || doc.review?.summary || ''
                      return (
                        <tr key={doc.doc_record_id} className="hover:bg-slate-800/30">
                          <td className="p-3">
                            <input
                              type="checkbox"
                              checked={selectedDocIds.includes(doc.doc_record_id)}
                              onChange={() => toggleDocSelection(doc.doc_record_id)}
                              className="accent-cyan-500"
                            />
                          </td>
                          <td className="p-3">
                            <div className="font-medium text-slate-100">{doc.filename}</div>
                            <div className="text-[10px] font-mono text-slate-500 flex items-center gap-2">
                              <span>{doc.doc_record_id}</span>
                              {doc.is_duplicate && (
                                <span className="px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-300">
                                  DUPLICATE
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="p-3 font-mono text-slate-300">
                            {doc.document_type || 'pending'}
                          </td>
                          <td className="p-3">
                            <span
                              className={`inline-block text-[10px] font-mono px-2 py-0.5 rounded border ${
                                STATUS_STYLES[doc.status] || STATUS_STYLES.Uploaded
                              }`}
                            >
                              {doc.status}
                            </span>
                            <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                              stage: {doc.last_stage}
                            </div>
                          </td>
                          <td className="p-3 font-mono">
                            <span className="text-cyan-300">{doc.entity_count}</span> /{' '}
                            <span className="text-emerald-300">{doc.relationship_count}</span> /{' '}
                            <span className={doc.conflict_count > 0 ? 'text-rose-400 font-bold' : 'text-slate-400'}>
                              {doc.conflict_count}
                            </span>
                          </td>
                          <td className="p-3 font-mono text-[11px] text-slate-400">
                            <div>{doc.duration_ms}ms</div>
                            <div>retries: {doc.retry_count}</div>
                          </td>
                          <td className="p-3 max-w-xs">
                            <p className="text-slate-400 line-clamp-2">{reasonText || '—'}</p>
                          </td>
                          <td className="p-3 text-right">
                            <button
                              type="button"
                              onClick={() => handleOpenInspect(doc.doc_record_id)}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-700 hover:border-cyan-500/50 text-slate-200 hover:text-cyan-300 cursor-pointer"
                            >
                              <Eye className="w-3.5 h-3.5" />
                              <span>Inspect</span>
                            </button>
                          </td>
                        </tr>
                      )
                    })
                  )}
                </tbody>
              </table>
            </div>
            {eligibleVisibleDocs.length > 0 && (
              <div className="px-4 py-2.5 bg-[#0d1424] border-t border-slate-800 text-[11px] text-slate-400 flex items-center justify-between">
                <span>
                  {eligibleVisibleDocs.length} visible document(s) currently pass all 6 AI review dimensions and approval policy checks.
                </span>
                <button
                  type="button"
                  onClick={() => setSelectedDocIds(eligibleVisibleDocs.map((d) => d.doc_record_id))}
                  className="text-cyan-400 hover:text-cyan-300 cursor-pointer"
                >
                  Select All Visible Eligible
                </button>
              </div>
            )}
          </div>
        </>
      )}

      {!batchSummary && (
        <div className="rounded-xl border border-dashed border-slate-800 bg-[#0d1424]/50 p-10 text-center space-y-2">
          <Clock className="w-8 h-8 text-cyan-400 mx-auto" />
          <h3 className="text-sm font-semibold text-slate-200">No batch jobs created yet</h3>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Upload a multi-file batch above to run persistent background extraction, 6-dimension AI quality review, and policy-gated bulk Relate approval.
          </p>
        </div>
      )}

      {/* Bulk Approval Scope Confirmation Modal */}
      {approvalModal && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="max-w-xl w-full rounded-xl bg-[#111827] border border-slate-700 p-5 space-y-4 shadow-2xl">
            <div className="flex items-start justify-between">
              <div>
                <h3 className="text-base font-semibold text-slate-100">
                  Confirm Relate Graph Bulk Approval
                </h3>
                <p className="text-xs font-mono text-slate-400 mt-0.5">
                  Scope: workspace={approvalModal.preview.workspace_id} · batch=
                  {approvalModal.preview.batch_id} · mode={approvalModal.preview.mode}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setApprovalModal(null)}
                className="text-slate-400 hover:text-slate-200 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-2.5">
                <div className="text-slate-400">Eligible Docs</div>
                <div className="text-lg font-mono font-bold text-emerald-300">
                  {approvalModal.preview.eligible_count}
                </div>
              </div>
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-2.5">
                <div className="text-slate-400">Excluded Docs</div>
                <div className="text-lg font-mono font-bold text-amber-300">
                  {approvalModal.preview.excluded_count}
                </div>
              </div>
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-2.5">
                <div className="text-slate-400">Entities to Write</div>
                <div className="text-lg font-mono font-bold text-cyan-300">
                  {approvalModal.preview.total_entities}
                </div>
              </div>
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-2.5">
                <div className="text-slate-400">Rels to Write</div>
                <div className="text-lg font-mono font-bold text-slate-100">
                  {approvalModal.preview.total_relationships}
                </div>
              </div>
            </div>

            {approvalModal.preview.warnings?.length > 0 && (
              <div className="rounded-lg bg-amber-500/10 border border-amber-500/40 p-3 text-xs text-amber-200 space-y-1">
                <div className="font-semibold flex items-center gap-1.5">
                  <AlertTriangle className="w-3.5 h-3.5" />
                  <span>Policy Warnings</span>
                </div>
                {approvalModal.preview.warnings.map((w, idx) => (
                  <div key={idx}>• {w}</div>
                ))}
              </div>
            )}

            {approvalModal.preview.excluded_docs?.length > 0 && (
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs space-y-1 max-h-36 overflow-y-auto">
                <div className="font-semibold text-slate-300">
                  Excluded from Bulk Approval ({approvalModal.preview.excluded_docs.length})
                </div>
                {approvalModal.preview.excluded_docs.map((ex, idx) => (
                  <div key={idx} className="text-slate-400 font-mono">
                    {ex.filename} — {ex.reason}
                  </div>
                ))}
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setApprovalModal(null)}
                className="px-3.5 py-2 rounded-lg border border-slate-700 text-xs text-slate-300 hover:bg-slate-800 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={actionLoading || approvalModal.preview.eligible_count === 0}
                onClick={executeConfirmedApproval}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-xs font-semibold text-white cursor-pointer"
              >
                {actionLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <CheckCircle2 className="w-4 h-4" />}
                <span>Commit Approved Knowledge to Relate</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Reject Reason Modal */}
      {rejectModalOpen && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <form
            onSubmit={handleConfirmReject}
            className="max-w-md w-full rounded-xl bg-[#111827] border border-slate-700 p-5 space-y-4"
          >
            <h3 className="text-base font-semibold text-slate-100">
              Reject {selectedDocIds.length} Selected Document(s)
            </h3>
            <textarea
              required
              minLength={3}
              value={rejectReason}
              onChange={(e) => setRejectReason(e.target.value)}
              placeholder="Enter mandatory rejection reason (min 3 chars)..."
              rows={3}
              className="w-full rounded-lg bg-[#090e1a] border border-slate-700 p-2.5 text-xs text-slate-100 focus:outline-none focus:border-rose-500"
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setRejectModalOpen(false)}
                className="px-3 py-1.5 rounded-lg border border-slate-700 text-xs text-slate-300 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={actionLoading || rejectReason.trim().length < 3}
                className="px-3.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-xs font-semibold text-white cursor-pointer"
              >
                Confirm Rejection
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Exception & AI Review Inspector Modal */}
      {inspectDoc && (
        <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4 overflow-y-auto">
          <div className="max-w-3xl w-full rounded-xl bg-[#111827] border border-slate-700 p-5 space-y-4 max-h-[90vh] overflow-y-auto">
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="flex items-center gap-2">
                  <ShieldAlert className="w-4 h-4 text-cyan-400" />
                  <h3 className="text-base font-semibold text-slate-100">{inspectDoc.filename}</h3>
                  <span
                    className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                      STATUS_STYLES[inspectDoc.status] || STATUS_STYLES.Uploaded
                    }`}
                  >
                    {inspectDoc.status}
                  </span>
                </div>
                <p className="text-xs font-mono text-slate-400 mt-0.5">
                  Record: {inspectDoc.doc_record_id} · Entities: {inspectDoc.entity_count} · Rels:{' '}
                  {inspectDoc.relationship_count}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setInspectDoc(null)}
                className="text-slate-400 hover:text-slate-200 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {inspectDoc.review && (
              <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3.5 space-y-3">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-slate-200">
                    AI Batch Review Agent — 6 Dimensions
                  </span>
                  <span className="font-mono text-slate-400">
                    Confidence: {Math.round((inspectDoc.review.classification_confidence || 0) * 100)}%
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {inspectDoc.review.dimensions?.map((dim) => (
                    <div
                      key={dim.name}
                      className="rounded border border-slate-800 bg-[#111827] p-2.5 space-y-1 text-xs"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-medium text-slate-200">{dim.name}</span>
                        <DimensionBadge status={dim.status} />
                      </div>
                      {dim.findings?.length > 0 ? (
                        <ul className="text-[11px] text-slate-400 list-disc pl-4 space-y-0.5">
                          {dim.findings.map((f, i) => (
                            <li key={i}>{f}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="text-[11px] text-slate-500">All checks passed.</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {inspectDraft && (
              <div className="space-y-3 text-xs">
                <div className="flex flex-wrap items-center gap-3">
                  <label className="text-slate-400">
                    Confirmed Document Type:
                    <select
                      value={inspectDraft.document_type || ''}
                      onChange={(e) =>
                        setInspectDraft((prev) => ({
                          ...prev,
                          document_type: e.target.value,
                          confirmed_document_type: e.target.value,
                        }))
                      }
                      className="ml-2 rounded bg-[#090e1a] border border-slate-700 px-2 py-1 text-slate-200"
                    >
                      {[
                        'pid',
                        'pfd',
                        'datasheet',
                        'line_list',
                        'hazop',
                        'sop',
                        'maintenance_report',
                        'inspection_report',
                        'engineering_doc',
                      ].map((dt) => (
                        <option key={dt} value={dt}>
                          {dt}
                        </option>
                      ))}
                    </select>
                  </label>

                  {inspectDoc.is_duplicate && (
                    <label className="inline-flex items-center gap-1.5 text-amber-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={clearDupChecked}
                        onChange={(e) => setClearDupChecked(e.target.checked)}
                        className="accent-amber-500"
                      />
                      <span>Override duplicate hash warning and mark as intentional revision</span>
                    </label>
                  )}
                </div>

                {inspectDraft.relationships?.some((r) => r.review_status === 'uncertain') && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 space-y-2">
                    <div className="font-semibold text-amber-200">
                      Uncertain Relationships Requiring Human Verification
                    </div>
                    {inspectDraft.relationships.map((rel, rIdx) => (
                      <div
                        key={rIdx}
                        className="flex items-center justify-between gap-2 rounded bg-[#090e1a] px-2.5 py-1.5 font-mono"
                      >
                        <span className="text-slate-200">
                          {rel.source} ─[{rel.relationship}]→ {rel.target}
                        </span>
                        <label className="inline-flex items-center gap-1 text-emerald-300 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={rel.review_status === 'verified' && rel.approved !== false}
                            onChange={(e) =>
                              setInspectDraft((prev) => {
                                const next = [...prev.relationships]
                                next[rIdx] = {
                                  ...next[rIdx],
                                  review_status: e.target.checked ? 'verified' : 'uncertain',
                                  approved: e.target.checked,
                                }
                                return { ...prev, relationships: next }
                              })
                            }
                          />
                          <span>Verify & Approve</span>
                        </label>
                      </div>
                    ))}
                  </div>
                )}

                {inspectDraft.conflicts?.length > 0 && (
                  <div className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-3 space-y-2">
                    <div className="font-semibold text-rose-200">
                      Conflicting Specifications ({inspectDraft.conflicts.length})
                    </div>
                    {inspectDraft.conflicts.map((cf, cIdx) => (
                      <div
                        key={cIdx}
                        className="flex items-center justify-between gap-2 rounded bg-[#090e1a] px-2.5 py-1.5"
                      >
                        <span className="text-slate-200 font-mono">
                          {cf.equipment_id} · {cf.field_name}: existing=&quot;{cf.existing_value}&quot; vs new=&quot;
                          {cf.incoming_value}&quot;
                        </span>
                        <label className="inline-flex items-center gap-1 text-emerald-300 cursor-pointer shrink-0">
                          <input
                            type="checkbox"
                            checked={Boolean(cf.approved)}
                            onChange={(e) =>
                              setInspectDraft((prev) => {
                                const next = [...prev.conflicts]
                                next[cIdx] = { ...next[cIdx], approved: e.target.checked }
                                return { ...prev, conflicts: next }
                              })
                            }
                          />
                          <span>Approve Update</span>
                        </label>
                      </div>
                    ))}
                  </div>
                )}

                <div className="flex justify-end gap-2 pt-2">
                  <button
                    type="button"
                    onClick={() => setInspectDoc(null)}
                    className="px-3.5 py-2 rounded-lg border border-slate-700 text-slate-300 cursor-pointer"
                  >
                    Close
                  </button>
                  <button
                    type="button"
                    disabled={actionLoading}
                    onClick={handleSaveResolution}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white font-semibold cursor-pointer"
                  >
                    {actionLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <XCircle className="w-4 h-4 hidden" />}
                    <span>Save & Re-Run AI Review</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
