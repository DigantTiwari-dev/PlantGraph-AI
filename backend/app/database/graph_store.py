from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    DocumentItem,
    EquipmentSummary,
    GraphEdgeDTO,
    GraphNodeDTO,
    GraphPayload,
    MaintenanceRecordItem,
    RelationshipEdgeItem,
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
}

ALLOWED_REL_TYPES = {
    "FEEDS",
    "DISCHARGES_TO",
    "CONNECTED_TO",
    "HAS_EQUIPMENT",
    "DOCUMENTED_IN",
    "HAS_MAINTENANCE_RECORD",
    "REPORTED_IN",
    "HAS_PIPELINE",
}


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


def upsert_plant_statement(plant_id: str, plant_name: str, description: str = "") -> Tuple[str, Dict[str, Any]]:
    query = """
    MERGE (p:Plant {id: $id})
    SET p.name = $name,
        p.description = $description
    """
    return query, {"id": plant_id, "name": plant_name, "description": description}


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
) -> List[Tuple[str, Dict[str, Any]]]:
    label = sanitize_equipment_label(equipment_type)
    label_clause = f":Equipment:{label}" if label != "Equipment" else ":Equipment"
    specs_json = json.dumps(specifications or {}, ensure_ascii=False)

    upsert_eq = f"""
    MERGE (e:Equipment {{id: $id}})
    SET e{label_clause},
        e.name = $name,
        e.equipment_type = $equipment_type,
        e.description = $description,
        e.status = $status,
        e.location = $location,
        e.specifications = $specifications,
        e.source_document = $source_document
    """
    params = {
        "id": eq_id,
        "name": name,
        "equipment_type": equipment_type or label,
        "description": description or f"{name} ({equipment_type})",
        "status": status or "Operational",
        "location": location or "",
        "specifications": specs_json,
        "source_document": source_document or "",
    }
    link_plant = """
    MATCH (p:Plant {id: $plant_id}), (e:Equipment {id: $eq_id})
    MERGE (p)-[:HAS_EQUIPMENT]->(e)
    """
    return [(upsert_eq, params), (link_plant, {"plant_id": plant_id, "eq_id": eq_id})]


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
) -> List[Tuple[str, Dict[str, Any]]]:
    safe_rel = sanitize_rel_type(rel_type)
    edge_key = f"{source_id}->{safe_rel}->{target_id}->{line_tag or ''}"
    stmts: List[Tuple[str, Dict[str, Any]]] = []

    rel_query = f"""
    MATCH (src:Equipment {{id: $source_id}}), (dst:Equipment {{id: $target_id}})
    MERGE (src)-[r:{safe_rel} {{edge_key: $edge_key}}]->(dst)
    SET r.line_tag = $line_tag,
        r.evidence = $evidence,
        r.source_document = $source_document,
        r.confidence = $confidence,
        r.verified = $verified
    """
    stmts.append(
        (
            rel_query,
            {
                "source_id": source_id,
                "target_id": target_id,
                "edge_key": edge_key,
                "line_tag": line_tag or "",
                "evidence": evidence or "",
                "source_document": source_document or "",
                "confidence": confidence or "verified",
                "verified": bool(verified),
            },
        )
    )

    if line_tag:
        pipeline_query = """
        MERGE (pl:Pipeline {id: $line_id})
        SET pl.name = $name,
            pl.equipment_type = 'Pipeline',
            pl.status = 'Operational',
            pl.source_id = $source_id,
            pl.target_id = $target_id,
            pl.description = $description,
            pl.source_document = $source_document
        WITH pl
        MATCH (p:Plant {id: $plant_id})
        MERGE (p)-[:HAS_PIPELINE]->(pl)
        """
        stmts.append(
            (
                pipeline_query,
                {
                    "line_id": line_tag,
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
) -> List[Tuple[str, Dict[str, Any]]]:
    description = issue
    if recommended_action:
        description = f"{issue}. Recommended action: {recommended_action}"

    upsert_mr = """
    MERGE (m:MaintenanceRecord {id: $id})
    SET m.equipment_id = $equipment_id,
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
    MATCH (e:Equipment {id: $equipment_id}), (m:MaintenanceRecord {id: $record_id})
    MERGE (e)-[:HAS_MAINTENANCE_RECORD]->(m)
    """
    return [
        (
            upsert_mr,
            {
                "id": record_id,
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
        (link_eq, {"equipment_id": equipment_id, "record_id": record_id}),
    ]


def upsert_document_statements(
    *,
    doc_id: str,
    filename: str,
    document_type: str,
    extracted_text: str,
    source_path: str,
    mentioned_equipment_ids: Optional[List[str]] = None,
    ingested_at: Optional[str] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    timestamp = ingested_at or datetime.now(timezone.utc).isoformat()
    stmts: List[Tuple[str, Dict[str, Any]]] = [
        (
            """
            MERGE (d:Document {id: $id})
            SET d.filename = $filename,
                d.document_type = $document_type,
                d.extracted_text = $extracted_text,
                d.source_path = $source_path,
                d.ingested_at = $ingested_at
            """,
            {
                "id": doc_id,
                "filename": filename,
                "document_type": document_type,
                "extracted_text": extracted_text,
                "source_path": source_path,
                "ingested_at": timestamp,
            },
        )
    ]

    for eq_id in sorted(set(mentioned_equipment_ids or [])):
        stmts.append(
            (
                """
                MATCH (e:Equipment {id: $eq_id}), (d:Document {id: $doc_id})
                MERGE (e)-[:DOCUMENTED_IN]->(d)
                """,
                {"eq_id": eq_id, "doc_id": doc_id},
            )
        )

    stmts.append(
        (
            """
            MATCH (m:MaintenanceRecord {source_document: $filename}), (d:Document {id: $doc_id})
            MERGE (m)-[:REPORTED_IN]->(d)
            """,
            {"filename": filename, "doc_id": doc_id},
        )
    )
    stmts.append(
        (
            """
            MATCH (e:Equipment {source_document: $filename}), (d:Document {id: $doc_id})
            MERGE (e)-[:DOCUMENTED_IN]->(d)
            """,
            {"filename": filename, "doc_id": doc_id},
        )
    )
    return stmts


def _severity_rank(severity: Optional[str]) -> int:
    mapping = {"High": 3, "Critical": 4, "Medium": 2, "Low": 1}
    return mapping.get((severity or "").capitalize(), 0)


def list_equipment(client: RelateClient = relate_client, equipment_type: Optional[str] = None) -> List[EquipmentSummary]:
    if equipment_type:
        query = """
        MATCH (e:Equipment)
        WHERE toLower(e.equipment_type) = toLower($eq_type)
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        RETURN e, collect(m) AS records
        ORDER BY e.id
        """
        rows = client.execute_read(query, {"eq_type": equipment_type})
    else:
        query = """
        MATCH (e:Equipment)
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        RETURN e, collect(m) AS records
        ORDER BY e.id
        """
        rows = client.execute_read(query)

    items: List[EquipmentSummary] = []
    for row in rows:
        props = row["e"]["properties"]
        records = [r["properties"] for r in (row.get("records") or []) if isinstance(r, dict) and r.get("properties")]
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
                open_maintenance_count=len(open_records),
                highest_severity=highest_sev,
            )
        )
    return items


def get_equipment_detail(equipment_id: str, client: RelateClient = relate_client) -> Optional[Dict[str, Any]]:
    rows = client.execute_read(
        """
        MATCH (e:Equipment {id: $id})
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        OPTIONAL MATCH (e)-[:DOCUMENTED_IN]->(d:Document)
        RETURN e, collect(DISTINCT m) AS maintenance, collect(DISTINCT d) AS documents
        """,
        {"id": equipment_id},
    )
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
        DocumentItem(
            id=d["properties"].get("id", ""),
            filename=d["properties"].get("filename", ""),
            document_type=d["properties"].get("document_type", ""),
            source_path=d["properties"].get("source_path", ""),
            extracted_text=d["properties"].get("extracted_text", ""),
            ingested_at=d["properties"].get("ingested_at"),
        )
        for d in (row.get("documents") or [])
        if isinstance(d, dict) and d.get("properties")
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
        open_maintenance_count=len(open_records),
        highest_severity=highest_sev,
    )
    return {
        "equipment": equipment,
        "maintenance_records": maintenance_list,
        "documents": doc_list,
    }


def get_equipment_connections(
    equipment_id: str,
    depth: int = 2,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    safe_depth = max(1, min(depth, 5))
    query = f"""
    MATCH (start:Equipment {{id: $id}})
    OPTIONAL MATCH p = (start)-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO*1..{safe_depth}]-(other:Equipment)
    RETURN start, other, relationships(p) AS rels
    """
    rows = client.execute_read(query, {"id": equipment_id})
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
            # Resolve source/target ids via edge_key or separate query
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
                        confidence=rprops.get("confidence", "verified"),
                        verified=bool(rprops.get("verified", True)),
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
) -> List[MaintenanceRecordItem]:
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


def get_maintenance_record(record_id: str, client: RelateClient = relate_client) -> Optional[MaintenanceRecordItem]:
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


def list_documents(client: RelateClient = relate_client) -> List[DocumentItem]:
    rows = client.execute_read(
        """
        MATCH (d:Document)
        OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
        RETURN d, collect(DISTINCT e.id) AS eq_ids
        ORDER BY d.ingested_at DESC, d.filename ASC
        """
    )
    docs: List[DocumentItem] = []
    for row in rows:
        props = row["d"]["properties"]
        eq_ids = sorted([x for x in (row.get("eq_ids") or []) if x])
        docs.append(
            DocumentItem(
                id=props.get("id", ""),
                filename=props.get("filename", ""),
                document_type=props.get("document_type", "text"),
                source_path=props.get("source_path", ""),
                extracted_text=props.get("extracted_text", ""),
                ingested_at=props.get("ingested_at"),
                mentioned_equipment=eq_ids,
            )
        )
    return docs


def get_document(document_id: str, client: RelateClient = relate_client) -> Optional[DocumentItem]:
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
    props = rows[0]["d"]["properties"]
    eq_ids = sorted([x for x in (rows[0].get("eq_ids") or []) if x])
    return DocumentItem(
        id=props.get("id", ""),
        filename=props.get("filename", ""),
        document_type=props.get("document_type", "text"),
        source_path=props.get("source_path", ""),
        extracted_text=props.get("extracted_text", ""),
        ingested_at=props.get("ingested_at"),
        mentioned_equipment=eq_ids,
    )


def get_full_graph(
    client: RelateClient = relate_client,
    include_documents: bool = True,
    include_maintenance: bool = True,
    include_pipelines: bool = False,
) -> GraphPayload:
    """Retrieve the live knowledge graph from Relate for visualization."""
    eq_rows = client.execute_read(
        """
        MATCH (e:Equipment)
        OPTIONAL MATCH (e)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        RETURN e, labels(e) AS lbls, collect(m) AS records
        ORDER BY e.id
        """
    )

    nodes: Dict[str, GraphNodeDTO] = {}
    edges: Dict[str, GraphEdgeDTO] = {}

    for row in eq_rows:
        props = dict(row["e"]["properties"])
        nid = props.get("id", "")
        if not nid:
            continue
        props["specifications"] = _parse_specs(props.get("specifications"))
        records = [r["properties"] for r in (row.get("records") or []) if isinstance(r, dict) and r.get("properties")]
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
        """
        MATCH (a:Equipment)-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO]->(b:Equipment)
        RETURN a.id AS src, b.id AS dst, type(r) AS rtype, properties(r) AS rprops
        """
    )
    for row in rel_rows:
        rprops = dict(row.get("rprops") or {})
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
            """
            MATCH (e:Equipment)-[r:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
            RETURN e.id AS eq_id, m, labels(m) AS lbls
            ORDER BY m.id
            """
        )
        for row in mr_rows:
            mprops = dict(row["m"]["properties"])
            mid = mprops.get("id", "")
            if not mid:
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

    if include_documents:
        doc_rows = client.execute_read(
            """
            MATCH (d:Document)
            OPTIONAL MATCH (e:Equipment)-[r:DOCUMENTED_IN]->(d)
            RETURN d, labels(d) AS lbls, collect(e.id) AS eq_ids
            """
        )
        for row in doc_rows:
            dprops = dict(row["d"]["properties"])
            did = dprops.get("id", "")
            if not did:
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
            """
            MATCH (pl:Pipeline)
            RETURN pl, labels(pl) AS lbls
            """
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

    return GraphPayload(
        nodes=list(nodes.values()),
        edges=list(edges.values()),
        metadata={
            "node_count": len(nodes),
            "edge_count": len(edges),
            "database": str(client.db_path),
        },
    )


def find_shortest_path(
    source_id: str,
    target_id: str,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    query = """
    MATCH p = shortestPath((a:Equipment {id: $source})-[*..8]-(b:Equipment {id: $target}))
    RETURN [n IN nodes(p) | n.id] AS node_ids,
           [r IN relationships(p) | {type: type(r), properties: properties(r)}] AS rels
    """
    rows = client.execute_read(query, {"source": source_id, "target": target_id})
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
