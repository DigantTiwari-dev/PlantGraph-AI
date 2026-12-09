import React, { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  Ban,
  Check,
  CheckCircle2,
  Eye,
  FileText,
  FileUp,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  UploadCloud,
  X,
} from 'lucide-react'
import {
  confirmIngestion,
  deleteDocument,
  fetchDocumentDetail,
  fetchDocuments,
  reclassifyDocument,
  rejectDocument,
  uploadDocuments,
} from '../services/api'
import { SeverityBadge, StatusBadge } from '../components/StatusBadge'

const DOC_TYPES = [
  'pid',
  'pfd',
  'datasheet',
  'line_list',
  'hazop',
  'sop',
  'maintenance_report',
  'inspection_report',
  'generic_engineering',
]

const EQUIPMENT_TYPES = [
  'Tank',
  'Pump',
  'Valve',
  'Filter',
  'Pipeline',
  'Instrument',
  'ProcessUnit',
  'Compressor',
  'HeatExchanger',
  'Equipment',
]
const REL_TYPES = ['FEEDS', 'DISCHARGES_TO', 'CONNECTED_TO', 'MEASURED_BY', 'CONTROLLED_BY']

export default function IngestionPage({ onGraphUpdated }) {
  const fileInputRef = useRef(null)
  const [dragging, setDragging] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadProgress, setUploadProgress] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const [error, setError] = useState(null)
  const [preview, setPreview] = useState(null)
  const [ingestResult, setIngestResult] = useState(null)
  const [documents, setDocuments] = useState([])
  const [batchQueue, setBatchQueue] = useState([])
  const [uploadErrors, setUploadErrors] = useState([])
  const [reclassifying, setReclassifying] = useState(false)
  const [evidenceModal, setEvidenceModal] = useState(null)

  const loadDocuments = async () => {
    try {
      const docs = await fetchDocuments()
      setDocuments(docs)
    } catch {
      // handled gracefully
    }
  }

  useEffect(() => {
    loadDocuments()
  }, [])

  const handleFiles = async (fileList) => {
    const selected = Array.from(fileList || []).filter(Boolean)
    if (selected.length === 0) return
    setError(null)
    setUploadErrors([])
    setIngestResult(null)
    setPreview(null)
    setUploading(true)
    setUploadProgress(0)
    try {
      const data = await uploadDocuments(selected, (evt) => {
        if (evt.total) {
          setUploadProgress(Math.round((evt.loaded / evt.total) * 100))
        }
      })
      const docs = data.documents || []
      setBatchQueue(docs)
      setUploadErrors(data.errors || [])
      if (docs.length > 0) {
        setPreview(docs[0])
      }
      await loadDocuments()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Upload & extraction failed')
    } finally {
      setUploading(false)
    }
  }

  const handleOpenDocument = async (docId) => {
    setError(null)
    setIngestResult(null)
    try {
      const detail = await fetchDocumentDetail(docId)
      if (detail.draft_preview) {
        setPreview(detail.draft_preview)
      } else {
        setPreview({
          document_id: detail.id,
          filename: detail.filename,
          document_type: detail.document_type,
          source_path: detail.source_path,
          file_size_bytes: detail.file_size_bytes || detail.extracted_text.length,
          extraction_method: detail.extraction_method || 'stored_document',
          ocr_used: false,
          processing_status: detail.processing_status,
          workspace_id: detail.workspace_id,
          warnings: detail.warnings || [],
          extracted_text_preview: (detail.extracted_text || '').slice(0, 1200),
          extracted_text: detail.extracted_text || '',
          entities: [],
          relationships: [],
          maintenance_records: [],
          safety_notes: [],
        })
      }
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to load document')
    }
  }

  const handleDeleteDocument = async (docId, filename) => {
    setError(null)
    try {
      await deleteDocument(docId)
      if (preview?.document_id === docId) {
        setPreview(null)
      }
      setBatchQueue((prev) => prev.filter((d) => d.document_id !== docId))
      await loadDocuments()
      onGraphUpdated?.()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || `Failed to delete ${filename}`)
    }
  }

  const updateCollectionItem = (collectionKey, idx, patch) => {
    setPreview((prev) => ({
      ...prev,
      [collectionKey]: (prev[collectionKey] || []).map((item, i) =>
        i === idx ? { ...item, ...patch } : item
      ),
    }))
  }

  const setApproval = (collectionKey, idx, status) => {
    const approved = status === 'approved'
    updateCollectionItem(collectionKey, idx, {
      approval_status: status,
      include: approved,
      ...(collectionKey === 'relationships' ? { verified: approved } : {}),
    })
  }

  const approveAllVerified = () => {
    setPreview((prev) => ({
      ...prev,
      entities: prev.entities.map((e) =>
        e.confidence !== 'uncertain'
          ? { ...e, approval_status: 'approved', include: true }
          : e
      ),
      relationships: prev.relationships.map((r) =>
        r.confidence !== 'uncertain'
          ? { ...r, approval_status: 'approved', include: true, verified: true }
          : r
      ),
      maintenance_records: prev.maintenance_records.map((m) => ({
        ...m,
        approval_status: 'approved',
        include: true,
      })),
      safety_notes: (prev.safety_notes || []).map((s) => ({
        ...s,
        approval_status: 'approved',
        include: true,
      })),
      hazop_items: (prev.hazop_items || []).map((h) => ({
        ...h,
        approval_status: 'approved',
        include: true,
      })),
      inspection_records: (prev.inspection_records || []).map((i) => ({
        ...i,
        approval_status: 'approved',
        include: true,
      })),
      sop_steps: (prev.sop_steps || []).map((sp) => ({
        ...sp,
        approval_status: 'approved',
        include: true,
      })),
    }))
  }

  const handleReclassify = async (newType) => {
    if (!preview || reclassifying) return
    setReclassifying(true)
    setError(null)
    try {
      const updated = await reclassifyDocument(preview.document_id, newType)
      setPreview(updated)
      await loadDocuments()
    } catch (err) {
      setError(err.response?.data?.detail || 'Reclassification failed')
    } finally {
      setReclassifying(false)
    }
  }

  const setConflictResolution = (idx, resolution) => {
    setPreview((prev) => ({
      ...prev,
      conflicts: (prev.conflicts || []).map((c, i) => (i === idx ? { ...c, resolution } : c)),
    }))
  }

  const toggleResolutionMerge = (idx) => {
    setPreview((prev) => ({
      ...prev,
      resolution_candidates: (prev.resolution_candidates || []).map((c, i) =>
        i === idx
          ? {
              ...c,
              approved_merge: !c.approved_merge,
              resolved_id: !c.approved_merge && c.matched_equipment_id ? c.matched_equipment_id : c.extracted_id,
            }
          : c
      ),
    }))
  }

  const handleRejectDocument = async () => {
    if (!preview) return
    setError(null)
    try {
      await rejectDocument(preview.document_id)
      setPreview(null)
      await loadDocuments()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Failed to reject document')
    }
  }

  const handleConfirm = async () => {
    if (!preview || confirming) return
    setConfirming(true)
    setError(null)
    try {
      const res = await confirmIngestion({
        document_id: preview.document_id,
        filename: preview.filename,
        document_type: preview.document_type,
        source_path: preview.source_path,
        extracted_text: preview.extracted_text,
        document_version: preview.document_version || 1,
        entities: preview.entities,
        relationships: preview.relationships,
        maintenance_records: preview.maintenance_records,
        safety_notes: preview.safety_notes || [],
        hazop_items: preview.hazop_items || [],
        inspection_records: preview.inspection_records || [],
        sop_steps: preview.sop_steps || [],
        resolution_candidates: preview.resolution_candidates || [],
        conflicts: preview.conflicts || [],
      })
      setIngestResult(res)
      await loadDocuments()
      onGraphUpdated?.()
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Ingestion confirmation failed')
    } finally {
      setConfirming(false)
    }
  }

  return (
    <div className="p-6 lg:p-8 max-w-7xl mx-auto space-y-6">
      <div>
        <h2 className="text-xl font-semibold text-slate-100">
          Document Upload & Extraction Review
        </h2>
        <p className="text-sm text-slate-400 mt-0.5">
          Upload P&IDs, datasheets, maintenance reports, CSV, JSON, or Excel files. Review, edit, approve, or reject extracted items before committing verified data to Relate.
        </p>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          handleFiles(e.dataTransfer.files)
        }}
        onClick={() => fileInputRef.current?.click()}
        className={`rounded-xl border-2 border-dashed p-8 text-center transition-colors cursor-pointer ${
          dragging
            ? 'border-cyan-400 bg-cyan-500/10'
            : 'border-slate-700 bg-[#111827] hover:border-slate-600'
        }`}
      >
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".pdf,.csv,.json,.txt,.xlsx"
          className="hidden"
          onChange={(e) => handleFiles(e.target.files)}
        />
        <UploadCloud className="w-9 h-9 text-cyan-400 mx-auto" />
        <p className="mt-3 text-sm font-medium text-slate-200">
          Drag & drop one or more documents here, or click to select
        </p>
        <p className="mt-1 text-xs text-slate-400">
          Supported formats:{' '}
          <span className="font-mono text-slate-300">.pdf, .csv, .json, .txt, .xlsx</span> (max 15 MB each)
        </p>

        {uploading && (
          <div className="mt-4 max-w-sm mx-auto space-y-1.5">
            <div className="h-2 rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-cyan-400 transition-all"
                style={{ width: `${uploadProgress}%` }}
              />
            </div>
            <p className="text-xs text-cyan-300 flex items-center justify-center gap-1.5">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Uploading & extracting ({uploadProgress}%)...
            </p>
          </div>
        )}
      </div>

      {uploadErrors.length > 0 && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200 space-y-1">
          <div className="font-semibold">Some files could not be processed:</div>
          {uploadErrors.map((ue, i) => (
            <div key={i}>
              <span className="font-mono">{ue.filename}</span>: {ue.error}
            </div>
          ))}
        </div>
      )}

      {batchQueue.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl bg-[#111827] border border-slate-800 p-3">
          <span className="text-xs text-slate-400 mr-1">Uploaded batch ({batchQueue.length}):</span>
          {batchQueue.map((item) => (
            <button
              key={item.document_id}
              type="button"
              onClick={() => setPreview(item)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border cursor-pointer ${
                preview?.document_id === item.document_id
                  ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/40'
                  : 'bg-[#090e1a] text-slate-300 border-slate-800 hover:border-slate-700'
              }`}
            >
              {item.filename}
            </button>
          ))}
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {ingestResult && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-5 space-y-2">
          <div className="flex items-center gap-2 text-emerald-300 font-semibold text-sm">
            <CheckCircle2 className="w-5 h-5" />
            <span>Committed Approved Graph Data to Relate ({ingestResult.filename})</span>
          </div>
          <p className="text-xs text-emerald-200/90">
            Ingested {ingestResult.ingested_entities} equipment,{' '}
            {ingestResult.ingested_relationships} relationships,{' '}
            {ingestResult.ingested_maintenance_records} maintenance records,{' '}
            {ingestResult.ingested_safety_notes || 0} safety notes,{' '}
            {ingestResult.ingested_hazop_items || 0} HAZOP hazards,{' '}
            {ingestResult.ingested_inspection_records || 0} inspections, and{' '}
            {ingestResult.ingested_sop_steps || 0} SOP steps.
            {ingestResult.bookmark ? ` Bookmark: ${ingestResult.bookmark}` : ''}
          </p>
        </div>
      )}

      {preview && (
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-6 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
            <div>
              <div className="flex items-center gap-2 flex-wrap">
                <FileUp className="w-4 h-4 text-cyan-400" />
                <h3 className="text-base font-semibold text-slate-100">{preview.filename}</h3>
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-cyan-300">
                  v{preview.document_version || 1}
                </span>
                <select
                  value={preview.document_type}
                  onChange={(e) => handleReclassify(e.target.value)}
                  disabled={reclassifying}
                  className="rounded bg-[#090e1a] border border-slate-700 px-2 py-1 text-xs font-mono text-cyan-300"
                  title="Override or confirm document type classification"
                >
                  {DOC_TYPES.map((dt) => (
                    <option key={dt} value={dt}>
                      {dt}
                    </option>
                  ))}
                </select>
                <StatusBadge status={preview.processing_status || 'pending_review'} />
              </div>
              <p className="text-xs text-slate-400 mt-1">
                Method: <span className="font-mono text-slate-300">{preview.extraction_method}</span> · Size:{' '}
                {(preview.file_size_bytes / 1024).toFixed(1)} KB · OCR used:{' '}
                {preview.ocr_used ? 'Yes' : 'No'}
                {preview.classification && (
                  <> · Classification confidence: {Math.round((preview.classification.confidence || 0) * 100)}%</>
                )}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={approveAllVerified}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 text-xs font-medium text-slate-200 cursor-pointer"
              >
                <Check className="w-3.5 h-3.5 text-emerald-400" />
                Approve All Verified
              </button>
              <button
                type="button"
                onClick={handleRejectDocument}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-rose-500/40 bg-rose-500/10 hover:bg-rose-500/20 text-xs font-medium text-rose-300 cursor-pointer"
              >
                <Ban className="w-3.5 h-3.5" />
                Reject Document
              </button>
              <button
                type="button"
                onClick={handleConfirm}
                disabled={confirming}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 text-xs font-semibold cursor-pointer"
              >
                <ShieldCheck className="w-4 h-4" />
                <span>{confirming ? 'Committing to Relate...' : 'Commit Approved to Relate'}</span>
              </button>
            </div>
          </div>

          {preview.warnings?.length > 0 && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-4 space-y-1.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-amber-300">
                <AlertTriangle className="w-4 h-4" />
                <span>Extraction Review Warnings</span>
              </div>
              <ul className="list-disc list-inside text-xs text-amber-200/90 space-y-1">
                {preview.warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
              Extracted Text Preview
            </h4>
            <pre className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs font-mono text-slate-300 max-h-40 overflow-y-auto whitespace-pre-wrap">
              {preview.extracted_text_preview || '(No text extracted)'}
            </pre>
          </div>

          {/* Entities Review & Editing */}
          <div className="space-y-2.5">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Equipment Entities ({preview.entities.length}) — Edit & Approve/Reject
            </h4>
            <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800">
              {preview.entities.length === 0 ? (
                <p className="p-3 text-xs text-slate-500">No equipment entities detected.</p>
              ) : (
                preview.entities.map((ent, idx) => {
                  const rejected = ent.approval_status === 'rejected' || !ent.include
                  return (
                    <div
                      key={`${ent.id}-${idx}`}
                      className={`p-3 space-y-2 ${rejected ? 'opacity-50' : ''}`}
                    >
                      <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
                        <input
                          type="text"
                          value={ent.id}
                          onChange={(e) =>
                            updateCollectionItem('entities', idx, { id: e.target.value.toUpperCase() })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-cyan-300"
                          aria-label="Equipment ID"
                        />
                        <input
                          type="text"
                          value={ent.name}
                          onChange={(e) =>
                            updateCollectionItem('entities', idx, { name: e.target.value })
                          }
                          className="md:col-span-3 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs text-slate-200"
                          aria-label="Equipment Name"
                        />
                        <select
                          value={ent.equipment_type}
                          onChange={(e) =>
                            updateCollectionItem('entities', idx, { equipment_type: e.target.value })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2 py-1.5 text-xs text-slate-200"
                        >
                          {EQUIPMENT_TYPES.map((t) => (
                            <option key={t} value={t}>
                              {t}
                            </option>
                          ))}
                        </select>
                        <input
                          type="text"
                          value={ent.location || ''}
                          placeholder="Area / Location"
                          onChange={(e) =>
                            updateCollectionItem('entities', idx, { location: e.target.value })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300"
                        />
                        <div className="md:col-span-3 flex items-center justify-end gap-1.5">
                          <StatusBadge status={ent.confidence || 'verified'} />
                          <button
                            type="button"
                            onClick={() => setApproval('entities', idx, 'approved')}
                            className={`p-1.5 rounded border text-xs cursor-pointer ${
                              ent.approval_status === 'approved' || (ent.include && ent.approval_status !== 'rejected')
                                ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                                : 'border-slate-700 text-slate-400 hover:text-emerald-300'
                            }`}
                            title="Approve entity"
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setApproval('entities', idx, 'rejected')}
                            className={`p-1.5 rounded border text-xs cursor-pointer ${
                              rejected
                                ? 'bg-rose-500/20 border-rose-500/50 text-rose-300'
                                : 'border-slate-700 text-slate-400 hover:text-rose-300'
                            }`}
                            title="Reject entity"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                      {(ent.evidence || ent.page) && (
                        <div className="text-[11px] text-slate-400 font-mono">
                          {ent.page ? `p.${ent.page} · ` : ''}
                          Evidence: {ent.evidence}
                        </div>
                      )}
                    </div>
                  )
                })
              )}
            </div>
          </div>

          {/* Relationships Review & Uncertain Confirmation */}
          <div className="space-y-2.5">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Extracted Relationships ({preview.relationships.length}) — Confirm Uncertain Links
            </h4>
            <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800">
              {preview.relationships.length === 0 ? (
                <p className="p-3 text-xs text-slate-500">No relationships detected.</p>
              ) : (
                preview.relationships.map((rel, idx) => {
                  const isUncertainPending =
                    rel.confidence === 'uncertain' && !rel.verified && rel.approval_status !== 'approved'
                  const rejected = rel.approval_status === 'rejected' || (!rel.include && !isUncertainPending)
                  return (
                    <div
                      key={`${rel.source}-${rel.target}-${idx}`}
                      className={`p-3 space-y-2 ${rejected ? 'opacity-50' : ''}`}
                    >
                      <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
                        <input
                          type="text"
                          value={rel.source}
                          onChange={(e) =>
                            updateCollectionItem('relationships', idx, { source: e.target.value.toUpperCase() })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-cyan-300"
                        />
                        <select
                          value={rel.type}
                          onChange={(e) =>
                            updateCollectionItem('relationships', idx, { type: e.target.value })
                          }
                          className="md:col-span-3 rounded bg-[#111827] border border-slate-700 px-2 py-1.5 text-xs font-mono text-slate-200"
                        >
                          {REL_TYPES.map((rt) => (
                            <option key={rt} value={rt}>
                              {rt}
                            </option>
                          ))}
                        </select>
                        <input
                          type="text"
                          value={rel.target}
                          onChange={(e) =>
                            updateCollectionItem('relationships', idx, { target: e.target.value.toUpperCase() })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-cyan-300"
                        />
                        <input
                          type="text"
                          value={rel.line_tag || ''}
                          placeholder="Line tag"
                          onChange={(e) =>
                            updateCollectionItem('relationships', idx, { line_tag: e.target.value.toUpperCase() })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-slate-300"
                        />
                        <div className="md:col-span-3 flex items-center justify-end gap-1.5">
                          <StatusBadge
                            status={
                              rel.verified || rel.approval_status === 'approved'
                                ? 'verified'
                                : 'uncertain'
                            }
                          />
                          <button
                            type="button"
                            onClick={() => setApproval('relationships', idx, 'approved')}
                            className={`px-2 py-1 rounded border text-[11px] font-medium cursor-pointer ${
                              rel.include && (rel.verified || rel.approval_status === 'approved')
                                ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                                : 'border-amber-500/40 text-amber-300 hover:bg-emerald-500/15'
                            }`}
                          >
                            {isUncertainPending ? 'Confirm' : 'Approve'}
                          </button>
                          <button
                            type="button"
                            onClick={() => setApproval('relationships', idx, 'rejected')}
                            className={`p-1.5 rounded border text-xs cursor-pointer ${
                              rejected
                                ? 'bg-rose-500/20 border-rose-500/50 text-rose-300'
                                : 'border-slate-700 text-slate-400 hover:text-rose-300'
                            }`}
                            title="Reject relationship"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                      <div className="text-[11px] text-slate-400 font-mono">
                        {rel.page ? `p.${rel.page} · ` : ''}
                        {rel.evidence}
                      </div>
                    </div>
                  )
                })
              )}
            </div>
          </div>

          {/* Maintenance Records Review */}
          {preview.maintenance_records.length > 0 && (
            <div className="space-y-2.5">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted Maintenance Records ({preview.maintenance_records.length})
              </h4>
              <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800">
                {preview.maintenance_records.map((mr, idx) => {
                  const rejected = mr.approval_status === 'rejected' || !mr.include
                  return (
                    <div key={`${mr.id}-${idx}`} className={`p-3 space-y-2 ${rejected ? 'opacity-50' : ''}`}>
                      <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
                        <input
                          type="text"
                          value={mr.equipment_id}
                          onChange={(e) =>
                            updateCollectionItem('maintenance_records', idx, {
                              equipment_id: e.target.value.toUpperCase(),
                            })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-cyan-300"
                        />
                        <input
                          type="text"
                          value={mr.issue}
                          onChange={(e) =>
                            updateCollectionItem('maintenance_records', idx, { issue: e.target.value })
                          }
                          className="md:col-span-5 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs text-slate-200"
                        />
                        <select
                          value={mr.severity}
                          onChange={(e) =>
                            updateCollectionItem('maintenance_records', idx, { severity: e.target.value })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2 py-1.5 text-xs text-slate-200"
                        >
                          <option value="High">High</option>
                          <option value="Medium">Medium</option>
                          <option value="Low">Low</option>
                        </select>
                        <div className="md:col-span-3 flex items-center justify-end gap-1.5">
                          <SeverityBadge severity={mr.severity} />
                          <StatusBadge status={mr.status} />
                          <button
                            type="button"
                            onClick={() => setApproval('maintenance_records', idx, 'approved')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              !rejected
                                ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                                : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setApproval('maintenance_records', idx, 'rejected')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              rejected
                                ? 'bg-rose-500/20 border-rose-500/50 text-rose-300'
                                : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                      <div className="text-[11px] text-slate-400 font-mono">
                        {mr.id} {mr.page ? `· p.${mr.page} ` : ''}
                        {mr.evidence ? `· ${mr.evidence}` : ''}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* Safety Notes Review */}
          {(preview.safety_notes || []).length > 0 && (
            <div className="space-y-2.5">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                <ShieldAlert className="w-3.5 h-3.5 text-amber-400" />
                Extracted Safety & Hazard Information ({preview.safety_notes.length})
              </h4>
              <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800">
                {preview.safety_notes.map((sn, idx) => {
                  const rejected = sn.approval_status === 'rejected' || !sn.include
                  return (
                    <div key={`${sn.id}-${idx}`} className={`p-3 space-y-2 ${rejected ? 'opacity-50' : ''}`}>
                      <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
                        <input
                          type="text"
                          value={sn.equipment_id || ''}
                          placeholder="Eq Tag"
                          onChange={(e) =>
                            updateCollectionItem('safety_notes', idx, {
                              equipment_id: e.target.value.toUpperCase() || null,
                            })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-cyan-300"
                        />
                        <input
                          type="text"
                          value={sn.requirement}
                          onChange={(e) =>
                            updateCollectionItem('safety_notes', idx, { requirement: e.target.value })
                          }
                          className="md:col-span-6 rounded bg-[#111827] border border-slate-700 px-2.5 py-1.5 text-xs text-slate-200"
                        />
                        <select
                          value={sn.severity}
                          onChange={(e) =>
                            updateCollectionItem('safety_notes', idx, { severity: e.target.value })
                          }
                          className="md:col-span-2 rounded bg-[#111827] border border-slate-700 px-2 py-1.5 text-xs text-slate-200"
                        >
                          <option value="High">High</option>
                          <option value="Medium">Medium</option>
                          <option value="Low">Low</option>
                        </select>
                        <div className="md:col-span-2 flex items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => setApproval('safety_notes', idx, 'approved')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              !rejected
                                ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                                : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setApproval('safety_notes', idx, 'rejected')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              rejected
                                ? 'bg-rose-500/20 border-rose-500/50 text-rose-300'
                                : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                      <div className="text-[11px] text-slate-400 font-mono">
                        {sn.hazard_type} {sn.page ? `· p.${sn.page} ` : ''}· Confidence: {sn.confidence}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {preview.conflicts?.length > 0 && (
            <div className="rounded-xl border border-rose-500/40 bg-rose-500/5 p-4 space-y-3">
              <div className="flex items-center gap-2 text-xs font-semibold text-rose-300 uppercase tracking-wider">
                <AlertTriangle className="w-4 h-4" />
                <span>Specification Conflicts Across Document Versions ({preview.conflicts.length})</span>
              </div>
              <div className="space-y-2.5">
                {preview.conflicts.map((c, idx) => (
                  <div key={c.id} className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 space-y-2 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="font-mono font-semibold text-slate-100">
                        {c.equipment_id} · {c.spec_key}
                      </div>
                      <span className="text-[11px] font-mono text-slate-400">
                        Resolution: <strong className="text-cyan-300">{c.resolution}</strong>
                      </span>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                      <div className="rounded bg-slate-900/70 border border-slate-800 p-2">
                        <div className="text-[10px] uppercase text-slate-400">
                          Existing (v{c.existing_version} · {c.existing_source})
                        </div>
                        <div className="font-mono text-slate-200 mt-0.5">{String(c.existing_value)}</div>
                      </div>
                      <div className="rounded bg-slate-900/70 border border-amber-500/30 p-2">
                        <div className="text-[10px] uppercase text-amber-300">
                          Incoming (v{c.incoming_version} · {c.incoming_source}{c.incoming_page ? ` p.${c.incoming_page}` : ''})
                        </div>
                        <div className="font-mono text-amber-200 mt-0.5">{String(c.incoming_value)}</div>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setConflictResolution(idx, 'keep_existing')}
                        className={`px-2.5 py-1 rounded border cursor-pointer ${
                          c.resolution === 'keep_existing'
                            ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                            : 'border-slate-700 text-slate-300 hover:bg-slate-800'
                        }`}
                      >
                        Keep Existing
                      </button>
                      <button
                        type="button"
                        onClick={() => setConflictResolution(idx, 'accept_incoming')}
                        className={`px-2.5 py-1 rounded border cursor-pointer ${
                          c.resolution === 'accept_incoming'
                            ? 'bg-cyan-500/20 border-cyan-500/50 text-cyan-300'
                            : 'border-slate-700 text-slate-300 hover:bg-slate-800'
                        }`}
                      >
                        Accept Incoming (Supersede v{c.existing_version})
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setEvidenceModal({
                            title: `${c.equipment_id} · ${c.spec_key}`,
                            source_document: c.incoming_source,
                            page: c.incoming_page,
                            evidence: c.evidence,
                            extra: `Existing v${c.existing_version}: ${c.existing_value} | Incoming v${c.incoming_version}: ${c.incoming_value}`,
                          })
                        }
                        className="ml-auto text-cyan-400 hover:text-cyan-300 cursor-pointer"
                      >
                        Inspect Evidence
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {preview.resolution_candidates?.some((c) => c.status === 'ambiguous') && (
            <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-4 space-y-3">
              <div className="text-xs font-semibold text-amber-300 uppercase tracking-wider">
                Ambiguous Cross-Document Entity Matches (Confirm Before Merging)
              </div>
              <div className="space-y-2">
                {preview.resolution_candidates.map((cand, idx) =>
                  cand.status !== 'ambiguous' ? null : (
                    <div
                      key={`${cand.extracted_id}-${idx}`}
                      className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 flex flex-wrap items-center justify-between gap-2 text-xs"
                    >
                      <div>
                        <div className="font-mono text-slate-200">
                          {cand.extracted_name} ({cand.extracted_id}) → {cand.matched_equipment_id} ({cand.matched_equipment_name})
                        </div>
                        <div className="text-slate-400">
                          {cand.reason} · Match confidence: {Math.round((cand.match_confidence || 0) * 100)}%
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => toggleResolutionMerge(idx)}
                        className={`px-3 py-1 rounded border cursor-pointer ${
                          cand.approved_merge
                            ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                            : 'border-slate-700 text-slate-300 hover:bg-slate-800'
                        }`}
                      >
                        {cand.approved_merge ? `Confirmed Merge -> ${cand.matched_equipment_id}` : 'Confirm Merge'}
                      </button>
                    </div>
                  )
                )}
              </div>
            </div>
          )}

          {preview.hazop_items?.length > 0 && (
            <div className="space-y-3">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted HAZOP Hazards & Safeguards ({preview.hazop_items.length})
              </h4>
              <div className="space-y-2">
                {preview.hazop_items.map((hz, idx) => {
                  const rejected = hz.approval_status === 'rejected' || !hz.include
                  return (
                    <div
                      key={hz.id}
                      className={`rounded-lg border p-3 text-xs space-y-1.5 ${
                        rejected ? 'bg-slate-950/60 border-slate-800/60 opacity-50' : 'bg-[#090e1a] border-slate-800'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="font-semibold text-slate-200">
                            {hz.id} · {hz.process_node || hz.equipment_id || 'Process Node'} ({hz.severity})
                          </div>
                          <div className="text-slate-300">
                            Deviation: {hz.deviation || 'N/A'} · Hazard: {hz.hazard}
                          </div>
                          <div className="text-slate-400">
                            Safeguard: {hz.safeguard || 'None'} · Consequence: {hz.consequence || 'N/A'}
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setApproval('hazop_items', idx, 'approved')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              hz.approval_status === 'approved' && hz.include
                                ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                                : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setApproval('hazop_items', idx, 'rejected')}
                            className={`p-1.5 rounded border cursor-pointer ${
                              rejected ? 'bg-rose-500/20 border-rose-500/50 text-rose-300' : 'border-slate-700 text-slate-400'
                            }`}
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {preview.inspection_records?.length > 0 && (
            <div className="space-y-3">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted Inspection Records ({preview.inspection_records.length})
              </h4>
              <div className="space-y-2">
                {preview.inspection_records.map((ir, idx) => {
                  const rejected = ir.approval_status === 'rejected' || !ir.include
                  return (
                    <div
                      key={ir.id}
                      className={`rounded-lg border p-3 text-xs flex items-start justify-between gap-2 ${
                        rejected ? 'bg-slate-950/60 border-slate-800/60 opacity-50' : 'bg-[#090e1a] border-slate-800'
                      }`}
                    >
                      <div>
                        <div className="font-semibold text-slate-200">
                          {ir.id} · {ir.equipment_id} ({ir.status} / {ir.severity})
                        </div>
                        <div className="text-slate-300">{ir.finding}</div>
                        {ir.defect && <div className="text-amber-300">Defect: {ir.defect}</div>}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => setApproval('inspection_records', idx, 'approved')}
                          className={`p-1.5 rounded border cursor-pointer ${
                            ir.approval_status === 'approved' && ir.include
                              ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                              : 'border-slate-700 text-slate-400'
                          }`}
                        >
                          <Check className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => setApproval('inspection_records', idx, 'rejected')}
                          className={`p-1.5 rounded border cursor-pointer ${
                            rejected ? 'bg-rose-500/20 border-rose-500/50 text-rose-300' : 'border-slate-700 text-slate-400'
                          }`}
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {preview.sop_steps?.length > 0 && (
            <div className="space-y-3">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted SOP Steps ({preview.sop_steps.length})
              </h4>
              <div className="space-y-2">
                {preview.sop_steps.map((sp, idx) => {
                  const rejected = sp.approval_status === 'rejected' || !sp.include
                  return (
                    <div
                      key={sp.id}
                      className={`rounded-lg border p-3 text-xs flex items-start justify-between gap-2 ${
                        rejected ? 'bg-slate-950/60 border-slate-800/60 opacity-50' : 'bg-[#090e1a] border-slate-800'
                      }`}
                    >
                      <div>
                        <div className="font-semibold text-slate-200">
                          Step {sp.step_number} · {sp.procedure_name || 'SOP'}{' '}
                          {sp.equipment_id ? `(${sp.equipment_id})` : ''}
                        </div>
                        <div className="text-slate-300">{sp.instruction}</div>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => setApproval('sop_steps', idx, 'approved')}
                          className={`p-1.5 rounded border cursor-pointer ${
                            sp.approval_status === 'approved' && sp.include
                              ? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-300'
                              : 'border-slate-700 text-slate-400'
                          }`}
                        >
                          <Check className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => setApproval('sop_steps', idx, 'rejected')}
                          className={`p-1.5 rounded border cursor-pointer ${
                            rejected ? 'bg-rose-500/20 border-rose-500/50 text-rose-300' : 'border-slate-700 text-slate-400'
                          }`}
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800 flex items-center gap-2">
          <FileText className="w-4 h-4 text-cyan-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Workspace Documents in Relate ({documents.length})
          </h3>
        </div>
        {documents.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            No documents uploaded in this workspace yet. Upload P&IDs, datasheets, maintenance reports, CSV, JSON, or Excel files above.
          </div>
        ) : (
          <div className="divide-y divide-slate-800/70">
            {documents.map((d) => (
              <div key={d.id} className="px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-sm font-medium text-slate-200">{d.filename}</div>
                  <div className="text-xs text-slate-500 font-mono truncate">
                    {d.id} · {d.file_size_bytes ? `${(d.file_size_bytes / 1024).toFixed(1)} KB` : 'seeded'}
                  </div>
                </div>
                <div className="flex items-center gap-2 flex-wrap">
                  {d.mentioned_equipment?.map((tag) => (
                    <span
                      key={tag}
                      className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-800 text-cyan-300"
                    >
                      {tag}
                    </span>
                  ))}
                  <StatusBadge status={d.processing_status || 'ingested'} />
                  <StatusBadge status={d.document_type} />
                  <button
                    type="button"
                    onClick={() => handleOpenDocument(d.id)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-700 hover:bg-slate-800 text-xs text-slate-300 cursor-pointer"
                  >
                    <Eye className="w-3.5 h-3.5" />
                    <span>Review</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDeleteDocument(d.id, d.filename)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-rose-500/30 hover:bg-rose-500/15 text-xs text-rose-300 cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    <span>Delete</span>
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
      {evidenceModal && (
        <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
          <div className="max-w-lg w-full rounded-xl bg-[#111827] border border-slate-700 p-5 space-y-3 shadow-2xl">
            <div className="flex items-start justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-100">{evidenceModal.title}</h3>
              <button
                type="button"
                onClick={() => setEvidenceModal(null)}
                className="p-1 rounded hover:bg-slate-800 text-slate-400 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs text-slate-200 whitespace-pre-wrap">
              {evidenceModal.evidence}
            </div>
            {evidenceModal.extra && (
              <div className="text-xs font-mono text-cyan-300">{evidenceModal.extra}</div>
            )}
            <div className="text-[11px] font-mono text-slate-400">
              Source: {evidenceModal.source_document}
              {evidenceModal.page ? ` (p.${evidenceModal.page})` : ''}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
