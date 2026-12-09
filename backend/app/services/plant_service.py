from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.database.graph_store import (
    find_shortest_path,
    get_document,
    get_equipment_connections,
    get_equipment_detail,
    get_full_graph,
    get_maintenance_record,
    list_documents,
    list_equipment,
    list_maintenance_records,
    upsert_document_statements,
    upsert_equipment_statements,
    upsert_maintenance_statements,
    upsert_plant_statement,
    upsert_relationship_statements,
)
from app.database.relate_client import RelateClient, relate_client
from app.ingestion.extractor import extract_document_preview
from app.schemas.models import (
    DashboardStatsResponse,
    IngestionConfirmRequest,
    IngestionConfirmResponse,
    IngestionPreviewResponse,
)


def get_dashboard_stats(client: RelateClient = relate_client) -> DashboardStatsResponse:
    health = client.health_check()
    equipment = list_equipment(client)
    maintenance = list_maintenance_records(client)
    documents = list_documents(client)

    rel_count_rows = client.execute_read(
        "MATCH (a:Equipment)-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO]->(b:Equipment) RETURN count(r) AS cnt"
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


def preview_uploaded_document(filename: str, file_bytes: bytes) -> IngestionPreviewResponse:
    return extract_document_preview(
        filename=filename,
        file_bytes=file_bytes,
        upload_dir=settings.uploads_path,
    )


def confirm_ingestion(
    payload: IngestionConfirmRequest,
    client: RelateClient = relate_client,
) -> IngestionConfirmResponse:
    statements: List[Tuple[str, Dict[str, Any]]] = [
        upsert_plant_statement(payload.plant_id, payload.plant_name)
    ]

    included_entities = [e for e in payload.entities if e.include]
    included_rels = [r for r in payload.relationships if r.include]
    included_mrs = [m for m in payload.maintenance_records if m.include]

    # Ensure referenced equipment IDs exist before creating relationships/maintenance
    existing_rows = client.execute_read("MATCH (e:Equipment) RETURN e.id AS id")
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
            )
        )

    mentioned_ids = sorted(
        {e.id for e in included_entities}
        | {m.equipment_id for m in valid_mrs}
        | {r.source for r in valid_rels}
        | {r.target for r in valid_rels}
    )
    statements.extend(
        upsert_document_statements(
            doc_id=payload.document_id,
            filename=payload.filename,
            document_type=payload.document_type,
            extracted_text=payload.extracted_text,
            source_path=payload.source_path,
            mentioned_equipment_ids=mentioned_ids,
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
    )


__all__ = [
    "confirm_ingestion",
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
    "preview_uploaded_document",
]
