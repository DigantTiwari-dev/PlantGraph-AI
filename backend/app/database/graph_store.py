from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    DocumentItem,
    EquipmentSummary,
    EvidenceClaimDTO,
    GraphEdgeDTO,
    GraphNodeDTO,
    GraphPayload,
    IngestionPreviewResponse,
    MaintenanceRecordItem,
    RelationshipEdgeItem,
    SafetyNoteItem,
)

logger = logging.getLogger(__name__)

ALLOWED_EQUIPMENT_LABELS = {
    "Tank",
    "Pump",
    "Valve",
    "Filter",
    "Pipeline",
    "Compressor",
    "HeatExchanger",
    "Instrument",
    "ProcessUnit",
}

ALLOWED_REL_TYPES = {
    "FEEDS",
    "DISCHARGES_TO",
    "CONNECTED_TO",
    "INSTALLED_IN",
    "MEASURED_BY",
    "CONTROLLED_BY",
    "HAS_EQUIPMENT",
    "DOCUMENTED_IN",
    "MENTIONED_IN",
    "SUPPORTED_BY",
    "HAS_MAINTENANCE_RECORD",
    "HAS_INSPECTION_RECORD",
    "HAS_HAZARD",
    "HAS_SAFEGUARD",
    "HAS_SAFETY_NOTE",
    "HAS_SPECIFICATION",
    "HAS_SOP_STEP",
    "REPORTED_IN",
    "HAS_PIPELINE",
}


def make_ws_key(workspace_id: str, entity_id: str) -> str:
    return f"{workspace_id}::{entity_id}"


def make_evidence_id(
    workspace_id: str,
    target_type: str,
    target_id: str,
    source_document: str,
    page_number: Optional[int],
    extracted_text: str,
) -> str:
    raw = f"{workspace_id}|{target_type}|{target_id}|{source_document}|{page_number or 0}|{(extracted_text or '')[:240]}"
    return f"EV-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"


