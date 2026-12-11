from __future__ import annotations

from typing import List, Optional
import logging
import uuid
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from app.agent.checkpointing import get_checkpointer
from app.agent.graph_agent import run_agent_query
from app.agent.llm_provider import get_active_provider, has_llm_configured, redact_secret
from app.agent.memory import delete_memory, list_memories, store_memory_record, update_memory
from app.auth.dependencies import get_current_user, require_role
from app.config import settings
from app.database.graph_store import (
    backfill_workspace_evidence,
    list_evidence_claims,
    update_evidence_claim_status,
)
from app.database.relate_client import RelateDatabaseError, relate_client
from app.ingestion.extractor import ALLOWED_EXTENSIONS, MAX_FILE_SIZE_BYTES
from app.schemas.models import (
    ActionExecuteRequest,
    ActionExecuteResponse,
    ActionStageRequest,
    ActionStageResponse,
    AgentMemoryCreateRequest,
    AgentMemoryItem,
    AgentMemoryUpdateRequest,
    AgentQueryRequest,
    AgentQueryResponse,
    AuditLogItem,
    BatchApprovePreviewRequest,
    BatchApprovePreviewResponse,
    BatchApproveRequest,
    BatchApproveResponse,
    BatchDetailResponse,
    BatchDocumentItem,
    BatchJobSummary,
    BatchRejectRequest,
    ConflictRecordItem,
    ConflictResolutionRequest,
    ConversationHistoryResponse,
    ConversationThreadItem,
    DashboardStatsResponse,
    DeletionImpactReport,
    DeletionImpactRequest,
    DocumentItem,
    EquipmentSummary,
    EvidenceClaimDTO,
    EvidenceStatusUpdateRequest,
    GraphPayload,
    IngestionConfirmRequest,
    IngestionConfirmResponse,
    IngestionPreviewResponse,
    JudgeRunResponse,
    JudgeScenarioInfo,
    KnowledgeHealthResponse,
    MaintenanceRecordItem,
    MultiUploadResponse,
    RecordSummaryItem,
    SafetyNoteItem,
    UserProfile,
)
from app.services import plant_service, record_management
from app.services.audit_service import audit_store
from app.services.batch_service import QueueBackpressureError, batch_manager

router = APIRouter(prefix="/api")
logger = logging.getLogger("plantgraph.api")


@router.get("/health")
def health_check():
    try:
        return relate_client.health_check()
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate database unavailable: {exc}") from exc


