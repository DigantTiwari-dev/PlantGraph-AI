from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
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
    workspace_role: str = "admin"  # viewer | reviewer | admin
    workspace_type: str = "personal"  # personal | team
    is_workspace_owner: bool = True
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
    page: Optional[int] = None
    confidence: str = "verified"
    verified: bool = True
    verification_status: str = "verified"
    evidence_count: int = 0
    sources: List[str] = Field(default_factory=list)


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
    document_checksum: str = ""
    document_version: int = 1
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


class ExecutedQueryItem(BaseModel):
    tool: str
    cypher: str
    params: Dict[str, Any] = Field(default_factory=dict)
    row_count: int = 0
    status: str = "succeeded"
    duration_ms: Optional[int] = None


class ReferencedEntityItem(BaseModel):
    id: str
    name: str
    equipment_type: str = "Equipment"
    status: str = "Operational"
    verification_status: str = "verified"
    source_document: Optional[str] = None


class RelationshipDetailItem(BaseModel):
    edge_key: str
    source: str
    target: str
    rel_type: str
    line_tag: Optional[str] = None
    evidence: str = ""
    source_document: Optional[str] = None
    page: Optional[int] = None
    verification_status: str = "verified"
    confidence: str = "verified"
    evidence_count: int = 1


class SourceDocumentRef(BaseModel):
    document_id: Optional[str] = None
    filename: str
    document_version: int = 1
    pages: List[int] = Field(default_factory=list)
    verification_status: str = "verified"


class ConfidenceAssessment(BaseModel):
    overall_status: str = "verified"  # verified | partial_evidence | uncertain | no_data
    verified_facts_count: int = 0
    unverified_count: int = 0
    conflicting_count: int = 0
    uncertainty_notes: List[str] = Field(default_factory=list)


class AgentQueryResponse(BaseModel):
    question: str
    answer: str
    thread_id: str = ""
    conversation_turns: int = 1
    conversation_summary: str = ""
    mode: str  # "llm" or "deterministic_fallback"
    needs_clarification: bool = False
    error_category: Optional[str] = None
    plan: List[str] = Field(default_factory=list)
    graph_paths: List[Dict[str, Any]] = Field(default_factory=list)
    version_comparison: List[Dict[str, Any]] = Field(default_factory=list)
    pending_action: Optional[PendingActionPreview] = None
    steps: List[AgentStep]
    cypher_queries: List[str]
    executed_queries: List[ExecutedQueryItem] = Field(default_factory=list)
    referenced_entities: List[ReferencedEntityItem] = Field(default_factory=list)
    relationship_details: List[RelationshipDetailItem] = Field(default_factory=list)
    source_documents: List[SourceDocumentRef] = Field(default_factory=list)
    page_references: List[int] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    missing_information: List[str] = Field(default_factory=list)
    impact_report: Optional[Dict[str, Any]] = None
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
    document_checksum: str = ""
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
    document_checksum: str = ""
    reviewer_id: Optional[str] = None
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


# Edit 8 Part 2 — Team Workspaces & RBAC
class WorkspaceSummary(BaseModel):
    id: str
    name: str
    workspace_type: str = "personal"  # personal | team
    owner_user_id: str
    role: str = "admin"  # viewer | reviewer | admin
    is_owner: bool = False
    member_count: int = 1
    created_at: Optional[str] = None


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)


class WorkspaceInviteRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    role: Literal["viewer", "reviewer", "admin"] = "viewer"


class WorkspaceMemberRoleUpdateRequest(BaseModel):
    role: Literal["viewer", "reviewer", "admin"]


class WorkspaceTransferOwnershipRequest(BaseModel):
    new_owner_user_id: str


class WorkspaceMemberItem(BaseModel):
    user_id: str
    email: str
    full_name: str
    role: str
    is_owner: bool = False
    joined_at: Optional[str] = None
    invited_by: Optional[str] = None


# Edit 8 Part 3 — Streaming Telemetry & Anomaly Alerts
class TelemetryConnectorCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    connector_type: Literal["http_push", "http_poll", "csv_import", "mqtt", "opcua"]
    endpoint_url: Optional[str] = None
    poll_interval_seconds: int = Field(default=60, ge=5, le=86400)
    config: Dict[str, Any] = Field(default_factory=dict)