def upsert_evidence_statements(
    *,
    workspace_id: str,
    target_type: str,
    target_id: str,
    source_document: str,
    source_document_id: str = "",
    document_version: int = 1,
    page_number: Optional[int] = None,
    extracted_text: str = "",
    bbox: Optional[List[float]] = None,
    extraction_method: str = "",
    extraction_confidence: float = 1.0,
    confidence_label: str = "verified",
    verification_status: str = "verified",
    reviewer_id: str = "",
    reviewed_at: str = "",
    document_checksum: str = "",
    target_label: str = "",
    evidence_id: Optional[str] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    ev_id = evidence_id or make_evidence_id(
        workspace_id=workspace_id,
        target_type=target_type,
        target_id=target_id,
        source_document=source_document,
        page_number=page_number,
        extracted_text=extracted_text,
    )
    now = datetime.now(timezone.utc).isoformat()
    ws_key = make_ws_key(workspace_id, ev_id)
    stmt_ev = """
    MERGE (ev:Evidence {ws_key: $ws_key})
    SET ev.id = $id,
        ev.workspace_id = $workspace_id,
        ev.target_type = $target_type,
        ev.target_id = $target_id,
        ev.target_label = $target_label,
        ev.source_document_id = $source_document_id,
        ev.source_document = $source_document,
        ev.document_version = $document_version,
        ev.page_number = $page_number,
        ev.extracted_text = $extracted_text,
        ev.bbox_json = $bbox_json,
        ev.extraction_method = $extraction_method,
        ev.extraction_confidence = $extraction_confidence,
        ev.confidence_label = $confidence_label,
        ev.verification_status = $verification_status,
        ev.reviewer_id = $reviewer_id,
        ev.reviewed_at = $reviewed_at,
        ev.document_checksum = $document_checksum,
        ev.created_at = coalesce(ev.created_at, $created_at)
    """
    params = {
        "ws_key": ws_key,
        "id": ev_id,
        "workspace_id": workspace_id,
        "target_type": target_type,
        "target_id": target_id,
        "target_label": target_label or target_id,
        "source_document_id": source_document_id or "",
        "source_document": source_document or "",
        "document_version": int(document_version or 1),
        "page_number": int(page_number) if page_number is not None else 0,
        "extracted_text": extracted_text or "",
        "bbox_json": json.dumps(bbox) if bbox else "",
        "extraction_method": extraction_method or "",
        "extraction_confidence": float(extraction_confidence),
        "confidence_label": confidence_label or "verified",
        "verification_status": verification_status or "verified",
        "reviewer_id": reviewer_id or "",
        "reviewed_at": reviewed_at or (now if verification_status in {"verified", "rejected", "superseded"} else ""),
        "document_checksum": document_checksum or "",
        "created_at": now,
    }
    stmts: List[Tuple[str, Dict[str, Any]]] = [(stmt_ev, params)]
    if target_type == "node":
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $target_id, workspace_id: $workspace_id}),
                      (ev:Evidence {ws_key: $ws_key})
                MERGE (e)-[:HAS_EVIDENCE]->(ev)
                """,
                {"target_id": target_id, "workspace_id": workspace_id, "ws_key": ws_key},
            )
        )
    if source_document_id:
        stmts.append(
            (
                """
                MATCH (ev:Evidence {ws_key: $ws_key}),
                      (d:Document {id: $doc_id, workspace_id: $workspace_id})
                MERGE (ev)-[:FROM_DOCUMENT]->(d)
                """,
                {"ws_key": ws_key, "doc_id": source_document_id, "workspace_id": workspace_id},
            )
        )
    elif source_document:
        stmts.append(
            (
                """
                MATCH (ev:Evidence {ws_key: $ws_key}),
                      (d:Document {filename: $filename, workspace_id: $workspace_id})
                MERGE (ev)-[:FROM_DOCUMENT]->(d)
                """,
                {"ws_key": ws_key, "filename": source_document, "workspace_id": workspace_id},
            )
        )
    return stmts


def sanitize_equipment_label(equipment_type: str) -> str:
    cleaned = "".join(ch for ch in (equipment_type or "").strip() if ch.isalnum())
    if cleaned in ALLOWED_EQUIPMENT_LABELS:
        return cleaned
    title = cleaned.capitalize()
    if title in ALLOWED_EQUIPMENT_LABELS:
        return title
    return "Equipment"


def sanitize_rel_type(rel_type: str) -> str:
    cleaned = (rel_type or "CONNECTED_TO").strip().upper().replace(" ", "_")
    if cleaned in ALLOWED_REL_TYPES:
        return cleaned
    return "CONNECTED_TO"


def _parse_specs(raw_specs: Any) -> Dict[str, Any]:
    if isinstance(raw_specs, dict):
        return raw_specs
    if isinstance(raw_specs, str) and raw_specs.strip():
        try:
            parsed = json.loads(raw_specs)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {"raw": raw_specs}
    return {}


def upsert_plant_statement(
    plant_id: str,
    plant_name: str,
    description: str = "",
    workspace_id: str = "PLANT-01",
) -> Tuple[str, Dict[str, Any]]:
    query = """
    MERGE (p:Plant {ws_key: $ws_key})
    SET p.id = $id,
        p.workspace_id = $workspace_id,
        p.name = $name,
        p.description = $description
    """
    return query, {
        "ws_key": make_ws_key(workspace_id, plant_id),
        "id": plant_id,
        "workspace_id": workspace_id,
        "name": plant_name,
        "description": description,
    }


def upsert_equipment_statements(
    *,
    plant_id: str,
    eq_id: str,
    name: str,
    equipment_type: str,
    description: str = "",
    status: str = "Operational",
    location: str = "",
    specifications: Optional[Dict[str, Any]] = None,
    source_document: Optional[str] = None,
    workspace_id: str = "PLANT-01",
    aliases: Optional[List[str]] = None,
    page: Optional[int] = None,
    bbox: Optional[List[float]] = None,
    extraction_method: str = "",
    confidence: str = "verified",
    review_status: str = "approved",
    document_version: int = 1,
) -> List[Tuple[str, Dict[str, Any]]]:
    label = sanitize_equipment_label(equipment_type)
    label_clause = f":Equipment:{label}" if label != "Equipment" else ":Equipment"
    specs_json = json.dumps(specifications or {}, ensure_ascii=False)
    ws_key = make_ws_key(workspace_id, eq_id)

    upsert_eq = f"""
    MERGE (e:Equipment {{ws_key: $ws_key}})
    SET e{label_clause},
        e.id = $id,
        e.workspace_id = $workspace_id,
        e.name = $name,
        e.equipment_type = $equipment_type,
        e.description = $description,
        e.status = $status,
        e.location = $location,
        e.specifications = $specifications,
        e.source_document = $source_document,
        e.aliases_json = $aliases_json,
        e.page = $page,
        e.bbox_json = $bbox_json,
        e.extraction_method = $extraction_method,
        e.confidence = $confidence,
        e.review_status = $review_status,
        e.document_version = $document_version
    """
    params = {
        "ws_key": ws_key,
        "id": eq_id,
        "workspace_id": workspace_id,
        "name": name,
        "equipment_type": equipment_type or label,
        "description": description or f"{name} ({equipment_type})",
        "status": status or "Operational",
        "location": location or "",
        "specifications": specs_json,
        "source_document": source_document or "",
        "aliases_json": json.dumps(sorted(set(aliases or [])), ensure_ascii=False),
        "page": int(page) if page is not None else 0,
        "bbox_json": json.dumps(bbox) if bbox else "",
        "extraction_method": extraction_method,
        "confidence": confidence,
        "review_status": review_status,
        "document_version": int(document_version),
    }
    link_plant = """
    MATCH (p:Plant {id: $plant_id, workspace_id: $workspace_id}),
          (e:Equipment {id: $eq_id, workspace_id: $workspace_id})
    MERGE (p)-[:HAS_EQUIPMENT]->(e)
    """
    return [
        (upsert_eq, params),
        (link_plant, {"plant_id": plant_id, "eq_id": eq_id, "workspace_id": workspace_id}),
    ]


def upsert_relationship_statements(
    *,
    source_id: str,
    target_id: str,
    rel_type: str,
    line_tag: Optional[str] = None,
    evidence: str = "",
    source_document: str = "",
    confidence: str = "verified",
    verified: bool = True,
    plant_id: str = "PLANT-01",
    workspace_id: str = "PLANT-01",
    page: Optional[int] = None,
    bbox: Optional[List[float]] = None,
    extraction_method: str = "",
    review_status: str = "approved",
) -> List[Tuple[str, Dict[str, Any]]]:
    safe_rel = sanitize_rel_type(rel_type)
    edge_key = f"{source_id}->{safe_rel}->{target_id}->{line_tag or ''}"
    ws_edge_key = f"{workspace_id}::{edge_key}"
    stmts: List[Tuple[str, Dict[str, Any]]] = []

    rel_query = f"""
    MATCH (src:Equipment {{id: $source_id, workspace_id: $workspace_id}}),
          (dst:Equipment {{id: $target_id, workspace_id: $workspace_id}})
    MERGE (src)-[r:{safe_rel} {{ws_edge_key: $ws_edge_key}}]->(dst)
    SET r.edge_key = $edge_key,
        r.workspace_id = $workspace_id,
        r.line_tag = CASE WHEN coalesce(r.line_tag, '') = '' THEN $line_tag ELSE r.line_tag END,
        r.evidence = CASE WHEN coalesce(r.evidence, '') = '' THEN $evidence ELSE r.evidence END,
        r.source_document = CASE WHEN coalesce(r.source_document, '') = '' THEN $source_document ELSE r.source_document END,
        r.confidence = CASE WHEN coalesce(r.verified, false) = true THEN coalesce(r.confidence, 'verified') ELSE $confidence END,
        r.verified = CASE WHEN coalesce(r.verified, false) = true THEN true ELSE $verified END,
        r.page = CASE WHEN coalesce(r.page, 0) = 0 THEN $page ELSE r.page END,
        r.bbox_json = CASE WHEN coalesce(r.bbox_json, '') = '' THEN $bbox_json ELSE r.bbox_json END,
        r.extraction_method = CASE WHEN coalesce(r.extraction_method, '') = '' THEN $extraction_method ELSE r.extraction_method END,
        r.review_status = CASE WHEN coalesce(r.review_status, '') = 'approved' THEN 'approved' ELSE $review_status END
    """
    stmts.append(
        (
            rel_query,
            {
                "source_id": source_id,
                "target_id": target_id,
                "workspace_id": workspace_id,
                "ws_edge_key": ws_edge_key,
                "edge_key": edge_key,
                "line_tag": line_tag or "",
                "evidence": evidence or "",
                "source_document": source_document or "",
                "confidence": confidence or "verified",
                "verified": bool(verified),
                "page": int(page) if page is not None else 0,
                "bbox_json": json.dumps(bbox) if bbox else "",
                "extraction_method": extraction_method,
                "review_status": review_status,
            },
        )
    )

    if line_tag:
        pipeline_query = """
        MERGE (pl:Pipeline {ws_key: $ws_key})
        SET pl.id = $line_id,
            pl.workspace_id = $workspace_id,
            pl.name = $name,
            pl.equipment_type = 'Pipeline',
            pl.status = 'Operational',
            pl.source_id = $source_id,
            pl.target_id = $target_id,
            pl.description = $description,
            pl.source_document = $source_document
        WITH pl
        MATCH (p:Plant {id: $plant_id, workspace_id: $workspace_id})
        MERGE (p)-[:HAS_PIPELINE]->(pl)
        """
        stmts.append(
            (
                pipeline_query,
                {
                    "ws_key": make_ws_key(workspace_id, line_tag),
                    "line_id": line_tag,
                    "workspace_id": workspace_id,
                    "name": f"Process Line {line_tag}",
                    "source_id": source_id,
                    "target_id": target_id,
                    "description": f"Process line {line_tag} connecting {source_id} to {target_id} via {safe_rel}",
                    "source_document": source_document or "",
                    "plant_id": plant_id,
                },
            )
        )

    return stmts


def upsert_maintenance_statements(
    *,
    record_id: str,
    equipment_id: str,
    issue: str,
    severity: str,
    status: str,
    reported_date: str,
    recommended_action: str = "",
    source_document: str = "",
    page: Optional[int] = None,
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    description = issue
    if recommended_action:
        description = f"{issue}. Recommended action: {recommended_action}"

    ws_key = make_ws_key(workspace_id, record_id)
    upsert_mr = """
    MERGE (m:MaintenanceRecord {ws_key: $ws_key})
    SET m.id = $id,
        m.workspace_id = $workspace_id,
        m.equipment_id = $equipment_id,
        m.issue = $issue,
        m.severity = $severity,
        m.status = $status,
        m.reported_date = $reported_date,
        m.recommended_action = $recommended_action,
        m.description = $description,
        m.source_document = $source_document,
        m.page = $page
    """
    link_eq = """
    MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
          (m:MaintenanceRecord {id: $record_id, workspace_id: $workspace_id})
    MERGE (e)-[:HAS_MAINTENANCE_RECORD]->(m)
    """
    return [
        (
            upsert_mr,
            {
                "ws_key": ws_key,
                "id": record_id,
                "workspace_id": workspace_id,
                "equipment_id": equipment_id,
                "issue": issue,
                "severity": severity,
                "status": status,
                "reported_date": reported_date,
                "recommended_action": recommended_action,
                "description": description,
                "source_document": source_document,
                "page": int(page) if page is not None else 0,
            },
        ),
        (link_eq, {"equipment_id": equipment_id, "record_id": record_id, "workspace_id": workspace_id}),
    ]


def upsert_safety_statements(
    *,
    safety_id: str,
    equipment_id: Optional[str],
    title: str,
    hazard_type: str,
    severity: str,
    requirement: str,
    source_document: str = "",
    page: Optional[int] = None,
    evidence: str = "",
    doc_id: Optional[str] = None,
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    ws_key = make_ws_key(workspace_id, safety_id)
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (s:SafetyNote {ws_key: $ws_key})
            SET s.id = $id,
                s.workspace_id = $workspace_id,
                s.equipment_id = $equipment_id,
                s.title = $title,
                s.hazard_type = $hazard_type,
                s.severity = $severity,
                s.requirement = $requirement,
                s.source_document = $source_document,
                s.page = $page,
                s.evidence = $evidence
            """,
            {
                "ws_key": ws_key,
                "id": safety_id,
                "workspace_id": workspace_id,
                "equipment_id": equipment_id or "",
                "title": title,
                "hazard_type": hazard_type,
                "severity": severity,
                "requirement": requirement,
                "source_document": source_document,
                "page": int(page) if page is not None else 0,
                "evidence": evidence,
            },
        )
    ]
    if equipment_id:
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                      (s:SafetyNote {ws_key: $ws_key})
                MERGE (e)-[:HAS_SAFETY_NOTE]->(s)
                """,
                {"equipment_id": equipment_id, "workspace_id": workspace_id, "ws_key": ws_key},
            )
        )
    if doc_id:
        stmts.append(
            (
                """
                MATCH (s:SafetyNote {ws_key: $ws_key}),
                      (d:Document {id: $doc_id, workspace_id: $workspace_id})
                MERGE (s)-[:REPORTED_IN]->(d)
                """,
                {"ws_key": ws_key, "doc_id": doc_id, "workspace_id": workspace_id},
            )
        )
    return stmts


def upsert_hazop_statements(
    *,
    hazop_id: str,
    process_node: str,
    equipment_id: Optional[str],
    deviation: str,
    hazard: str,
    cause: str,
    consequence: str,
    safeguard: str,
    recommendation: str,
    severity: str,
    source_document: str = "",
    page: Optional[int] = None,
    evidence: str = "",
    doc_id: Optional[str] = None,
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    ws_key = make_ws_key(workspace_id, hazop_id)
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (h:HazopHazard {ws_key: $ws_key})
            SET h.id = $id,
                h.workspace_id = $workspace_id,
                h.process_node = $process_node,
                h.equipment_id = $equipment_id,
                h.deviation = $deviation,
                h.hazard = $hazard,
                h.cause = $cause,
                h.consequence = $consequence,
                h.safeguard = $safeguard,
                h.recommendation = $recommendation,
                h.severity = $severity,
                h.source_document = $source_document,
                h.page = $page,
                h.evidence = $evidence
            """,
            {
                "ws_key": ws_key,
                "id": hazop_id,
                "workspace_id": workspace_id,
                "process_node": process_node,
                "equipment_id": equipment_id or "",
                "deviation": deviation,
                "hazard": hazard,
                "cause": cause,
                "consequence": consequence,
                "safeguard": safeguard,
                "recommendation": recommendation,
                "severity": severity,
                "source_document": source_document,
                "page": int(page) if page is not None else 0,
                "evidence": evidence,
            },
        )
    ]
    if equipment_id:
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                      (h:HazopHazard {ws_key: $ws_key})
                MERGE (e)-[:HAS_HAZARD]->(h)
                """,
                {"equipment_id": equipment_id, "workspace_id": workspace_id, "ws_key": ws_key},
            )
        )
    if safeguard:
        sg_id = f"SG-{hazop_id}"
        sg_ws_key = make_ws_key(workspace_id, sg_id)
        stmts.append(
            (
                """
                MERGE (sg:SafetySafeguard {ws_key: $sg_ws_key})
                SET sg.id = $sg_id,
                    sg.workspace_id = $workspace_id,
                    sg.equipment_id = $equipment_id,
                    sg.name = $safeguard,
                    sg.description = $safeguard,
                    sg.source_document = $source_document,
                    sg.page = $page,
                    sg.evidence = $evidence
                """,
                {
                    "sg_ws_key": sg_ws_key,
                    "sg_id": sg_id,
                    "workspace_id": workspace_id,
                    "equipment_id": equipment_id or "",
                    "safeguard": safeguard,
                    "source_document": source_document,
                    "page": int(page) if page is not None else 0,
                    "evidence": evidence,
                },
            )
        )
        if equipment_id:
            stmts.append(
                (
                    """
                    MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                          (sg:SafetySafeguard {ws_key: $sg_ws_key})
                    MERGE (e)-[:HAS_SAFEGUARD]->(sg)
                    """,
                    {"equipment_id": equipment_id, "workspace_id": workspace_id, "sg_ws_key": sg_ws_key},
                )
            )
    if doc_id:
        stmts.append(
            (
                """
                MATCH (h:HazopHazard {ws_key: $ws_key}),
                      (d:Document {id: $doc_id, workspace_id: $workspace_id})
                MERGE (h)-[:SUPPORTED_BY]->(d)
                """,
                {"ws_key": ws_key, "doc_id": doc_id, "workspace_id": workspace_id},
            )
        )
    return stmts


def upsert_inspection_statements(
    *,
    inspection_id: str,
    equipment_id: str,
    finding: str,
    defect: str,
    severity: str,
    status: str,
    inspection_date: str,
    recommendation: str,
    source_document: str = "",
    page: Optional[int] = None,
    evidence: str = "",
    doc_id: Optional[str] = None,
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    ws_key = make_ws_key(workspace_id, inspection_id)
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (ir:InspectionRecord {ws_key: $ws_key})
            SET ir.id = $id,
                ir.workspace_id = $workspace_id,
                ir.equipment_id = $equipment_id,
                ir.finding = $finding,
                ir.defect = $defect,
                ir.severity = $severity,
                ir.status = $status,
                ir.inspection_date = $inspection_date,
                ir.recommendation = $recommendation,
                ir.source_document = $source_document,
                ir.page = $page,
                ir.evidence = $evidence
            """,
            {
                "ws_key": ws_key,
                "id": inspection_id,
                "workspace_id": workspace_id,
                "equipment_id": equipment_id,
                "finding": finding,
                "defect": defect,
                "severity": severity,
                "status": status,
                "inspection_date": inspection_date,
                "recommendation": recommendation,
                "source_document": source_document,
                "page": int(page) if page is not None else 0,
                "evidence": evidence,
            },
        ),
        (
            """
            MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                  (ir:InspectionRecord {ws_key: $ws_key})
            MERGE (e)-[:HAS_INSPECTION_RECORD]->(ir)
            """,
            {"equipment_id": equipment_id, "workspace_id": workspace_id, "ws_key": ws_key},
        ),
    ]
    if doc_id:
        stmts.append(
            (
                """
                MATCH (ir:InspectionRecord {ws_key: $ws_key}),
                      (d:Document {id: $doc_id, workspace_id: $workspace_id})
                MERGE (ir)-[:REPORTED_IN]->(d)
                """,
                {"ws_key": ws_key, "doc_id": doc_id, "workspace_id": workspace_id},
            )
        )
    return stmts


