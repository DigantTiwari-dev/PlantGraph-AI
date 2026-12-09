from __future__ import annotations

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
    upsert_document_statements,
    upsert_equipment_statements,
    upsert_maintenance_statements,
    upsert_plant_statement,
    upsert_relationship_statements,
    upsert_safety_statements,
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
    )


def preview_uploaded_document(
    filename: str,
    file_bytes: bytes,
    *,
    workspace_id: str = "default",
    user_id: str = "system",
    client: RelateClient = relate_client,
) -> IngestionPreviewResponse:
    preview = extract_document_preview(
        filename=filename,
        file_bytes=file_bytes,
        upload_dir=settings.uploads_path,
        workspace_id=workspace_id,
    )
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
) -> IngestionConfirmResponse:
    statements: List[Tuple[str, Dict[str, Any]]] = [
        upsert_plant_statement(payload.plant_id, payload.plant_name, workspace_id=workspace_id)
    ]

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

    existing_rows = client.execute_read(
        "MATCH (e:Equipment {workspace_id: $workspace_id}) RETURN e.id AS id",
        {"workspace_id": workspace_id},
    )
    known_eq_ids = {r["id"] for r in existing_rows}

    for ent in included_entities:
        known_eq_ids.add(ent.id)
        statements.extend(
            upsert_equipment_statements(
                plant_id=payload.plant_id,
                eq_id=ent.id,
                name=ent.name,
                equipment_type=ent.equipment_type,
                description=ent.description,
                status=ent.status,
                location=ent.location,
                specifications=ent.specifications,
                source_document=payload.filename,
                workspace_id=workspace_id,
            )
        )

    valid_rels = [r for r in included_rels if r.source in known_eq_ids and r.target in known_eq_ids]
    for rel in valid_rels:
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
    "reject_document_extraction",
    "seed_demo_for_workspace",
]