class TelemetryEventIngest(BaseModel):
    source_id: str = Field(default="http-push-default", min_length=1, max_length=100)
    sensor_id: str = Field(..., min_length=1, max_length=100)
    equipment_id: str = Field(..., min_length=1, max_length=60)
    metric: str = Field(..., min_length=1, max_length=60)
    value: float
    unit: str = Field(..., min_length=1, max_length=30)
    timestamp: str
    idempotency_key: Optional[str] = None


class TelemetryRuleCreate(BaseModel):
    equipment_id: str = Field(..., min_length=1, max_length=60)
    metric: str = Field(..., min_length=1, max_length=60)
    min_threshold: Optional[float] = None
    max_threshold: Optional[float] = None
    max_delta: Optional[float] = None
    stale_after_seconds: int = Field(default=300, ge=10, le=86400)
    severity: Literal["Low", "Medium", "High", "Critical"] = "High"
    detection_type: Literal["rule_based", "statistical_zscore"] = "rule_based"


class TelemetryMappingReviewRequest(BaseModel):
    sensor_id: str
    equipment_id: str
    metric: str
    unit: str
    action: Literal["verify", "reject"] = "verify"


class TelemetryAlertAckRequest(BaseModel):
    status: Literal["acknowledged", "false_positive", "resolved"] = "acknowledged"
    note: Optional[str] = Field(default=None, max_length=500)


# Phase 2–8 Evidence, Knowledge Health, Conflicts & Judge Mode DTOs
class EvidenceClaimDTO(BaseModel):
    id: str
    workspace_id: str = "PLANT-01"
    target_type: str  # node | relationship
    target_id: str
    target_label: str = ""
    source_document_id: str = ""
    source_document: str = ""
    document_version: int = 1
    page_number: Optional[int] = None
    extracted_text: str = ""
    bbox: Optional[List[float]] = None
    extraction_method: str = ""
    extraction_confidence: float = 1.0
    confidence_label: str = "verified"
    verification_status: str = "verified"  # verified | unverified | rejected | conflicting | superseded
    reviewer_id: str = ""
    reviewed_at: str = ""
    document_checksum: str = ""
    created_at: str = ""


class EvidenceStatusUpdateRequest(BaseModel):
    verification_status: Literal["verified", "unverified", "rejected", "conflicting", "superseded"]
    note: Optional[str] = Field(default=None, max_length=500)


class KnowledgeGapItem(BaseModel):
    id: str
    category: str
    item_type: str  # equipment | relationship | document | conflict | review
    title: str
    detail: str
    source_document: Optional[str] = None
    severity: str = "Medium"


class IntegrityMetricItem(BaseModel):
    key: str
    label: str
    value_pct: float
    numerator: int
    denominator: int
    formula: str
    definition: str


class KnowledgeHealthResponse(BaseModel):
    workspace_id: str
    computed_at: str
    counts: Dict[str, int]
    integrity_metrics: List[IntegrityMetricItem]
    affected_by_metric: Dict[str, List[KnowledgeGapItem]] = Field(default_factory=dict)


class ConflictRecordItem(BaseModel):
    id: str
    conflict_kind: str = "specification"  # specification | relationship
    equipment_id: str
    property_name: str
    previous_value: str
    new_value: str
    previous_source: str = ""
    previous_version: int = 1
    new_source: str = ""
    new_version: int = 2
    page_number: Optional[int] = None
    evidence: str = ""
    verification_status: str = "pending"
    conflict_status: str = "unresolved"  # unresolved | resolved_keep_existing | resolved_accept_incoming | resolved_superseded
    reviewer_id: Optional[str] = None
    reviewed_at: Optional[str] = None


class ConflictResolutionRequest(BaseModel):
    resolution: Literal["keep_existing", "accept_incoming", "mark_superseded"]
    note: Optional[str] = Field(default=None, max_length=500)


class JudgeScenarioInfo(BaseModel):
    id: str
    title: str
    category: str
    question: str
    description: str
    what_it_proves: List[str] = Field(default_factory=list)


class JudgeRunResponse(BaseModel):
    scenario: JudgeScenarioInfo
    judge_workspace_id: str
    agent_result: Optional[AgentQueryResponse] = None
    knowledge_health: Optional[KnowledgeHealthResponse] = None
    conflicts: List[ConflictRecordItem] = Field(default_factory=list)
    evidence_samples: List[EvidenceClaimDTO] = Field(default_factory=list)
