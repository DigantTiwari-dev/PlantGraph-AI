from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class EquipmentSummary(BaseModel):
    id: str
    name: str
    equipment_type: str
    description: str = ""
    status: str = "Operational"
    location: str = ""
    specifications: Dict[str, Any] = Field(default_factory=dict)
    source_document: Optional[str] = None
    open_maintenance_count: int = 0
    highest_severity: Optional[str] = None


class MaintenanceRecordItem(BaseModel):
    id: str
    equipment_id: str
    equipment_name: Optional[str] = None
    equipment_type: Optional[str] = None
    issue: str
    severity: str
    status: str
    reported_date: str
    recommended_action: str = ""
    description: str = ""
    source_document: Optional[str] = None
    page: Optional[int] = None


class RelationshipEdgeItem(BaseModel):
    id: str
    source: str
    target: str
    type: str
    line_tag: Optional[str] = None
    evidence: Optional[str] = None
    source_document: Optional[str] = None
    confidence: str = "verified"
    verified: bool = True


class DocumentItem(BaseModel):
    id: str
    filename: str
    document_type: str
    source_path: str
    extracted_text: str = ""
    ingested_at: Optional[str] = None
    mentioned_equipment: List[str] = Field(default_factory=list)


class GraphNodeDTO(BaseModel):
    id: str
    label: str
    node_category: str  # Equipment, Plant, Document, MaintenanceRecord, Pipeline
    equipment_type: str
    labels: List[str] = Field(default_factory=list)
    properties: Dict[str, Any] = Field(default_factory=dict)
    has_active_issue: bool = False
    open_issues_count: int = 0
    highest_severity: Optional[str] = None


class GraphEdgeDTO(BaseModel):
    id: str
    source: str
    target: str
    type: str
    properties: Dict[str, Any] = Field(default_factory=dict)


class GraphPayload(BaseModel):
    nodes: List[GraphNodeDTO]
    edges: List[GraphEdgeDTO]
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DashboardStatsResponse(BaseModel):
    total_equipment: int
    total_relationships: int
    active_maintenance_issues: int
    total_maintenance_records: int
    uploaded_documents: int
    equipment_by_type: Dict[str, int]
    equipment_health: List[EquipmentSummary]
    recent_ingestion_activity: List[DocumentItem]
    database_status: str
    database_path: str


class AgentQueryRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)


class AgentStep(BaseModel):
    step: str
    tool: str
    summary: str
    cypher: Optional[str] = None


class EvidenceReference(BaseModel):
    type: str  # equipment, maintenance, document, relationship
    id: str
    title: str
    detail: str
    source_document: Optional[str] = None
    page: Optional[int] = None


class AgentQueryResponse(BaseModel):
    question: str
    answer: str
    mode: str  # "llm" or "deterministic_fallback"
    steps: List[AgentStep]
    cypher_queries: List[str]
    highlighted_node_ids: List[str]
    highlighted_edge_ids: List[str]
    evidence: List[EvidenceReference]
    graph_context: Optional[GraphPayload] = None


class ExtractedEntityDraft(BaseModel):
    id: str
    name: str
    equipment_type: str
    description: str = ""
    status: str = "Operational"
    location: str = ""
    specifications: Dict[str, Any] = Field(default_factory=dict)
    confidence: str = "verified"
    include: bool = True


class ExtractedRelationshipDraft(BaseModel):
    source: str
    target: str
    type: str
    line_tag: Optional[str] = None
    evidence: str = ""
    confidence: str = "verified"  # "verified" or "uncertain"
    verified: bool = True
    include: bool = True


class ExtractedMaintenanceDraft(BaseModel):
    id: str
    equipment_id: str
    issue: str
    severity: str = "Medium"
    status: str = "Open"
    reported_date: str = ""
    recommended_action: str = ""
    page: Optional[int] = None
    confidence: str = "verified"
    include: bool = True


class IngestionPreviewResponse(BaseModel):
    document_id: str
    filename: str
    document_type: str
    source_path: str
    file_size_bytes: int
    extraction_method: str
    ocr_used: bool = False
    warnings: List[str] = Field(default_factory=list)
    extracted_text_preview: str
    extracted_text: str
    entities: List[ExtractedEntityDraft]
    relationships: List[ExtractedRelationshipDraft]
    maintenance_records: List[ExtractedMaintenanceDraft]


class IngestionConfirmRequest(BaseModel):
    document_id: str
    filename: str
    document_type: str
    source_path: str
    extracted_text: str
    plant_id: str = "PLANT-01"
    plant_name: str = "Demo Water Treatment Plant"
    entities: List[ExtractedEntityDraft] = Field(default_factory=list)
    relationships: List[ExtractedRelationshipDraft] = Field(default_factory=list)
    maintenance_records: List[ExtractedMaintenanceDraft] = Field(default_factory=list)


class IngestionConfirmResponse(BaseModel):
    status: str
    document_id: str
    filename: str
    bookmark: Optional[str] = None
    stats: Dict[str, int] = Field(default_factory=dict)
    ingested_entities: int
    ingested_relationships: int
    ingested_maintenance_records: int
