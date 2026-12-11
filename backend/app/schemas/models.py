from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class UserRegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=6, max_length=128)
    full_name: str = Field(..., min_length=1, max_length=120)
    workspace_name: Optional[str] = Field(default=None, max_length=120)


class UserLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class UserProfile(BaseModel):
    id: str
    email: str
    full_name: str
    workspace_id: str
    workspace_name: str
    created_at: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile


class EquipmentSummary(BaseModel):
    id: str
    name: str
    equipment_type: str
    description: str = ""
    status: str = "Operational"
    location: str = ""
    specifications: Dict[str, Any] = Field(default_factory=dict)
    source_document: Optional[str] = None
    document_version: int = 1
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
    workspace_id: str = "default"
    processing_status: str = "ingested"
    file_size_bytes: int = 0
    extraction_method: str = ""
    warnings: List[str] = Field(default_factory=list)
    draft_preview: Optional["IngestionPreviewResponse"] = None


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
    thread_id: Optional[str] = Field(default=None, max_length=120)


class AgentStep(BaseModel):
    step: str
    tool: str
    summary: str
    cypher: Optional[str] = None
    status: str = "succeeded"  # planned | executed | succeeded | failed
    stage: str = "executed"  # planned | executed
    duration_ms: Optional[int] = None
    error: Optional[str] = None


class EvidenceReference(BaseModel):
    type: str  # equipment, maintenance, document, relationship, safety, hazop, inspection, specification, document_chunk
    id: str
    title: str
    detail: str
    source_document: Optional[str] = None
    page: Optional[int] = None
    confidence_tier: str = "verified_graph"  # verified_graph | extracted_document | agent_memory | unverified
    equipment_tag: Optional[str] = None
    property_name: Optional[str] = None
    value: Optional[str] = None
    revision: Optional[int] = None
    verification_status: str = "verified"


class AgentMemoryItem(BaseModel):
    id: str
    workspace_id: str
    user_id: str
    category: str = "observation"
    summary: str
    equipment_ids: List[str] = Field(default_factory=list)
    document_names: List[str] = Field(default_factory=list)
    source_thread_id: str = ""
    source_threads: List[str] = Field(default_factory=list)
    status: str = "active"
    created_at: str = ""
    updated_at: str = ""
    consolidated_count: int = 1


class AgentMemoryCreateRequest(BaseModel):
    category: str = "observation"
    summary: str = Field(..., min_length=8)
    equipment_ids: List[str] = Field(default_factory=list)
    document_names: List[str] = Field(default_factory=list)
    source_thread_id: str = ""


class AgentMemoryUpdateRequest(BaseModel):
    summary: Optional[str] = Field(default=None, min_length=8)
    category: Optional[str] = None
    status: Optional[str] = None


class PendingActionPreview(BaseModel):
    action_token: str
    action_type: str  # archive | delete | restore | archive_category | delete_category
    category: str
    scope_description: str
    target_ids: List[str] = Field(default_factory=list)
    total_targeted: int = 0
    impact_summary: str = ""
    direct_dependencies: int = 0
    indirect_dependencies: int = 0
    affected_relationships: int = 0
    affected_documents: int = 0
    affected_memories: int = 0
    preserved_records: List[str] = Field(default_factory=list)
    restorable: bool = False
    requires_confirmation: bool = True
    status: str = "pending_confirmation"  # pending_confirmation | executed | cancelled


class AgentQueryResponse(BaseModel):
    question: str
    answer: str
    thread_id: str = ""
    conversation_turns: int = 1
    mode: str  # "llm" or "deterministic_fallback"
    needs_clarification: bool = False
    error_category: Optional[str] = None
    plan: List[str] = Field(default_factory=list)
    graph_paths: List[Dict[str, Any]] = Field(default_factory=list)
    version_comparison: List[Dict[str, Any]] = Field(default_factory=list)
    pending_action: Optional[PendingActionPreview] = None
    steps: List[AgentStep]
    cypher_queries: List[str]
    highlighted_node_ids: List[str]
    highlighted_edge_ids: List[str]
    evidence: List[EvidenceReference]
    recalled_memories: List[AgentMemoryItem] = Field(default_factory=list)
    graph_context: Optional[GraphPayload] = None


class ConversationThreadItem(BaseModel):
    thread_id: str
    title: str
    created_at: str
    updated_at: str


class ConversationHistoryResponse(BaseModel):
    thread_id: str
    messages: List[Dict[str, Any]] = Field(default_factory=list)


