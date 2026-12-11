from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from app.database.graph_store import (
    list_documents,
    list_equipment,
    list_evidence_claims,
    supersede_specification_statement,
    upsert_evidence_statements,
    upsert_specification_statements,
)
from app.database.relate_client import RelateClient, relate_client
from app.ingestion.entity_resolution import normalize_tag
from app.schemas.models import (
    ConflictRecordItem,
    IntegrityMetricItem,
    KnowledgeGapItem,
    KnowledgeHealthResponse,
)
from app.services.audit_service import AuditAndActionStore, audit_store
from app.services.batch_service import PersistentBatchManager, batch_manager


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((float(numerator) / float(denominator)) * 100.0, 1)


def list_workspace_conflicts(
    *,
    workspace_id: str,
    client: RelateClient = relate_client,
) -> List[ConflictRecordItem]:
    """Retrieve all specification & evidence contradictions in a workspace without auto-overwriting."""
    if not client.store_exists():
        return []

    spec_rows = client.execute_read(
        """
        MATCH (s:EngineeringSpecification {workspace_id: $ws})
        RETURN s
        ORDER BY s.equipment_id ASC, s.spec_key ASC, s.version ASC
        """,
        {"ws": workspace_id},
    )

    by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in spec_rows:
        props = row["s"]["properties"]
        if props.get("archived"):
            continue
        by_key[(props.get("equipment_id", ""), props.get("spec_key", ""))].append(props)

    conflicts: List[ConflictRecordItem] = []
    for (eq_id, spec_key), items in sorted(by_key.items()):
        # Sort oldest/lowest version first
        items.sort(key=lambda p: (int(p.get("version") or 1), str(p.get("id") or "")))
        distinct_vals = {str(p.get("value", "")).strip() for p in items if str(p.get("value", "")).strip()}
        pending_items = [p for p in items if p.get("status") in {"pending_conflict", "rejected_superseded"}]

        if pending_items or len(distinct_vals) > 1:
            active_candidates = [p for p in items if p.get("status") == "active"]
            baseline = active_candidates[0] if active_candidates else items[0]
            challengers = [p for p in items if p.get("id") != baseline.get("id") and (
                p.get("status") in {"pending_conflict", "rejected_superseded", "superseded"}
                or str(p.get("value", "")).strip() != str(baseline.get("value", "")).strip()
            )]
            for ch in challengers:
                raw_status = ch.get("status", "pending_conflict")
                if raw_status == "pending_conflict":
                    c_status = "unresolved"
                    v_status = "pending"
                elif raw_status == "rejected_superseded":
                    c_status = "resolved_keep_existing"
                    v_status = "rejected"
                elif raw_status == "superseded":
                    c_status = "resolved_superseded"
                    v_status = "superseded"
                else:
                    c_status = "unresolved"
                    v_status = "conflicting"

                conflicts.append(
                    ConflictRecordItem(
                        id=ch.get("id") or f"CONF-{eq_id}-{spec_key}-v{ch.get('version', 1)}",
                        conflict_kind="specification",
                        equipment_id=eq_id,
                        property_name=spec_key,
                        previous_value=str(baseline.get("value", "")),
                        new_value=str(ch.get("value", "")),
                        previous_source=str(baseline.get("source_document") or ""),
                        previous_version=int(baseline.get("version") or 1),
                        new_source=str(ch.get("source_document") or ""),
                        new_version=int(ch.get("version") or 1),
                        page_number=(int(ch["page"]) if ch.get("page") else None),
                        evidence=str(ch.get("evidence") or ""),
                        verification_status=v_status,
                        conflict_status=c_status,
                        reviewer_id=ch.get("reviewer_id") or None,
                        reviewed_at=ch.get("reviewed_at") or None,
                    )
                )

    # Include conflicting relationship/node Evidence records
    ev_claims = list_evidence_claims(workspace_id=workspace_id, client=client)
    for ev in ev_claims:
        if ev.verification_status in {"conflicting", "superseded"} and ev.target_type == "relationship":
            conflicts.append(
                ConflictRecordItem(
                    id=ev.id,
                    conflict_kind="relationship",
                    equipment_id=ev.target_id,
                    property_name="relationship_evidence",
                    previous_value="Existing verified link",
                    new_value=ev.extracted_text or ev.target_label,
                    previous_source="",
                    previous_version=1,
                    new_source=ev.source_document,
                    new_version=ev.document_version,
                    page_number=ev.page_number,
                    evidence=ev.extracted_text,
                    verification_status=ev.verification_status,
                    conflict_status="unresolved" if ev.verification_status == "conflicting" else "resolved_superseded",
                    reviewer_id=ev.reviewer_id or None,
                    reviewed_at=ev.reviewed_at or None,
                )
            )

    return conflicts