def upsert_sop_statements(
    *,
    sop_id: str,
    procedure_name: str,
    step_number: int,
    equipment_id: Optional[str],
    instruction: str,
    operating_limits: str = "",
    warnings: str = "",
    source_document: str = "",
    page: Optional[int] = None,
    evidence: str = "",
    doc_id: Optional[str] = None,
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    ws_key = make_ws_key(workspace_id, sop_id)
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (sp:SopStep {ws_key: $ws_key})
            SET sp.id = $id,
                sp.workspace_id = $workspace_id,
                sp.procedure_name = $procedure_name,
                sp.step_number = $step_number,
                sp.equipment_id = $equipment_id,
                sp.instruction = $instruction,
                sp.operating_limits = $operating_limits,
                sp.warnings = $warnings,
                sp.source_document = $source_document,
                sp.page = $page,
                sp.evidence = $evidence
            """,
            {
                "ws_key": ws_key,
                "id": sop_id,
                "workspace_id": workspace_id,
                "procedure_name": procedure_name,
                "step_number": int(step_number),
                "equipment_id": equipment_id or "",
                "instruction": instruction,
                "operating_limits": operating_limits,
                "warnings": warnings,
                "source_document": source_document,
                "page": int(page) if page is not None else 0,
                "evidence": evidence,
            },
        )
    ]
    if equipment_id:
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                      (sp:SopStep {ws_key: $ws_key})
                MERGE (e)-[:HAS_SOP_STEP]->(sp)
                """,
                {"equipment_id": equipment_id, "workspace_id": workspace_id, "ws_key": ws_key},
            )
        )
    if doc_id:
        stmts.append(
            (
                """
                MATCH (sp:SopStep {ws_key: $ws_key}),
                      (d:Document {id: $doc_id, workspace_id: $workspace_id})
                MERGE (sp)-[:SUPPORTED_BY]->(d)
                """,
                {"ws_key": ws_key, "doc_id": doc_id, "workspace_id": workspace_id},
            )
        )
    return stmts


def upsert_document_statements(
    *,
    doc_id: str,
    filename: str,
    document_type: str,
    extracted_text: str,
    source_path: str,
    mentioned_equipment_ids: Optional[List[str]] = None,
    ingested_at: Optional[str] = None,
    workspace_id: str = "PLANT-01",
    processing_status: str = "ingested",
    file_size_bytes: int = 0,
    extraction_method: str = "",
    warnings: Optional[List[str]] = None,
    draft_json: Optional[str] = None,
    document_version: int = 1,
    document_checksum: str = "",
) -> List[Tuple[str, Dict[str, Any]]]:
    timestamp = ingested_at or datetime.now(timezone.utc).isoformat()
    ws_key = make_ws_key(workspace_id, doc_id)
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (d:Document {ws_key: $ws_key})
            SET d.id = $id,
                d.filename = $filename,
                d.document_type = $document_type,
                d.extracted_text = $extracted_text,
                d.source_path = $source_path,
                d.ingested_at = $ingested_at,
                d.workspace_id = $workspace_id,
                d.processing_status = $processing_status,
                d.file_size_bytes = $file_size_bytes,
                d.extraction_method = $extraction_method,
                d.document_version = $document_version,
                d.checksum = CASE WHEN $checksum <> '' THEN $checksum ELSE coalesce(d.checksum, '') END,
                d.warnings_json = $warnings_json,
                d.draft_json = CASE WHEN $draft_json <> '' THEN $draft_json ELSE coalesce(d.draft_json, '') END
            WITH d
            OPTIONAL MATCH (w:Workspace {id: $workspace_id})
            FOREACH (_ IN CASE WHEN w IS NOT NULL THEN [1] ELSE [] END |
                MERGE (w)-[:HAS_DOCUMENT]->(d)
            )
            """,
            {
                "ws_key": ws_key,
                "id": doc_id,
                "filename": filename,
                "document_type": document_type,
                "extracted_text": extracted_text,
                "source_path": source_path,
                "ingested_at": timestamp,
                "workspace_id": workspace_id,
                "processing_status": processing_status,
                "file_size_bytes": int(file_size_bytes),
                "extraction_method": extraction_method,
                "document_version": int(document_version),
                "checksum": document_checksum or "",
                "warnings_json": json.dumps(warnings or [], ensure_ascii=False),
                "draft_json": draft_json or "",
            },
        )
    ]

    for eq_id in sorted(set(mentioned_equipment_ids or [])):
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $eq_id, workspace_id: $workspace_id}),
                      (d:Document {ws_key: $ws_key})
                MERGE (e)-[:DOCUMENTED_IN]->(d)
                """,
                {"eq_id": eq_id, "workspace_id": workspace_id, "ws_key": ws_key},
            )
        )

    stmts.append(
        (
            """
            MATCH (m:MaintenanceRecord {source_document: $filename, workspace_id: $workspace_id}),
                  (d:Document {ws_key: $ws_key})
            MERGE (m)-[:REPORTED_IN]->(d)
            """,
            {"filename": filename, "workspace_id": workspace_id, "ws_key": ws_key},
        )
    )
    stmts.append(
        (
            """
            MATCH (e:Equipment {source_document: $filename, workspace_id: $workspace_id}),
                  (d:Document {ws_key: $ws_key})
            MERGE (e)-[:DOCUMENTED_IN]->(d)
            """,
            {"filename": filename, "workspace_id": workspace_id, "ws_key": ws_key},
        )
    )
    return stmts