class ExtractedEntityDraft(BaseModel):
    id: str
    name: str
    equipment_type: str
    description: str = ""
    status: str = "Operational"
    location: str = ""
    specifications: Dict[str, Any] = Field(default_factory=dict)
    aliases: List[str] = Field(default_factory=list)
    source_document: Optional[str] = None
    page: Optional[int] = None
    bbox: Optional[List[float]] = None
    extraction_method: str = ""
    evidence: str = ""
    confidence: str = "verified"
    confidence_score: float = 1.0
    review_status: str = "pending"
    approval_status: str = "pending"  # pending | approved | rejected
    include: bool = True


class ExtractedRelationshipDraft(BaseModel):
    source: str
    target: str
    type: str
    line_tag: Optional[str] = None
    source_document: Optional[str] = None
    page: Optional[int] = None
    bbox: Optional[List[float]] = None
    extraction_method: str = ""
    evidence: str = ""
    confidence: str = "verified"  # "verified" | "medium" | "uncertain"
    confidence_score: float = 1.0
    verified: bool = True
    review_status: str = "pending"
    approval_status: str = "pending"
    include: bool = True


class ExtractedMaintenanceDraft(BaseModel):
    id: str
    equipment_id: str
    issue: str
    severity: str = "Medium"
    status: str = "Open"
    reported_date: str = ""
    recommended_action: str = ""
    source_document: Optional[str] = None
    page: Optional[int] = None
    extraction_method: str = ""
    evidence: str = ""
    confidence: str = "verified"
    confidence_score: float = 1.0
    review_status: str = "pending"
    approval_status: str = "pending"
    include: bool = True


class ExtractedSafetyDraft(BaseModel):
    id: str
    equipment_id: Optional[str] = None
    title: str
    hazard_type: str = "General Safety"
    severity: str = "Medium"
    requirement: str
    source_document: Optional[str] = None
    page: Optional[int] = None
    extraction_method: str = ""
    evidence: str = ""
    confidence: str = "verified"
    confidence_score: float = 1.0
    review_status: str = "pending"
    approval_status: str = "pending"
    include: bool = True


class HazopHazardDraft(BaseModel):
    id: str
    process_node: str = ""
    equipment_id: Optional[str] = None
    deviation: str = ""
    hazard: str
    cause: str = ""
    consequence: str = ""
    safeguard: str = ""
    recommendation: str = ""
    severity: str = "Medium"
    source_document: Optional[str] = None
    page: Optional[int] = None
    evidence: str = ""
    confidence: str = "verified"
    approval_status: str = "pending"
    include: bool = True


class InspectionRecordDraft(BaseModel):
    id: str
    equipment_id: str
    finding: str
    defect: str = ""
    severity: str = "Medium"
    status: str = "Open"
    inspection_date: str = ""
    recommendation: str = ""
    source_document: Optional[str] = None
    page: Optional[int] = None
    evidence: str = ""
    confidence: str = "verified"
    approval_status: str = "pending"
    include: bool = True


class SopStepDraft(BaseModel):
    id: str
    procedure_name: str = ""
    step_number: int = 1
    equipment_id: Optional[str] = None
    instruction: str
    operating_limits: str = ""
    warnings: str = ""
    source_document: Optional[str] = None
    page: Optional[int] = None
    evidence: str = ""
    confidence: str = "verified"
    approval_status: str = "pending"
    include: bool = True


class ClassificationInfo(BaseModel):
    document_type: str
    confidence: float
    needs_confirmation: bool = False
    signals: List[str] = Field(default_factory=list)


class EntityResolutionCandidate(BaseModel):
    extracted_id: str
    extracted_name: str
    matched_equipment_id: Optional[str] = None
    matched_equipment_name: Optional[str] = None
    match_confidence: float = 0.0
    status: str = "new"  # exact | ambiguous | new
    reason: str = ""
    resolved_id: str = ""
    approved_merge: bool = False


class SpecificationConflictItem(BaseModel):
    id: str
    equipment_id: str
    spec_key: str
    existing_value: Any
    existing_source: str = ""
    existing_version: int = 1
    incoming_value: Any
    incoming_source: str = ""
    incoming_version: int = 2
    incoming_page: Optional[int] = None
    evidence: str = ""
    resolution: str = "pending"  # pending | keep_existing | accept_incoming
    approved: Optional[bool] = None


class SafetyNoteItem(BaseModel):
    id: str
    equipment_id: Optional[str] = None
    title: str
    hazard_type: str = "General Safety"
    severity: str = "Medium"
    requirement: str
    source_document: Optional[str] = None
    page: Optional[int] = None
    evidence: str = ""
    workspace_id: str = "PLANT-01"


