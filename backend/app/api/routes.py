from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, File, HTTPException, Query, UploadFile

from app.agent.graph_agent import run_agent_query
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
def dashboard_stats():
    try:
        return plant_service.get_dashboard_stats()
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/equipment", response_model=list[EquipmentSummary])
def get_equipment_list(equipment_type: Optional[str] = Query(default=None)):
    try:
        return plant_service.list_equipment(equipment_type=equipment_type)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/equipment/{equipment_id}")
def get_equipment(equipment_id: str):
    try:
        detail = plant_service.get_equipment_detail(equipment_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Equipment '{equipment_id}' not found.")
    return detail


@router.get("/equipment/{equipment_id}/connections")
def get_connections(equipment_id: str, depth: int = Query(default=2, ge=1, le=5)):
    try:
        res = plant_service.get_equipment_connections(equipment_id, depth=depth)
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
):
    try:
        return plant_service.get_full_graph(
            include_documents=include_documents,
            include_maintenance=include_maintenance,
            include_pipelines=include_pipelines,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/graph/path")
def get_graph_path(
    source: str = Query(..., min_length=1),
    target: str = Query(..., min_length=1),
):
    try:
        return plant_service.find_shortest_path(source, target)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/agent/query", response_model=AgentQueryResponse)
def query_agent(payload: AgentQueryRequest):
    try:
        return run_agent_query(payload.question)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Relate query failed: {exc}") from exc


async def _handle_preview_upload(file: UploadFile) -> IngestionPreviewResponse:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    content = await file.read()
    try:
        return plant_service.preview_uploaded_document(file.filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Text/CSV/JSON file must be valid UTF-8.") from exc


@router.post("/documents/upload", response_model=IngestionPreviewResponse)
async def upload_document(file: UploadFile = File(...)):
    return await _handle_preview_upload(file)


@router.post("/ingestion/preview", response_model=IngestionPreviewResponse)
async def preview_ingestion(file: UploadFile = File(...)):
    return await _handle_preview_upload(file)


@router.post("/ingestion/confirm", response_model=IngestionConfirmResponse)
def confirm_ingestion(payload: IngestionConfirmRequest):
    try:
        return plant_service.confirm_ingestion(payload)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=f"Failed to write to Relate: {exc}") from exc


@router.get("/documents", response_model=list[DocumentItem])
def get_documents():
    try:
        return plant_service.list_documents()
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/documents/{document_id}", response_model=DocumentItem)
def get_document(document_id: str):
    try:
        doc = plant_service.get_document(document_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document '{document_id}' not found.")
    return doc


@router.get("/maintenance", response_model=list[MaintenanceRecordItem])
def get_maintenance(
    status: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    equipment_id: Optional[str] = Query(default=None),
):
    try:
        return plant_service.list_maintenance_records(
            status=status,
            severity=severity,
            equipment_id=equipment_id,
        )
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/maintenance/{record_id}", response_model=MaintenanceRecordItem)
def get_maintenance_detail(record_id: str):
    try:
        rec = plant_service.get_maintenance_record(record_id)
    except RelateDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Maintenance record '{record_id}' not found.")
    return rec