def supersede_specification_statement(
    *,
    equipment_id: str,
    spec_key: str,
    workspace_id: str,
) -> Tuple[str, Dict[str, Any]]:
    return (
        """
        MATCH (s:EngineeringSpecification {equipment_id: $equipment_id, spec_key: $spec_key, workspace_id: $workspace_id})
        WHERE s.status = 'active'
        SET s.status = 'superseded'
        """,
        {
            "equipment_id": equipment_id,
            "spec_key": spec_key,
            "workspace_id": workspace_id,
        },
    )


def upsert_specification_statements(
    *,
    spec_id: str,
    equipment_id: str,
    spec_key: str,
    value: Any,
    source_document: str,
    version: int,
    page: Optional[int] = None,
    evidence: str = "",
    status: str = "active",
    workspace_id: str = "PLANT-01",
) -> List[Tuple[str, Dict[str, Any]]]:
    ws_key = make_ws_key(workspace_id, spec_id)
    upsert_spec = """
    MERGE (s:EngineeringSpecification {ws_key: $ws_key})
    SET s.id = $id,
        s.workspace_id = $workspace_id,
        s.equipment_id = $equipment_id,
        s.spec_key = $spec_key,
        s.value = $value,
        s.source_document = $source_document,
        s.version = $version,
        s.page = $page,
        s.evidence = $evidence,
        s.status = $status
    """
    link_eq = """
    MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
          (s:EngineeringSpecification {ws_key: $ws_key})
    MERGE (e)-[:HAS_SPECIFICATION]->(s)
    """
    return [
        (
            upsert_spec,
            {
                "ws_key": ws_key,
                "id": spec_id,
                "workspace_id": workspace_id,
                "equipment_id": equipment_id,
                "spec_key": spec_key,
                "value": str(value),
                "source_document": source_document or "",
                "version": int(version),
                "page": int(page) if page is not None else 0,
                "evidence": evidence or f"{spec_key}: {value}",
                "status": status,
            },
        ),
        (
            link_eq,
            {
                "equipment_id": equipment_id,
                "workspace_id": workspace_id,
                "ws_key": ws_key,
            },
        ),
    ]


def save_document_draft(
    preview: IngestionPreviewResponse,
    workspace_id: str,
    user_id: str,
    client: RelateClient = relate_client,
) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    draft_json = preview.model_dump_json()
    ws_key = make_ws_key(workspace_id, preview.document_id)
    client.execute_write_batch(
        [
            (
                """
                MERGE (d:Document {ws_key: $ws_key})
                SET d.id = $id,
                    d.filename = $filename,
                    d.document_type = $document_type,
                    d.extracted_text = $extracted_text,
                    d.source_path = $source_path,
                    d.ingested_at = $ingested_at,
                    d.workspace_id = $workspace_id,
                    d.owner_user_id = $user_id,
                    d.processing_status = $processing_status,
                    d.file_size_bytes = $file_size_bytes,
                    d.extraction_method = $extraction_method,
                    d.document_version = $document_version,
                    d.checksum = CASE WHEN $checksum <> '' THEN $checksum ELSE coalesce(d.checksum, '') END,
                    d.warnings_json = $warnings_json,
                    d.draft_json = $draft_json
                WITH d
                OPTIONAL MATCH (w:Workspace {id: $workspace_id})
                FOREACH (_ IN CASE WHEN w IS NOT NULL THEN [1] ELSE [] END |
                    MERGE (w)-[:HAS_DOCUMENT]->(d)
                )
                """,
                {
                    "ws_key": ws_key,
                    "id": preview.document_id,
                    "filename": preview.filename,
                    "document_type": preview.document_type,
                    "extracted_text": preview.extracted_text,
                    "source_path": preview.source_path,
                    "ingested_at": timestamp,
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "processing_status": preview.processing_status,
                    "file_size_bytes": preview.file_size_bytes,
                    "extraction_method": preview.extraction_method,
                    "document_version": int(getattr(preview, "document_version", 1) or 1),
                    "checksum": getattr(preview, "document_checksum", "") or "",
                    "warnings_json": json.dumps(preview.warnings or [], ensure_ascii=False),
                    "draft_json": draft_json,
                },
            )
        ]
    )


def _severity_rank(severity: Optional[str]) -> int:
    mapping = {"High": 3, "Critical": 4, "Medium": 2, "Low": 1}
    return mapping.get((severity or "").capitalize(), 0)


