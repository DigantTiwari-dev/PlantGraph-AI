from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from app.agent.graph_agent import run_agent_query
from app.auth.dependencies import get_current_user
from app.database.relate_client import RelateDatabaseError, relate_client
from app.schemas.models import (
    AgentQueryRequest,
    AgentQueryResponse,
    DashboardStatsResponse,
    DocumentItem,
    EquipmentSummary,
    GraphPayload,
    IngestionConfirmRequest,
    IngestionConfirmResponse,
    IngestionPreviewResponse,
    MaintenanceRecordItem,
    MultiUploadResponse,
    SafetyNoteItem,
    UserProfile,
)
from app.services import plant_service

router = APIRouter(prefix="/api")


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
def seed_workspace_demo(current_user: UserProfile = Depends(get_current_user)):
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
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.get_full_graph(
            include_documents=include_documents,
            include_maintenance=include_maintenance,
            include_pipelines=include_pipelines,
            include_safety=include_safety,
            workspace_id=current_user.workspace_id,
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


@router.post("/agent/query", response_model=AgentQueryResponse)
def query_agent(
    payload: AgentQueryRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return run_agent_query(payload.question, workspace_id=current_user.workspace_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate query failed: {exc}") from exc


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
    current_user: UserProfile = Depends(get_current_user),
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
    current_user: UserProfile = Depends(get_current_user),
):
    return await _handle_preview_upload(file, current_user)


@router.post("/ingestion/confirm", response_model=IngestionConfirmResponse)
def confirm_ingestion(
    payload: IngestionConfirmRequest,
    current_user: UserProfile = Depends(get_current_user),
):
    try:
        return plant_service.confirm_ingestion(
            payload,
            workspace_id=current_user.workspace_id,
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


@router.post("/documents/{document_id}/reject")
def reject_document(document_id: str, current_user: UserProfile = Depends(get_current_user)):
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
def delete_document(document_id: str, current_user: UserProfile = Depends(get_current_user)):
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
