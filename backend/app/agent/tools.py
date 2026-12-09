from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.database.relate_client import ReadOnlyViolationError, RelateClient, relate_client

FORBIDDEN_LABELS_RE = re.compile(r":\s*(?:User|Workspace|RevokedToken)\b", re.IGNORECASE)


def equipment_lookup(
    query: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Find equipment nodes in Relate by exact ID or partial name/type match."""
    if not client.db_path.exists():
        return {"tool": "equipment_lookup", "cypher": "", "params": {}, "results": []}

    ws_clause = "e.workspace_id = $workspace_id AND " if workspace_id else ""
    cypher = f"""
    MATCH (e:Equipment)
    WHERE {ws_clause}(
       toLower(e.id) = toLower($q)
       OR toLower(e.name) CONTAINS toLower($q)
       OR toLower(e.equipment_type) CONTAINS toLower($q)
       OR toLower(e.id) CONTAINS toLower($q)
    )
    RETURN e.id AS id, e.name AS name, e.equipment_type AS equipment_type,
           e.location AS location, e.status AS status,
           e.specifications AS specifications, e.source_document AS source_document
    ORDER BY e.id
    """
    params: Dict[str, Any] = {"q": query.strip()}
    if workspace_id:
        params["workspace_id"] = workspace_id
    rows = client.execute_read(cypher, params)
    return {
        "tool": "equipment_lookup",
        "cypher": cypher.strip(),
        "params": params,
        "results": rows,
    }


def relate_graph_query(
    cypher: str,
    params: Optional[Dict[str, Any]] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute a validated, strictly read-only, workspace-scoped Cypher query against Relate."""
    if not client.db_path.exists():
        return {"tool": "relate_graph_query", "cypher": cypher.strip(), "results": [], "graph": {"nodes": [], "relationships": []}}

    if FORBIDDEN_LABELS_RE.search(cypher):
        return {
            "tool": "relate_graph_query",
            "cypher": cypher.strip(),
            "error": "Access to authentication or system user nodes is forbidden.",
            "results": [],
            "graph": {"nodes": [], "relationships": []},
        }

    bound_params = dict(params or {})
    if workspace_id:
        if "$workspace_id" not in cypher:
            return {
                "tool": "relate_graph_query",
                "cypher": cypher.strip(),
                "error": "Workspace-scoped queries must filter by $workspace_id.",
                "results": [],
                "graph": {"nodes": [], "relationships": []},
            }
        bound_params["workspace_id"] = workspace_id

    try:
        rows, graph = client.execute_read_with_graph(cypher, bound_params)
    except ReadOnlyViolationError as exc:
        return {
            "tool": "relate_graph_query",
            "cypher": cypher.strip(),
            "error": str(exc),
            "results": [],
            "graph": {"nodes": [], "relationships": []},
        }
    return {
        "tool": "relate_graph_query",
        "cypher": cypher.strip(),
        "params": bound_params,
        "results": rows,
        "graph": graph,
    }


def relationship_traversal(
    equipment_id: str,
    max_hops: int = 2,
    target_type: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Find equipment connected directly or indirectly to equipment_id in Relate."""
    if not client.db_path.exists():
        return {"tool": "relationship_traversal", "cypher": "", "params": {}, "results": []}

    hops = max(1, min(int(max_hops), 5))
    type_filter = "AND toLower(other.equipment_type) = toLower($target_type)" if target_type else ""
    start_props = "{id: $id, workspace_id: $workspace_id}" if workspace_id else "{id: $id}"
    ws_other_filter = "AND other.workspace_id = $workspace_id" if workspace_id else ""
    cypher = f"""
    MATCH p = (start:Equipment {start_props})-[rels:FEEDS|DISCHARGES_TO|CONNECTED_TO*1..{hops}]-(other:Equipment)
    WHERE other.id <> start.id {ws_other_filter} {type_filter}
    RETURN other.id AS connected_id,
           other.name AS connected_name,
           other.equipment_type AS connected_type,
           other.location AS location,
           other.status AS status,
           length(p) AS hop_distance,
           [n IN nodes(p) | n.id] AS path_node_ids,
           [r IN rels | {{
               type: type(r),
               edge_key: r.edge_key,
               line_tag: r.line_tag,
               evidence: r.evidence,
               source_document: r.source_document
           }}] AS path_rels
    ORDER BY hop_distance ASC, connected_id ASC
    """
    params: Dict[str, Any] = {"id": equipment_id}
    if target_type:
        params["target_type"] = target_type
    if workspace_id:
        params["workspace_id"] = workspace_id

    raw_rows = client.execute_read(cypher, params)

    by_id: Dict[str, Dict[str, Any]] = {}
    for row in raw_rows:
        cid = row["connected_id"]
        if cid not in by_id:
            by_id[cid] = row

    return {
        "tool": "relationship_traversal",
        "cypher": cypher.strip(),
        "params": params,
        "results": list(by_id.values()),
    }


def maintenance_lookup(
    equipment_ids: Optional[List[str]] = None,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve maintenance records for equipment from Relate."""
    if not client.db_path.exists():
        return {"tool": "maintenance_lookup", "cypher": "", "params": {}, "results": []}

    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("e.workspace_id = $workspace_id AND m.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_ids:
        clauses.append("m.equipment_id IN $equipment_ids")
        params["equipment_ids"] = equipment_ids
    if status:
        clauses.append("toLower(m.status) = toLower($status)")
        params["status"] = status
    if severity:
        clauses.append("toLower(m.severity) = toLower($severity)")
        params["severity"] = severity

    where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cypher = f"""
    MATCH (e:Equipment)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
    {where_clause}
    RETURN m.id AS record_id, m.equipment_id AS equipment_id,
           e.name AS equipment_name, e.equipment_type AS equipment_type,
           m.issue AS issue, m.severity AS severity, m.status AS status,
           m.reported_date AS reported_date, m.recommended_action AS recommended_action,
           m.source_document AS source_document, m.page AS page
    ORDER BY m.reported_date DESC, m.id ASC
    """
    rows = client.execute_read(cypher, params)
    return {
        "tool": "maintenance_lookup",
        "cypher": cypher.strip(),
        "params": params,
        "results": rows,
    }


def safety_lookup(
    equipment_ids: Optional[List[str]] = None,
    severity: Optional[str] = None,
    query: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve safety notes and hazard requirements from Relate."""
    if not client.db_path.exists():
        return {"tool": "safety_lookup", "cypher": "", "params": {}, "results": []}

    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("s.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_ids:
        clauses.append("s.equipment_id IN $equipment_ids")
        params["equipment_ids"] = equipment_ids
    if severity:
        clauses.append("toLower(s.severity) = toLower($severity)")
        params["severity"] = severity
    if query:
        clauses.append(
            "(toLower(s.requirement) CONTAINS toLower($q) OR toLower(s.hazard_type) CONTAINS toLower($q))"
        )
        params["q"] = query

    where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cypher = f"""
    MATCH (s:SafetyNote)
    {where_clause}
    RETURN s.id AS safety_id, s.equipment_id AS equipment_id, s.title AS title,
           s.hazard_type AS hazard_type, s.severity AS severity,
           s.requirement AS requirement, s.source_document AS source_document,
           s.page AS page, s.evidence AS evidence
    ORDER BY s.id ASC
    """
    rows = client.execute_read(cypher, params)
    return {
        "tool": "safety_lookup",
        "cypher": cypher.strip(),
        "params": params,
        "results": rows,
    }


def document_retrieval(
    query: Optional[str] = None,
    equipment_id: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve source documents linked to equipment or matching a search term in Relate."""
    if not client.db_path.exists():
        return {"tool": "document_retrieval", "cypher": "", "params": {}, "results": []}

    ws_doc_filter = "d.workspace_id = $workspace_id" if workspace_id else "true"
    ws_eq_filter = "AND e.workspace_id = $workspace_id" if workspace_id else ""

    if equipment_id:
        cypher = f"""
        MATCH (e:Equipment {{id: $eq_id}})-[:DOCUMENTED_IN]->(d:Document)
        WHERE {ws_doc_filter} {ws_eq_filter}
        RETURN d.id AS document_id, d.filename AS filename, d.document_type AS document_type,
               d.source_path AS source_path, d.extracted_text AS extracted_text
        ORDER BY d.filename
        """
        params: Dict[str, Any] = {"eq_id": equipment_id}
    elif query:
        cypher = f"""
        MATCH (d:Document)
        WHERE {ws_doc_filter}
          AND (toLower(d.filename) CONTAINS toLower($q)
               OR toLower(d.extracted_text) CONTAINS toLower($q))
        OPTIONAL MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d)
        RETURN d.id AS document_id, d.filename AS filename, d.document_type AS document_type,
               d.source_path AS source_path, d.extracted_text AS extracted_text,
               collect(DISTINCT e.id) AS equipment_ids
        ORDER BY d.filename
        """
        params = {"q": query}
    else:
        cypher = f"""
        MATCH (d:Document)
        WHERE {ws_doc_filter}
        RETURN d.id AS document_id, d.filename AS filename, d.document_type AS document_type,
               d.source_path AS source_path, d.extracted_text AS extracted_text
        ORDER BY d.filename
        """
        params = {}

    if workspace_id:
        params["workspace_id"] = workspace_id

    rows = client.execute_read(cypher, params)
    return {
        "tool": "document_retrieval",
        "cypher": cypher.strip(),
        "params": params,
        "results": rows,
    }
