from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.database.graph_store import (
    delete_document,
    find_shortest_path,
    get_document,
    get_equipment_connections,
    get_equipment_detail,
    get_full_graph,
    get_maintenance_record,
    list_documents,
    list_equipment,
    list_maintenance_records,
    list_safety_notes,
    save_document_draft,
    supersede_specification_statement,
    upsert_document_statements,
    upsert_equipment_statements,
    upsert_evidence_statements,
    upsert_hazop_statements,
    upsert_inspection_statements,
    upsert_maintenance_statements,
    upsert_plant_statement,
    upsert_relationship_statements,
    upsert_safety_statements,
    upsert_sop_statements,
    upsert_specification_statements,
)
from app.database.relate_client import RelateClient, relate_client
from app.ingestion.extractor import extract_document_preview
from app.schemas.models import (
    DashboardStatsResponse,
    IngestionConfirmRequest,
    IngestionConfirmResponse,
    IngestionPreviewResponse,
)


def get_dashboard_stats(
    client: RelateClient = relate_client,
    workspace_id: str = "PLANT-01",
) -> DashboardStatsResponse:
    health = client.health_check()
    equipment = list_equipment(client, workspace_id=workspace_id)
    maintenance = list_maintenance_records(client, workspace_id=workspace_id)
    documents = list_documents(client, workspace_id=workspace_id)

    rel_count_rows = client.execute_read(
        """
        MATCH (a:Equipment {workspace_id: $workspace_id})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO]->(b:Equipment {workspace_id: $workspace_id})
        RETURN count(r) AS cnt
        """,
        {"workspace_id": workspace_id},
    )
    total_eq_rels = rel_count_rows[0]["cnt"] if rel_count_rows else 0

    by_type: Dict[str, int] = {}
    for eq in equipment:
        by_type[eq.equipment_type] = by_type.get(eq.equipment_type, 0) + 1

    active_issues = [m for m in maintenance if m.status.lower() == "open"]

    return DashboardStatsResponse(
        total_equipment=len(equipment),
        total_relationships=total_eq_rels,
        active_maintenance_issues=len(active_issues),
        total_maintenance_records=len(maintenance),
        uploaded_documents=len(documents),
        equipment_by_type=by_type,
        equipment_health=equipment,
        recent_ingestion_activity=documents[:6],
        database_status=health["status"],
        database_path=health["database"],
    )