def resolve_workspace_conflict(
    *,
    conflict_id: str,
    resolution: str,
    reviewer_id: str,
    reviewer_email: str,
    workspace_id: str,
    note: Optional[str] = None,
    client: RelateClient = relate_client,
    audit: AuditAndActionStore = audit_store,
) -> Optional[ConflictRecordItem]:
    """Explicitly resolve a specification or evidence conflict with full Relate + audit history."""
    if not client.store_exists():
        return None
    now = _now_iso()

    spec_rows = client.execute_read(
        "MATCH (s:EngineeringSpecification {id: $id, workspace_id: $ws}) RETURN s LIMIT 1",
        {"id": conflict_id, "ws": workspace_id},
    )
    if spec_rows:
        sp = spec_rows[0]["s"]["properties"]
        eq_id = sp.get("equipment_id", "")
        spec_key = sp.get("spec_key", "")
        new_val = sp.get("value", "")

        stmts: List[Tuple[str, Dict[str, Any]]] = []
        if resolution == "accept_incoming":
            stmts.append(
                supersede_specification_statement(
                    equipment_id=eq_id,
                    spec_key=spec_key,
                    workspace_id=workspace_id,
                )
            )
            stmts.append(
                (
                    """
                    MATCH (s:EngineeringSpecification {id: $id, workspace_id: $ws})
                    SET s.status = 'active',
                        s.reviewer_id = $reviewer_id,
                        s.reviewed_at = $reviewed_at,
                        s.review_note = $note
                    """,
                    {
                        "id": conflict_id,
                        "ws": workspace_id,
                        "reviewer_id": reviewer_id,
                        "reviewed_at": now,
                        "note": note or "",
                    },
                )
            )
            # Update Equipment scalar specifications JSON explicitly upon human confirmation
            eq_rows = client.execute_read(
                "MATCH (e:Equipment {id: $eq_id, workspace_id: $ws}) RETURN e.specifications AS specs LIMIT 1",
                {"eq_id": eq_id, "ws": workspace_id},
            )
            specs_dict: Dict[str, Any] = {}
            if eq_rows and eq_rows[0].get("specs"):
                try:
                    parsed = json.loads(eq_rows[0]["specs"])
                    if isinstance(parsed, dict):
                        specs_dict = parsed
                except Exception:
                    specs_dict = {}
            specs_dict[spec_key] = new_val
            stmts.append(
                (
                    """
                    MATCH (e:Equipment {id: $eq_id, workspace_id: $ws})
                    SET e.specifications = $specs_json,
                        e.document_version = $ver,
                        e.source_document = CASE WHEN $src <> '' THEN $src ELSE e.source_document END
                    """,
                    {
                        "eq_id": eq_id,
                        "ws": workspace_id,
                        "specs_json": json.dumps(specs_dict, ensure_ascii=False),
                        "ver": int(sp.get("version") or 1),
                        "src": sp.get("source_document") or "",
                    },
                )
            )
            stmts.extend(
                upsert_evidence_statements(
                    workspace_id=workspace_id,
                    target_type="node",
                    target_id=eq_id,
                    target_label=f"{eq_id}.{spec_key}",
                    source_document=sp.get("source_document") or "",
                    document_version=int(sp.get("version") or 1),
                    page_number=int(sp["page"]) if sp.get("page") else None,
                    extracted_text=sp.get("evidence") or f"Conflict resolved: {spec_key} = {new_val}",
                    extraction_method="human_conflict_resolution",
                    verification_status="verified",
                    reviewer_id=reviewer_id,
                    reviewed_at=now,
                )
            )
        elif resolution == "mark_superseded":
            stmts.append(
                (
                    """
                    MATCH (s:EngineeringSpecification {id: $id, workspace_id: $ws})
                    SET s.status = 'superseded',
                        s.reviewer_id = $reviewer_id,
                        s.reviewed_at = $reviewed_at,
                        s.review_note = $note
                    """,
                    {
                        "id": conflict_id,
                        "ws": workspace_id,
                        "reviewer_id": reviewer_id,
                        "reviewed_at": now,
                        "note": note or "",
                    },
                )
            )
        else:
            # keep_existing
            stmts.append(
                (
                    """
                    MATCH (s:EngineeringSpecification {id: $id, workspace_id: $ws})
                    SET s.status = 'rejected_superseded',
                        s.reviewer_id = $reviewer_id,
                        s.reviewed_at = $reviewed_at,
                        s.review_note = $note
                    """,
                    {
                        "id": conflict_id,
                        "ws": workspace_id,
                        "reviewer_id": reviewer_id,
                        "reviewed_at": now,
                        "note": note or "",
                    },
                )
            )

        client.execute_write_batch(stmts)
        audit.log_audit_event(
            workspace_id=workspace_id,
            user_id=reviewer_id,
            user_email=reviewer_email,
            action_type=f"conflict_{resolution}",
            category="conflict",
            scope="specific",
            target_ids=[conflict_id, eq_id],
            affected_count=1,
            verified_remaining=0,
            status="succeeded",
            details=json.dumps({"equipment_id": eq_id, "spec_key": spec_key, "value": new_val, "note": note or ""}),
        )
        all_conflicts = list_workspace_conflicts(workspace_id=workspace_id, client=client)
        for item in all_conflicts:
            if item.id == conflict_id:
                return item
        return ConflictRecordItem(
            id=conflict_id,
            conflict_kind="specification",
            equipment_id=eq_id,
            property_name=spec_key,
            previous_value="",
            new_value=str(new_val),
            new_source=str(sp.get("source_document") or ""),
            new_version=int(sp.get("version") or 1),
            verification_status="verified" if resolution == "accept_incoming" else "rejected",
            conflict_status=f"resolved_{resolution}",
            reviewer_id=reviewer_id,
            reviewed_at=now,
        )

    # Check relationship Evidence node resolution
    ev_rows = client.execute_read(
        "MATCH (ev:Evidence {id: $id, workspace_id: $ws}) RETURN ev LIMIT 1",
        {"id": conflict_id, "ws": workspace_id},
    )
    if ev_rows:
        target_status = {
            "accept_incoming": "verified",
            "keep_existing": "rejected",
            "mark_superseded": "superseded",
        }[resolution]
        client.execute_write_batch(
            [
                (
                    """
                    MATCH (ev:Evidence {id: $id, workspace_id: $ws})
                    SET ev.verification_status = $st,
                        ev.reviewer_id = $reviewer_id,
                        ev.reviewed_at = $reviewed_at
                    """,
                    {"id": conflict_id, "ws": workspace_id, "st": target_status, "reviewer_id": reviewer_id, "reviewed_at": now},
                )
            ]
        )
        audit.log_audit_event(
            workspace_id=workspace_id,
            user_id=reviewer_id,
            user_email=reviewer_email,
            action_type=f"evidence_conflict_{resolution}",
            category="conflict",
            scope="specific",
            target_ids=[conflict_id],
            affected_count=1,
            verified_remaining=0,
            status="succeeded",
            details=json.dumps({"note": note or ""}),
        )
        ev = ev_rows[0]["ev"]["properties"]
        return ConflictRecordItem(
            id=conflict_id,
            conflict_kind="relationship",
            equipment_id=ev.get("target_id", ""),
            property_name="relationship_evidence",
            previous_value="Existing link",
            new_value=ev.get("extracted_text", ""),
            new_source=ev.get("source_document", ""),
            new_version=int(ev.get("document_version") or 1),
            verification_status=target_status,
            conflict_status=f"resolved_{resolution}",
            reviewer_id=reviewer_id,
            reviewed_at=now,
        )
    return None


