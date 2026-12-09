from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.agent.checkpointing import PersistentSQLiteSaver, get_checkpointer
from app.agent.memory import list_memories
from app.config import settings
from app.database.dependency_analyzer import analyze_deletion_impact
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    ActionExecuteRequest,
    ActionExecuteResponse,
    ActionStageRequest,
    ActionStageResponse,
    DeletionImpactReport,
    PendingActionPreview,
    RecordSummaryItem,
)
from app.services.audit_service import AuditAndActionStore, audit_store, compute_scope_hash

logger = logging.getLogger(__name__)

VALID_CATEGORIES = {
    "all",
    "equipment",
    "relationship",
    "pipeline",
    "document",
    "extraction_draft",
    "approved_extraction",
    "maintenance",
    "inspection",
    "hazop",
    "safety_note",
    "specification",
    "agent_memory",
    "conversation_thread",
}

VALID_ACTIONS = {"archive", "delete", "restore"}


class ScopeConflictError(ValueError):
    """Raised when the workspace records or impact changed between preview and execution."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_workspace_records(
    *,
    workspace_id: str,
    user_id: str,
    category: Optional[str] = None,
    search: Optional[str] = None,
    entity_type: Optional[str] = None,
    document: Optional[str] = None,
    review_status: Optional[str] = None,
    include_archived: bool = True,
    only_archived: bool = False,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
) -> List[RecordSummaryItem]:
    """List workspace-authorized records across all PlantGraph AI categories."""
    records: List[RecordSummaryItem] = []
    want_cat = category.lower().strip() if category and category != "all" else None

    if client.store_exists():
        params = {"ws": workspace_id}

        # 1. Equipment
        if want_cat in (None, "equipment"):
            rows = client.execute_read(
                """
                MATCH (e:Equipment {workspace_id: $ws})
                OPTIONAL MATCH (e)-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|HAS_MAINTENANCE_RECORD|HAS_INSPECTION_RECORD|HAS_HAZARD|HAS_SAFETY_NOTE|HAS_SPECIFICATION]-(dep)
                RETURN e, count(DISTINCT dep) + count(DISTINCT r) AS dep_cnt
                ORDER BY e.id
                """,
                params,
            )
            for row in rows:
                p = row["e"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=p.get("name") or p.get("id", ""),
                        category="equipment",
                        entity_type=p.get("equipment_type", "Equipment"),
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        created_at=p.get("ingested_at") or None,
                        review_status=p.get("review_status") or "approved",
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=int(row.get("dep_cnt") or 0),
                        details={
                            "status": p.get("status", "Operational"),
                            "location": p.get("location", ""),
                            "document_version": int(p.get("document_version") or 1),
                        },
                    )
                )

        # 2. Relationships
        if want_cat in (None, "relationship"):
            rows = client.execute_read(
                """
                MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
                RETURN a.id AS src, b.id AS dst, type(r) AS rtype, properties(r) AS rp
                """,
                params,
            )
            for row in rows:
                rp = dict(row.get("rp") or {})
                ek = rp.get("edge_key") or f"{row['src']}->{row['rtype']}->{row['dst']}"
                records.append(
                    RecordSummaryItem(
                        id=ek,
                        name=f"{row['src']} -[{row['rtype']}]-> {row['dst']}",
                        category="relationship",
                        entity_type=row["rtype"],
                        workspace_id=workspace_id,
                        source_document=rp.get("source_document") or None,
                        review_status=rp.get("review_status") or ("approved" if rp.get("verified", True) else "pending"),
                        archived=bool(rp.get("archived", False)),
                        archived_at=rp.get("archived_at") or None,
                        dependency_count=2,
                        details={
                            "source": row["src"],
                            "target": row["dst"],
                            "line_tag": rp.get("line_tag"),
                            "confidence": rp.get("confidence", "verified"),
                        },
                    )
                )

        # 3. Pipelines
        if want_cat in (None, "pipeline"):
            rows = client.execute_read(
                "MATCH (p:Pipeline {workspace_id: $ws}) RETURN p ORDER BY p.id",
                params,
            )
            for row in rows:
                p = row["p"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=p.get("name") or p.get("id", ""),
                        category="pipeline",
                        entity_type="Pipeline",
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        review_status="verified",
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=2 if (p.get("source_id") and p.get("target_id")) else 0,
                        details={"source_id": p.get("source_id"), "target_id": p.get("target_id")},
                    )
                )

        # 4, 5, 6. Documents, Extraction Drafts & Approved Extractions
        if want_cat in (None, "document", "extraction_draft", "approved_extraction"):
            rows = client.execute_read(
                """
                MATCH (d:Document {workspace_id: $ws})
                OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
                RETURN d, count(DISTINCT e) AS eq_cnt
                ORDER BY d.ingested_at DESC, d.filename ASC
                """,
                params,
            )
            for row in rows:
                p = row["d"]["properties"]
                pstat = str(p.get("processing_status") or "ingested")
                doc_cat = "document"
                if want_cat == "extraction_draft":
                    if pstat not in ("pending_review", "rejected"):
                        continue
                    doc_cat = "extraction_draft"
                elif want_cat == "approved_extraction":
                    if pstat != "ingested":
                        continue
                    doc_cat = "approved_extraction"
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=p.get("filename") or p.get("id", ""),
                        category=doc_cat,
                        entity_type=p.get("document_type", "document"),
                        workspace_id=workspace_id,
                        source_document=p.get("filename") or None,
                        created_at=p.get("ingested_at") or None,
                        review_status=pstat,
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=int(row.get("eq_cnt") or 0),
                        details={"source_path": p.get("source_path", ""), "processing_status": pstat},
                    )
                )

        # 7. Maintenance Records
        if want_cat in (None, "maintenance"):
            rows = client.execute_read(
                "MATCH (m:MaintenanceRecord {workspace_id: $ws}) RETURN m ORDER BY m.reported_date DESC, m.id",
                params,
            )
            for row in rows:
                p = row["m"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=f"{p.get('equipment_id', '')}: {p.get('issue', '')[:60]}",
                        category="maintenance",
                        entity_type=f"Maintenance ({p.get('severity', 'Medium')})",
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        created_at=p.get("reported_date") or None,
                        review_status=p.get("status", "Open"),
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=1 if p.get("equipment_id") else 0,
                        details={"equipment_id": p.get("equipment_id"), "severity": p.get("severity"), "status": p.get("status")},
                    )
                )

        # 8. Inspection Records
        if want_cat in (None, "inspection"):
            rows = client.execute_read(
                "MATCH (ir:InspectionRecord {workspace_id: $ws}) RETURN ir ORDER BY ir.inspection_date DESC, ir.id",
                params,
            )
            for row in rows:
                p = row["ir"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=f"{p.get('equipment_id', '')}: {(p.get('finding') or p.get('defect') or '')[:60]}",
                        category="inspection",
                        entity_type=f"Inspection ({p.get('severity', 'Medium')})",
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        created_at=p.get("inspection_date") or None,
                        review_status=p.get("status", "Open"),
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=1 if p.get("equipment_id") else 0,
                        details={"equipment_id": p.get("equipment_id"), "severity": p.get("severity")},
                    )
                )

        # 9. HAZOP Records
        if want_cat in (None, "hazop"):
            rows = client.execute_read(
                "MATCH (h:HazopHazard {workspace_id: $ws}) RETURN h ORDER BY h.id",
                params,
            )
            for row in rows:
                p = row["h"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=f"{p.get('process_node') or p.get('equipment_id') or 'HAZOP'}: {p.get('hazard', '')[:60]}",
                        category="hazop",
                        entity_type=f"HAZOP ({p.get('severity', 'Medium')})",
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        review_status="verified",
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=1 if p.get("equipment_id") else 0,
                        details={"equipment_id": p.get("equipment_id"), "deviation": p.get("deviation")},
                    )
                )

        # 10. Safety Notes
        if want_cat in (None, "safety_note"):
            rows = client.execute_read(
                "MATCH (s:SafetyNote {workspace_id: $ws}) RETURN s ORDER BY s.id",
                params,
            )
            for row in rows:
                p = row["s"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=p.get("title") or p.get("id", ""),
                        category="safety_note",
                        entity_type=p.get("hazard_type", "SafetyNote"),
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        review_status="verified",
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=1 if p.get("equipment_id") else 0,
                        details={"equipment_id": p.get("equipment_id"), "severity": p.get("severity")},
                    )
                )

        # 11. Specifications
        if want_cat in (None, "specification"):
            rows = client.execute_read(
                "MATCH (sp:EngineeringSpecification {workspace_id: $ws}) RETURN sp ORDER BY sp.equipment_id, sp.version DESC",
                params,
            )
            for row in rows:
                p = row["sp"]["properties"]
                records.append(
                    RecordSummaryItem(
                        id=p.get("id", ""),
                        name=f"{p.get('equipment_id', '')} · {p.get('spec_key', '')} = {p.get('value', '')}",
                        category="specification",
                        entity_type=f"Spec v{p.get('version', 1)}",
                        workspace_id=workspace_id,
                        source_document=p.get("source_document") or None,
                        review_status=p.get("status", "active"),
                        archived=bool(p.get("archived", False)),
                        archived_at=p.get("archived_at") or None,
                        dependency_count=1 if p.get("equipment_id") else 0,
                        details={"equipment_id": p.get("equipment_id"), "version": p.get("version", 1)},
                    )
                )

        # 12. Agent Memories (user + workspace scoped)
        if want_cat in (None, "agent_memory"):
            for m in list_memories(workspace_id, user_id, include_archived=True, client=client):
                is_arch = m["status"] == "archived"
                records.append(
                    RecordSummaryItem(
                        id=m["id"],
                        name=m["summary"][:90],
                        category="agent_memory",
                        entity_type=m["category"],
                        workspace_id=workspace_id,
                        source_document=m["document_names"][0] if m["document_names"] else None,
                        created_at=m.get("updated_at") or m.get("created_at"),
                        review_status=m["status"],
                        archived=is_arch,
                        archived_at=m.get("updated_at") if is_arch else None,
                        dependency_count=len(m.get("equipment_ids") or []),
                        details={"equipment_ids": m.get("equipment_ids"), "consolidated_count": m.get("consolidated_count", 1)},
                    )
                )

    # 13. Conversation Threads & LangGraph Checkpoints
    if want_cat in (None, "conversation_thread"):
        saver = checkpointer or get_checkpointer()
        for t in saver.list_user_threads(workspace_id=workspace_id, user_id=user_id, include_archived=True):
            records.append(
                RecordSummaryItem(
                    id=t["thread_id"],
                    name=t["title"] or t["thread_id"],
                    category="conversation_thread",
                    entity_type=f"Thread ({t.get('checkpoint_count', 0)} checkpoints)",
                    workspace_id=workspace_id,
                    created_at=t.get("updated_at") or t.get("created_at"),
                    review_status="archived" if t.get("archived") else "active",
                    archived=bool(t.get("archived", False)),
                    archived_at=t.get("archived_at"),
                    dependency_count=int(t.get("checkpoint_count") or 0),
                    details={"checkpoint_count": int(t.get("checkpoint_count") or 0)},
                )
            )

    # Apply filters
    filtered: List[RecordSummaryItem] = []
    q_low = (search or "").strip().lower()
    et_low = (entity_type or "").strip().lower()
    doc_low = (document or "").strip().lower()
    rs_low = (review_status or "").strip().lower()

    for r in records:
        if only_archived and not r.archived:
            continue
        if not include_archived and r.archived:
            continue
        if q_low and q_low not in r.id.lower() and q_low not in r.name.lower() and q_low not in r.entity_type.lower():
            continue
        if et_low and et_low not in r.entity_type.lower():
            continue
        if doc_low and doc_low not in (r.source_document or "").lower():
            continue
        if rs_low and rs_low != r.review_status.lower():
            continue
        if date_from and r.created_at and r.created_at < date_from:
            continue
        if date_to and r.created_at and r.created_at > f"{date_to}T23:59:59":
            continue
        filtered.append(r)

    return filtered


def compute_impact_for_request(
    *,
    workspace_id: str,
    user_id: str,
    category: str,
    target_ids: List[str],
    scope: str = "specific",
    action_type: str = "delete",
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
) -> DeletionImpactReport:
    if category not in VALID_CATEGORIES:
        raise ValueError(f"Unsupported record category: '{category}'.")
    if action_type not in VALID_ACTIONS:
        raise ValueError(f"Unsupported action_type: '{action_type}'.")

    include_arch = action_type in ("restore", "delete")
    all_records = list_workspace_records(
        workspace_id=workspace_id,
        user_id=user_id,
        category=None if (scope == "workspace" or category == "all") else category,
        include_archived=include_arch,
        only_archived=(action_type == "restore"),
        client=client,
        checkpointer=checkpointer,
    )
    return analyze_deletion_impact(
        workspace_id=workspace_id,
        user_id=user_id,
        category=category,
        target_ids=target_ids,
        scope=scope,
        action_type=action_type,
        all_records=all_records,
        client=client,
        checkpointer=checkpointer,
    )


def stage_record_action(
    *,
    req: ActionStageRequest,
    workspace_id: str,
    user_id: str,
    user_email: str = "",
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
    auditor: AuditAndActionStore = audit_store,
) -> ActionStageResponse:
    impact = compute_impact_for_request(
        workspace_id=workspace_id,
        user_id=user_id,
        category=req.category,
        target_ids=req.target_ids,
        scope=req.scope,
        action_type=req.action_type,
        client=client,
        checkpointer=checkpointer,
    )
    if impact.total_selected == 0:
        raise ValueError("No matching records found in your authorized workspace for the selected scope.")

    resolved_ids = [r.id for r in impact.selected_records]
    token = auditor.save_staged_action(
        workspace_id=workspace_id,
        user_id=user_id,
        action_type=req.action_type,
        category=req.category,
        scope=req.scope,
        target_ids=resolved_ids,
        snapshot_affected_count=impact.total_affected_dependencies,
        impact_dict=impact.model_dump(),
    )
    auditor.log_audit_event(
        workspace_id=workspace_id,
        user_id=user_id,
        user_email=user_email,
        action_type=f"preview_{req.action_type}",
        category=req.category,
        scope=req.scope,
        target_ids=resolved_ids,
        affected_count=impact.total_selected,
        verified_remaining=impact.total_selected,
        status="staged_preview",
        details=impact.summary_text,
    )
    preview = PendingActionPreview(
        action_token=token,
        action_type=req.action_type,
        category=req.category,
        scope_description=(
            f"All {impact.total_selected} records in workspace"
            if req.scope == "workspace" or req.category == "all"
            else f"{impact.total_selected} {req.category.replace('_', ' ')} record(s)"
        ),
        target_ids=resolved_ids,
        total_targeted=impact.total_selected,
        impact_summary=impact.summary_text,
        direct_dependencies=len(impact.direct_dependencies),
        indirect_dependencies=len(impact.indirect_dependencies),
        affected_relationships=impact.breakdown.relationships,
        affected_documents=impact.breakdown.documents,
        affected_memories=impact.breakdown.agent_memories,
        preserved_records=impact.preserved_records,
        restorable=impact.restorable,
        requires_confirmation=True,
        status="pending_confirmation",
    )
    return ActionStageResponse(action_token=token, impact=impact, preview=preview)


_RELATE_LABEL_BY_CAT = {
    "equipment": "Equipment",
    "pipeline": "Pipeline",
    "document": "Document",
    "extraction_draft": "Document",
    "approved_extraction": "Document",
    "maintenance": "MaintenanceRecord",
    "inspection": "InspectionRecord",
    "hazop": "HazopHazard",
    "safety_note": "SafetyNote",
    "specification": "EngineeringSpecification",
}


def _unlink_uploaded_files(paths: List[str]) -> None:
    uploads_root = settings.uploads_path.resolve()
    for p in paths:
        if not p:
            continue
        try:
            fp = Path(p).resolve()
            if fp.is_file() and uploads_root in fp.parents:
                fp.unlink(missing_ok=True)
        except Exception:
            pass


def _execute_category_mutation(
    *,
    category: str,
    target_ids: List[str],
    action_type: str,
    workspace_id: str,
    user_id: str,
    cascade_dependents: bool,
    client: RelateClient,
    saver: PersistentSQLiteSaver,
) -> Tuple[int, int]:
    """Perform archive / restore / delete for one concrete category and verify post-action counts."""
    if not target_ids:
        return 0, 0
    now = _now_iso()

    if category == "conversation_thread":
        changed = 0
        for tid in target_ids:
            if action_type == "archive":
                if saver.set_user_thread_archived(workspace_id=workspace_id, user_id=user_id, thread_id=tid, archived=True):
                    changed += 1
            elif action_type == "restore":
                if saver.set_user_thread_archived(workspace_id=workspace_id, user_id=user_id, thread_id=tid, archived=False):
                    changed += 1
            else:
                if saver.delete_user_thread(workspace_id=workspace_id, user_id=user_id, thread_id=tid):
                    changed += 1
        active_left = [
            t for t in saver.list_user_threads(workspace_id=workspace_id, user_id=user_id, include_archived=(action_type == "delete"))
            if t["thread_id"] in set(target_ids)
        ]
        return changed, len(active_left)

    if category == "agent_memory":
        if action_type == "archive":
            client.execute_write_batch([(
                """
                MATCH (m:AgentMemory {workspace_id: $ws, user_id: $uid})
                WHERE m.id IN $ids
                SET m.archived = true, m.status = 'archived', m.updated_at = $now
                """,
                {"ws": workspace_id, "uid": user_id, "ids": target_ids, "now": now},
            )])
        elif action_type == "restore":
            client.execute_write_batch([(
                """
                MATCH (m:AgentMemory {workspace_id: $ws, user_id: $uid})
                WHERE m.id IN $ids
                SET m.archived = false, m.status = 'active', m.updated_at = $now
                """,
                {"ws": workspace_id, "uid": user_id, "ids": target_ids, "now": now},
            )])
        else:
            client.execute_write_batch([(
                """
                MATCH (m:AgentMemory {workspace_id: $ws, user_id: $uid})
                WHERE m.id IN $ids
                DETACH DELETE m
                """,
                {"ws": workspace_id, "uid": user_id, "ids": target_ids},
            )])
        rem = client.execute_read(
            "MATCH (m:AgentMemory {workspace_id: $ws, user_id: $uid}) WHERE m.id IN $ids RETURN count(m) AS cnt",
            {"ws": workspace_id, "uid": user_id, "ids": target_ids},
        )
        cnt = int(rem[0]["cnt"]) if rem else 0
        if action_type == "archive":
            rem_act = client.execute_read(
                "MATCH (m:AgentMemory {workspace_id: $ws, user_id: $uid}) WHERE m.id IN $ids AND coalesce(m.archived, false) = false RETURN count(m) AS cnt",
                {"ws": workspace_id, "uid": user_id, "ids": target_ids},
            )
            cnt = int(rem_act[0]["cnt"]) if rem_act else 0
        return len(target_ids), cnt

    if category == "relationship":
        if action_type == "archive":
            client.execute_write_batch([(
                """
                MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
                WHERE coalesce(r.edge_key, a.id + '->' + type(r) + '->' + b.id) IN $ids
                SET r.archived = true, r.archived_at = $now, r.archived_by = $uid
                """,
                {"ws": workspace_id, "ids": target_ids, "now": now, "uid": user_id},
            )])
            rem = client.execute_read(
                """
                MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
                WHERE coalesce(r.edge_key, a.id + '->' + type(r) + '->' + b.id) IN $ids AND coalesce(r.archived, false) = false
                RETURN count(r) AS cnt
                """,
                {"ws": workspace_id, "ids": target_ids},
            )
            return len(target_ids), int(rem[0]["cnt"]) if rem else 0
        if action_type == "restore":
            client.execute_write_batch([(
                """
                MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
                WHERE coalesce(r.edge_key, a.id + '->' + type(r) + '->' + b.id) IN $ids
                SET r.archived = false, r.archived_at = '', r.archived_by = ''
                """,
                {"ws": workspace_id, "ids": target_ids},
            )])
            return len(target_ids), len(target_ids)
        client.execute_write_batch([(
            """
            MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
            WHERE coalesce(r.edge_key, a.id + '->' + type(r) + '->' + b.id) IN $ids
            DELETE r
            """,
            {"ws": workspace_id, "ids": target_ids},
        )])
        rem = client.execute_read(
            """
            MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
            WHERE coalesce(r.edge_key, a.id + '->' + type(r) + '->' + b.id) IN $ids
            RETURN count(r) AS cnt
            """,
            {"ws": workspace_id, "ids": target_ids},
        )
        return len(target_ids), int(rem[0]["cnt"]) if rem else 0

    label = _RELATE_LABEL_BY_CAT[category]
    if action_type == "archive":
        client.execute_write_batch([(
            f"""
            MATCH (n:{label} {{workspace_id: $ws}})
            WHERE n.id IN $ids
            SET n.archived = true, n.archived_at = $now, n.archived_by = $uid
            """,
            {"ws": workspace_id, "ids": target_ids, "now": now, "uid": user_id},
        )])
        rem = client.execute_read(
            f"MATCH (n:{label} {{workspace_id: $ws}}) WHERE n.id IN $ids AND coalesce(n.archived, false) = false RETURN count(n) AS cnt",
            {"ws": workspace_id, "ids": target_ids},
        )
        return len(target_ids), int(rem[0]["cnt"]) if rem else 0

    if action_type == "restore":
        client.execute_write_batch([(
            f"""
            MATCH (n:{label} {{workspace_id: $ws}})
            WHERE n.id IN $ids
            SET n.archived = false, n.archived_at = '', n.archived_by = ''
            """,
            {"ws": workspace_id, "ids": target_ids},
        )])
        rem = client.execute_read(
            f"MATCH (n:{label} {{workspace_id: $ws}}) WHERE n.id IN $ids AND coalesce(n.archived, false) = false RETURN count(n) AS cnt",
            {"ws": workspace_id, "ids": target_ids},
        )
        return len(target_ids), int(rem[0]["cnt"]) if rem else 0

    # Permanent deletion
    file_paths: List[str] = []
    if label == "Document":
        doc_rows = client.execute_read(
            "MATCH (d:Document {workspace_id: $ws}) WHERE d.id IN $ids RETURN d.source_path AS sp",
            {"ws": workspace_id, "ids": target_ids},
        )
        file_paths = [r.get("sp") or "" for r in doc_rows]

    stmts: List[Tuple[str, Dict[str, Any]]] = []
    if label == "Equipment" and cascade_dependents:
        for dep_lbl in ("MaintenanceRecord", "InspectionRecord", "HazopHazard", "SafetySafeguard", "SafetyNote", "EngineeringSpecification"):
            stmts.append((
                f"MATCH (n:{dep_lbl} {{workspace_id: $ws}}) WHERE n.equipment_id IN $ids DETACH DELETE n",
                {"ws": workspace_id, "ids": target_ids},
            ))
    stmts.append((
        f"MATCH (n:{label} {{workspace_id: $ws}}) WHERE n.id IN $ids DETACH DELETE n",
        {"ws": workspace_id, "ids": target_ids},
    ))
    client.execute_write_batch(stmts)
    if file_paths:
        _unlink_uploaded_files(file_paths)

    rem = client.execute_read(
        f"MATCH (n:{label} {{workspace_id: $ws}}) WHERE n.id IN $ids RETURN count(n) AS cnt",
        {"ws": workspace_id, "ids": target_ids},
    )
    return len(target_ids), int(rem[0]["cnt"]) if rem else 0


def execute_staged_action(
    *,
    req: ActionExecuteRequest,
    workspace_id: str,
    user_id: str,
    user_email: str = "",
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
    auditor: AuditAndActionStore = audit_store,
) -> Optional[ActionExecuteResponse]:
    staged = auditor.get_staged_action(
        action_token=req.action_token,
        workspace_id=workspace_id,
        user_id=user_id,
    )
    if staged is None:
        return None
    if staged["status"] != "pending":
        raise ValueError(f"Action token '{req.action_token}' has already been {staged['status']}.")

    if not req.confirm:
        auditor.mark_staged_action(req.action_token, "cancelled")
        audit_id = auditor.log_audit_event(
            workspace_id=workspace_id,
            user_id=user_id,
            user_email=user_email,
            action_type=staged["action_type"],
            category=staged["category"],
            scope=staged["scope"],
            target_ids=staged["target_ids"],
            affected_count=0,
            verified_remaining=len(staged["target_ids"]),
            status="cancelled",
            details="User explicitly cancelled staged action.",
        )
        return ActionExecuteResponse(
            status="cancelled",
            action_type=staged["action_type"],
            category=staged["category"],
            affected_count=0,
            verified_remaining=len(staged["target_ids"]),
            audit_id=audit_id,
            message="Operation cancelled. Zero records were modified.",
        )

    effective_action = req.action_type_override or staged["action_type"]
    if effective_action not in VALID_ACTIONS:
        raise ValueError(f"Invalid action override '{effective_action}'.")

    # Immediately recalculate live impact before committing
    live_impact = compute_impact_for_request(
        workspace_id=workspace_id,
        user_id=user_id,
        category=staged["category"],
        target_ids=staged["target_ids"] if staged["scope"] == "specific" else [],
        scope=staged["scope"],
        action_type=effective_action,
        client=client,
        checkpointer=checkpointer,
    )
    live_ids = [r.id for r in live_impact.selected_records]
    live_hash = compute_scope_hash(workspace_id, staged["category"], staged["scope"], live_ids)
    if live_hash != staged["scope_hash"] or abs(live_impact.total_affected_dependencies - staged["snapshot_affected_count"]) > 0:
        auditor.mark_staged_action(req.action_token, "stale")
        raise ScopeConflictError(
            "Workspace records or dependency impact changed since preview. Please stage and confirm the updated scope."
        )

    saver = checkpointer or get_checkpointer()
    grouped_ids: Dict[str, List[str]] = {}
    for rec in live_impact.selected_records:
        grouped_ids.setdefault(rec.category, []).append(rec.id)

    total_affected = 0
    total_remaining = 0
    for cat_key, ids in grouped_ids.items():
        affected, remaining = _execute_category_mutation(
            category=cat_key,
            target_ids=ids,
            action_type=effective_action,
            workspace_id=workspace_id,
            user_id=user_id,
            cascade_dependents=req.cascade_dependents,
            client=client,
            saver=saver,
        )
        total_affected += affected
        total_remaining += remaining

    auditor.mark_staged_action(req.action_token, "executed")
    audit_id = auditor.log_audit_event(
        workspace_id=workspace_id,
        user_id=user_id,
        user_email=user_email,
        action_type=effective_action,
        category=staged["category"],
        scope=staged["scope"],
        target_ids=live_ids,
        affected_count=total_affected,
        verified_remaining=total_remaining,
        status="executed",
        details=f"Verified post-execution remaining={total_remaining}; cascade={req.cascade_dependents}.",
    )

    verb = {"archive": "Archived", "restore": "Restored", "delete": "Permanently deleted"}[effective_action]
    return ActionExecuteResponse(
        status="executed",
        action_type=effective_action,
        category=staged["category"],
        affected_count=total_affected,
        verified_remaining=total_remaining,
        preserved_count=len(live_impact.preserved_records),
        audit_id=audit_id,
        message=(
            f"{verb} {total_affected} {staged['category'].replace('_', ' ')} record(s). "
            f"Verified remaining targeted active count: {total_remaining}. (Audit ID: {audit_id})"
        ),
    )