def seed_demo_for_workspace(
    workspace_id: str,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    from scripts.seed_dataset import seed_database

    return seed_database(
        db_path=client.db_path,
        sample_dir=settings.sample_data_path,
        workspace_id=workspace_id,
        include_evidence=(workspace_id != "PLANT-01"),
    )


def _extract_revision_ordinal(file_bytes: bytes) -> Optional[int]:
    """Parse an explicit document revision marker like 'Revision: Rev B' or 'Rev 2'."""
    import re

    text = file_bytes[:4096].decode("utf-8", errors="ignore")
    m = re.search(
        r"(?im)^\s*(?:rev(?:ision)?|doc(?:ument)?\s*rev(?:ision)?)\s*[:\-]\s*(?:rev\.?\s*)?([A-Za-z0-9._-]+)",
        text,
    )
    if not m:
        m = re.search(r"\bREV(?:ISION)?\.?\s*([A-Z]|\d+)\b", text)
    if not m:
        return None
    token = m.group(1).strip().upper()
    if token.isdigit():
        return max(1, int(token))
    if len(token) == 1 and "A" <= token <= "Z":
        return (ord(token) - ord("A")) + 1
    return None


def preview_uploaded_document(
    filename: str,
    file_bytes: bytes,
    *,
    workspace_id: str = "default",
    user_id: str = "system",
    doc_type_override: Optional[str] = None,
    client: RelateClient = relate_client,
) -> IngestionPreviewResponse:
    existing_eq = list_equipment(client, workspace_id=workspace_id)
    prior_docs = [d for d in list_documents(client, workspace_id=workspace_id) if d.filename == Path(filename).name]
    if prior_docs:
        next_version = len(prior_docs) + 1
    else:
        explicit_rev = _extract_revision_ordinal(file_bytes)
        next_version = explicit_rev if explicit_rev is not None else 1
    preview = extract_document_preview(
        filename=filename,
        file_bytes=file_bytes,
        upload_dir=settings.uploads_path,
        workspace_id=workspace_id,
        existing_equipment=existing_eq,
        doc_type_override=doc_type_override,
        document_version=next_version,
    )
    save_document_draft(preview, workspace_id=workspace_id, user_id=user_id, client=client)
    return preview


def reclassify_document_draft(
    document_id: str,
    new_doc_type: str,
    *,
    workspace_id: str,
    user_id: str,
    client: RelateClient = relate_client,
) -> Optional[IngestionPreviewResponse]:
    doc = get_document(document_id, client=client, workspace_id=workspace_id)
    if doc is None:
        return None
    file_bytes = Path(doc.source_path).read_bytes() if doc.source_path and Path(doc.source_path).is_file() else doc.extracted_text.encode("utf-8")
    existing_eq = list_equipment(client, workspace_id=workspace_id)
    preview = extract_document_preview(
        filename=doc.filename,
        file_bytes=file_bytes,
        upload_dir=settings.uploads_path,
        workspace_id=workspace_id,
        existing_equipment=existing_eq,
        doc_type_override=new_doc_type,
        document_version=doc.draft_preview.document_version if doc.draft_preview else 1,
    )
    # Keep original document_id
    preview.document_id = document_id
    save_document_draft(preview, workspace_id=workspace_id, user_id=user_id, client=client)
    return preview


def delete_workspace_document(
    document_id: str,
    workspace_id: str,
    client: RelateClient = relate_client,
) -> bool:
    source_path = delete_document(document_id, workspace_id=workspace_id, client=client)
    if source_path is None:
        return False
    if source_path:
        try:
            file_path = Path(source_path).resolve()
            uploads_root = settings.uploads_path.resolve()
            if file_path.is_file() and uploads_root in file_path.parents:
                file_path.unlink(missing_ok=True)
        except Exception:
            pass
    return True


def reject_document_extraction(
    document_id: str,
    workspace_id: str,
    client: RelateClient = relate_client,
) -> bool:
    rows = client.execute_read(
        "MATCH (d:Document {id: $id, workspace_id: $workspace_id}) RETURN d.id AS id LIMIT 1",
        {"id": document_id, "workspace_id": workspace_id},
    )
    if not rows:
        return False
    client.execute_write_batch(
        [
            (
                """
                MATCH (d:Document {id: $id, workspace_id: $workspace_id})
                SET d.processing_status = 'rejected'
                """,
                {"id": document_id, "workspace_id": workspace_id},
            )
        ]
    )
    return True


def _is_approved_for_commit(include: bool, approval_status: str, confidence: str = "verified", verified: bool = True) -> bool:
    if approval_status == "rejected":
        return False
    if not include and approval_status != "approved":
        return False
    if confidence == "uncertain" and not verified and approval_status != "approved":
        return False
    return True


def confirm_ingestion(
    payload: IngestionConfirmRequest,
    client: RelateClient = relate_client,
    workspace_id: str = "PLANT-01",
    reviewer_id: Optional[str] = None,
) -> IngestionConfirmResponse:
    effective_reviewer = reviewer_id or payload.reviewer_id or "system"
    reviewed_at = datetime.now(timezone.utc).isoformat()
    doc_checksum = (payload.document_checksum or "").strip()
    if not doc_checksum and payload.source_path:
        try:
            sp = Path(payload.source_path)
            if sp.is_file():
                doc_checksum = hashlib.sha256(sp.read_bytes()).hexdigest()
        except Exception:
            doc_checksum = ""
    if not doc_checksum and payload.extracted_text:
        doc_checksum = hashlib.sha256(payload.extracted_text.encode("utf-8")).hexdigest()

    statements: List[Tuple[str, Dict[str, Any]]] = [
        upsert_plant_statement(payload.plant_id, payload.plant_name, workspace_id=workspace_id)
    ]
    evidence_statements: List[Tuple[str, Dict[str, Any]]] = []

    included_entities = [
        e for e in payload.entities if _is_approved_for_commit(e.include, e.approval_status, e.confidence, True)
    ]
    included_rels = [
        r for r in payload.relationships if _is_approved_for_commit(r.include, r.approval_status, r.confidence, r.verified)
    ]
    included_mrs = [
        m for m in payload.maintenance_records if _is_approved_for_commit(m.include, m.approval_status, m.confidence, True)
    ]
    included_safety = [
        s for s in payload.safety_notes if _is_approved_for_commit(s.include, s.approval_status, s.confidence, True)
    ]
    included_hazop = [
        h for h in payload.hazop_items if _is_approved_for_commit(h.include, h.approval_status, h.confidence, True)
    ]
    included_insp = [
        i for i in payload.inspection_records if _is_approved_for_commit(i.include, i.approval_status, i.confidence, True)
    ]
    included_sop = [
        sp for sp in payload.sop_steps if _is_approved_for_commit(sp.include, sp.approval_status, sp.confidence, True)
    ]

    # Apply engineer-approved entity resolution merges (never auto-merge ambiguous ones)
    merge_map: Dict[str, str] = {}
    for cand in payload.resolution_candidates:
        if cand.approved_merge and cand.resolved_id and cand.extracted_id != cand.resolved_id:
            merge_map[cand.extracted_id] = cand.resolved_id

    existing_eq_map = {eq.id: eq for eq in list_equipment(client, workspace_id=workspace_id)}
    known_eq_ids = set(existing_eq_map.keys())
    conflict_map = {(c.equipment_id, c.spec_key.strip().lower().replace(" ", "_")): c for c in payload.conflicts}
    spec_statements: List[Tuple[str, Dict[str, Any]]] = []

    for ent in included_entities:
        if ent.id in merge_map:
            if ent.id not in ent.aliases:
                ent.aliases.append(ent.id)
            ent.id = merge_map[ent.id]
        known_eq_ids.add(ent.id)

        existing_eq = existing_eq_map.get(ent.id)
        merged_specs: Dict[str, Any] = dict(existing_eq.specifications) if existing_eq else {}
        existing_norm_keys = {k.strip().lower().replace(" ", "_"): k for k in merged_specs}
        effective_source = existing_eq.source_document if (existing_eq and existing_eq.source_document) else payload.filename
        effective_version = existing_eq.document_version if existing_eq else payload.document_version

        for raw_k, in_val in (ent.specifications or {}).items():
            if in_val in (None, ""):
                continue
            norm_k = raw_k.strip().lower().replace(" ", "_")
            matched_key = existing_norm_keys.get(norm_k, raw_k)
            if matched_key in merged_specs and str(merged_specs[matched_key]).strip().lower() != str(in_val).strip().lower():
                conf = conflict_map.get((ent.id, norm_k))
                if conf and conf.approved is True and conf.resolution == "pending":
                    res = "accept_incoming"
                else:
                    res = conf.resolution if conf else "pending"
                # Ensure baseline existing value is recorded in EngineeringSpecification history
                base_ver = existing_eq.document_version if existing_eq else 1
                base_src = (existing_eq.source_document or "Verified Graph") if existing_eq else "Verified Graph"
                in_doc_tag = payload.document_id[:8]
                if res == "accept_incoming":
                    spec_statements.extend(
                        upsert_specification_statements(
                            spec_id=f"SPEC-{ent.id}-{norm_k}-v{base_ver}-base",
                            equipment_id=ent.id,
                            spec_key=matched_key,
                            value=merged_specs[matched_key],
                            source_document=base_src,
                            version=base_ver,
                            evidence=f"Historical value prior to {payload.filename}",
                            status="superseded",
                            workspace_id=workspace_id,
                        )
                    )
                    spec_statements.append(
                        supersede_specification_statement(
                            equipment_id=ent.id,
                            spec_key=matched_key,
                            workspace_id=workspace_id,
                        )
                    )
                    merged_specs[matched_key] = in_val
                    effective_source = payload.filename
                    effective_version = payload.document_version
                    spec_statements.extend(
                        upsert_specification_statements(
                            spec_id=f"SPEC-{ent.id}-{norm_k}-v{payload.document_version}-{in_doc_tag}",
                            equipment_id=ent.id,
                            spec_key=matched_key,
                            value=in_val,
                            source_document=payload.filename,
                            version=payload.document_version,
                            page=ent.page,
                            evidence=conf.evidence if conf else ent.evidence,
                            status="active",
                            workspace_id=workspace_id,
                        )
                    )
                else:
                    # Keep existing value; never silently overwrite! Record incoming conflict in history
                    spec_statements.extend(
                        upsert_specification_statements(
                            spec_id=f"SPEC-{ent.id}-{norm_k}-v{base_ver}-base",
                            equipment_id=ent.id,
                            spec_key=matched_key,
                            value=merged_specs[matched_key],
                            source_document=base_src,
                            version=base_ver,
                            evidence=f"Retained verified specification from {base_src}",
                            status="active",
                            workspace_id=workspace_id,
                        )
                    )
                    spec_statements.extend(
                        upsert_specification_statements(
                            spec_id=f"SPEC-{ent.id}-{norm_k}-v{payload.document_version}-{in_doc_tag}",
                            equipment_id=ent.id,
                            spec_key=matched_key,
                            value=in_val,
                            source_document=payload.filename,
                            version=payload.document_version,
                            page=ent.page,
                            evidence=conf.evidence if conf else ent.evidence,
                            status="rejected_superseded" if res == "keep_existing" else "pending_conflict",
                            workspace_id=workspace_id,
                        )
                    )
            else:
                merged_specs[matched_key] = in_val
                existing_norm_keys[norm_k] = matched_key
                effective_source = payload.filename
                effective_version = payload.document_version
                spec_statements.extend(
                    upsert_specification_statements(
                        spec_id=f"SPEC-{ent.id}-{norm_k}-v{payload.document_version}-{payload.document_id[:8]}",
                        equipment_id=ent.id,
                        spec_key=matched_key,
                        value=in_val,
                        source_document=payload.filename,
                        version=payload.document_version,
                        page=ent.page,
                        evidence=ent.evidence,
                        status="active",
                        workspace_id=workspace_id,
                    )
                )

        statements.extend(
            upsert_equipment_statements(
                plant_id=payload.plant_id,
                eq_id=ent.id,
                name=ent.name,
                equipment_type=ent.equipment_type,
                description=ent.description,
                status=ent.status,
                location=ent.location,
                specifications=merged_specs,
                source_document=effective_source,
                workspace_id=workspace_id,
                aliases=ent.aliases,
                page=ent.page,
                bbox=ent.bbox,
                extraction_method=ent.extraction_method,
                confidence=ent.confidence,
                review_status="approved",
                document_version=effective_version,
            )
        )
        evidence_statements.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="node",
                target_id=ent.id,
                target_label=f"{ent.id} ({ent.name})",
                source_document_id=payload.document_id,
                source_document=payload.filename,
                document_version=payload.document_version,
                page_number=ent.page,
                extracted_text=ent.evidence or ent.description or f"{ent.id} extracted from {payload.filename}",
                bbox=ent.bbox,
                extraction_method=ent.extraction_method or "document_extraction",
                extraction_confidence=ent.confidence_score,
                confidence_label=ent.confidence,
                verification_status="verified",
                reviewer_id=effective_reviewer,
                reviewed_at=reviewed_at,
                document_checksum=doc_checksum,
            )
        )

    # Also record rejected or conflicting entity evidence claims without inserting rejected entities as verified
    for ent in payload.entities:
        if ent.approval_status == "rejected":
            evidence_statements.extend(
                upsert_evidence_statements(
                    workspace_id=workspace_id,
                    target_type="node",
                    target_id=merge_map.get(ent.id, ent.id),
                    target_label=f"{ent.id} ({ent.name})",
                    source_document_id=payload.document_id,
                    source_document=payload.filename,
                    document_version=payload.document_version,
                    page_number=ent.page,
                    extracted_text=ent.evidence or ent.description or f"Rejected extraction for {ent.id}",
                    bbox=ent.bbox,
                    extraction_method=ent.extraction_method or "document_extraction",
                    extraction_confidence=ent.confidence_score,
                    confidence_label=ent.confidence,
                    verification_status="rejected",
                    reviewer_id=effective_reviewer,
                    reviewed_at=reviewed_at,
                    document_checksum=doc_checksum,
                )
            )

    for conf in payload.conflicts:
        conf_status = "conflicting"
        if conf.resolution == "accept_incoming":
            conf_status = "verified"
        elif conf.resolution == "keep_existing":
            conf_status = "superseded"
        evidence_statements.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="node",
                target_id=conf.equipment_id,
                target_label=f"{conf.equipment_id}.{conf.spec_key}",
                source_document_id=payload.document_id,
                source_document=conf.incoming_source or payload.filename,
                document_version=conf.incoming_version,
                page_number=conf.incoming_page,
                extracted_text=conf.evidence or f"{conf.spec_key}: {conf.existing_value} -> {conf.incoming_value}",
                extraction_method="conflict_detector",
                extraction_confidence=0.8,
                confidence_label="medium",
                verification_status=conf_status,
                reviewer_id=effective_reviewer if conf.resolution != "pending" else "",
                reviewed_at=reviewed_at if conf.resolution != "pending" else "",
                document_checksum=doc_checksum,
            )
        )

    statements.extend(spec_statements)

    for rel in included_rels:
        rel.source = merge_map.get(rel.source, rel.source)
        rel.target = merge_map.get(rel.target, rel.target)

    valid_rels = [r for r in included_rels if r.source in known_eq_ids and r.target in known_eq_ids]
    for rel in valid_rels:
        edge_key = f"{rel.source}->{rel.type.strip().upper().replace(' ', '_')}->{rel.target}->{rel.line_tag or ''}"
        statements.extend(
            upsert_relationship_statements(
                source_id=rel.source,
                target_id=rel.target,
                rel_type=rel.type,
                line_tag=rel.line_tag,
                evidence=rel.evidence,
                source_document=payload.filename,
                confidence=rel.confidence,
                verified=rel.verified,
                plant_id=payload.plant_id,
                workspace_id=workspace_id,
                page=rel.page,
                bbox=rel.bbox,
                extraction_method=rel.extraction_method,
                review_status="approved",
            )
        )
        evidence_statements.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="relationship",
                target_id=edge_key,
                target_label=f"{rel.source} -> {rel.type} -> {rel.target}",
                source_document_id=payload.document_id,
                source_document=payload.filename,
                document_version=payload.document_version,
                page_number=rel.page,
                extracted_text=rel.evidence or f"{rel.source} {rel.type} {rel.target}",
                bbox=rel.bbox,
                extraction_method=rel.extraction_method or "relationship_extraction",
                extraction_confidence=rel.confidence_score,
                confidence_label=rel.confidence,
                verification_status="verified" if rel.verified else "unverified",
                reviewer_id=effective_reviewer,
                reviewed_at=reviewed_at,
                document_checksum=doc_checksum,
            )
        )

    # Preserve non-approved (rejected / unverified) relationship provenance claims without creating unapproved production edges
    valid_edge_keys = {
        f"{r.source}->{r.type.strip().upper().replace(' ', '_')}->{r.target}->{r.line_tag or ''}"
        for r in valid_rels
    }
    for rel in payload.relationships:
        src_r = merge_map.get(rel.source, rel.source)
        dst_r = merge_map.get(rel.target, rel.target)
        ek = f"{src_r}->{rel.type.strip().upper().replace(' ', '_')}->{dst_r}->{rel.line_tag or ''}"
        if ek in valid_edge_keys:
            continue
        ev_status = "rejected" if rel.approval_status == "rejected" else "unverified"
        evidence_statements.extend(
            upsert_evidence_statements(
                workspace_id=workspace_id,
                target_type="relationship",
                target_id=ek,
                target_label=f"{src_r} -> {rel.type} -> {dst_r}",
                source_document_id=payload.document_id,
                source_document=payload.filename,
                document_version=payload.document_version,
                page_number=rel.page,
                extracted_text=rel.evidence or f"Unverified/rejected link {src_r} {rel.type} {dst_r}",
                bbox=rel.bbox,
                extraction_method=rel.extraction_method or "relationship_extraction",
                extraction_confidence=rel.confidence_score,
                confidence_label=rel.confidence,
                verification_status=ev_status,
                reviewer_id=effective_reviewer if ev_status == "rejected" else "",
                reviewed_at=reviewed_at if ev_status == "rejected" else "",
                document_checksum=doc_checksum,
            )
        )

    valid_mrs = [m for m in included_mrs if m.equipment_id in known_eq_ids]
    for mr in valid_mrs:
        statements.extend(
            upsert_maintenance_statements(
                record_id=mr.id,
                equipment_id=mr.equipment_id,
                issue=mr.issue,
                severity=mr.severity,
                status=mr.status,
                reported_date=mr.reported_date,
                recommended_action=mr.recommended_action,
                source_document=payload.filename,
                page=mr.page,
                workspace_id=workspace_id,
            )
        )

    mentioned_ids = sorted(
        {e.id for e in included_entities}
        | {m.equipment_id for m in valid_mrs}
        | {r.source for r in valid_rels}
        | {r.target for r in valid_rels}
        | {s.equipment_id for s in included_safety if s.equipment_id and s.equipment_id in known_eq_ids}
    )
    statements.extend(
        upsert_document_statements(
            doc_id=payload.document_id,
            filename=payload.filename,
            document_type=payload.document_type,
            extracted_text=payload.extracted_text,
            source_path=payload.source_path,
            mentioned_equipment_ids=mentioned_ids,
            workspace_id=workspace_id,
            processing_status="ingested",
            document_version=payload.document_version,
            document_checksum=doc_checksum,
        )
    )

    for sn in included_safety:
        eq_target = sn.equipment_id if sn.equipment_id and sn.equipment_id in known_eq_ids else None
        statements.extend(
            upsert_safety_statements(
                safety_id=sn.id,
                equipment_id=eq_target,
                title=sn.title,
                hazard_type=sn.hazard_type,
                severity=sn.severity,
                requirement=sn.requirement,
                source_document=payload.filename,
                page=sn.page,
                evidence=sn.evidence,
                doc_id=payload.document_id,
                workspace_id=workspace_id,
            )
        )

    for hz in included_hazop:
        eq_target = merge_map.get(hz.equipment_id, hz.equipment_id) if hz.equipment_id else None
        if eq_target and eq_target not in known_eq_ids:
            eq_target = None
        statements.extend(
            upsert_hazop_statements(
                hazop_id=hz.id,
                process_node=hz.process_node,
                equipment_id=eq_target,
                deviation=hz.deviation,
                hazard=hz.hazard,
                cause=hz.cause,
                consequence=hz.consequence,
                safeguard=hz.safeguard,
                recommendation=hz.recommendation,
                severity=hz.severity,
                source_document=payload.filename,
                page=hz.page,
                evidence=hz.evidence,
                doc_id=payload.document_id,
                workspace_id=workspace_id,
            )
        )

    valid_insp = [
        i for i in included_insp
        if merge_map.get(i.equipment_id, i.equipment_id) in known_eq_ids
    ]
    for ir in valid_insp:
        eq_target = merge_map.get(ir.equipment_id, ir.equipment_id)
        statements.extend(
            upsert_inspection_statements(
                inspection_id=ir.id,
                equipment_id=eq_target,
                finding=ir.finding,
                defect=ir.defect,
                severity=ir.severity,
                status=ir.status,
                inspection_date=ir.inspection_date,
                recommendation=ir.recommendation,
                source_document=payload.filename,
                page=ir.page,
                evidence=ir.evidence,
                doc_id=payload.document_id,
                workspace_id=workspace_id,
            )
        )

    for sp in included_sop:
        eq_target = merge_map.get(sp.equipment_id, sp.equipment_id) if sp.equipment_id else None
        if eq_target and eq_target not in known_eq_ids:
            eq_target = None
        statements.extend(
            upsert_sop_statements(
                sop_id=sp.id,
                procedure_name=sp.procedure_name,
                step_number=sp.step_number,
                equipment_id=eq_target,
                instruction=sp.instruction,
                operating_limits=sp.operating_limits,
                warnings=sp.warnings,
                source_document=payload.filename,
                page=sp.page,
                evidence=sp.evidence,
                doc_id=payload.document_id,
                workspace_id=workspace_id,
            )
        )

    statements.extend(evidence_statements)
    tx = client.execute_write_batch(statements)
    return IngestionConfirmResponse(
        status="ingested",
        document_id=payload.document_id,
        filename=payload.filename,
        bookmark=tx["bookmark"],
        stats=tx["stats"],
        ingested_entities=len(included_entities),
        ingested_relationships=len(valid_rels),
        ingested_maintenance_records=len(valid_mrs),
        ingested_safety_notes=len(included_safety),
        ingested_hazop_items=len(included_hazop),
        ingested_inspection_records=len(valid_insp),
        ingested_sop_steps=len(included_sop),
    )


__all__ = [
    "confirm_ingestion",
    "delete_workspace_document",
    "find_shortest_path",
    "get_dashboard_stats",
    "get_document",
    "get_equipment_connections",
    "get_equipment_detail",
    "get_full_graph",
    "get_maintenance_record",
    "list_documents",
    "list_equipment",
    "list_maintenance_records",
    "list_safety_notes",
    "preview_uploaded_document",
    "reclassify_document_draft",
    "reject_document_extraction",
    "seed_demo_for_workspace",
]