class IngestionPreviewResponse(BaseModel):
    document_id: str
    filename: str
    document_type: str
    source_path: str
    file_size_bytes: int
    extraction_method: str
    ocr_used: bool = False
    processing_status: str = "pending_review"
    workspace_id: str = "default"
    document_version: int = 1
    classification: Optional[ClassificationInfo] = None
    warnings: List[str] = Field(default_factory=list)
    extracted_text_preview: str
    extracted_text: str
    entities: List[ExtractedEntityDraft]
    relationships: List[ExtractedRelationshipDraft]
    maintenance_records: List[ExtractedMaintenanceDraft]
    safety_notes: List[ExtractedSafetyDraft] = Field(default_factory=list)
    hazop_items: List[HazopHazardDraft] = Field(default_factory=list)
    inspection_records: List[InspectionRecordDraft] = Field(default_factory=list)
    sop_steps: List[SopStepDraft] = Field(default_factory=list)
    resolution_candidates: List[EntityResolutionCandidate] = Field(default_factory=list)
    conflicts: List[SpecificationConflictItem] = Field(default_factory=list)


class MultiUploadResponse(BaseModel):
    documents: List[IngestionPreviewResponse]
    errors: List[Dict[str, str]] = Field(default_factory=list)


class IngestionConfirmRequest(BaseModel):
    document_id: str
    filename: str
    document_type: str
    source_path: str
    extracted_text: str
    plant_id: str = "PLANT-01"
    plant_name: str = "Demo Water Treatment Plant"
    document_version: int = 1
    entities: List[ExtractedEntityDraft] = Field(default_factory=list)
    relationships: List[ExtractedRelationshipDraft] = Field(default_factory=list)
    maintenance_records: List[ExtractedMaintenanceDraft] = Field(default_factory=list)
    safety_notes: List[ExtractedSafetyDraft] = Field(default_factory=list)
    hazop_items: List[HazopHazardDraft] = Field(default_factory=list)
    inspection_records: List[InspectionRecordDraft] = Field(default_factory=list)
    sop_steps: List[SopStepDraft] = Field(default_factory=list)
    resolution_candidates: List[EntityResolutionCandidate] = Field(default_factory=list)
    conflicts: List[SpecificationConflictItem] = Field(default_factory=list)


class IngestionConfirmResponse(BaseModel):
    status: str
    document_id: str
    filename: str
    bookmark: Optional[str] = None
    stats: Dict[str, int] = Field(default_factory=dict)
    ingested_entities: int
    ingested_relationships: int
    ingested_maintenance_records: int
    ingested_safety_notes: int = 0
    ingested_hazop_items: int = 0
    ingested_inspection_records: int = 0
    ingested_sop_steps: int = 0


class RecordSummaryItem(BaseModel):
    id: str
    name: str
    category: str
    entity_type: str = ""
    workspace_id: str
    source_document: Optional[str] = None
    created_at: Optional[str] = None
    review_status: str = "verified"
    archived: bool = False
    archived_at: Optional[str] = None
    dependency_count: int = 0
    details: Dict[str, Any] = Field(default_factory=dict)


class DependencyBreakdown(BaseModel):
    connected_equipment: int = 0
    pipelines: int = 0
    relationships: int = 0
    documents: int = 0
    maintenance_records: int = 0
    inspection_records: int = 0
    hazop_hazards: int = 0
    safety_safeguards: int = 0
    safety_notes: int = 0
    specifications: int = 0
    agent_memories: int = 0
    conversation_threads: int = 0


class DeletionImpactRequest(BaseModel):
    category: str
    target_ids: List[str] = Field(default_factory=list)
    scope: str = "specific"  # specific | category | workspace
    action_type: str = "delete"  # archive | delete | restore


class DeletionImpactReport(BaseModel):
    workspace_id: str
    category: str
    scope: str
    action_type: str
    selected_records: List[RecordSummaryItem] = Field(default_factory=list)
    total_selected: int = 0
    total_affected_dependencies: int = 0
    direct_dependencies: List[Dict[str, Any]] = Field(default_factory=list)
    indirect_dependencies: List[Dict[str, Any]] = Field(default_factory=list)
    breakdown: DependencyBreakdown = Field(default_factory=DependencyBreakdown)
    invalidated_relationships: List[str] = Field(default_factory=list)
    preserved_records: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    restorable: bool = False
    summary_text: str = ""


class ActionStageRequest(BaseModel):
    category: str
    target_ids: List[str] = Field(default_factory=list)
    scope: str = "specific"
    action_type: str = "delete"