def compute_knowledge_health(
    *,
    workspace_id: str,
    client: RelateClient = relate_client,
    batch_mgr: PersistentBatchManager = batch_manager,
) -> KnowledgeHealthResponse:
    """Compute live database-derived Knowledge Gaps and transparent Integrity Metrics (zero fake scores)."""
    now = _now_iso()
    if not client.store_exists():
        empty_counts = {
            "total_entities": 0,
            "total_relationships": 0,
            "verified_relationships": 0,
            "relationships_with_evidence": 0,
            "relationships_missing_evidence": 0,
            "unverified_relationships": 0,
            "equipment_without_specifications": 0,
            "duplicate_equipment_tags": 0,
            "ambiguous_entity_matches": 0,
            "missing_maintenance_records": 0,
            "incomplete_document_extractions": 0,
            "missing_required_properties": 0,
            "orphaned_nodes": 0,
            "missing_source_documents": 0,
            "unresolved_review_items": 0,
            "unresolved_conflicts": 0,
        }
        return KnowledgeHealthResponse(
            workspace_id=workspace_id,
            computed_at=now,
            counts=empty_counts,
            integrity_metrics=[],
            affected_by_metric={},
        )

    equipment_list = list_equipment(client, workspace_id=workspace_id)
    documents = list_documents(client, workspace_id=workspace_id)
    doc_filenames = {d.filename for d in documents}
    ev_claims = list_evidence_claims(workspace_id=workspace_id, client=client)
    conflicts = list_workspace_conflicts(workspace_id=workspace_id, client=client)

    ev_node_targets: Set[str] = {
        ev.target_id for ev in ev_claims if ev.target_type == "node" and ev.verification_status != "rejected"
    }
    ev_rel_targets: Set[str] = {
        ev.target_id for ev in ev_claims if ev.target_type == "relationship" and ev.verification_status != "rejected"
    }

    rel_rows = client.execute_read(
        """
        MATCH (a:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]->(b:Equipment {workspace_id: $ws})
        WHERE coalesce(a.archived, false) = false AND coalesce(b.archived, false) = false
              AND coalesce(r.archived, false) = false
        RETURN a.id AS src, b.id AS dst, type(r) AS rel_type, properties(r) AS props
        """,
        {"ws": workspace_id},
    )

    maint_rows = client.execute_read(
        """
        MATCH (m:MaintenanceRecord {workspace_id: $ws})
        WHERE coalesce(m.archived, false) = false
        RETURN DISTINCT m.equipment_id AS eq_id
        """,
        {"ws": workspace_id},
    )
    eq_with_maint = {r["eq_id"] for r in maint_rows if r.get("eq_id")}

    # Build normalized tag groups for duplicate tag detection
    norm_groups: Dict[str, List[str]] = defaultdict(list)
    for eq in equipment_list:
        norm_groups[normalize_tag(eq.id)].append(eq.id)

    connected_eq_ids: Set[str] = set()
    rel_with_ev_items: List[KnowledgeGapItem] = []
    rel_missing_ev_items: List[KnowledgeGapItem] = []
    unverified_rel_items: List[KnowledgeGapItem] = []
    verified_rel_count = 0

    for row in rel_rows:
        src, dst, rtype = row["src"], row["dst"], row["rel_type"]
        connected_eq_ids.add(src)
        connected_eq_ids.add(dst)
        rprops = row.get("props") or {}
        edge_key = rprops.get("edge_key") or f"{src}->{rtype}->{dst}->{rprops.get('line_tag') or ''}"
        has_inline_ev = bool((rprops.get("evidence") or "").strip()) and bool((rprops.get("source_document") or "").strip())
        has_ev_node = edge_key in ev_rel_targets
        is_verified = bool(rprops.get("verified", True)) and str(rprops.get("confidence") or "verified") != "uncertain"

        if is_verified:
            verified_rel_count += 1
        else:
            unverified_rel_items.append(
                KnowledgeGapItem(
                    id=edge_key,
                    category="unverified_relationships",
                    item_type="relationship",
                    title=f"{src} -[{rtype}]-> {dst}",
                    detail=f"Confidence={rprops.get('confidence', 'uncertain')}, verified={rprops.get('verified')}",
                    source_document=rprops.get("source_document") or None,
                    severity="High",
                )
            )

        if has_ev_node or has_inline_ev:
            rel_with_ev_items.append(
                KnowledgeGapItem(
                    id=edge_key,
                    category="relationships_with_evidence",
                    item_type="relationship",
                    title=f"{src} -[{rtype}]-> {dst}",
                    detail=rprops.get("evidence") or "Backed by (:Evidence) record",
                    source_document=rprops.get("source_document") or None,
                    severity="Low",
                )
            )
        else:
            rel_missing_ev_items.append(
                KnowledgeGapItem(
                    id=edge_key,
                    category="relationships_missing_evidence",
                    item_type="relationship",
                    title=f"{src} -[{rtype}]-> {dst}",
                    detail="Relationship lacks explicit source document and extracted text evidence.",
                    source_document=rprops.get("source_document") or None,
                    severity="High",
                )
            )

    no_spec_items: List[KnowledgeGapItem] = []
    dup_tag_items: List[KnowledgeGapItem] = []
    missing_maint_items: List[KnowledgeGapItem] = []
    missing_props_items: List[KnowledgeGapItem] = []
    orphan_items: List[KnowledgeGapItem] = []
    missing_src_doc_items: List[KnowledgeGapItem] = []
    entities_with_ev_count = 0

    for eq in equipment_list:
        has_ev = (eq.id in ev_node_targets) or bool((eq.source_document or "").strip() and (eq.source_document in doc_filenames))
        if has_ev:
            entities_with_ev_count += 1

        if not eq.specifications:
            no_spec_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="equipment_without_specifications",
                    item_type="equipment",
                    title=f"{eq.id} ({eq.name})",
                    detail="No engineering specifications (capacity, pressure, material, etc.) attached.",
                    source_document=eq.source_document,
                    severity="Medium",
                )
            )
        if len(norm_groups.get(normalize_tag(eq.id), [])) > 1:
            dup_tag_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="duplicate_equipment_tags",
                    item_type="equipment",
                    title=f"{eq.id} (alias of {', '.join(norm_groups[normalize_tag(eq.id)])})",
                    detail="Normalized tag collides with another equipment node in workspace.",
                    source_document=eq.source_document,
                    severity="High",
                )
            )
        if eq.id not in eq_with_maint:
            missing_maint_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="missing_maintenance_records",
                    item_type="equipment",
                    title=f"{eq.id} ({eq.name})",
                    detail="No maintenance or inspection log linked to this equipment.",
                    source_document=eq.source_document,
                    severity="Low",
                )
            )
        missing_fields = [
            fname for fname, fval in (
                ("name", eq.name),
                ("equipment_type", eq.equipment_type),
                ("status", eq.status),
                ("location", eq.location),
            )
            if not str(fval or "").strip()
        ]
        if missing_fields:
            missing_props_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="missing_required_properties",
                    item_type="equipment",
                    title=f"{eq.id} ({eq.name or 'Unnamed'})",
                    detail=f"Missing required properties: {', '.join(missing_fields)}",
                    source_document=eq.source_document,
                    severity="Medium",
                )
            )
        if eq.id not in connected_eq_ids:
            orphan_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="orphaned_nodes",
                    item_type="equipment",
                    title=f"{eq.id} ({eq.name})",
                    detail="Equipment has 0 verified upstream or downstream process connections.",
                    source_document=eq.source_document,
                    severity="High",
                )
            )
        if eq.source_document and eq.source_document not in doc_filenames:
            missing_src_doc_items.append(
                KnowledgeGapItem(
                    id=eq.id,
                    category="missing_source_documents",
                    item_type="document",
                    title=f"{eq.id} -> missing '{eq.source_document}'",
                    detail=f"Referenced source document '{eq.source_document}' has no ingested :Document node.",
                    source_document=eq.source_document,
                    severity="High",
                )
            )

    ambiguous_items: List[KnowledgeGapItem] = []
    incomplete_doc_items: List[KnowledgeGapItem] = []
    unresolved_review_items: List[KnowledgeGapItem] = []

    for d in documents:
        if d.processing_status in {"pending_review", "needs_attention"}:
            unresolved_review_items.append(
                KnowledgeGapItem(
                    id=d.id,
                    category="unresolved_review_items",
                    item_type="review",
                    title=d.filename,
                    detail=f"Document draft status is '{d.processing_status}' awaiting engineer confirmation.",
                    source_document=d.filename,
                    severity="Medium",
                )
            )
        if d.warnings or len((d.extracted_text or "").strip()) < 25:
            incomplete_doc_items.append(
                KnowledgeGapItem(
                    id=d.id,
                    category="incomplete_document_extractions",
                    item_type="document",
                    title=d.filename,
                    detail="; ".join(d.warnings[:2]) if d.warnings else "Minimal extracted text.",
                    source_document=d.filename,
                    severity="Medium",
                )
            )
        if d.draft_preview:
            for cand in d.draft_preview.resolution_candidates:
                if cand.status == "ambiguous" and not cand.approved_merge:
                    ambiguous_items.append(
                        KnowledgeGapItem(
                            id=f"{d.id}:{cand.extracted_id}",
                            category="ambiguous_entity_matches",
                            item_type="equipment",
                            title=f"{cand.extracted_id} ~ {cand.matched_equipment_id}",
                            detail=cand.reason,
                            source_document=d.filename,
                            severity="Medium",
                        )
                    )

    for b in batch_mgr.list_batches(workspace_id=workspace_id):
        detail = batch_mgr.get_batch_detail(batch_id=b.batch_id, workspace_id=workspace_id)
        if not detail:
            continue
        for bdoc in detail.documents:
            if bdoc.status in {"Needs Attention", "Ready for Approval", "Failed"}:
                unresolved_review_items.append(
                    KnowledgeGapItem(
                        id=bdoc.doc_record_id,
                        category="unresolved_review_items",
                        item_type="review",
                        title=f"{bdoc.filename} ({bdoc.status})",
                        detail=bdoc.error_message or f"Batch {b.batch_id} item awaits action.",
                        source_document=bdoc.filename,
                        severity="High" if bdoc.status == "Failed" else "Medium",
                    )
                )

    unresolved_conflict_items = [
        KnowledgeGapItem(
            id=c.id,
            category="unresolved_conflicts",
            item_type="conflict",
            title=f"{c.equipment_id}.{c.property_name}: {c.previous_value} vs {c.new_value}",
            detail=f"From '{c.new_source}' (v{c.new_version}) vs '{c.previous_source}' (v{c.previous_version})",
            source_document=c.new_source or c.previous_source,
            severity="High",
        )
        for c in conflicts
        if c.conflict_status == "unresolved"
    ]

    total_entities = len(equipment_list)
    total_relationships = len(rel_rows)
    counts = {
        "total_entities": total_entities,
        "total_relationships": total_relationships,
        "verified_relationships": verified_rel_count,
        "relationships_with_evidence": len(rel_with_ev_items),
        "relationships_missing_evidence": len(rel_missing_ev_items),
        "unverified_relationships": len(unverified_rel_items),
        "equipment_without_specifications": len(no_spec_items),
        "duplicate_equipment_tags": len(dup_tag_items),
        "ambiguous_entity_matches": len(ambiguous_items),
        "missing_maintenance_records": len(missing_maint_items),
        "incomplete_document_extractions": len(incomplete_doc_items),
        "missing_required_properties": len(missing_props_items),
        "orphaned_nodes": len(orphan_items),
        "missing_source_documents": len(missing_src_doc_items),
        "unresolved_review_items": len(unresolved_review_items),
        "unresolved_conflicts": len(unresolved_conflict_items),
    }

    # 6 Transparent, Formula-Defined Integrity Metrics (no fake single trust score)
    ev_num = entities_with_ev_count + len(rel_with_ev_items)
    ev_den = total_entities + total_relationships
    res_bad = len({x.id for x in dup_tag_items}) + len(ambiguous_items)
    res_num = max(0, total_entities - res_bad)
    spec_num = max(0, total_entities - len(no_spec_items))
    conflict_den = max(1, len(conflicts) + spec_num) if (conflicts or total_entities) else 0
    clean_docs = max(0, len(documents) - len(incomplete_doc_items))

    integrity_metrics = [
        IntegrityMetricItem(
            key="evidence_coverage",
            label="Evidence Coverage",
            value_pct=_safe_pct(ev_num, ev_den),
            numerator=ev_num,
            denominator=ev_den,
            formula="(Entities with Evidence + Relationships with Evidence) / (Total Entities + Total Relationships)",
            definition="Share of equipment nodes and process connections traceable to an ingested source document.",
        ),
        IntegrityMetricItem(
            key="verification_coverage",
            label="Verification Coverage",
            value_pct=_safe_pct(verified_rel_count, total_relationships),
            numerator=verified_rel_count,
            denominator=total_relationships,
            formula="Verified Relationships / Total Process Relationships",
            definition="Share of process connections explicitly verified rather than left uncertain or unconfirmed.",
        ),
        IntegrityMetricItem(
            key="entity_resolution_quality",
            label="Entity Resolution Quality",
            value_pct=_safe_pct(res_num, total_entities),
            numerator=res_num,
            denominator=total_entities,
            formula="(Total Entities - Duplicate/Ambiguous Entities) / Total Entities",
            definition="Share of equipment nodes free of normalized tag collisions or unconfirmed cross-document merges.",
        ),
        IntegrityMetricItem(
            key="specification_completeness",
            label="Specification Completeness",
            value_pct=_safe_pct(spec_num, total_entities),
            numerator=spec_num,
            denominator=total_entities,
            formula="Equipment with Specifications / Total Equipment",
            definition="Share of equipment nodes containing extracted or seeded engineering specification parameters.",
        ),
        IntegrityMetricItem(
            key="unresolved_conflict_rate",
            label="Unresolved Conflict Rate",
            value_pct=_safe_pct(len(unresolved_conflict_items), conflict_den),
            numerator=len(unresolved_conflict_items),
            denominator=conflict_den,
            formula="Unresolved Conflicts / (Total Conflicts + Verified Spec Entities)",
            definition="Share of contradictory specifications or edge claims awaiting reviewer resolution (lower is better).",
        ),
        IntegrityMetricItem(
            key="document_extraction_quality",
            label="Document Extraction Quality",
            value_pct=_safe_pct(clean_docs, len(documents)),
            numerator=clean_docs,
            denominator=len(documents),
            formula="(Total Documents - Incomplete/Warning Documents) / Total Documents",
            definition="Share of ingested workspace documents parsed cleanly without warnings or sparse-text failures.",
        ),
    ]

    affected_by_metric = {
        "relationships_with_evidence": rel_with_ev_items,
        "relationships_missing_evidence": rel_missing_ev_items,
        "unverified_relationships": unverified_rel_items,
        "equipment_without_specifications": no_spec_items,
        "duplicate_equipment_tags": dup_tag_items,
        "ambiguous_entity_matches": ambiguous_items,
        "missing_maintenance_records": missing_maint_items,
        "incomplete_document_extractions": incomplete_doc_items,
        "missing_required_properties": missing_props_items,
        "orphaned_nodes": orphan_items,
        "missing_source_documents": missing_src_doc_items,
        "unresolved_review_items": unresolved_review_items,
        "unresolved_conflicts": unresolved_conflict_items,
        "evidence_coverage": rel_missing_ev_items + missing_src_doc_items,
        "verification_coverage": unverified_rel_items,
        "entity_resolution_quality": dup_tag_items + ambiguous_items,
        "specification_completeness": no_spec_items,
        "unresolved_conflict_rate": unresolved_conflict_items,
        "document_extraction_quality": incomplete_doc_items,
    }

    return KnowledgeHealthResponse(
        workspace_id=workspace_id,
        computed_at=now,
        counts=counts,
        integrity_metrics=integrity_metrics,
        affected_by_metric=affected_by_metric,
    )