@router.get("/dashboard/stats", response_model=DashboardStatsResponse)
def dashboard_stats(current_user: UserProfile = Depends(get_current_user)):
    try:
        return plant_service.get_dashboard_stats(workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/workspace/seed-demo")
def seed_workspace_demo(current_user: UserProfile = Depends(require_role("admin"))):
    try:
        return plant_service.seed_demo_for_workspace(workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Demo seed failed: {exc}") from exc


@router.get("/equipment", response_model=list[EquipmentSummary])
def get_equipment_list(
    equipment_type: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.list_equipment(
            equipment_type=equipment_type,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/equipment/{equipment_id}")
def get_equipment(equipment_id: str, current_user: UserProfile = Depends(get_current_user)):
    try:
        detail = plant_service.get_equipment_detail(
            equipment_id,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Equipment '{equipment_id}' not found.")
    return detail


@router.get("/equipment/{equipment_id}/connections")
def get_connections(
    equipment_id: str,
    depth: int = Query(default=2, ge=1, le=5),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        res = plant_service.get_equipment_connections(
            equipment_id,
            depth=depth,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not res.get("found"):
        raise HTTPException(status_code=404, detail=f"Equipment '{equipment_id}' not found.")
    return res


@router.get("/graph", response_model=GraphPayload)
def get_graph(
    include_documents: bool = Query(default=True),
    include_maintenance: bool = Query(default=True),
    include_pipelines: bool = Query(default=False),
    include_safety: bool = Query(default=True),
    limit: Optional[int] = Query(default=None, ge=10, le=2000),
    search: Optional[str] = Query(default=None),
    focus_id: Optional[str] = Query(default=None),
    depth: int = Query(default=2, ge=1, le=4),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.get_full_graph(
            include_documents=include_documents,
            include_maintenance=include_maintenance,
            include_pipelines=include_pipelines,
            include_safety=include_safety,
            workspace_id=current_user.workspace_id,
            limit=limit,
            search=search,
            focus_id=focus_id,
            depth=depth,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/graph/path")
def get_graph_path(
    source: str = Query(..., min_length=1),
    target: str = Query(..., min_length=1),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.find_shortest_path(
            source,
            target,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/agent/status")
def get_agent_status(current_user: UserProfile = Depends(get_current_user)):
    provider = get_active_provider()
    return {
        "provider": provider,
        "model": settings.openai_model if provider == "openai" else settings.gemini_model,
        "llm_configured": has_llm_configured(),
        "fallback_mode": "deterministic_relate",
    }


@router.post("/agent/query", response_model=AgentQueryResponse)
def query_agent(
    payload: AgentQueryRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    request_id = uuid.uuid4().hex[:10]
    try:
        res = run_agent_query(
            payload.question,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            user_role=current_user.workspace_role,
            thread_id=payload.thread_id,
        )
        if not (res.answer or "").strip():
            res.answer = "No response text was generated. Please try rephrasing your question."
        return res
    except HTTPException:
        raise
    except PermissionError as exc:
        logger.warning("[%s] Agent permission error: %s", request_id, exc)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        logger.error("[%s] Relate database error in agent query: %s", request_id, exc)
        raise HTTPException(
            status_code=503,
            detail=f"Relate database is temporarily unavailable (ref: {request_id}).",
        ) from exc
    except Exception as exc:
        safe_err = redact_secret(
            redact_secret(str(exc), settings.gemini_api_key),
            settings.openai_api_key,
        )
        logger.exception("[%s] Unexpected agent error: %s", request_id, safe_err)
        raise HTTPException(
            status_code=500,
            detail=f"AI Assistant encountered an unexpected error (ref: {request_id}). Please retry.",
        ) from exc


@router.get("/agent/threads", response_model=list[ConversationThreadItem])
def list_agent_threads(current_user: UserProfile = Depends(get_current_user)):
    saver = get_checkpointer()
    return saver.list_user_threads(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
    )


@router.get("/agent/threads/{thread_id}", response_model=ConversationHistoryResponse)
def get_agent_thread_history(
    thread_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    saver = get_checkpointer()
    msgs = saver.get_user_thread_messages(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
        thread_id=thread_id,
    )
    if msgs is None:
        raise HTTPException(status_code=404, detail=f"Conversation thread '{thread_id}' not found.")
    return ConversationHistoryResponse(thread_id=thread_id, messages=msgs)


@router.delete("/agent/threads/{thread_id}")
def delete_agent_thread(
    thread_id: str,
    current_user: UserProfile = Depends(require_role("admin")),
):
    saver = get_checkpointer()
    deleted = saver.delete_user_thread(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
        thread_id=thread_id,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Conversation thread '{thread_id}' not found.")
    return {"status": "deleted", "thread_id": thread_id}


async def _handle_preview_upload(
    file: UploadFile,
    current_user: UserProfile,
) -> IngestionPreviewResponse:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    content = await file.read()
    try:
        return plant_service.preview_uploaded_document(
            file.filename,
            content,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Text/CSV/JSON file must be valid UTF-8.") from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Failed to persist upload metadata: {exc}") from exc


@router.post("/documents/upload", response_model=MultiUploadResponse)
async def upload_documents(
    files: List[UploadFile] = File(...),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")
    previews: List[IngestionPreviewResponse] = []
    errors: List[dict[str, str]] = []
    for f in files:
        fname = f.filename or "unnamed"
        try:
            content = await f.read()
            if not f.filename:
                raise ValueError("Missing filename.")
            preview = plant_service.preview_uploaded_document(
                f.filename,
                content,
                workspace_id=current_user.workspace_id,
                user_id=current_user.id,
            )
            previews.append(preview)
        except (ValueError, UnicodeDecodeError) as exc:
            errors.append({"filename": fname, "error": str(exc)})
        except Exception as exc:
            errors.append({"filename": fname, "error": f"Extraction failed: {exc}"})

    if not previews and errors:
        raise HTTPException(status_code=400, detail=errors[0]["error"])
    return MultiUploadResponse(documents=previews, errors=errors)


@router.post("/ingestion/preview", response_model=IngestionPreviewResponse)
async def preview_ingestion(
    file: UploadFile = File(...),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    return await _handle_preview_upload(file, current_user)


@router.post("/ingestion/confirm", response_model=IngestionConfirmResponse)
def confirm_ingestion(
    payload: IngestionConfirmRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        return plant_service.confirm_ingestion(
            payload,
            workspace_id=current_user.workspace_id,
            reviewer_id=current_user.id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Failed to write to Relate: {exc}") from exc


@router.get("/documents", response_model=list[DocumentItem])
def get_documents(current_user: UserProfile = Depends(get_current_user)):
    try:
        return plant_service.list_documents(workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/documents/{document_id}", response_model=DocumentItem)
def get_document(document_id: str, current_user: UserProfile = Depends(get_current_user)):
    try:
        doc = plant_service.get_document(document_id, workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document '{document_id}' not found.")
    return doc


@router.post("/documents/{document_id}/reclassify", response_model=IngestionPreviewResponse)
def reclassify_document(
    document_id: str,
    document_type: str = Query(..., min_length=2),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        preview = plant_service.reclassify_document_draft(
            document_id,
            document_type,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if preview is None:
        raise HTTPException(status_code=404, detail=f"Document '{document_id}' not found.")
    return preview


@router.post("/documents/{document_id}/reject")
def reject_document(document_id: str, current_user: UserProfile = Depends(require_role("reviewer", "admin"))):
    try:
        rejected = plant_service.reject_document_extraction(
            document_id,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not rejected:
        raise HTTPException(
            status_code=404,
            detail=f"Document '{document_id}' not found in your workspace.",
        )
    return {"status": "rejected", "document_id": document_id}


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, current_user: UserProfile = Depends(require_role("admin"))):
    try:
        deleted = plant_service.delete_workspace_document(
            document_id,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Document '{document_id}' not found in your workspace.",
        )
    return {"status": "deleted", "document_id": document_id}


@router.get("/maintenance", response_model=list[MaintenanceRecordItem])
def get_maintenance(
    status: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    equipment_id: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.list_maintenance_records(
            status=status,
            severity=severity,
            equipment_id=equipment_id,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/maintenance/{record_id}", response_model=MaintenanceRecordItem)
def get_maintenance_detail(
    record_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        rec = plant_service.get_maintenance_record(
            record_id,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Maintenance record '{record_id}' not found.")
    return rec


@router.get("/safety", response_model=list[SafetyNoteItem])
def get_safety_notes(
    equipment_id: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.list_safety_notes(
            workspace_id=current_user.workspace_id,
            equipment_id=equipment_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/memory", response_model=list[AgentMemoryItem])
def list_user_memories(
    category: Optional[str] = Query(default=None),
    equipment_id: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return [
            AgentMemoryItem(**m)
            for m in list_memories(
                workspace_id=current_user.workspace_id,
                user_id=current_user.id,
                category=category,
                equipment_id=equipment_id,
            )
        ]
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/memory", response_model=AgentMemoryItem)
def create_user_memory(
    payload: AgentMemoryCreateRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        rec = store_memory_record(
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            category=payload.category,
            summary=payload.summary,
            equipment_ids=payload.equipment_ids,
            document_names=payload.document_names,
            source_thread_id=payload.source_thread_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=400, detail="Memory summary is trivial or too short.")
    return AgentMemoryItem(**rec)


@router.patch("/memory/{memory_id}", response_model=AgentMemoryItem)
def edit_user_memory(
    memory_id: str,
    payload: AgentMemoryUpdateRequest,
    current_user: UserProfile = Depends(require_role("admin")),
):
    try:
        rec = update_memory(
            memory_id=memory_id,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            summary=payload.summary,
            category=payload.category,
            status=payload.status,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found.")
    return AgentMemoryItem(**rec)


@router.delete("/memory/{memory_id}")
def remove_user_memory(
    memory_id: str,
    current_user: UserProfile = Depends(require_role("admin")),
):
    try:
        deleted = delete_memory(
            memory_id=memory_id,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found.")
    return {"status": "deleted", "memory_id": memory_id}


@router.get("/records", response_model=list[RecordSummaryItem])
def list_records(
    category: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    entity_type: Optional[str] = Query(default=None),
    document: Optional[str] = Query(default=None),
    review_status: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=True),
    only_archived: bool = Query(default=False),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return record_management.list_workspace_records(
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            category=category,
            search=search,
            entity_type=entity_type,
            document=document,
            review_status=review_status,
            include_archived=include_archived,
            only_archived=only_archived,
            date_from=date_from,
            date_to=date_to,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/records/impact", response_model=DeletionImpactReport)
def analyze_records_impact(
    payload: DeletionImpactRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return record_management.compute_impact_for_request(
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            category=payload.category,
            target_ids=payload.target_ids,
            scope=payload.scope,
            action_type=payload.action_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/records/stage-action", response_model=ActionStageResponse)
def stage_records_action(
    payload: ActionStageRequest,
    current_user: UserProfile = Depends(require_role("admin")),
):
    try:
        return record_management.stage_record_action(
            req=payload,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            user_email=current_user.email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _execute_staged_impl(payload: ActionExecuteRequest, current_user: UserProfile) -> ActionExecuteResponse:
    try:
        res = record_management.execute_staged_action(
            req=payload,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            user_email=current_user.email,
        )
    except record_management.ScopeConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail="Staged confirmation token not found for your user/workspace.")
    return res


@router.post("/records/execute-action", response_model=ActionExecuteResponse)
def execute_records_action(
    payload: ActionExecuteRequest,
    current_user: UserProfile = Depends(require_role("admin")),
):
    return _execute_staged_impl(payload, current_user)


@router.post("/agent/actions/confirm", response_model=ActionExecuteResponse)
def confirm_agent_staged_action(
    payload: ActionExecuteRequest,
    current_user: UserProfile = Depends(require_role("admin")),
):
    return _execute_staged_impl(payload, current_user)


@router.get("/audit", response_model=list[AuditLogItem])
def get_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    current_user: UserProfile = Depends(require_role("admin")),
):
    return audit_store.list_audit_logs(workspace_id=current_user.workspace_id, limit=limit)


@router.get("/batches/config")
def get_batch_upload_config(current_user: UserProfile = Depends(get_current_user)):
    return {
        "upload_chunk_size": max(1, int(settings.batch_upload_chunk_size or 25)),
        "max_concurrent_uploads": max(1, int(settings.batch_max_concurrent_uploads or 3)),
        "worker_count": max(1, int(settings.batch_worker_count or 2)),
        "max_inflight_queue": max(10, int(settings.batch_max_inflight_queue or 1000)),
        "max_file_size_bytes": MAX_FILE_SIZE_BYTES,
        "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
        "unlimited_file_count": True,
    }


@router.get("/batches/queue/status")
def get_batch_queue_status(current_user: UserProfile = Depends(get_current_user)):
    return batch_manager.get_queue_status(workspace_id=current_user.workspace_id)


@router.post("/batches/create")
def create_batch_job(current_user: UserProfile = Depends(require_role("reviewer", "admin"))):
    batch_id = batch_manager.create_batch(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
        user_email=current_user.email,
    )
    return {"batch_id": batch_id, "status": "queued"}


@router.post("/batches/upload", response_model=BatchDetailResponse)
async def upload_batch_documents(
    files: List[UploadFile] = File(...),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")
    batch_id = batch_manager.create_batch(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
        user_email=current_user.email,
    )
    try:
        await batch_manager.add_streamed_files_to_batch(
            batch_id=batch_id,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            upload_files=files,
            enqueue=True,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    detail = batch_manager.get_batch_detail(batch_id=batch_id, workspace_id=current_user.workspace_id)
    if detail is None:
        raise HTTPException(status_code=500, detail="Batch creation failed.")
    return detail


@router.post("/batches/{batch_id}/files", response_model=BatchDetailResponse)
async def append_batch_files(
    batch_id: str,
    files: List[UploadFile] = File(...),
    idempotency_keys: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")
    parsed_keys = [k.strip() for k in idempotency_keys.split(",")] if idempotency_keys else None
    try:
        await batch_manager.add_streamed_files_to_batch(
            batch_id=batch_id,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            upload_files=files,
            idempotency_keys=parsed_keys,
            enqueue=True,
        )
    except QueueBackpressureError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    detail = batch_manager.get_batch_detail(batch_id=batch_id, workspace_id=current_user.workspace_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    return detail


@router.get("/batches", response_model=list[BatchJobSummary])
def list_batches(current_user: UserProfile = Depends(get_current_user)):
    return batch_manager.list_batches(workspace_id=current_user.workspace_id)


@router.get("/batches/{batch_id}", response_model=BatchDetailResponse)
def get_batch_detail(
    batch_id: str,
    status: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    detail = batch_manager.get_batch_detail(
        batch_id=batch_id,
        workspace_id=current_user.workspace_id,
        status_filter=status,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    return detail


@router.get("/batches/{batch_id}/documents/{doc_record_id}", response_model=BatchDocumentItem)
def get_batch_document(
    batch_id: str,
    doc_record_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    doc = batch_manager.get_batch_document_detail(
        batch_id=batch_id,
        doc_record_id=doc_record_id,
        workspace_id=current_user.workspace_id,
    )
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Batch document '{doc_record_id}' not found.")
    return doc


@router.post("/batches/{batch_id}/documents/{doc_record_id}/resolve", response_model=BatchDocumentItem)
def resolve_batch_document(
    batch_id: str,
    doc_record_id: str,
    payload: IngestionPreviewResponse,
    clear_duplicate: bool = Query(default=False),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    doc = batch_manager.update_batch_document_resolution(
        batch_id=batch_id,
        doc_record_id=doc_record_id,
        workspace_id=current_user.workspace_id,
        updated_preview=payload,
        clear_duplicate=clear_duplicate,
    )
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Batch document '{doc_record_id}' not found.")
    return doc


@router.post("/batches/{batch_id}/approve-preview", response_model=BatchApprovePreviewResponse)
def preview_batch_approval(
    batch_id: str,
    payload: BatchApprovePreviewRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    res = batch_manager.preview_bulk_approval(
        batch_id=batch_id,
        workspace_id=current_user.workspace_id,
        req=payload,
    )
    if res is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    return res


@router.post("/batches/{batch_id}/approve", response_model=BatchApproveResponse)
def approve_batch(
    batch_id: str,
    payload: BatchApproveRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        res = batch_manager.approve_batch_documents(
            batch_id=batch_id,
            workspace_id=current_user.workspace_id,
            user_id=current_user.id,
            user_email=current_user.email,
            req=payload,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    return res


@router.post("/batches/{batch_id}/retry-failed")
def retry_failed_batch(
    batch_id: str,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    retried = batch_manager.retry_failed_documents(
        batch_id=batch_id,
        workspace_id=current_user.workspace_id,
    )
    return {"batch_id": batch_id, "retried_count": len(retried), "retried_doc_ids": retried}


@router.post("/batches/{batch_id}/reject")
def reject_batch_docs(
    batch_id: str,
    payload: BatchRejectRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    cnt = batch_manager.reject_documents(
        batch_id=batch_id,
        workspace_id=current_user.workspace_id,
        req=payload,
    )
    return {"batch_id": batch_id, "rejected_count": cnt}


@router.post("/batches/{batch_id}/resume")
def resume_batch_jobs(
    batch_id: str,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    detail = batch_manager.get_batch_detail(batch_id=batch_id, workspace_id=current_user.workspace_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    resumed = batch_manager.recover_interrupted_batches()
    return {"batch_id": batch_id, "resumed_count": resumed}


# ==============================================================================
# Edit 8 Part 3 — Streaming Telemetry, Connectors & Anomaly Alerts
# ==============================================================================
from app.schemas.models import (
    TelemetryAlertAckRequest,
    TelemetryConnectorCreate,
    TelemetryEventIngest,
    TelemetryMappingReviewRequest,
    TelemetryRuleCreate,
)
from app.telemetry.service import TelemetryError, telemetry_service


@router.get("/telemetry/summary")
def get_telemetry_summary(
    equipment_id: Optional[str] = Query(default=None),
    metric: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    current_user: UserProfile = Depends(get_current_user),
):
    return telemetry_service.query_equipment_telemetry(
        workspace_id=current_user.workspace_id,
        equipment_id=equipment_id,
        metric=metric,
        limit=limit,
    )


@router.get("/telemetry/connectors")
def list_telemetry_connectors(current_user: UserProfile = Depends(get_current_user)):
    return telemetry_service.list_connectors(workspace_id=current_user.workspace_id)


@router.post("/telemetry/connectors")
def create_telemetry_connector(
    payload: TelemetryConnectorCreate,
    current_user: UserProfile = Depends(require_role("admin")),
):
    return telemetry_service.create_connector(
        workspace_id=current_user.workspace_id,
        req=payload,
    )


@router.post("/telemetry/connectors/{connector_id}/poll")
def poll_telemetry_connector(
    connector_id: str,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        return telemetry_service.poll_http_connector(
            workspace_id=current_user.workspace_id,
            connector_id=connector_id,
        )
    except TelemetryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/telemetry/events")
def ingest_telemetry_event(
    payload: TelemetryEventIngest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        return telemetry_service.ingest_event(
            workspace_id=current_user.workspace_id,
            event=payload,
        )
    except TelemetryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/telemetry/events/batch")
def ingest_telemetry_batch(
    events: List[TelemetryEventIngest],
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    results = []
    errors = []
    for idx, ev in enumerate(events):
        try:
            results.append(telemetry_service.ingest_event(workspace_id=current_user.workspace_id, event=ev))
        except TelemetryError as exc:
            errors.append({"index": idx, "equipment_id": ev.equipment_id, "error": str(exc)})
    return {"ingested": sum(1 for r in results if r["status"] == "ingested"), "results": results, "errors": errors}


@router.post("/telemetry/import-csv")
async def import_telemetry_csv(
    file: UploadFile = File(...),
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    raw = (await file.read()).decode("utf-8", errors="ignore")
    return telemetry_service.ingest_csv(
        workspace_id=current_user.workspace_id,
        csv_text=raw,
        source_id=f"csv:{file.filename or 'upload.csv'}",
    )


@router.get("/telemetry/mappings")
def list_telemetry_mappings(current_user: UserProfile = Depends(get_current_user)):
    return telemetry_service.list_mappings(workspace_id=current_user.workspace_id)


@router.post("/telemetry/mappings/review")
def review_telemetry_mapping(
    payload: TelemetryMappingReviewRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    try:
        return telemetry_service.review_mapping(
            workspace_id=current_user.workspace_id,
            req=payload,
        )
    except TelemetryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/telemetry/rules")
def list_telemetry_rules(current_user: UserProfile = Depends(get_current_user)):
    return telemetry_service.list_rules(workspace_id=current_user.workspace_id)


@router.post("/telemetry/rules")
def create_telemetry_rule(
    payload: TelemetryRuleCreate,
    current_user: UserProfile = Depends(require_role("admin")),
):
    try:
        return telemetry_service.create_rule(
            workspace_id=current_user.workspace_id,
            req=payload,
        )
    except TelemetryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/telemetry/alerts")
def list_telemetry_alerts(
    equipment_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: UserProfile = Depends(get_current_user),
):
    return telemetry_service.list_alerts(
        workspace_id=current_user.workspace_id,
        equipment_id=equipment_id,
        status=status,
        severity=severity,
        limit=limit,
    )


@router.post("/telemetry/alerts/{alert_id}/acknowledge")
def acknowledge_telemetry_alert(
    alert_id: str,
    payload: TelemetryAlertAckRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    updated = telemetry_service.acknowledge_alert(
        workspace_id=current_user.workspace_id,
        alert_id=alert_id,
        user_email=current_user.email,
        req=payload,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Telemetry alert '{alert_id}' not found.")
    return updated


# Phase 2 — Evidence & Provenance Endpoints
@router.get("/evidence", response_model=list[EvidenceClaimDTO])
def get_workspace_evidence(
    target_id: Optional[str] = Query(default=None),
    target_type: Optional[str] = Query(default=None),
    verification_status: Optional[str] = Query(default=None),
    source_document: Optional[str] = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
):
    return list_evidence_claims(
        workspace_id=current_user.workspace_id,
        target_id=target_id,
        target_type=target_type,
        verification_status=verification_status,
        source_document=source_document,
    )


@router.post("/evidence/backfill")
def backfill_evidence_for_workspace(
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    created = backfill_workspace_evidence(workspace_id=current_user.workspace_id)
    return {"workspace_id": current_user.workspace_id, "statements_applied": created}


@router.post("/evidence/{evidence_id}/status", response_model=EvidenceClaimDTO)
def update_evidence_status(
    evidence_id: str,
    payload: EvidenceStatusUpdateRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    updated = update_evidence_claim_status(
        evidence_id=evidence_id,
        verification_status=payload.verification_status,
        reviewer_id=current_user.id,
        workspace_id=current_user.workspace_id,
        note=payload.note,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Evidence record '{evidence_id}' not found.")
    audit_store.log_audit_event(
        workspace_id=current_user.workspace_id,
        user_id=current_user.id,
        user_email=current_user.email,
        action_type=f"evidence_{payload.verification_status}",
        category="evidence",
        scope="specific",
        target_ids=[evidence_id],
        affected_count=1,
        verified_remaining=0,
        status="succeeded",
        details=f"target_id={updated.target_id} note={payload.note or ''}",
    )
    return updated


# Phase 4 — Industrial Impact Intelligence Engine
@router.get("/impact/{equipment_id}")
def get_equipment_impact(
    equipment_id: str,
    max_depth: int = Query(default=3, ge=1, le=5),
    current_user: UserProfile = Depends(get_current_user),
):
    from app.agent.tools import impact_analysis_traversal

    try:
        return impact_analysis_traversal(
            equipment_id=equipment_id,
            max_hops=max_depth,
            workspace_id=current_user.workspace_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Phase 5 — Knowledge Health, Gap Detection & Contradiction Resolution
@router.get("/knowledge-health", response_model=KnowledgeHealthResponse)
def get_knowledge_health(current_user: UserProfile = Depends(get_current_user)):
    from app.services.knowledge_health import compute_knowledge_health

    try:
        return compute_knowledge_health(workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/knowledge-health/metric/{metric_key}")
def get_knowledge_health_metric_items(
    metric_key: str,
    current_user: UserProfile = Depends(get_current_user),
):
    from app.services.knowledge_health import compute_knowledge_health

    health = compute_knowledge_health(workspace_id=current_user.workspace_id)
    items = health.affected_by_metric.get(metric_key)
    if items is None:
        raise HTTPException(status_code=404, detail=f"Unknown knowledge health metric '{metric_key}'.")
    return {
        "metric_key": metric_key,
        "count": len(items),
        "items": [i.model_dump() for i in items],
    }


@router.get("/conflicts", response_model=list[ConflictRecordItem])
def get_workspace_conflicts(current_user: UserProfile = Depends(get_current_user)):
    from app.services.knowledge_health import list_workspace_conflicts

    return list_workspace_conflicts(workspace_id=current_user.workspace_id)


@router.post("/conflicts/{conflict_id}/resolve", response_model=ConflictRecordItem)
def resolve_conflict(
    conflict_id: str,
    payload: ConflictResolutionRequest,
    current_user: UserProfile = Depends(require_role("reviewer", "admin")),
):
    from app.services.knowledge_health import resolve_workspace_conflict

    resolved = resolve_workspace_conflict(
        conflict_id=conflict_id,
        resolution=payload.resolution,
        reviewer_id=current_user.id,
        reviewer_email=current_user.email,
        workspace_id=current_user.workspace_id,
        note=payload.note,
    )
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"Conflict '{conflict_id}' not found.")
    return resolved


# Phase 8 — Judge Mode Benchmark Endpoints
@router.post("/judge/setup")
def setup_judge_mode(current_user: UserProfile = Depends(get_current_user)):
    from app.services.judge_service import setup_judge_workspace

    try:
        return setup_judge_workspace(user_id=current_user.id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/judge/scenarios", response_model=list[JudgeScenarioInfo])
def get_judge_scenarios(current_user: UserProfile = Depends(get_current_user)):
    from app.services.judge_service import list_judge_scenarios

    return list_judge_scenarios()


@router.post("/judge/run/{scenario_id}", response_model=JudgeRunResponse)
def execute_judge_scenario(
    scenario_id: str,
    current_user: UserProfile = Depends(get_current_user),
):
    from app.services.judge_service import run_judge_scenario

    try:
        return run_judge_scenario(scenario_id=scenario_id, user_id=current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
