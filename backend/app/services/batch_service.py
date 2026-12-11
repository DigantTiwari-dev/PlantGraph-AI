from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import settings
from app.database.graph_store import get_document, list_documents, list_equipment, save_document_draft
from app.database.relate_client import RelateClient, relate_client
from app.ingestion.batch_reviewer import review_extracted_document
from app.ingestion.extractor import ALLOWED_EXTENSIONS, MAX_FILE_SIZE_BYTES, extract_document_preview
from app.schemas.models import (
    BatchAiReviewResult,
    BatchApprovePreviewRequest,
    BatchApprovePreviewResponse,
    BatchApproveRequest,
    BatchApproveResponse,
    BatchApproveResultItem,
    BatchCounts,
    BatchDetailResponse,
    BatchDocumentItem,
    BatchJobSummary,
    IngestionConfirmRequest,
    IngestionPreviewResponse,
)
from app.services import plant_service
from app.services.audit_service import AuditAndActionStore, audit_store

logger = logging.getLogger(__name__)

PENDING_PROCESSING_STATES = {"Uploaded", "Queued", "Processing", "AI Review", "Retry Pending"}
TERMINAL_REVIEWED_STATES = {"Ready for Approval", "Needs Attention", "Approved", "Rejected"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_filename(raw: str) -> str:
    name = Path(raw).name
    return re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".") or "uploaded_file"


class QueueBackpressureError(RuntimeError):
    """Raised when persistent pending queue depth reaches the configured safety ceiling."""

    def __init__(self, message: str, retry_after: int = 5) -> None:
        self.retry_after = retry_after
        super().__init__(message)


