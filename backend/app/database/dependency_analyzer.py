from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from app.agent.checkpointing import PersistentSQLiteSaver, get_checkpointer
from app.agent.memory import list_memories
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    DeletionImpactReport,
    DependencyBreakdown,
    RecordSummaryItem,
)


def _fetch_target_records(
    *,
    all_records: List[RecordSummaryItem],
    category: str,
    target_ids: List[str],
    scope: str,
) -> List[RecordSummaryItem]:
    if scope == "workspace" or category == "all":
        if target_ids:
            tset = set(target_ids)
            return [r for r in all_records if r.id in tset]
        return list(all_records)
    cat_records = [r for r in all_records if r.category == category]
    if scope == "category" and not target_ids:
        return cat_records
    tset = set(target_ids)
    return [r for r in cat_records if r.id in tset]


def analyze_deletion_impact(
    *,
    workspace_id: str,
    user_id: str,
    category: str,
    target_ids: List[str],
    scope: str = "specific",
    action_type: str = "delete",
    all_records: List[RecordSummaryItem],
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
) -> DeletionImpactReport:
    """Calculate true direct & indirect dependencies in Relate + SQLite before destructive action."""
    selected = _fetch_target_records(
        all_records=all_records,
        category=category,
        target_ids=target_ids,
        scope=scope,
    )
    sel_ids = [r.id for r in selected]
    breakdown = DependencyBreakdown()
    direct_deps: List[Dict[str, Any]] = []
    indirect_deps: List[Dict[str, Any]] = []
    invalidated_rels: Set[str] = set()
    preserved: List[str] = []
    warnings: List[str] = []

    if not selected:
        return DeletionImpactReport(
            workspace_id=workspace_id,
            category=category,
            scope=scope,
            action_type=action_type,
            selected_records=[],
            total_selected=0,
            total_affected_dependencies=0,
            restorable=(action_type == "archive"),
            summary_text="No matching records were found in your current workspace.",
        )

    if client.store_exists():
        if category == "equipment" or (scope == "workspace" and any(r.category == "equipment" for r in selected)):
            eq_ids = [r.id for r in selected if r.category == "equipment"]
            if eq_ids:
                rel_rows = client.execute_read(
                    """
                    MATCH (e:Equipment {workspace_id: $ws})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN|MEASURED_BY|CONTROLLED_BY]-(other:Equipment {workspace_id: $ws})
                    WHERE e.id IN $eq_ids AND coalesce(r.archived, false) = false
                    RETURN DISTINCT other.id AS other_id, other.name AS other_name, other.equipment_type AS other_type,
                                    type(r) AS rel_type, coalesce(r.edge_key, e.id + '->' + type(r) + '->' + other.id) AS edge_key
                    """,
                    {"ws": workspace_id, "eq_ids": eq_ids},
                )
                seen_conn: Set[str] = set()
                for row in rel_rows:
                    ek = row.get("edge_key") or ""
                    if ek:
                        invalidated_rels.add(ek)
                    oid = row.get("other_id")
                    if oid and oid not in eq_ids and oid not in seen_conn:
                        seen_conn.add(oid)
                        direct_deps.append(
                            {
                                "id": oid,
                                "category": "equipment",
                                "relation": row.get("rel_type"),
                                "label": f"{oid} ({row.get('other_name') or row.get('other_type')})",
                            }
                        )
                breakdown.connected_equipment = len(seen_conn)
                breakdown.relationships = len(invalidated_rels)

                # 2-3 hop indirect connected equipment
                ind_rows = client.execute_read(
                    """
                    MATCH (e:Equipment {workspace_id: $ws})-[:FEEDS|DISCHARGES_TO|CONNECTED_TO*2..3]-(other:Equipment {workspace_id: $ws})
                    WHERE e.id IN $eq_ids AND NOT other.id IN $eq_ids
                    RETURN DISTINCT other.id AS other_id, other.name AS other_name, other.equipment_type AS other_type
                    """,
                    {"ws": workspace_id, "eq_ids": eq_ids},
                )
                for row in ind_rows:
                    oid = row.get("other_id")
                    if oid and oid not in seen_conn:
                        indirect_deps.append(
                            {
                                "id": oid,
                                "category": "equipment",
                                "relation": "MULTI_HOP",
                                "label": f"{oid} ({row.get('other_name') or row.get('other_type')})",
                            }
                        )

                # Pipelines
                pl_rows = client.execute_read(
                    """
                    MATCH (p:Pipeline {workspace_id: $ws})
                    WHERE (p.source_id IN $eq_ids OR p.target_id IN $eq_ids) AND coalesce(p.archived, false) = false
                    RETURN p.id AS id, p.name AS name
                    """,
                    {"ws": workspace_id, "eq_ids": eq_ids},
                )
                breakdown.pipelines = len(pl_rows)
                for row in pl_rows:
                    direct_deps.append({"id": row["id"], "category": "pipeline", "relation": "PIPELINE_LINK", "label": row.get("name") or row["id"]})

                # Maintenance, Inspection, HAZOP, Safety, Specs, Documents
                for lbl, rel_name, attr_name in (
                    ("MaintenanceRecord", "HAS_MAINTENANCE_RECORD", "maintenance_records"),
                    ("InspectionRecord", "HAS_INSPECTION_RECORD", "inspection_records"),
                    ("HazopHazard", "HAS_HAZARD", "hazop_hazards"),
                    ("SafetySafeguard", "HAS_SAFEGUARD", "safety_safeguards"),
                    ("SafetyNote", "HAS_SAFETY_NOTE", "safety_notes"),
                    ("EngineeringSpecification", "HAS_SPECIFICATION", "specifications"),
                ):
                    dep_rows = client.execute_read(
                        f"""
                        MATCH (e:Equipment {{workspace_id: $ws}})-[:{rel_name}]->(n:{lbl})
                        WHERE e.id IN $eq_ids AND coalesce(n.archived, false) = false
                        RETURN DISTINCT n.id AS id
                        """,
                        {"ws": workspace_id, "eq_ids": eq_ids},
                    )
                    setattr(breakdown, attr_name, len(dep_rows))
                    for d in dep_rows:
                        direct_deps.append({"id": d["id"], "category": lbl, "relation": rel_name, "label": d["id"]})

                doc_rows = client.execute_read(
                    """
                    MATCH (e:Equipment {workspace_id: $ws})-[:DOCUMENTED_IN]->(d:Document {workspace_id: $ws})
                    WHERE e.id IN $eq_ids AND coalesce(d.archived, false) = false
                    RETURN DISTINCT d.id AS id, d.filename AS filename
                    """,
                    {"ws": workspace_id, "eq_ids": eq_ids},
                )
                breakdown.documents = len(doc_rows)
                for d in doc_rows:
                    direct_deps.append({"id": d["id"], "category": "document", "relation": "DOCUMENTED_IN", "label": d.get("filename") or d["id"]})

                # Agent memories referencing eq_ids
                mems = list_memories(workspace_id, user_id, client=client)
                ref_mems = [m for m in mems if set(m["equipment_ids"]) & set(eq_ids)]
                breakdown.agent_memories = len(ref_mems)
                for m in ref_mems:
                    direct_deps.append({"id": m["id"], "category": "agent_memory", "relation": "ABOUT_EQUIPMENT", "label": m["summary"][:80]})

                if doc_rows and category == "equipment":
                    preserved.append(
                        f"{len(doc_rows)} source document(s) ({', '.join(d.get('filename') or d['id'] for d in doc_rows[:4])}) will be preserved (provenance retained)."
                    )
                if seen_conn and category == "equipment":
                    preserved.append(
                        f"{len(seen_conn)} connected neighbor equipment item(s) remain intact (only links to deleted target are removed)."
                    )

        if category in ("document", "extraction_draft", "approved_extraction"):
            doc_ids = [r.id for r in selected]
            doc_names = [r.name for r in selected]
            eq_refs = client.execute_read(
                """
                MATCH (e:Equipment {workspace_id: $ws})-[:DOCUMENTED_IN]->(d:Document {workspace_id: $ws})
                WHERE d.id IN $doc_ids AND coalesce(e.archived, false) = false
                RETURN DISTINCT e.id AS id, e.name AS name
                """,
                {"ws": workspace_id, "doc_ids": doc_ids},
            )
            breakdown.connected_equipment = len(eq_refs)
            for er in eq_refs:
                direct_deps.append({"id": er["id"], "category": "equipment", "relation": "DOCUMENTED_IN", "label": f"{er['id']} ({er.get('name') or er['id']})"})
                invalidated_rels.add(f"{er['id']}->DOCUMENTED_IN")

            mr_refs = client.execute_read(
                """
                MATCH (m:MaintenanceRecord {workspace_id: $ws})
                WHERE m.source_document IN $doc_names AND coalesce(m.archived, false) = false
                RETURN DISTINCT m.id AS id
                """,
                {"ws": workspace_id, "doc_names": doc_names},
            )
            breakdown.maintenance_records = len(mr_refs)
            haz_refs = client.execute_read(
                """
                MATCH (h:HazopHazard {workspace_id: $ws})
                WHERE h.source_document IN $doc_names AND coalesce(h.archived, false) = false
                RETURN DISTINCT h.id AS id
                """,
                {"ws": workspace_id, "doc_names": doc_names},
            )
            breakdown.hazop_hazards = len(haz_refs)
            sp_refs = client.execute_read(
                """
                MATCH (s:EngineeringSpecification {workspace_id: $ws})
                WHERE s.source_document IN $doc_names AND coalesce(s.archived, false) = false
                RETURN DISTINCT s.id AS id
                """,
                {"ws": workspace_id, "doc_names": doc_names},
            )
            breakdown.specifications = len(sp_refs)

            mems = list_memories(workspace_id, user_id, client=client)
            ref_mems = [m for m in mems if set(m["document_names"]) & set(doc_names)]
            breakdown.agent_memories = len(ref_mems)

            if eq_refs:
                preserved.append(
                    f"{len(eq_refs)} extracted verified equipment node(s) ({', '.join(e['id'] for e in eq_refs[:5])}) will be preserved in Relate."
                )
            warnings.append(
                "Deleting source documents removes source file access and document evidence links for cited records."
            )

        if category == "relationship":
            breakdown.relationships = len(selected)
            for rel_rec in selected:
                invalidated_rels.add(rel_rec.id)
                src = rel_rec.details.get("source")
                dst = rel_rec.details.get("target")
                if src:
                    direct_deps.append({"id": src, "category": "equipment", "relation": "SOURCE", "label": src})
                if dst:
                    direct_deps.append({"id": dst, "category": "equipment", "relation": "TARGET", "label": dst})
            preserved.append("Both endpoint Equipment nodes and their source documents will be preserved.")

        if category in ("maintenance", "inspection", "hazop", "safety_note", "specification", "pipeline"):
            for rec in selected:
                eq_id = rec.details.get("equipment_id") or rec.details.get("source_id")
                if eq_id:
                    direct_deps.append({"id": eq_id, "category": "equipment", "relation": "PARENT_EQUIPMENT", "label": eq_id})
            preserved.append("Parent Equipment nodes and source documents remain intact.")

        if category == "agent_memory":
            breakdown.agent_memories = len(selected)
            preserved.append("Verified Industrial Knowledge Graph entities and uploaded documents are unaffected.")

        if category == "conversation_thread":
            saver = checkpointer or get_checkpointer()
            threads = saver.list_user_threads(workspace_id=workspace_id, user_id=user_id, include_archived=True)
            tset = set(sel_ids)
            cp_total = sum(t.get("checkpoint_count", 0) for t in threads if t["thread_id"] in tset)
            breakdown.conversation_threads = len(selected)
            if cp_total:
                direct_deps.append({"id": "checkpoints", "category": "langgraph_checkpoint", "relation": "STATE_SNAPSHOTS", "label": f"{cp_total} persisted LangGraph checkpoint(s)"})
            preserved.append("Long-term Relate AgentMemory records and Industrial Knowledge Graph data are preserved.")

    total_deps = (
        breakdown.connected_equipment
        + breakdown.pipelines
        + breakdown.relationships
        + breakdown.maintenance_records
        + breakdown.inspection_records
        + breakdown.hazop_hazards
        + breakdown.safety_safeguards
        + breakdown.safety_notes
        + breakdown.specifications
        + breakdown.agent_memories
        + (len(direct_deps) if category == "conversation_thread" else 0)
    )
    if category == "equipment" and breakdown.documents:
        # Documents are preserved rather than deleted, so count total references transparently
        pass

    restorable = action_type in ("archive", "restore")
    if action_type == "delete":
        warnings.append(
            "Permanent deletion cannot be automatically undone once executed. Use Archive instead if you may need to restore later."
        )

    scope_label = (
        f"all {len(selected)} record(s) across your workspace"
        if scope == "workspace" or category == "all"
        else f"{len(selected)} {category.replace('_', ' ')} record(s)"
    )
    summary_text = (
        f"{action_type.capitalize()} scope targets **{scope_label}** "
        f"({', '.join(sel_ids[:5])}{'...' if len(sel_ids) > 5 else ''}). "
        f"Detected **{len(direct_deps)} direct** and **{len(indirect_deps)} indirect** graph/record references, "
        f"plus **{len(invalidated_rels)}** relationship link(s) impacted."
    )

    return DeletionImpactReport(
        workspace_id=workspace_id,
        category=category,
        scope=scope,
        action_type=action_type,
        selected_records=selected,
        total_selected=len(selected),
        total_affected_dependencies=total_deps,
        direct_dependencies=direct_deps,
        indirect_dependencies=indirect_deps,
        breakdown=breakdown,
        invalidated_relationships=sorted(invalidated_rels),
        preserved_records=preserved,
        warnings=warnings,
        restorable=restorable,
        summary_text=summary_text,
    )