def list_equipment(
    client: RelateClient = relate_client,
    equipment_type: Optional[str] = None,
    workspace_id: Optional[str] = None,
) -> List[EquipmentSummary]:
    if not client.store_exists():
        return []
    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("e.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_type:
        clauses.append("toLower(e.equipment_type) = toLower($eq_type)")
        params["eq_type"] = equipment_type

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
    MATCH (e:Equipment)
    {where_sql}
    OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
    RETURN e, collect(m) AS records
    ORDER BY e.id
    """
    rows = client.execute_read(query, params)

    items: List[EquipmentSummary] = []
    for row in rows:
        props = row["e"]["properties"]
        if props.get("archived"):
            continue
        records = [r["properties"] for r in (row.get("records") or []) if isinstance(r, dict) and r.get("properties") and not r["properties"].get("archived")]
        open_records = [r for r in records if str(r.get("status", "")).lower() == "open"]
        highest_sev = None
        if open_records:
            highest_sev = max(open_records, key=lambda r: _severity_rank(r.get("severity"))).get("severity")
        items.append(
            EquipmentSummary(
                id=props.get("id", ""),
                name=props.get("name", ""),
                equipment_type=props.get("equipment_type", "Equipment"),
                description=props.get("description", ""),
                status=props.get("status", "Operational"),
                location=props.get("location", ""),
                specifications=_parse_specs(props.get("specifications")),
                source_document=props.get("source_document") or None,
                document_version=int(props.get("document_version") or 1),
                open_maintenance_count=len(open_records),
                highest_severity=highest_sev,
            )
        )
    return items


def get_equipment_detail(
    equipment_id: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not client.store_exists():
        return None
    if workspace_id:
        query = """
        MATCH (e:Equipment {id: $id, workspace_id: $workspace_id})
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        OPTIONAL MATCH (e)-[:DOCUMENTED_IN]->(d:Document)
        OPTIONAL MATCH (e)-[:HAS_SAFETY_NOTE]->(s:SafetyNote)
        OPTIONAL MATCH (e)-[:HAS_SPECIFICATION]->(sp:EngineeringSpecification)
        RETURN e, collect(DISTINCT m) AS maintenance, collect(DISTINCT d) AS documents, collect(DISTINCT s) AS safety, collect(DISTINCT sp) AS specs
        """
        params = {"id": equipment_id, "workspace_id": workspace_id}
    else:
        query = """
        MATCH (e:Equipment {id: $id})
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        OPTIONAL MATCH (e)-[:DOCUMENTED_IN]->(d:Document)
        OPTIONAL MATCH (e)-[:HAS_SAFETY_NOTE]->(s:SafetyNote)
        OPTIONAL MATCH (e)-[:HAS_SPECIFICATION]->(sp:EngineeringSpecification)
        RETURN e, collect(DISTINCT m) AS maintenance, collect(DISTINCT d) AS documents, collect(DISTINCT s) AS safety, collect(DISTINCT sp) AS specs
        """
        params = {"id": equipment_id}

    rows = client.execute_read(query, params)
    if not rows:
        return None

    row = rows[0]
    props = row["e"]["properties"]
    maintenance_list = [
        MaintenanceRecordItem(
            id=m["properties"].get("id", ""),
            equipment_id=m["properties"].get("equipment_id", equipment_id),
            equipment_name=props.get("name"),
            equipment_type=props.get("equipment_type"),
            issue=m["properties"].get("issue", ""),
            severity=m["properties"].get("severity", "Low"),
            status=m["properties"].get("status", "Open"),
            reported_date=m["properties"].get("reported_date", ""),
            recommended_action=m["properties"].get("recommended_action", ""),
            description=m["properties"].get("description", ""),
            source_document=m["properties"].get("source_document") or None,
            page=m["properties"].get("page") or None,
        )
        for m in (row.get("maintenance") or [])
        if isinstance(m, dict) and m.get("properties")
    ]
    doc_list = [
        _doc_from_row(d["properties"], [])
        for d in (row.get("documents") or [])
        if isinstance(d, dict) and d.get("properties")
    ]
    safety_list = [
        SafetyNoteItem(
            id=s["properties"].get("id", ""),
            equipment_id=s["properties"].get("equipment_id") or None,
            title=s["properties"].get("title", "Safety Note"),
            hazard_type=s["properties"].get("hazard_type", "General Safety"),
            severity=s["properties"].get("severity", "Medium"),
            requirement=s["properties"].get("requirement", ""),
            source_document=s["properties"].get("source_document") or None,
            page=s["properties"].get("page") or None,
            evidence=s["properties"].get("evidence", ""),
            workspace_id=s["properties"].get("workspace_id", "PLANT-01"),
        )
        for s in (row.get("safety") or [])
        if isinstance(s, dict) and s.get("properties")
    ]

    open_records = [m for m in maintenance_list if m.status.lower() == "open"]
    highest_sev = (
        max(open_records, key=lambda r: _severity_rank(r.severity)).severity if open_records else None
    )

    equipment = EquipmentSummary(
        id=props.get("id", ""),
        name=props.get("name", ""),
        equipment_type=props.get("equipment_type", "Equipment"),
        description=props.get("description", ""),
        status=props.get("status", "Operational"),
        location=props.get("location", ""),
        specifications=_parse_specs(props.get("specifications")),
        source_document=props.get("source_document") or None,
        document_version=int(props.get("document_version") or 1),
        open_maintenance_count=len(open_records),
        highest_severity=highest_sev,
    )
    spec_history = [
        {
            "id": sp["properties"].get("id", ""),
            "spec_key": sp["properties"].get("spec_key", ""),
            "value": sp["properties"].get("value", ""),
            "source_document": sp["properties"].get("source_document", ""),
            "version": int(sp["properties"].get("version") or 1),
            "page": sp["properties"].get("page") or None,
            "evidence": sp["properties"].get("evidence", ""),
            "status": sp["properties"].get("status", "active"),
        }
        for sp in (row.get("specs") or [])
        if isinstance(sp, dict) and sp.get("properties")
    ]
    spec_history.sort(key=lambda item: (-item["version"], item["spec_key"], item["status"]))
    return {
        "equipment": equipment,
        "maintenance_records": maintenance_list,
        "documents": doc_list,
        "safety_notes": safety_list,
        "spec_history": spec_history,
    }


def get_equipment_connections(
    equipment_id: str,
    depth: int = 2,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not client.store_exists():
        return {"found": False, "nodes": [], "edges": []}
    safe_depth = max(1, min(depth, 5))
    ws_match = "{id: $id, workspace_id: $workspace_id}" if workspace_id else "{id: $id}"
    query = f"""
    MATCH (start:Equipment {ws_match})
    OPTIONAL MATCH p = (start)-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO*1..{safe_depth}]-(other:Equipment)
    WHERE other.workspace_id = start.workspace_id
    RETURN start, other, relationships(p) AS rels
    """
    params: Dict[str, Any] = {"id": equipment_id}
    if workspace_id:
        params["workspace_id"] = workspace_id
    rows = client.execute_read(query, params)
    if not rows:
        return {"found": False, "nodes": [], "edges": []}

    nodes_map: Dict[str, Dict[str, Any]] = {}
    edges_map: Dict[str, RelationshipEdgeItem] = {}

    for row in rows:
        for key in ("start", "other"):
            node = row.get(key)
            if isinstance(node, dict) and node.get("properties"):
                props = node["properties"]
                nid = props.get("id")
                if nid:
                    nodes_map[nid] = props

        for rel in row.get("rels") or []:
            if not isinstance(rel, dict):
                continue
            rprops = rel.get("properties") or {}
            edge_key = rprops.get("edge_key") or f"{rel.get('start_node_element_id')}->{rel.get('end_node_element_id')}:{rel.get('type')}"
            if "->" in str(edge_key):
                parts = str(edge_key).split("->")
                if len(parts) >= 3:
                    src_id, rtype, dst_id = parts[0], parts[1], parts[2]
                    edges_map[edge_key] = RelationshipEdgeItem(
                        id=edge_key,
                        source=src_id,
                        target=dst_id,
                        type=rel.get("type", rtype),
                        line_tag=rprops.get("line_tag") or None,
                        evidence=rprops.get("evidence") or None,
                        source_document=rprops.get("source_document") or None,
                        page=rprops.get("page") or None,
                        confidence=rprops.get("confidence", "verified"),
                        verified=bool(rprops.get("verified", True)),
                        verification_status=(
                            rprops.get("verification_status")
                            or ("verified" if bool(rprops.get("verified", True)) else "unverified")
                        ),
                        evidence_count=int(rprops.get("evidence_count") or (1 if rprops.get("evidence") else 0)),
                    )

    return {
        "found": True,
        "equipment_id": equipment_id,
        "connected_equipment": [v for k, v in nodes_map.items() if k != equipment_id],
        "edges": list(edges_map.values()),
    }


def list_maintenance_records(
    client: RelateClient = relate_client,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    equipment_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
) -> List[MaintenanceRecordItem]:
    if not client.store_exists():
        return []
    if workspace_id:
        query = """
        MATCH (m:MaintenanceRecord {workspace_id: $workspace_id})
        OPTIONAL MATCH (e:Equipment {id: m.equipment_id, workspace_id: $workspace_id})
        RETURN m, e
        ORDER BY m.reported_date DESC, m.id ASC
        """
        rows = client.execute_read(query, {"workspace_id": workspace_id})
    else:
        query = """
        MATCH (m:MaintenanceRecord)
        OPTIONAL MATCH (e:Equipment {id: m.equipment_id})
        RETURN m, e
        ORDER BY m.reported_date DESC, m.id ASC
        """
        rows = client.execute_read(query)
    items: List[MaintenanceRecordItem] = []
    for row in rows:
        m = row["m"]["properties"]
        if m.get("archived"):
            continue
        e_props = (row.get("e") or {}).get("properties", {}) if isinstance(row.get("e"), dict) else {}
        if status and str(m.get("status", "")).lower() != status.lower():
            continue
        if severity and str(m.get("severity", "")).lower() != severity.lower():
            continue
        if equipment_id and str(m.get("equipment_id", "")).lower() != equipment_id.lower():
            continue
        items.append(
            MaintenanceRecordItem(
                id=m.get("id", ""),
                equipment_id=m.get("equipment_id", ""),
                equipment_name=e_props.get("name"),
                equipment_type=e_props.get("equipment_type"),
                issue=m.get("issue", ""),
                severity=m.get("severity", "Low"),
                status=m.get("status", "Open"),
                reported_date=m.get("reported_date", ""),
                recommended_action=m.get("recommended_action", ""),
                description=m.get("description", ""),
                source_document=m.get("source_document") or None,
                page=m.get("page") or None,
            )
        )
    return items


def get_maintenance_record(
    record_id: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Optional[MaintenanceRecordItem]:
    if not client.store_exists():
        return None
    if workspace_id:
        rows = client.execute_read(
            """
            MATCH (m:MaintenanceRecord {id: $id, workspace_id: $workspace_id})
            OPTIONAL MATCH (e:Equipment {id: m.equipment_id, workspace_id: $workspace_id})
            RETURN m, e
            """,
            {"id": record_id, "workspace_id": workspace_id},
        )
    else:
        rows = client.execute_read(
            """
            MATCH (m:MaintenanceRecord {id: $id})
            OPTIONAL MATCH (e:Equipment {id: m.equipment_id})
            RETURN m, e
            """,
            {"id": record_id},
        )
    if not rows:
        return None
    m = rows[0]["m"]["properties"]
    e_props = (rows[0].get("e") or {}).get("properties", {}) if isinstance(rows[0].get("e"), dict) else {}
    return MaintenanceRecordItem(
        id=m.get("id", ""),
        equipment_id=m.get("equipment_id", ""),
        equipment_name=e_props.get("name"),
        equipment_type=e_props.get("equipment_type"),
        issue=m.get("issue", ""),
        severity=m.get("severity", "Low"),
        status=m.get("status", "Open"),
        reported_date=m.get("reported_date", ""),
        recommended_action=m.get("recommended_action", ""),
        description=m.get("description", ""),
        source_document=m.get("source_document") or None,
        page=m.get("page") or None,
    )


def list_safety_notes(
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
    equipment_id: Optional[str] = None,
) -> List[SafetyNoteItem]:
    if not client.store_exists():
        return []
    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("s.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_id:
        clauses.append("toLower(s.equipment_id) = toLower($eq_id)")
        params["eq_id"] = equipment_id
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = client.execute_read(
        f"""
        MATCH (s:SafetyNote)
        {where_sql}
        RETURN s
        ORDER BY s.id
        """,
        params,
    )
    items: List[SafetyNoteItem] = []
    for row in rows:
        sp = row["s"]["properties"]
        if sp.get("archived"):
            continue
        items.append(
            SafetyNoteItem(
                id=sp.get("id", ""),
                equipment_id=sp.get("equipment_id") or None,
                title=sp.get("title", "Safety Note"),
                hazard_type=sp.get("hazard_type", "General Safety"),
                severity=sp.get("severity", "Medium"),
                requirement=sp.get("requirement", ""),
                source_document=sp.get("source_document") or None,
                page=sp.get("page") or None,
                evidence=sp.get("evidence", ""),
                workspace_id=sp.get("workspace_id", "PLANT-01"),
            )
        )
    return items


def _doc_from_row(props: Dict[str, Any], eq_ids: List[str], include_draft: bool = False) -> DocumentItem:
    warnings_list: List[str] = []
    if props.get("warnings_json"):
        try:
            warnings_list = json.loads(props["warnings_json"])
        except Exception:
            warnings_list = []

    draft_preview: Optional[IngestionPreviewResponse] = None
    if include_draft and props.get("draft_json"):
        try:
            draft_preview = IngestionPreviewResponse.model_validate_json(props["draft_json"])
        except Exception:
            draft_preview = None

    return DocumentItem(
        id=props.get("id", ""),
        filename=props.get("filename", ""),
        document_type=props.get("document_type", "text"),
        source_path=props.get("source_path", ""),
        extracted_text=props.get("extracted_text", ""),
        ingested_at=props.get("ingested_at"),
        mentioned_equipment=sorted([x for x in eq_ids if x]),
        workspace_id=props.get("workspace_id", "default"),
        processing_status=props.get("processing_status", "ingested"),
        file_size_bytes=int(props.get("file_size_bytes") or 0),
        extraction_method=props.get("extraction_method", ""),
        document_checksum=props.get("checksum", ""),
        document_version=int(props.get("document_version") or 1),
        warnings=warnings_list,
        draft_preview=draft_preview,
    )


def list_documents(
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> List[DocumentItem]:
    if not client.store_exists():
        return []
    if workspace_id:
        rows = client.execute_read(
            """
            MATCH (d:Document {workspace_id: $workspace_id})
            OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
            RETURN d, collect(DISTINCT e.id) AS eq_ids
            ORDER BY d.ingested_at DESC, d.filename ASC
            """,
            {"workspace_id": workspace_id},
        )
    else:
        rows = client.execute_read(
            """
            MATCH (d:Document)
            OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
            RETURN d, collect(DISTINCT e.id) AS eq_ids
            ORDER BY d.ingested_at DESC, d.filename ASC
            """
        )
    return [
        _doc_from_row(row["d"]["properties"], row.get("eq_ids") or [])
        for row in rows
        if not row["d"]["properties"].get("archived")
    ]


def get_document(
    document_id: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Optional[DocumentItem]:
    if not client.store_exists():
        return None
    if workspace_id:
        rows = client.execute_read(
            """
            MATCH (d:Document)
            WHERE d.workspace_id = $workspace_id AND (d.id = $id OR d.filename = $id)
            OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
            RETURN d, collect(DISTINCT e.id) AS eq_ids
            LIMIT 1
            """,
            {"id": document_id, "workspace_id": workspace_id},
        )
    else:
        rows = client.execute_read(
            """
            MATCH (d:Document)
            WHERE d.id = $id OR d.filename = $id
            OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
            RETURN d, collect(DISTINCT e.id) AS eq_ids
            LIMIT 1
            """,
            {"id": document_id},
        )
    if not rows:
        return None
    return _doc_from_row(rows[0]["d"]["properties"], rows[0].get("eq_ids") or [], include_draft=True)


def delete_document(
    document_id: str,
    workspace_id: str,
    client: RelateClient = relate_client,
) -> Optional[str]:
    """Delete a workspace-owned Document node from Relate and return its stored source_path."""
    rows = client.execute_read(
        """
        MATCH (d:Document {id: $id, workspace_id: $workspace_id})
        RETURN d.source_path AS source_path
        LIMIT 1
        """,
        {"id": document_id, "workspace_id": workspace_id},
    )
    if not rows:
        return None
    source_path = rows[0].get("source_path") or ""
    client.execute_write_batch(
        [
            (
                """
                MATCH (d:Document {id: $id, workspace_id: $workspace_id})
                DETACH DELETE d
                """,
                {"id": document_id, "workspace_id": workspace_id},
            )
        ]
    )
    return source_path


def get_full_graph(
    client: RelateClient = relate_client,
    include_documents: bool = True,
    include_maintenance: bool = True,
    include_pipelines: bool = False,
    include_safety: bool = True,
    workspace_id: Optional[str] = None,
    limit: Optional[int] = None,
    search: Optional[str] = None,
    focus_id: Optional[str] = None,
    depth: int = 2,
) -> GraphPayload:
    """Retrieve the live knowledge graph from Relate for visualization (scoped by workspace_id)."""
    if not client.store_exists():
        return GraphPayload(nodes=[], edges=[], metadata={"node_count": 0, "edge_count": 0})

    ws_filter = "{workspace_id: $workspace_id}" if workspace_id else ""
    params = {"workspace_id": workspace_id} if workspace_id else {}

    eq_rows = client.execute_read(
        f"""
        MATCH (e:Equipment {ws_filter})
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        RETURN e, labels(e) AS lbls, collect(m) AS records
        ORDER BY e.id
        """,
        params,
    )

    nodes: Dict[str, GraphNodeDTO] = {}
    edges: Dict[str, GraphEdgeDTO] = {}

    for row in eq_rows:
        props = dict(row["e"]["properties"])
        nid = props.get("id", "")
        if not nid or props.get("archived"):
            continue
        props["specifications"] = _parse_specs(props.get("specifications"))
        records = [r["properties"] for r in (row.get("records") or []) if isinstance(r, dict) and r.get("properties") and not r["properties"].get("archived")]
        open_records = [r for r in records if str(r.get("status", "")).lower() == "open"]
        highest_sev = (
            max(open_records, key=lambda r: _severity_rank(r.get("severity"))).get("severity")
            if open_records
            else None
        )
        nodes[nid] = GraphNodeDTO(
            id=nid,
            label=f"{nid} · {props.get('name', nid)}",
            node_category="Equipment",
            equipment_type=props.get("equipment_type", "Equipment"),
            labels=list(row.get("lbls") or []),
            properties=props,
            has_active_issue=len(open_records) > 0,
            open_issues_count=len(open_records),
            highest_severity=highest_sev,
        )

    rel_rows = client.execute_read(
        f"""
        MATCH (a:Equipment {ws_filter})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {ws_filter})
        RETURN a.id AS src, b.id AS dst, type(r) AS rtype, properties(r) AS rprops
        """,
        params,
    )
    for row in rel_rows:
        rprops = dict(row.get("rprops") or {})
        if rprops.get("archived") or row["src"] not in nodes or row["dst"] not in nodes:
            continue
        edge_id = rprops.get("edge_key") or f"{row['src']}->{row['rtype']}->{row['dst']}"
        edges[edge_id] = GraphEdgeDTO(
            id=edge_id,
            source=row["src"],
            target=row["dst"],
            type=row["rtype"],
            properties=rprops,
        )

    if include_maintenance:
        mr_rows = client.execute_read(
            f"""
            MATCH (e:Equipment {ws_filter})-[r:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord {ws_filter})
            RETURN e.id AS eq_id, m, labels(m) AS lbls
            ORDER BY m.id
            """,
            params,
        )
        for row in mr_rows:
            mprops = dict(row["m"]["properties"])
            mid = mprops.get("id", "")
            if not mid or mprops.get("archived") or row["eq_id"] not in nodes:
                continue
            is_open = str(mprops.get("status", "")).lower() == "open"
            nodes[mid] = GraphNodeDTO(
                id=mid,
                label=f"{mid} · {mprops.get('severity', '')} ({mprops.get('status', '')})",
                node_category="MaintenanceRecord",
                equipment_type="MaintenanceRecord",
                labels=list(row.get("lbls") or ["MaintenanceRecord"]),
                properties=mprops,
                has_active_issue=is_open,
                open_issues_count=1 if is_open else 0,
                highest_severity=mprops.get("severity") if is_open else None,
            )
            edge_id = f"{row['eq_id']}->HAS_MAINTENANCE_RECORD->{mid}"
            edges[edge_id] = GraphEdgeDTO(
                id=edge_id,
                source=row["eq_id"],
                target=mid,
                type="HAS_MAINTENANCE_RECORD",
                properties={
                    "source_document": mprops.get("source_document", ""),
                    "evidence": mprops.get("issue", ""),
                },
            )

    if include_safety:
        saf_rows = client.execute_read(
            f"""
            MATCH (s:SafetyNote {ws_filter})
            OPTIONAL MATCH (e:Equipment {ws_filter})-[:HAS_SAFETY_NOTE]->(s)
            RETURN s, labels(s) AS lbls, e.id AS eq_id
            ORDER BY s.id
            """,
            params,
        )
        for row in saf_rows:
            sprops = dict(row["s"]["properties"])
            sid = sprops.get("id", "")
            if not sid or sprops.get("archived"):
                continue
            nodes[sid] = GraphNodeDTO(
                id=sid,
                label=f"{sid} · {sprops.get('hazard_type', 'Safety')}",
                node_category="SafetyNote",
                equipment_type="SafetyNote",
                labels=list(row.get("lbls") or ["SafetyNote"]),
                properties=sprops,
                has_active_issue=str(sprops.get("severity", "")).lower() == "high",
                highest_severity=sprops.get("severity"),
            )
            eq_id = row.get("eq_id") or sprops.get("equipment_id")
            if eq_id and eq_id in nodes:
                edge_id = f"{eq_id}->HAS_SAFETY_NOTE->{sid}"
                edges[edge_id] = GraphEdgeDTO(
                    id=edge_id,
                    source=eq_id,
                    target=sid,
                    type="HAS_SAFETY_NOTE",
                    properties={
                        "source_document": sprops.get("source_document", ""),
                        "evidence": sprops.get("requirement", ""),
                    },
                )

        # Include HazopHazard, SafetySafeguard, and InspectionRecord nodes
        haz_rows = client.execute_read(
            f"""
            MATCH (h:HazopHazard {ws_filter})
            OPTIONAL MATCH (e:Equipment {ws_filter})-[:HAS_HAZARD]->(h)
            RETURN h, labels(h) AS lbls, e.id AS eq_id
            ORDER BY h.id
            """,
            params,
        )
        for row in haz_rows:
            hprops = dict(row["h"]["properties"])
            hid = hprops.get("id", "")
            if not hid or hprops.get("archived"):
                continue
            nodes[hid] = GraphNodeDTO(
                id=hid,
                label=f"{hid} · {hprops.get('hazard', 'HAZOP')}",
                node_category="HazopHazard",
                equipment_type="HazopHazard",
                labels=list(row.get("lbls") or ["HazopHazard"]),
                properties=hprops,
                has_active_issue=True,
                highest_severity=hprops.get("severity"),
            )
            eq_id = row.get("eq_id") or hprops.get("equipment_id")
            if eq_id and eq_id in nodes:
                eid = f"{eq_id}->HAS_HAZARD->{hid}"
                edges[eid] = GraphEdgeDTO(
                    id=eid,
                    source=eq_id,
                    target=hid,
                    type="HAS_HAZARD",
                    properties={"source_document": hprops.get("source_document", ""), "evidence": hprops.get("evidence", "")},
                )

        sg_rows = client.execute_read(
            f"""
            MATCH (sg:SafetySafeguard {ws_filter})
            OPTIONAL MATCH (e:Equipment {ws_filter})-[:HAS_SAFEGUARD]->(sg)
            RETURN sg, labels(sg) AS lbls, e.id AS eq_id
            ORDER BY sg.id
            """,
            params,
        )
        for row in sg_rows:
            sgprops = dict(row["sg"]["properties"])
            sgid = sgprops.get("id", "")
            if not sgid or sgprops.get("archived"):
                continue
            nodes[sgid] = GraphNodeDTO(
                id=sgid,
                label=f"{sgid} · Safeguard",
                node_category="SafetySafeguard",
                equipment_type="SafetySafeguard",
                labels=list(row.get("lbls") or ["SafetySafeguard"]),
                properties=sgprops,
            )
            eq_id = row.get("eq_id") or sgprops.get("equipment_id")
            if eq_id and eq_id in nodes:
                eid = f"{eq_id}->HAS_SAFEGUARD->{sgid}"
                edges[eid] = GraphEdgeDTO(
                    id=eid,
                    source=eq_id,
                    target=sgid,
                    type="HAS_SAFEGUARD",
                    properties={"source_document": sgprops.get("source_document", ""), "evidence": sgprops.get("evidence", "")},
                )

        ins_rows = client.execute_read(
            f"""
            MATCH (ir:InspectionRecord {ws_filter})
            OPTIONAL MATCH (e:Equipment {ws_filter})-[:HAS_INSPECTION_RECORD]->(ir)
            RETURN ir, labels(ir) AS lbls, e.id AS eq_id
            ORDER BY ir.id
            """,
            params,
        )
        for row in ins_rows:
            iprops = dict(row["ir"]["properties"])
            irid = iprops.get("id", "")
            if not irid or iprops.get("archived"):
                continue
            is_open = str(iprops.get("status", "")).lower() == "open"
            nodes[irid] = GraphNodeDTO(
                id=irid,
                label=f"{irid} · Inspection ({iprops.get('severity', '')})",
                node_category="InspectionRecord",
                equipment_type="InspectionRecord",
                labels=list(row.get("lbls") or ["InspectionRecord"]),
                properties=iprops,
                has_active_issue=is_open,
                highest_severity=iprops.get("severity") if is_open else None,
            )
            eq_id = row.get("eq_id") or iprops.get("equipment_id")
            if eq_id and eq_id in nodes:
                eid = f"{eq_id}->HAS_INSPECTION_RECORD->{irid}"
                edges[eid] = GraphEdgeDTO(
                    id=eid,
                    source=eq_id,
                    target=irid,
                    type="HAS_INSPECTION_RECORD",
                    properties={"source_document": iprops.get("source_document", ""), "evidence": iprops.get("evidence", "")},
                )

    if include_documents:
        doc_rows = client.execute_read(
            f"""
            MATCH (d:Document {ws_filter})
            OPTIONAL MATCH (e:Equipment)-[r:DOCUMENTED_IN]->(d)
            RETURN d, labels(d) AS lbls, collect(e.id) AS eq_ids
            """,
            params,
        )
        for row in doc_rows:
            dprops = dict(row["d"]["properties"])
            did = dprops.get("id", "")
            if not did or dprops.get("archived"):
                continue
            nodes[did] = GraphNodeDTO(
                id=did,
                label=dprops.get("filename", did),
                node_category="Document",
                equipment_type="Document",
                labels=list(row.get("lbls") or ["Document"]),
                properties={
                    "id": did,
                    "filename": dprops.get("filename", ""),
                    "document_type": dprops.get("document_type", ""),
                    "processing_status": dprops.get("processing_status", "ingested"),
                    "source_path": dprops.get("source_path", ""),
                    "ingested_at": dprops.get("ingested_at", ""),
                    "text_preview": (dprops.get("extracted_text", "")[:240]),
                },
            )
            for eq_id in row.get("eq_ids") or []:
                if eq_id and eq_id in nodes:
                    edge_id = f"{eq_id}->DOCUMENTED_IN->{did}"
                    edges[edge_id] = GraphEdgeDTO(
                        id=edge_id,
                        source=eq_id,
                        target=did,
                        type="DOCUMENTED_IN",
                        properties={"source_document": dprops.get("filename", "")},
                    )

    if include_pipelines:
        pl_rows = client.execute_read(
            f"""
            MATCH (pl:Pipeline {ws_filter})
            RETURN pl, labels(pl) AS lbls
            """,
            params,
        )
        for row in pl_rows:
            pprops = dict(row["pl"]["properties"])
            pid = pprops.get("id", "")
            if not pid:
                continue
            nodes[pid] = GraphNodeDTO(
                id=pid,
                label=f"{pid} · Pipeline",
                node_category="Pipeline",
                equipment_type="Pipeline",
                labels=list(row.get("lbls") or ["Pipeline"]),
                properties=pprops,
            )

    total_nodes = len(nodes)
    total_edges = len(edges)
    filtered_nodes = list(nodes.values())
    filtered_edges = list(edges.values())

    # Optional server-side focus / search neighborhood filtering for large graphs
    if focus_id and focus_id in nodes:
        keep_ids: Set[str] = {focus_id}
        frontier: Set[str] = {focus_id}
        for _ in range(max(1, min(int(depth), 4))):
            next_frontier: Set[str] = set()
            for e in filtered_edges:
                if e.source in frontier and e.target not in keep_ids:
                    next_frontier.add(e.target)
                if e.target in frontier and e.source not in keep_ids:
                    next_frontier.add(e.source)
            keep_ids.update(next_frontier)
            frontier = next_frontier
            if not frontier:
                break
        filtered_nodes = [n for n in filtered_nodes if n.id in keep_ids]
        filtered_edges = [e for e in filtered_edges if e.source in keep_ids and e.target in keep_ids]
    elif search and search.strip():
        q = search.strip().lower()
        seed_ids = {
            n.id
            for n in filtered_nodes
            if q in n.id.lower() or q in n.label.lower() or q in n.equipment_type.lower()
        }
        keep_ids = set(seed_ids)
        for e in filtered_edges:
            if e.source in seed_ids:
                keep_ids.add(e.target)
            if e.target in seed_ids:
                keep_ids.add(e.source)
        filtered_nodes = [n for n in filtered_nodes if n.id in keep_ids]
        filtered_edges = [e for e in filtered_edges if e.source in keep_ids and e.target in keep_ids]

    truncated = False
    if limit is not None and len(filtered_nodes) > limit:
        truncated = True
        filtered_nodes.sort(
            key=lambda n: (
                0 if n.node_category == "Equipment" else 1,
                0 if n.has_active_issue else 1,
                n.id,
            )
        )
        filtered_nodes = filtered_nodes[:limit]
        keep_set = {n.id for n in filtered_nodes}
        filtered_edges = [e for e in filtered_edges if e.source in keep_set and e.target in keep_set]

    return GraphPayload(
        nodes=filtered_nodes,
        edges=filtered_edges,
        metadata={
            "node_count": len(filtered_nodes),
            "edge_count": len(filtered_edges),
            "total_nodes": total_nodes,
            "total_edges": total_edges,
            "truncated": truncated,
            "applied_limit": limit,
            "focus_id": focus_id,
            "search": search,
            "workspace_id": workspace_id or "all",
            "database": str(client.db_path),
        },
    )


def find_shortest_path(
    source_id: str,
    target_id: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not client.store_exists():
        return {"found": False, "node_ids": [], "edge_ids": [], "steps": [], "cypher": ""}
    if workspace_id:
        query = """
        MATCH p = shortestPath((a:Equipment {id: $source, workspace_id: $workspace_id})-[*..8]-(b:Equipment {id: $target, workspace_id: $workspace_id}))
        RETURN [n IN nodes(p) | n.id] AS node_ids,
               [r IN relationships(p) | {type: type(r), properties: properties(r)}] AS rels
        """
        params = {"source": source_id, "target": target_id, "workspace_id": workspace_id}
    else:
        query = """
        MATCH p = shortestPath((a:Equipment {id: $source})-[*..8]-(b:Equipment {id: $target}))
        RETURN [n IN nodes(p) | n.id] AS node_ids,
               [r IN relationships(p) | {type: type(r), properties: properties(r)}] AS rels
        """
        params = {"source": source_id, "target": target_id}

    rows = client.execute_read(query, params)
    if not rows:
        return {"found": False, "node_ids": [], "edge_ids": [], "steps": [], "cypher": query.strip()}

    node_ids = rows[0]["node_ids"]
    rels = rows[0]["rels"]
    edge_ids = []
    steps = []
    for idx, rel in enumerate(rels):
        rprops = rel.get("properties") or {}
        edge_id = rprops.get("edge_key") or f"{node_ids[idx]}->{rel['type']}->{node_ids[idx + 1]}"
        edge_ids.append(edge_id)
        steps.append(
            {
                "from": node_ids[idx],
                "to": node_ids[idx + 1],
                "type": rel["type"],
                "line_tag": rprops.get("line_tag"),
                "evidence": rprops.get("evidence"),
            }
        )
    return {
        "found": True,
        "node_ids": node_ids,
        "edge_ids": edge_ids,
        "steps": steps,
        "cypher": query.strip(),
    }


def _evidence_dto_from_props(props: Dict[str, Any]) -> EvidenceClaimDTO:
    bbox: Optional[List[float]] = None
    raw_bbox = props.get("bbox_json")
    if raw_bbox:
        try:
            parsed = json.loads(raw_bbox) if isinstance(raw_bbox, str) else raw_bbox
            if isinstance(parsed, list):
                bbox = [float(x) for x in parsed[:4]]
        except Exception:
            bbox = None
    return EvidenceClaimDTO(
        id=props.get("id", ""),
        workspace_id=props.get("workspace_id", "PLANT-01"),
        target_type=props.get("target_type", "node"),
        target_id=props.get("target_id", ""),
        target_label=props.get("target_label", ""),
        source_document_id=props.get("source_document_id", ""),
        source_document=props.get("source_document", ""),
        document_version=int(props.get("document_version") or 1),
        page_number=(int(props["page_number"]) if props.get("page_number") not in (None, 0, "") else None),
        extracted_text=props.get("extracted_text", ""),
        bbox=bbox,
        extraction_method=props.get("extraction_method", ""),
        extraction_confidence=float(props.get("extraction_confidence") if props.get("extraction_confidence") is not None else 1.0),
        confidence_label=props.get("confidence_label", "verified"),
        verification_status=props.get("verification_status", "verified"),
        reviewer_id=props.get("reviewer_id", ""),
        reviewed_at=props.get("reviewed_at", ""),
        document_checksum=props.get("document_checksum", ""),
        created_at=props.get("created_at", ""),
    )


def list_evidence_claims(
    *,
    workspace_id: str,
    target_id: Optional[str] = None,
    target_type: Optional[str] = None,
    verification_status: Optional[str] = None,
    source_document: Optional[str] = None,
    client: RelateClient = relate_client,
) -> List[EvidenceClaimDTO]:
    if not client.store_exists():
        return []
    clauses = ["ev.workspace_id = $workspace_id"]
    params: Dict[str, Any] = {"workspace_id": workspace_id}
    if target_id:
        clauses.append("ev.target_id = $target_id")
        params["target_id"] = target_id
    if target_type:
        clauses.append("ev.target_type = $target_type")
        params["target_type"] = target_type
    if verification_status:
        clauses.append("ev.verification_status = $verification_status")
        params["verification_status"] = verification_status
    if source_document:
        clauses.append("ev.source_document = $source_document")
        params["source_document"] = source_document
    where_sql = " AND ".join(clauses)
    rows = client.execute_read(
        f"""
        MATCH (ev:Evidence)
        WHERE {where_sql}
        RETURN ev
        ORDER BY ev.created_at DESC, ev.id ASC
        """,
        params,
    )
    return [_evidence_dto_from_props(r["ev"]["properties"]) for r in rows]


def update_evidence_claim_status(
    *,
    evidence_id: str,
    verification_status: str,
    reviewer_id: str,
    workspace_id: str,
    note: Optional[str] = None,
    client: RelateClient = relate_client,
) -> Optional[EvidenceClaimDTO]:
    rows = client.execute_read(
        "MATCH (ev:Evidence {id: $id, workspace_id: $workspace_id}) RETURN ev LIMIT 1",
        {"id": evidence_id, "workspace_id": workspace_id},
    )
    if not rows:
        return None
    now = datetime.now(timezone.utc).isoformat()
    client.execute_write_batch(
        [
            (
                """
                MATCH (ev:Evidence {id: $id, workspace_id: $workspace_id})
                SET ev.verification_status = $status,
                    ev.reviewer_id = $reviewer_id,
                    ev.reviewed_at = $reviewed_at,
                    ev.review_note = coalesce($note, ev.review_note, '')
                """,
                {
                    "id": evidence_id,
                    "workspace_id": workspace_id,
                    "status": verification_status,
                    "reviewer_id": reviewer_id,
                    "reviewed_at": now,
                    "note": note or "",
                },
            )
        ]
    )
    updated = client.execute_read(
        "MATCH (ev:Evidence {id: $id, workspace_id: $workspace_id}) RETURN ev LIMIT 1",
        {"id": evidence_id, "workspace_id": workspace_id},
    )
    return _evidence_dto_from_props(updated[0]["ev"]["properties"]) if updated else None


def backfill_workspace_evidence(
    *,
    workspace_id: str,
    client: RelateClient = relate_client,
) -> int:
    """Backward-compatible migration ensuring existing Equipment & Edges have :Evidence nodes."""
    if not client.store_exists():
        return 0
    stmts: List[Tuple[str, Dict[str, Any]]] = []
    eq_rows = client.execute_read(
        """
        MATCH (e:Equipment {workspace_id: $ws})
        OPTIONAL MATCH (e)-[:HAS_EVIDENCE]->(ev:Evidence)
        WITH e, count(ev) AS ev_count
        WHERE ev_count = 0 AND coalesce(e.source_document, '') <> ''
        RETURN e
        """,
        {"ws": workspace_id},
    )
    for row in eq_rows:
        props = row["e"]["properties"]
        stmts.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="node",
                target_id=props.get("id", ""),
                target_label=props.get("name", ""),
                source_document=props.get("source_document", ""),
                document_version=int(props.get("document_version") or 1),
                page_number=int(props["page"]) if props.get("page") else None,
                extracted_text=props.get("description") or f"{props.get('id')} verified equipment record",
                extraction_method=props.get("extraction_method") or "legacy_backfill",
                confidence_label=props.get("confidence") or "verified",
                verification_status="verified" if props.get("review_status", "approved") == "approved" else "unverified",
            )
        )

    rel_rows = client.execute_read(
        """
        MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
        WHERE coalesce(r.source_document, '') <> '' OR coalesce(r.evidence, '') <> ''
        RETURN a.id AS src, b.id AS dst, type(r) AS rel_type, properties(r) AS props
        """,
        {"ws": workspace_id},
    )
    existing_rel_evs = {
        (ev.target_id, ev.source_document)
        for ev in list_evidence_claims(workspace_id=workspace_id, target_type="relationship", client=client)
    }
    for row in rel_rows:
        rprops = row.get("props") or {}
        edge_key = rprops.get("edge_key") or f"{row['src']}->{row['rel_type']}->{row['dst']}->{rprops.get('line_tag') or ''}"
        src_doc = rprops.get("source_document") or "Legacy Graph"
        if (edge_key, src_doc) in existing_rel_evs:
            continue
        stmts.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="relationship",
                target_id=edge_key,
                target_label=f"{row['src']} -> {row['rel_type']} -> {row['dst']}",
                source_document=src_doc,
                page_number=int(rprops["page"]) if rprops.get("page") else None,
                extracted_text=rprops.get("evidence") or f"{row['src']} {row['rel_type']} {row['dst']}",
                extraction_method=rprops.get("extraction_method") or "legacy_backfill",
                confidence_label=rprops.get("confidence") or "verified",
                verification_status="verified" if bool(rprops.get("verified", True)) else "unverified",
            )
        )
    if stmts:
        client.execute_write_batch(stmts)
    return len(stmts)