class PersistentBatchManager:
    """Persistent SQLite-backed background batch processor and HITL bulk approver."""

    def __init__(self, db_path: Optional[Path] = None, max_workers: Optional[int] = None) -> None:
        self._explicit_path = db_path
        self._explicit_workers = max_workers
        self._lock = threading.RLock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._inflight: Dict[str, Any] = {}
        self._timers: List[threading.Timer] = []
        self._shutting_down = False

    def _worker_count(self) -> int:
        raw = self._explicit_workers if self._explicit_workers is not None else settings.batch_worker_count
        return max(1, min(int(raw or 2), 16))

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None or getattr(self._executor, "_shutdown", False):
                self._shutting_down = False
                self._executor = ThreadPoolExecutor(
                    max_workers=self._worker_count(),
                    thread_name_prefix="plantgraph-batch",
                )
            return self._executor

    def start(self) -> None:
        """Reset shutdown flag on server startup."""
        with self._lock:
            self._shutting_down = False

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            self._shutting_down = True
            for tm in self._timers:
                tm.cancel()
            self._timers.clear()
            ex = self._executor
            self._executor = None
        if ex is not None:
            ex.shutdown(wait=wait)

    @property
    def db_path(self) -> Path:
        return Path(self._explicit_path) if self._explicit_path else settings.checkpoint_file

    def _connect(self) -> sqlite3.Connection:
        p = self.db_path
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS batch_jobs (
                batch_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                user_email TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                total_files INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                last_error TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS batch_documents (
                doc_record_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                file_path TEXT NOT NULL,
                file_size_bytes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                last_stage TEXT NOT NULL DEFAULT 'uploaded',
                retry_count INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                failure_reason TEXT,
                rejection_reason TEXT,
                idempotency_key TEXT,
                is_duplicate INTEGER NOT NULL DEFAULT 0,
                duplicate_of_id TEXT,
                document_id TEXT,
                document_type TEXT,
                eligible_for_bulk_approval INTEGER NOT NULL DEFAULT 0,
                entity_count INTEGER NOT NULL DEFAULT 0,
                relationship_count INTEGER NOT NULL DEFAULT 0,
                maintenance_count INTEGER NOT NULL DEFAULT 0,
                conflict_count INTEGER NOT NULL DEFAULT 0,
                review_json TEXT,
                preview_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_at TEXT
            )
            """
        )
        existing_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(batch_documents)").fetchall()
        }
        migrations = {
            "attempts": "ALTER TABLE batch_documents ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
            "next_retry_at": "ALTER TABLE batch_documents ADD COLUMN next_retry_at TEXT",
            "started_at": "ALTER TABLE batch_documents ADD COLUMN started_at TEXT",
            "completed_at": "ALTER TABLE batch_documents ADD COLUMN completed_at TEXT",
            "idempotency_key": "ALTER TABLE batch_documents ADD COLUMN idempotency_key TEXT",
        }
        for col, ddl in migrations.items():
            if col not in existing_cols:
                conn.execute(ddl)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bdoc_batch ON batch_documents(batch_id, workspace_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bdoc_hash ON batch_documents(workspace_id, file_hash)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bdoc_idem ON batch_documents(batch_id, idempotency_key)")
        conn.commit()
        return conn

    def create_batch(self, *, workspace_id: str, user_id: str, user_email: str = "") -> str:
        batch_id = f"BATCH-{uuid.uuid4().hex[:10].upper()}"
        now = _now_iso()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO batch_jobs (batch_id, workspace_id, user_id, user_email, status, total_files, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'queued', 0, ?, ?)
                    """,
                    (batch_id, workspace_id, user_id, user_email, now, now),
                )
                conn.commit()
        return batch_id

    def _check_backpressure(self, conn: sqlite3.Connection, incoming_count: int) -> None:
        max_queue = max(10, int(settings.batch_max_inflight_queue or 1000))
        pending_count = conn.execute(
            """
            SELECT COUNT(*) FROM batch_documents
            WHERE status IN ('Uploaded', 'Queued', 'Processing', 'AI Review', 'Retry Pending')
            """
        ).fetchone()[0]
        if pending_count >= max_queue:
            raise QueueBackpressureError(
                f"Processing queue is currently saturated ({pending_count}/{max_queue} pending jobs). Retry shortly.",
                retry_after=5,
            )

    def get_queue_status(self, *, workspace_id: str) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT status, COUNT(*) AS cnt FROM batch_documents
                    WHERE workspace_id = ?
                    GROUP BY status
                    """,
                    (workspace_id,),
                ).fetchall()
                counts_by_status = {r["status"]: int(r["cnt"]) for r in rows}
                global_pending = conn.execute(
                    """
                    SELECT COUNT(*) FROM batch_documents
                    WHERE status IN ('Uploaded', 'Queued', 'Processing', 'AI Review', 'Retry Pending')
                    """
                ).fetchone()[0]
        max_q = max(10, int(settings.batch_max_inflight_queue or 1000))
        return {
            "workspace_id": workspace_id,
            "queued": counts_by_status.get("Queued", 0) + counts_by_status.get("Uploaded", 0),
            "processing": counts_by_status.get("Processing", 0) + counts_by_status.get("AI Review", 0),
            "retry_pending": counts_by_status.get("Retry Pending", 0),
            "global_pending": int(global_pending),
            "inflight_workers": len(self._inflight),
            "worker_count": self._worker_count(),
            "max_inflight_queue": max_q,
            "backpressure_active": int(global_pending) >= max_q,
            "upload_chunk_size": max(1, int(settings.batch_upload_chunk_size or 25)),
            "max_concurrent_uploads": max(1, int(settings.batch_max_concurrent_uploads or 3)),
        }

    def cleanup_abandoned_uploads(self, max_age_hours: Optional[int] = None) -> int:
        """Remove stale empty temporary batch directories left behind by interrupted uploads."""
        hours = max_age_hours if max_age_hours is not None else max(1, int(settings.batch_stale_upload_hours or 24))
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        removed = 0
        with self._lock:
            with self._connect() as conn:
                stale_jobs = conn.execute(
                    """
                    SELECT batch_id, workspace_id FROM batch_jobs
                    WHERE total_files = 0 AND updated_at < ?
                    """,
                    (cutoff,),
                ).fetchall()
                uploads_root = settings.uploads_path.resolve()
                for row in stale_jobs:
                    bdir = (uploads_root / row["workspace_id"] / "batches" / row["batch_id"]).resolve()
                    if bdir.is_dir() and uploads_root in bdir.parents:
                        shutil.rmtree(bdir, ignore_errors=True)
                        removed += 1
                    conn.execute("DELETE FROM batch_jobs WHERE batch_id = ?", (row["batch_id"],))
                conn.commit()
        return removed

    async def add_streamed_files_to_batch(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        user_id: str,
        upload_files: Sequence[Any],
        idempotency_keys: Optional[Sequence[str]] = None,
        enqueue: bool = True,
        client: RelateClient = relate_client,
    ) -> List[BatchDocumentItem]:
        """Stream uploaded files in 1 MB chunks straight to disk with incremental SHA-256 and zero full-RAM buffering."""
        now = _now_iso()
        batch_dir = (settings.uploads_path / workspace_id / "batches" / batch_id).resolve()
        batch_dir.mkdir(parents=True, exist_ok=True)
        staged_records: List[Dict[str, Any]] = []

        # Authorize workspace + check queue backpressure before writing streamed files
        with self._lock:
            with self._connect() as conn:
                job = conn.execute(
                    "SELECT workspace_id FROM batch_jobs WHERE batch_id = ?",
                    (batch_id,),
                ).fetchone()
                if job is None or job["workspace_id"] != workspace_id:
                    raise PermissionError("Batch job not found in your authorized workspace.")
                self._check_backpressure(conn, len(upload_files))
                existing_idem = {
                    r["idempotency_key"]
                    for r in conn.execute(
                        "SELECT idempotency_key FROM batch_documents WHERE batch_id = ? AND idempotency_key IS NOT NULL",
                        (batch_id,),
                    ).fetchall()
                }
                existing_hashes = {
                    r["file_hash"]: r["doc_record_id"]
                    for r in conn.execute(
                        """
                        SELECT file_hash, doc_record_id FROM batch_documents
                        WHERE workspace_id = ? AND status NOT IN ('Failed', 'Rejected')
                        """,
                        (workspace_id,),
                    ).fetchall()
                }

        # Stream each UploadFile directly to disk in 1 MB slices (safe outside SQLite lock)
        for idx, up_file in enumerate(upload_files):
            raw_name = getattr(up_file, "filename", None) or "unnamed"
            safe_name = _safe_filename(raw_name)
            suffix = Path(safe_name).suffix.lower()
            idem_key = (
                str(idempotency_keys[idx]).strip()
                if idempotency_keys and idx < len(idempotency_keys) and str(idempotency_keys[idx]).strip()
                else None
            )
            if idem_key and idem_key in existing_idem:
                continue

            doc_record_id = f"BDOC-{uuid.uuid4().hex[:10].upper()}"
            dest = (batch_dir / f"{doc_record_id}_{safe_name}").resolve()
            if batch_dir not in dest.parents:
                raise ValueError(f"Invalid filename path: {raw_name}")

            hasher = hashlib.sha256()
            fsize = 0
            oversized = False
            with dest.open("wb") as out_fp:
                while True:
                    chunk = await up_file.read(1024 * 1024)
                    if not chunk:
                        break
                    fsize += len(chunk)
                    if fsize > MAX_FILE_SIZE_BYTES:
                        oversized = True
                        break
                    hasher.update(chunk)
                    out_fp.write(chunk)

            if oversized:
                dest.unlink(missing_ok=True)
            fhash = hasher.hexdigest() if not oversized else f"oversize-{doc_record_id}"
            if not idem_key:
                idem_key = f"{safe_name}:{fhash}"
            if idem_key in existing_idem:
                dest.unlink(missing_ok=True)
                continue
            existing_idem.add(idem_key)

            init_status = "Queued"
            failure_reason: Optional[str] = None
            is_dup = 0
            dup_of: Optional[str] = None
            if suffix not in ALLOWED_EXTENSIONS:
                init_status = "Failed"
                failure_reason = f"Unsupported file type '{suffix}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
            elif oversized or fsize > MAX_FILE_SIZE_BYTES:
                init_status = "Failed"
                failure_reason = f"File exceeds max size of {MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB."
            elif fsize == 0:
                init_status = "Failed"
                failure_reason = "Uploaded file is empty."
            elif fhash in existing_hashes:
                is_dup = 1
                dup_of = existing_hashes[fhash]
            else:
                existing_hashes[fhash] = doc_record_id

            staged_records.append(
                {
                    "doc_record_id": doc_record_id,
                    "safe_name": safe_name,
                    "fhash": fhash,
                    "dest": str(dest),
                    "fsize": fsize,
                    "init_status": init_status,
                    "failure_reason": failure_reason,
                    "is_dup": is_dup,
                    "dup_of": dup_of,
                    "idem_key": idem_key,
                }
            )

        if staged_records:
            with self._lock:
                with self._connect() as conn:
                    for rec in staged_records:
                        conn.execute(
                            """
                            INSERT INTO batch_documents (
                                doc_record_id, batch_id, workspace_id, user_id, filename, file_hash,
                                file_path, file_size_bytes, status, last_stage, retry_count, attempts,
                                duration_ms, failure_reason, idempotency_key, is_duplicate, duplicate_of_id,
                                created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'uploaded', 0, 0, 0, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                rec["doc_record_id"],
                                batch_id,
                                workspace_id,
                                user_id,
                                rec["safe_name"],
                                rec["fhash"],
                                rec["dest"],
                                rec["fsize"],
                                rec["init_status"],
                                rec["failure_reason"],
                                rec["idem_key"],
                                rec["is_dup"],
                                rec["dup_of"],
                                now,
                                now,
                            ),
                        )
                    total = conn.execute(
                        "SELECT COUNT(*) FROM batch_documents WHERE batch_id = ?",
                        (batch_id,),
                    ).fetchone()[0]
                    conn.execute(
                        "UPDATE batch_jobs SET total_files = ?, status = 'processing', updated_at = ? WHERE batch_id = ?",
                        (total, now, batch_id),
                    )
                    conn.commit()

        if enqueue and any(r["init_status"] == "Queued" for r in staged_records):
            self._dispatch_pending_from_db(client=client)
        else:
            self._refresh_batch_status(batch_id)

        detail = self.get_batch_detail(batch_id=batch_id, workspace_id=workspace_id)
        return detail.documents if detail else []

    def add_files_to_batch(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        user_id: str,
        files: Sequence[Tuple[str, bytes]],
        enqueue: bool = True,
        client: RelateClient = relate_client,
    ) -> List[BatchDocumentItem]:
        """Validate, store, deduplicate, and persist batch file records without blocking."""
        now = _now_iso()
        batch_dir = (settings.uploads_path / workspace_id / "batches" / batch_id).resolve()
        batch_dir.mkdir(parents=True, exist_ok=True)
        inserted_ids: List[str] = []

        with self._lock:
            with self._connect() as conn:
                job = conn.execute(
                    "SELECT workspace_id FROM batch_jobs WHERE batch_id = ?",
                    (batch_id,),
                ).fetchone()
                if job is None or job["workspace_id"] != workspace_id:
                    raise PermissionError("Batch job not found in your authorized workspace.")
                self._check_backpressure(conn, len(files))

                existing_hashes = {
                    r["file_hash"]: r["doc_record_id"]
                    for r in conn.execute(
                        """
                        SELECT file_hash, doc_record_id FROM batch_documents
                        WHERE workspace_id = ? AND status NOT IN ('Failed', 'Rejected')
                        """,
                        (workspace_id,),
                    ).fetchall()
                }
                existing_idem = {
                    r["idempotency_key"]
                    for r in conn.execute(
                        "SELECT idempotency_key FROM batch_documents WHERE batch_id = ? AND idempotency_key IS NOT NULL",
                        (batch_id,),
                    ).fetchall()
                }

                for raw_name, file_bytes in files:
                    safe_name = _safe_filename(raw_name or "unnamed")
                    suffix = Path(safe_name).suffix.lower()
                    doc_record_id = f"BDOC-{uuid.uuid4().hex[:10].upper()}"
                    fhash = hashlib.sha256(file_bytes).hexdigest()
                    fsize = len(file_bytes)
                    idem_key = f"{safe_name}:{fhash}"
                    if idem_key in existing_idem:
                        continue
                    existing_idem.add(idem_key)

                    dest = (batch_dir / f"{doc_record_id}_{safe_name}").resolve()
                    if batch_dir not in dest.parents:
                        raise ValueError(f"Invalid filename path: {raw_name}")
                    dest.write_bytes(file_bytes)

                    # Validate file upfront so invalid files fail immediately without crashing batch
                    init_status = "Queued"
                    failure_reason: Optional[str] = None
                    is_dup = 0
                    dup_of: Optional[str] = None
                    if suffix not in ALLOWED_EXTENSIONS:
                        init_status = "Failed"
                        failure_reason = f"Unsupported file type '{suffix}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
                    elif fsize == 0:
                        init_status = "Failed"
                        failure_reason = "Uploaded file is empty."
                    elif fsize > MAX_FILE_SIZE_BYTES:
                        init_status = "Failed"
                        failure_reason = f"File exceeds max size of {MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB."
                    elif fhash in existing_hashes:
                        is_dup = 1
                        dup_of = existing_hashes[fhash]
                    else:
                        existing_hashes[fhash] = doc_record_id

                    conn.execute(
                        """
                        INSERT INTO batch_documents (
                            doc_record_id, batch_id, workspace_id, user_id, filename, file_hash,
                            file_path, file_size_bytes, status, last_stage, retry_count, attempts,
                            duration_ms, failure_reason, idempotency_key, is_duplicate, duplicate_of_id,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'uploaded', 0, 0, 0, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_record_id,
                            batch_id,
                            workspace_id,
                            user_id,
                            safe_name,
                            fhash,
                            str(dest),
                            fsize,
                            init_status,
                            failure_reason,
                            idem_key,
                            is_dup,
                            dup_of,
                            now,
                            now,
                        ),
                    )
                    if init_status == "Queued":
                        inserted_ids.append(doc_record_id)

                total = conn.execute(
                    "SELECT COUNT(*) FROM batch_documents WHERE batch_id = ?",
                    (batch_id,),
                ).fetchone()[0]
                conn.execute(
                    "UPDATE batch_jobs SET total_files = ?, status = 'processing', updated_at = ? WHERE batch_id = ?",
                    (total, now, batch_id),
                )
                conn.commit()

        if enqueue and inserted_ids:
            self._dispatch_pending_from_db(client=client)
        else:
            self._refresh_batch_status(batch_id)

        detail = self.get_batch_detail(batch_id=batch_id, workspace_id=workspace_id)
        return detail.documents if detail else []

    def _dispatch_pending_from_db(self, client: RelateClient = relate_client) -> None:
        """Pull bounded slices of pending jobs from SQLite so RAM stays small even for thousands of files."""
        with self._lock:
            if self._shutting_down:
                return
            max_active = max(4, self._worker_count() * 4)
            avail = max_active - len(self._inflight)
            if avail <= 0:
                return
            now = _now_iso()
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT doc_record_id FROM batch_documents
                    WHERE status IN ('Queued', 'Retry Pending')
                      AND (next_retry_at IS NULL OR next_retry_at <= ?)
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (now, avail),
                ).fetchall()
            executor = self._get_executor()
            for r in rows:
                did = r["doc_record_id"]
                if did in self._inflight:
                    continue
                self._inflight[did] = executor.submit(self._process_single_document, did, client)

    def enqueue_documents(
        self,
        *,
        batch_id: str,
        doc_record_ids: List[str],
        client: RelateClient = relate_client,
    ) -> None:
        self._dispatch_pending_from_db(client=client)

    def _process_single_document(self, doc_record_id: str, client: RelateClient = relate_client) -> None:
        t0 = time.monotonic()
        timeout_s = max(10, int(settings.batch_processing_timeout_seconds or 120))
        batch_id = ""
        current_attempts = 1
        try:
            with self._lock:
                with self._connect() as conn:
                    # Atomic claim guarantees a job is never executed twice concurrently
                    now = _now_iso()
                    cur = conn.execute(
                        """
                        UPDATE batch_documents
                        SET status = 'Processing', last_stage = 'extraction', started_at = ?,
                            attempts = attempts + 1, next_retry_at = NULL, updated_at = ?
                        WHERE doc_record_id = ? AND status IN ('Queued', 'Retry Pending')
                        """,
                        (now, now, doc_record_id),
                    )
                    conn.commit()
                    if cur.rowcount == 0:
                        return
                    row = conn.execute(
                        "SELECT * FROM batch_documents WHERE doc_record_id = ?",
                        (doc_record_id,),
                    ).fetchone()
                    if row is None:
                        return
                    batch_id = row["batch_id"]
                    workspace_id = row["workspace_id"]
                    user_id = row["user_id"]
                    filename = row["filename"]
                    file_path = Path(row["file_path"])
                    is_dup = bool(row["is_duplicate"])
                    dup_of = row["duplicate_of_id"]
                    current_attempts = int(row["attempts"] or 1)

            file_bytes = file_path.read_bytes()
            existing_eq = list_equipment(client, workspace_id=workspace_id)
            prior_docs = [d for d in list_documents(client, workspace_id=workspace_id) if d.filename == filename]
            next_ver = len(prior_docs) + 1

            preview = extract_document_preview(
                filename=filename,
                file_bytes=file_bytes,
                upload_dir=settings.uploads_path,
                workspace_id=workspace_id,
                existing_equipment=existing_eq,
                document_version=next_ver,
                existing_stored_path=file_path,
            )
            if (time.monotonic() - t0) > timeout_s:
                raise TimeoutError(f"Document extraction exceeded processing timeout ({timeout_s}s).")
            save_document_draft(preview, workspace_id=workspace_id, user_id=user_id, client=client)

            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE batch_documents SET status = 'AI Review', last_stage = 'ai_review', updated_at = ? WHERE doc_record_id = ?",
                        (_now_iso(), doc_record_id),
                    )
                    conn.commit()

            review = review_extracted_document(preview, is_duplicate=is_dup, duplicate_of_id=dup_of)
            final_status = "Ready for Approval" if review.eligible_for_bulk_approval else "Needs Attention"
            dur_ms = int((time.monotonic() - t0) * 1000)
            done_at = _now_iso()

            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE batch_documents
                        SET status = ?, last_stage = 'reviewed', duration_ms = ?, completed_at = ?,
                            failure_reason = NULL, document_id = ?, document_type = ?,
                            eligible_for_bulk_approval = ?, entity_count = ?, relationship_count = ?,
                            maintenance_count = ?, conflict_count = ?,
                            review_json = ?, preview_json = ?, updated_at = ?
                        WHERE doc_record_id = ?
                        """,
                        (
                            final_status,
                            dur_ms,
                            done_at,
                            preview.document_id,
                            preview.document_type,
                            1 if review.eligible_for_bulk_approval else 0,
                            len(preview.entities),
                            len(preview.relationships),
                            len(preview.maintenance_records),
                            len(preview.conflicts),
                            review.model_dump_json(),
                            preview.model_dump_json(),
                            done_at,
                            doc_record_id,
                        ),
                    )
                    conn.commit()
        except Exception as exc:
            dur_ms = int((time.monotonic() - t0) * 1000)
            max_retries = max(0, int(settings.batch_max_retries or 3))
            is_permanent = isinstance(exc, ValueError)
            logger.warning("Batch document %s failed (attempt %s): %s", doc_record_id, current_attempts, exc)
            schedule_timer_s: Optional[int] = None
            with self._lock:
                with self._connect() as conn:
                    if not is_permanent and current_attempts < max_retries and not self._shutting_down:
                        backoff_s = min(60, 2 ** current_attempts)
                        next_at = (datetime.now(timezone.utc) + timedelta(seconds=backoff_s)).isoformat()
                        conn.execute(
                            """
                            UPDATE batch_documents
                            SET status = 'Retry Pending', failure_reason = ?, retry_count = retry_count + 1,
                                next_retry_at = ?, duration_ms = ?, updated_at = ?
                            WHERE doc_record_id = ?
                            """,
                            (str(exc), next_at, dur_ms, _now_iso(), doc_record_id),
                        )
                        schedule_timer_s = backoff_s
                    else:
                        conn.execute(
                            """
                            UPDATE batch_documents
                            SET status = 'Failed', failure_reason = ?, completed_at = ?, duration_ms = ?, updated_at = ?
                            WHERE doc_record_id = ?
                            """,
                            (str(exc), _now_iso(), dur_ms, _now_iso(), doc_record_id),
                        )
                    conn.commit()
            if schedule_timer_s is not None and not self._shutting_down:
                tm = threading.Timer(schedule_timer_s, self._dispatch_pending_from_db, kwargs={"client": client})
                tm.daemon = True
                with self._lock:
                    self._timers.append(tm)
                tm.start()
        finally:
            with self._lock:
                self._inflight.pop(doc_record_id, None)
            if batch_id:
                self._refresh_batch_status(batch_id)
            if not self._shutting_down:
                self._dispatch_pending_from_db(client=client)

    def _refresh_batch_status(self, batch_id: str) -> None:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT status FROM batch_documents WHERE batch_id = ?",
                    (batch_id,),
                ).fetchall()
                statuses = [r["status"] for r in rows]
                if any(s in PENDING_PROCESSING_STATES for s in statuses):
                    bstat = "processing"
                    comp_at = None
                elif any(s in ("Failed", "Needs Attention") for s in statuses):
                    bstat = "completed_with_exceptions"
                    comp_at = _now_iso()
                else:
                    bstat = "completed"
                    comp_at = _now_iso()
                conn.execute(
                    "UPDATE batch_jobs SET status = ?, completed_at = ?, updated_at = ? WHERE batch_id = ?",
                    (bstat, comp_at, _now_iso(), batch_id),
                )
                conn.commit()

    def wait_for_batch(self, batch_id: str, timeout: float = 30.0) -> None:
        """Block until all currently queued/processing documents in a batch finish (primarily for tests)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                with self._connect() as conn:
                    rem = conn.execute(
                        """
                        SELECT COUNT(*) FROM batch_documents
                        WHERE batch_id = ? AND status IN ('Uploaded', 'Queued', 'Processing', 'AI Review', 'Retry Pending')
                        """,
                        (batch_id,),
                    ).fetchone()[0]
                if rem == 0:
                    return
            time.sleep(0.05)

    def recover_interrupted_batches(self, client: RelateClient = relate_client) -> int:
        """Resume any documents left mid-flight if the backend server restarted."""
        to_resume: List[Tuple[str, str]] = []
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT batch_id, doc_record_id FROM batch_documents
                    WHERE status IN ('Uploaded', 'Queued', 'Processing', 'AI Review', 'Retry Pending')
                    """
                ).fetchall()
                for r in rows:
                    conn.execute(
                        "UPDATE batch_documents SET status = 'Queued', updated_at = ? WHERE doc_record_id = ?",
                        (_now_iso(), r["doc_record_id"]),
                    )
                    to_resume.append((r["batch_id"], r["doc_record_id"]))
                conn.commit()
        for bid, did in to_resume:
            self.enqueue_documents(batch_id=bid, doc_record_ids=[did], client=client)
        return len(to_resume)

    def _row_to_doc_item(self, row: sqlite3.Row, include_preview: bool = False) -> BatchDocumentItem:
        rev = BatchAiReviewResult.model_validate_json(row["review_json"]) if row["review_json"] else None
        prev = IngestionPreviewResponse.model_validate_json(row["preview_json"]) if (include_preview and row["preview_json"]) else None
        return BatchDocumentItem(
            doc_record_id=row["doc_record_id"],
            batch_id=row["batch_id"],
            filename=row["filename"],
            file_hash=row["file_hash"],
            file_size_bytes=int(row["file_size_bytes"] or 0),
            status=row["status"],
            last_stage=row["last_stage"],
            retry_count=int(row["retry_count"] or 0),
            duration_ms=int(row["duration_ms"] or 0),
            failure_reason=row["failure_reason"],
            rejection_reason=row["rejection_reason"],
            is_duplicate=bool(row["is_duplicate"]),
            duplicate_of_id=row["duplicate_of_id"],
            document_id=row["document_id"],
            document_type=row["document_type"],
            eligible_for_bulk_approval=bool(row["eligible_for_bulk_approval"]),
            entity_count=int(row["entity_count"] or 0),
            relationship_count=int(row["relationship_count"] or 0),
            maintenance_count=int(row["maintenance_count"] or 0),
            conflict_count=int(row["conflict_count"] or 0),
            review=rev,
            preview=prev,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            approved_at=row["approved_at"],
        )

    def _compute_counts(self, docs: List[BatchDocumentItem]) -> Tuple[BatchCounts, float]:
        c = BatchCounts(total_uploaded=len(docs))
        for d in docs:
            if d.status in ("Uploaded", "Queued", "Retry Pending"):
                c.queued += 1
            elif d.status in ("Processing", "AI Review"):
                c.processing += 1
            else:
                c.completed += 1
            if d.status == "Ready for Approval":
                c.ready_for_approval += 1
            elif d.status == "Needs Attention":
                c.needs_attention += 1
            elif d.status == "Failed":
                c.failed += 1
            elif d.status == "Approved":
                c.approved += 1
            elif d.status == "Rejected":
                c.rejected += 1
            if d.is_duplicate:
                c.duplicates += 1
            if d.conflict_count > 0:
                c.conflicting_specs += 1
        pct = round((c.completed / max(1, c.total_uploaded)) * 100.0, 1) if c.total_uploaded else 100.0
        return c, pct

    def list_batches(self, *, workspace_id: str) -> List[BatchJobSummary]:
        with self._lock:
            with self._connect() as conn:
                jobs = conn.execute(
                    "SELECT * FROM batch_jobs WHERE workspace_id = ? ORDER BY created_at DESC",
                    (workspace_id,),
                ).fetchall()
                summaries: List[BatchJobSummary] = []
                for job in jobs:
                    doc_rows = conn.execute(
                        "SELECT * FROM batch_documents WHERE batch_id = ? AND workspace_id = ?",
                        (job["batch_id"], workspace_id),
                    ).fetchall()
                    docs = [self._row_to_doc_item(r, include_preview=False) for r in doc_rows]
                    counts, pct = self._compute_counts(docs)
                    summaries.append(
                        BatchJobSummary(
                            batch_id=job["batch_id"],
                            workspace_id=workspace_id,
                            status=job["status"],
                            counts=counts,
                            progress_percent=pct,
                            created_at=job["created_at"],
                            updated_at=job["updated_at"],
                            completed_at=job["completed_at"],
                            last_error=job["last_error"],
                        )
                    )
                return summaries

    def get_batch_detail(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        status_filter: Optional[str] = None,
    ) -> Optional[BatchDetailResponse]:
        with self._lock:
            with self._connect() as conn:
                job = conn.execute(
                    "SELECT * FROM batch_jobs WHERE batch_id = ? AND workspace_id = ?",
                    (batch_id, workspace_id),
                ).fetchone()
                if job is None:
                    return None
                doc_rows = conn.execute(
                    "SELECT * FROM batch_documents WHERE batch_id = ? AND workspace_id = ? ORDER BY created_at ASC, filename ASC",
                    (batch_id, workspace_id),
                ).fetchall()
                all_docs = [self._row_to_doc_item(r, include_preview=False) for r in doc_rows]
                counts, pct = self._compute_counts(all_docs)
                filtered = (
                    [d for d in all_docs if d.status.lower() == status_filter.lower()]
                    if status_filter
                    else all_docs
                )
                return BatchDetailResponse(
                    batch=BatchJobSummary(
                        batch_id=job["batch_id"],
                        workspace_id=workspace_id,
                        status=job["status"],
                        counts=counts,
                        progress_percent=pct,
                        created_at=job["created_at"],
                        updated_at=job["updated_at"],
                        completed_at=job["completed_at"],
                        last_error=job["last_error"],
                    ),
                    documents=filtered,
                )

    def get_batch_document_detail(
        self,
        *,
        batch_id: str,
        doc_record_id: str,
        workspace_id: str,
    ) -> Optional[BatchDocumentItem]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM batch_documents WHERE batch_id = ? AND doc_record_id = ? AND workspace_id = ?",
                    (batch_id, doc_record_id, workspace_id),
                ).fetchone()
                if row is None:
                    return None
                return self._row_to_doc_item(row, include_preview=True)

    def update_batch_document_resolution(
        self,
        *,
        batch_id: str,
        doc_record_id: str,
        workspace_id: str,
        updated_preview: IngestionPreviewResponse,
        clear_duplicate: bool = False,
    ) -> Optional[BatchDocumentItem]:
        """Persist engineer fixes on an exception document and re-run the AI Batch Review Agent."""
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM batch_documents WHERE batch_id = ? AND doc_record_id = ? AND workspace_id = ?",
                    (batch_id, doc_record_id, workspace_id),
                ).fetchone()
                if row is None:
                    return None
                is_dup = False if clear_duplicate else bool(row["is_duplicate"])
                dup_of = None if clear_duplicate else row["duplicate_of_id"]
                review = review_extracted_document(
                    updated_preview, is_duplicate=is_dup, duplicate_of_id=dup_of
                )
                new_status = "Ready for Approval" if review.eligible_for_bulk_approval else "Needs Attention"
                conn.execute(
                    """
                    UPDATE batch_documents
                    SET status = ?, is_duplicate = ?, duplicate_of_id = ?,
                        eligible_for_bulk_approval = ?, document_type = ?,
                        entity_count = ?, relationship_count = ?,
                        maintenance_count = ?, conflict_count = ?,
                        review_json = ?, preview_json = ?, updated_at = ?
                    WHERE doc_record_id = ?
                    """,
                    (
                        new_status,
                        1 if is_dup else 0,
                        dup_of,
                        1 if review.eligible_for_bulk_approval else 0,
                        updated_preview.document_type,
                        len(updated_preview.entities),
                        len(updated_preview.relationships),
                        len(updated_preview.maintenance_records),
                        len(updated_preview.conflicts),
                        review.model_dump_json(),
                        updated_preview.model_dump_json(),
                        _now_iso(),
                        doc_record_id,
                    ),
                )
                conn.commit()
        self._refresh_batch_status(batch_id)
        return self.get_batch_document_detail(
            batch_id=batch_id, doc_record_id=doc_record_id, workspace_id=workspace_id
        )

    def retry_failed_documents(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        client: RelateClient = relate_client,
    ) -> List[str]:
        retry_ids: List[str] = []
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT doc_record_id FROM batch_documents
                    WHERE batch_id = ? AND workspace_id = ? AND status IN ('Failed', 'Retry Pending')
                    """,
                    (batch_id, workspace_id),
                ).fetchall()
                for r in rows:
                    did = r["doc_record_id"]
                    conn.execute(
                        """
                        UPDATE batch_documents
                        SET status = 'Retry Pending', retry_count = retry_count + 1,
                            failure_reason = NULL, updated_at = ?
                        WHERE doc_record_id = ?
                        """,
                        (_now_iso(), did),
                    )
                    retry_ids.append(did)
                if retry_ids:
                    conn.execute(
                        "UPDATE batch_jobs SET status = 'processing', updated_at = ? WHERE batch_id = ?",
                        (_now_iso(), batch_id),
                    )
                conn.commit()
        if retry_ids:
            self.enqueue_documents(batch_id=batch_id, doc_record_ids=retry_ids, client=client)
        return retry_ids

    def reject_documents(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        req: BatchRejectRequest,
    ) -> int:
        if not req.doc_record_ids:
            return 0
        count = 0
        with self._lock:
            with self._connect() as conn:
                for did in req.doc_record_ids:
                    cur = conn.execute(
                        """
                        UPDATE batch_documents
                        SET status = 'Rejected', rejection_reason = ?, eligible_for_bulk_approval = 0, updated_at = ?
                        WHERE batch_id = ? AND workspace_id = ? AND doc_record_id = ? AND status <> 'Approved'
                        """,
                        (req.reason, _now_iso(), batch_id, workspace_id, did),
                    )
                    count += cur.rowcount
                conn.commit()
        self._refresh_batch_status(batch_id)
        return count

    def preview_bulk_approval(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        req: BatchApprovePreviewRequest,
    ) -> Optional[BatchApprovePreviewResponse]:
        detail = self.get_batch_detail(batch_id=batch_id, workspace_id=workspace_id)
        if detail is None:
            return None

        target_set = set(req.doc_record_ids) if req.mode == "selected" else None
        eligible_ids: List[str] = []
        excluded: List[Dict[str, str]] = []
        tot_ent = 0
        tot_rel = 0
        tot_maint = 0
        warnings: List[str] = []

        for doc in detail.documents:
            if target_set is not None and doc.doc_record_id not in target_set:
                continue
            if doc.status == "Approved":
                excluded.append({"doc_record_id": doc.doc_record_id, "filename": doc.filename, "reason": "Already approved"})
                continue
            if doc.eligible_for_bulk_approval and doc.status == "Ready for Approval":
                eligible_ids.append(doc.doc_record_id)
                tot_ent += doc.entity_count
                tot_rel += doc.relationship_count
                tot_maint += doc.maintenance_count
            else:
                reason = (
                    (doc.review.blocking_reasons[0] if doc.review and doc.review.blocking_reasons else None)
                    or doc.failure_reason
                    or f"Status is '{doc.status}'"
                )
                excluded.append({"doc_record_id": doc.doc_record_id, "filename": doc.filename, "reason": reason})

        if excluded:
            warnings.append(f"{len(excluded)} document(s) are ineligible and will be excluded for human review.")

        return BatchApprovePreviewResponse(
            batch_id=batch_id,
            workspace_id=workspace_id,
            mode=req.mode,
            eligible_count=len(eligible_ids),
            excluded_count=len(excluded),
            total_entities=tot_ent,
            total_relationships=tot_rel,
            total_maintenance=tot_maint,
            warnings=warnings,
            eligible_doc_ids=eligible_ids,
            excluded_docs=excluded,
        )

    def approve_batch_documents(
        self,
        *,
        batch_id: str,
        workspace_id: str,
        user_id: str,
        user_email: str = "",
        req: BatchApproveRequest,
        client: RelateClient = relate_client,
        auditor: AuditAndActionStore = audit_store,
    ) -> Optional[BatchApproveResponse]:
        if not req.confirm:
            raise ValueError("Explicit confirmation (confirm=true) is required before executing bulk approval.")

        detail = self.get_batch_detail(batch_id=batch_id, workspace_id=workspace_id)
        if detail is None:
            return None

        target_set = set(req.doc_record_ids) if req.mode == "selected" else None
        results: List[BatchApproveResultItem] = []
        approved_cnt = 0
        failed_cnt = 0
        skipped_cnt = 0

        for summary_doc in detail.documents:
            if target_set is not None and summary_doc.doc_record_id not in target_set:
                continue

            full_doc = self.get_batch_document_detail(
                batch_id=batch_id, doc_record_id=summary_doc.doc_record_id, workspace_id=workspace_id
            )
            if full_doc is None or full_doc.preview is None:
                skipped_cnt += 1
                results.append(BatchApproveResultItem(doc_record_id=summary_doc.doc_record_id, filename=summary_doc.filename, status="skipped", error="No extracted preview available"))
                continue

            if full_doc.status == "Approved":
                skipped_cnt += 1
                results.append(BatchApproveResultItem(doc_record_id=full_doc.doc_record_id, filename=full_doc.filename, status="skipped", error="Already approved"))
                continue

            # Re-validate eligibility right before commit (policy safety)
            recheck = review_extracted_document(
                full_doc.preview, is_duplicate=full_doc.is_duplicate, duplicate_of_id=full_doc.duplicate_of_id
            )
            if not recheck.eligible_for_bulk_approval:
                skipped_cnt += 1
                results.append(
                    BatchApproveResultItem(
                        doc_record_id=full_doc.doc_record_id,
                        filename=full_doc.filename,
                        status="skipped",
                        error="; ".join(recheck.blocking_reasons) or "Failed approval policy gate",
                    )
                )
                continue

            try:
                p = full_doc.preview
                for item in (*p.entities, *p.relationships, *p.maintenance_records, *p.safety_notes, *p.hazop_items, *p.inspection_records, *p.sop_steps):
                    item.approval_status = "approved"
                    item.include = True
                    if hasattr(item, "verified"):
                        item.verified = True

                confirm_payload = IngestionConfirmRequest(
                    document_id=p.document_id,
                    filename=p.filename,
                    document_type=p.document_type,
                    source_path=p.source_path,
                    extracted_text=p.extracted_text,
                    document_version=p.document_version,
                    entities=p.entities,
                    relationships=p.relationships,
                    maintenance_records=p.maintenance_records,
                    safety_notes=p.safety_notes,
                    hazop_items=p.hazop_items,
                    inspection_records=p.inspection_records,
                    sop_steps=p.sop_steps,
                    resolution_candidates=p.resolution_candidates,
                    conflicts=p.conflicts,
                )
                conf_res = plant_service.confirm_ingestion(confirm_payload, client=client, workspace_id=workspace_id)

                # Verify Relate write succeeded
                persisted_doc = get_document(p.document_id, client=client, workspace_id=workspace_id)
                if persisted_doc is None or persisted_doc.processing_status != "ingested":
                    raise RuntimeError("Relate write verification failed: ingested document not found.")

                now = _now_iso()
                with self._lock:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE batch_documents SET status = 'Approved', approved_at = ?, updated_at = ? WHERE doc_record_id = ?",
                            (now, now, full_doc.doc_record_id),
                        )
                        conn.commit()

                approved_cnt += 1
                results.append(
                    BatchApproveResultItem(
                        doc_record_id=full_doc.doc_record_id,
                        filename=full_doc.filename,
                        status="approved",
                        ingested_entities=conf_res.ingested_entities,
                        ingested_relationships=conf_res.ingested_relationships,
                    )
                )
            except Exception as exc:
                failed_cnt += 1
                with self._lock:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE batch_documents SET status = 'Failed', failure_reason = ?, updated_at = ? WHERE doc_record_id = ?",
                            (str(exc), _now_iso(), full_doc.doc_record_id),
                        )
                        conn.commit()
                results.append(
                    BatchApproveResultItem(
                        doc_record_id=full_doc.doc_record_id,
                        filename=full_doc.filename,
                        status="failed",
                        error=str(exc),
                    )
                )

        self._refresh_batch_status(batch_id)
        auditor.log_audit_event(
            workspace_id=workspace_id,
            user_id=user_id,
            user_email=user_email,
            action_type=f"batch_approve_{req.mode}",
            category="batch_job",
            scope=batch_id,
            target_ids=[r.doc_record_id for r in results if r.status == "approved"],
            affected_count=approved_cnt,
            verified_remaining=failed_cnt,
            status="executed_with_failures" if failed_cnt else "executed",
            details=f"Batch {batch_id}: approved={approved_cnt}, failed={failed_cnt}, skipped={skipped_cnt}",
        )

        final_status = "completed_with_failures" if failed_cnt else "completed"
        return BatchApproveResponse(
            batch_id=batch_id,
            status=final_status,
            approved_count=approved_cnt,
            failed_count=failed_cnt,
            skipped_count=skipped_cnt,
            results=results,
        )


batch_manager = PersistentBatchManager()
