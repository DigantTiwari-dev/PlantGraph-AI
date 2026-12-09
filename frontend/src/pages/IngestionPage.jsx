import React, { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  FileUp,
  Loader2,
  ShieldCheck,
  UploadCloud,
} from 'lucide-react'
import {
  confirmIngestion,
  fetchDocuments,
  previewIngestion,
} from '../services/api'
import { SeverityBadge, StatusBadge } from '../components/StatusBadge'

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

  const handleFile = async (file) => {
    if (!file) return
    setError(null)
    setIngestResult(null)
    setPreview(null)
    setUploading(true)
    setUploadProgress(0)
    try {
      const data = await previewIngestion(file, (evt) => {
        if (evt.total) {
          setUploadProgress(Math.round((evt.loaded / evt.total) * 100))
        }
      })
      setPreview(data)
    } catch (err) {
      setError(err.response?.data?.detail || err.message || 'Extraction preview failed')
    } finally {
      setUploading(false)
    }
  }

  const toggleEntity = (idx) => {
    setPreview((prev) => ({
      ...prev,
      entities: prev.entities.map((e, i) => (i === idx ? { ...e, include: !e.include } : e)),
    }))
  }

  const toggleRelationship = (idx) => {
    setPreview((prev) => ({
      ...prev,
      relationships: prev.relationships.map((r, i) =>
        i === idx ? { ...r, include: !r.include, verified: !r.include ? true : r.verified } : r
      ),
    }))
  }

  const toggleMaintenance = (idx) => {
    setPreview((prev) => ({
      ...prev,
      maintenance_records: prev.maintenance_records.map((m, i) =>
        i === idx ? { ...m, include: !m.include } : m
      ),
    }))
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
        entities: preview.entities,
        relationships: preview.relationships,
        maintenance_records: preview.maintenance_records,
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
        <h2 className="text-xl font-semibold text-slate-100">Document Ingestion Pipeline</h2>
        <p className="text-sm text-slate-400 mt-0.5">
          Upload P&ID PDFs, datasheets, CSVs, JSON datasets, or maintenance reports. Inspect and confirm extracted entities and uncertain relationships before committing to Relate.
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
          handleFile(e.dataTransfer.files?.[0])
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
          accept=".pdf,.csv,.json,.txt"
          className="hidden"
          onChange={(e) => handleFile(e.target.files?.[0])}
        />
        <UploadCloud className="w-9 h-9 text-cyan-400 mx-auto" />
        <p className="mt-3 text-sm font-medium text-slate-200">
          Drag & drop a document here, or click to select
        </p>
        <p className="mt-1 text-xs text-slate-400">
          Supported formats: <span className="font-mono text-slate-300">.pdf, .csv, .json, .txt</span> (max 15 MB)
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
              Extracting structure ({uploadProgress}%)...
            </p>
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {ingestResult && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-5 space-y-2">
          <div className="flex items-center gap-2 text-emerald-300 font-semibold text-sm">
            <CheckCircle2 className="w-5 h-5" />
            <span>Committed to Relate Database ({ingestResult.filename})</span>
          </div>
          <p className="text-xs text-emerald-200/90">
            Ingested {ingestResult.ingested_entities} entities, {ingestResult.ingested_relationships}{' '}
            relationships, and {ingestResult.ingested_maintenance_records} maintenance records.
            {ingestResult.bookmark ? ` Bookmark: ${ingestResult.bookmark}` : ''}
          </p>
        </div>
      )}

      {preview && (
        <div className="rounded-xl bg-[#111827] border border-slate-800 p-6 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
            <div>
              <div className="flex items-center gap-2">
                <FileUp className="w-4 h-4 text-cyan-400" />
                <h3 className="text-base font-semibold text-slate-100">{preview.filename}</h3>
                <StatusBadge status={preview.document_type} />
              </div>
              <p className="text-xs text-slate-400 mt-1">
                Method: <span className="font-mono text-slate-300">{preview.extraction_method}</span> · Size:{' '}
                {(preview.file_size_bytes / 1024).toFixed(1)} KB · OCR used:{' '}
                {preview.ocr_used ? 'Yes' : 'No'}
              </p>
            </div>
            <button
              onClick={handleConfirm}
              disabled={confirming}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-cyan-500 hover:bg-cyan-400 disabled:opacity-50 text-slate-950 text-xs font-semibold cursor-pointer"
            >
              <ShieldCheck className="w-4 h-4" />
              <span>{confirming ? 'Committing to Relate...' : 'Confirm & Ingest into Relate'}</span>
            </button>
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
            <pre className="rounded-lg bg-[#090e1a] border border-slate-800 p-3 text-xs font-mono text-slate-300 max-h-44 overflow-y-auto whitespace-pre-wrap">
              {preview.extracted_text_preview || '(No text extracted)'}
            </pre>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="space-y-2">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted Entities ({preview.entities.length})
              </h4>
              <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800 max-h-64 overflow-y-auto">
                {preview.entities.length === 0 ? (
                  <p className="p-3 text-xs text-slate-500">No equipment entities detected.</p>
                ) : (
                  preview.entities.map((ent, idx) => (
                    <label
                      key={`${ent.id}-${idx}`}
                      className="flex items-center justify-between gap-3 p-3 text-xs hover:bg-slate-800/40 cursor-pointer"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <input
                          type="checkbox"
                          checked={ent.include}
                          onChange={() => toggleEntity(idx)}
                          className="accent-cyan-400"
                        />
                        <span className="font-mono font-semibold text-cyan-300">{ent.id}</span>
                        <span className="text-slate-200 truncate">{ent.name}</span>
                      </div>
                      <span className="text-[11px] text-slate-400 shrink-0">{ent.equipment_type}</span>
                    </label>
                  ))
                )}
              </div>
            </div>

            <div className="space-y-2">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted Relationships ({preview.relationships.length})
              </h4>
              <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800 max-h-64 overflow-y-auto">
                {preview.relationships.length === 0 ? (
                  <p className="p-3 text-xs text-slate-500">No relationships detected.</p>
                ) : (
                  preview.relationships.map((rel, idx) => (
                    <label
                      key={`${rel.source}-${rel.target}-${idx}`}
                      className="flex items-start justify-between gap-3 p-3 text-xs hover:bg-slate-800/40 cursor-pointer"
                    >
                      <div className="flex items-start gap-2.5">
                        <input
                          type="checkbox"
                          checked={rel.include}
                          onChange={() => toggleRelationship(idx)}
                          className="accent-cyan-400 mt-0.5"
                        />
                        <div>
                          <div className="font-mono text-slate-200">
                            {rel.source} <span className="text-cyan-400">-[{rel.type}]-&gt;</span>{' '}
                            {rel.target}
                            {rel.line_tag ? ` (${rel.line_tag})` : ''}
                          </div>
                          <div className="text-[11px] text-slate-400 mt-0.5">{rel.evidence}</div>
                        </div>
                      </div>
                      <span
                        className={`shrink-0 text-[10px] font-medium px-2 py-0.5 rounded border ${
                          rel.confidence === 'uncertain'
                            ? 'bg-amber-500/15 text-amber-300 border-amber-500/40'
                            : 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                        }`}
                      >
                        {rel.confidence}
                      </span>
                    </label>
                  ))
                )}
              </div>
            </div>
          </div>

          {preview.maintenance_records.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Extracted Maintenance Records ({preview.maintenance_records.length})
              </h4>
              <div className="rounded-lg border border-slate-800 bg-[#090e1a] divide-y divide-slate-800">
                {preview.maintenance_records.map((mr, idx) => (
                  <label
                    key={`${mr.id}-${idx}`}
                    className="flex items-center justify-between gap-3 p-3 text-xs hover:bg-slate-800/40 cursor-pointer"
                  >
                    <div className="flex items-center gap-2.5">
                      <input
                        type="checkbox"
                        checked={mr.include}
                        onChange={() => toggleMaintenance(idx)}
                        className="accent-cyan-400"
                      />
                      <span className="font-mono font-semibold text-cyan-300">{mr.id}</span>
                      <span className="font-mono text-slate-300">{mr.equipment_id}</span>
                      <span className="text-slate-200">{mr.issue}</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <SeverityBadge severity={mr.severity} />
                      <StatusBadge status={mr.status} />
                    </div>
                  </label>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="rounded-xl bg-[#111827] border border-slate-800 overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800 flex items-center gap-2">
          <FileText className="w-4 h-4 text-cyan-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Ingested Documents in Relate ({documents.length})
          </h3>
        </div>
        <div className="divide-y divide-slate-800/70">
          {documents.map((d) => (
            <div key={d.id} className="px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-sm font-medium text-slate-200">{d.filename}</div>
                <div className="text-xs text-slate-500 font-mono">{d.source_path}</div>
              </div>
              <div className="flex items-center gap-2">
                {d.mentioned_equipment?.map((tag) => (
                  <span
                    key={tag}
                    className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-800 text-cyan-300"
                  >
                    {tag}
                  </span>
                ))}
                <StatusBadge status={d.document_type} />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