class ActionStageResponse(BaseModel):
    action_token: str
    impact: DeletionImpactReport
    preview: PendingActionPreview


class ActionExecuteRequest(BaseModel):
    action_token: str
    confirm: bool = True
    action_type_override: Optional[str] = None
    cascade_dependents: bool = False


class ActionExecuteResponse(BaseModel):
    status: str
    action_type: str
    category: str
    affected_count: int
    verified_remaining: int
    preserved_count: int = 0
    audit_id: str
    message: str


class AuditLogItem(BaseModel):
    id: str
    workspace_id: str
    user_id: str
    user_email: str = ""
    action_type: str
    category: str
    scope: str
    target_ids: List[str] = Field(default_factory=list)
    affected_count: int = 0
    verified_remaining: int = 0
    status: str
    details: str = ""
    created_at: str = ""


class BatchReviewDimension(BaseModel):
    name: str
    status: str = "pass"  # pass | warn | fail
    findings: List[str] = Field(default_factory=list)


class BatchAiReviewResult(BaseModel):
    eligible_for_bulk_approval: bool = False
    overall_status: str = "needs_attention"  # ready_for_approval | needs_attention | failed
    classification_confidence: float = 0.0
    dimensions: List[BatchReviewDimension] = Field(default_factory=list)
    blocking_reasons: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    summary: str = ""
    reviewed_by: str = "deterministic_batch_reviewer"


class BatchDocumentItem(BaseModel):
    doc_record_id: str
    batch_id: str
    filename: str
    file_hash: str
    file_size_bytes: int = 0
    status: str = "Uploaded"
    last_stage: str = "uploaded"
    retry_count: int = 0
    duration_ms: int = 0
    failure_reason: Optional[str] = None
    rejection_reason: Optional[str] = None
    is_duplicate: bool = False
    duplicate_of_id: Optional[str] = None
    document_id: Optional[str] = None
    document_type: Optional[str] = None
    eligible_for_bulk_approval: bool = False
    entity_count: int = 0
    relationship_count: int = 0
    maintenance_count: int = 0
    conflict_count: int = 0
    review: Optional[BatchAiReviewResult] = None
    preview: Optional[IngestionPreviewResponse] = None
    created_at: str = ""
    updated_at: str = ""
    approved_at: Optional[str] = None


class BatchCounts(BaseModel):
    total_uploaded: int = 0
    queued: int = 0
    processing: int = 0
    completed: int = 0
    ready_for_approval: int = 0
    needs_attention: int = 0
    failed: int = 0
    duplicates: int = 0
    conflicting_specs: int = 0
    approved: int = 0
    rejected: int = 0


class BatchJobSummary(BaseModel):
    batch_id: str
    workspace_id: str
    status: str = "queued"
    counts: BatchCounts = Field(default_factory=BatchCounts)
    progress_percent: float = 0.0
    created_at: str = ""
    updated_at: str = ""
    completed_at: Optional[str] = None
    last_error: Optional[str] = None


class BatchDetailResponse(BaseModel):
    batch: BatchJobSummary
    documents: List[BatchDocumentItem] = Field(default_factory=list)


class BatchApprovePreviewRequest(BaseModel):
    mode: str = "all_eligible"  # all_eligible | selected
    doc_record_ids: List[str] = Field(default_factory=list)


class BatchApprovePreviewResponse(BaseModel):
    batch_id: str
    workspace_id: str
    mode: str
    eligible_count: int = 0
    excluded_count: int = 0
    total_entities: int = 0
    total_relationships: int = 0
    total_maintenance: int = 0
    warnings: List[str] = Field(default_factory=list)
    eligible_doc_ids: List[str] = Field(default_factory=list)
    excluded_docs: List[Dict[str, str]] = Field(default_factory=list)


class BatchApproveRequest(BaseModel):
    mode: str = "all_eligible"  # all_eligible | selected
    doc_record_ids: List[str] = Field(default_factory=list)
    confirm: bool = True


class BatchApproveResultItem(BaseModel):
    doc_record_id: str
    filename: str
    status: str  # approved | failed | skipped
    error: Optional[str] = None
    ingested_entities: int = 0
    ingested_relationships: int = 0


class BatchApproveResponse(BaseModel):
    batch_id: str
    status: str
    approved_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    results: List[BatchApproveResultItem] = Field(default_factory=list)


class BatchRejectRequest(BaseModel):
    doc_record_ids: List[str] = Field(default_factory=list)
    reason: str = Field(..., min_length=3, max_length=500)
