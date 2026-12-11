from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.database.relate_client import ReadOnlyViolationError, RelateClient, relate_client

FORBIDDEN_LABELS_RE = re.compile(r":\s*(?:User|Workspace|RevokedToken|AgentMemory)\b", re.IGNORECASE)
FORBIDDEN_CYPHER_INJECTION_RE = re.compile(r"(?://|/\*|\bUNION\b|\bOR\s+TRUE\b)", re.IGNORECASE)


def equipment_lookup(
    query: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Find equipment nodes in Relate by exact ID or partial name/type match."""
    if not client.store_exists():
        return {"tool": "equipment_lookup", "cypher": "", "params": {}, "results": []}

    ws_clause = "e.workspace_id = $workspace_id AND " if workspace_id else ""
    cypher = f"""
    MATCH (e:Equipment)
    WHERE {ws_clause}coalesce(e.archived, false) = false AND (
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
    if not client.store_exists():
        return {"tool": "relate_graph_query", "cypher": cypher.strip(), "results": [], "graph": {"nodes": [], "relationships": []}}

    if FORBIDDEN_LABELS_RE.search(cypher) or FORBIDDEN_CYPHER_INJECTION_RE.search(cypher):
        return {
            "tool": "relate_graph_query",
            "cypher": cypher.strip(),
            "error": "Query contains forbidden system labels or unsafe Cypher constructs.",
            "results": [],
            "graph": {"nodes": [], "relationships": []},
        }

    bound_params = dict(params or {})
    if workspace_id:
        if not re.search(r"workspace_id\s*[:=]\s*\$workspace_id\b", cypher):
            return {
                "tool": "relate_graph_query",
                "cypher": cypher.strip(),
                "error": "Workspace-scoped queries must bind workspace_id = $workspace_id.",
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
    if not client.store_exists():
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
    if not client.store_exists():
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
    if not client.store_exists():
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
    if not client.store_exists():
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


def hazop_lookup(
    equipment_ids: Optional[List[str]] = None,
    severity: Optional[str] = None,
    query: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve HAZOP hazards and safeguards from Relate."""
    if not client.store_exists():
        return {"tool": "hazop_lookup", "cypher": "", "params": {}, "results": []}

    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("h.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_ids:
        clauses.append("h.equipment_id IN $equipment_ids")
        params["equipment_ids"] = equipment_ids
    if severity:
        clauses.append("toLower(h.severity) = toLower($severity)")
        params["severity"] = severity
    if query:
        clauses.append(
            "(toLower(h.hazard) CONTAINS toLower($q) OR toLower(h.deviation) CONTAINS toLower($q) "
            "OR toLower(h.safeguard) CONTAINS toLower($q))"
        )
        params["q"] = query

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cypher = f"""
    MATCH (h:HazopHazard)
    {where_sql}
    RETURN h.id AS hazop_id, h.process_node AS process_node, h.equipment_id AS equipment_id,
           h.deviation AS deviation, h.hazard AS hazard, h.cause AS cause,
           h.consequence AS consequence, h.safeguard AS safeguard,
           h.recommendation AS recommendation, h.severity AS severity,
           h.source_document AS source_document, h.page AS page, h.evidence AS evidence
    ORDER BY h.id ASC
    """
    rows = client.execute_read(cypher, params)
    return {"tool": "hazop_lookup", "cypher": cypher.strip(), "params": params, "results": rows}


def inspection_lookup(
    equipment_ids: Optional[List[str]] = None,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve inspection records from Relate."""
    if not client.store_exists():
        return {"tool": "inspection_lookup", "cypher": "", "params": {}, "results": []}

    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("ir.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_ids:
        clauses.append("ir.equipment_id IN $equipment_ids")
        params["equipment_ids"] = equipment_ids
    if status:
        clauses.append("toLower(ir.status) = toLower($status)")
        params["status"] = status
    if severity:
        clauses.append("toLower(ir.severity) = toLower($severity)")
        params["severity"] = severity

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cypher = f"""
    MATCH (ir:InspectionRecord)
    {where_sql}
    RETURN ir.id AS inspection_id, ir.equipment_id AS equipment_id,
           ir.finding AS finding, ir.defect AS defect, ir.severity AS severity,
           ir.status AS status, ir.inspection_date AS inspection_date,
           ir.recommendation AS recommendation, ir.source_document AS source_document,
           ir.page AS page, ir.evidence AS evidence
    ORDER BY ir.inspection_date DESC, ir.id ASC
    """
    rows = client.execute_read(cypher, params)
    return {"tool": "inspection_lookup", "cypher": cypher.strip(), "params": params, "results": rows}


def impact_analysis_traversal(
    equipment_id: str,
    max_hops: int = 3,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Trace directed upstream and downstream dependencies in Relate with cycle checks & verified vs inferred separation."""
    if not client.store_exists():
        return {
            "tool": "impact_analysis_traversal",
            "cypher": "",
            "params": {},
            "upstream": [],
            "downstream": [],
            "impact_report": {},
        }

    hops = max(1, min(int(max_hops), 5))
    start_props = "{id: $id, workspace_id: $workspace_id}" if workspace_id else "{id: $id}"
    ws_other = "AND other.workspace_id = $workspace_id" if workspace_id else ""
    params: Dict[str, Any] = {"id": equipment_id}
    if workspace_id:
        params["workspace_id"] = workspace_id

    downstream_cypher = f"""
    MATCH p = (start:Equipment {start_props})-[rels:FEEDS|DISCHARGES_TO|CONNECTED_TO|MEASURED_BY|CONTROLLED_BY*1..{hops}]->(other:Equipment)
    WHERE other.id <> start.id {ws_other}
    RETURN other.id AS equipment_id, other.name AS name, other.equipment_type AS equipment_type,
           length(p) AS hop_distance,
           [n IN nodes(p) | n.id] AS path_node_ids,
           [r IN rels | {{type: type(r), edge_key: r.edge_key, line_tag: r.line_tag, evidence: r.evidence, confidence: coalesce(r.confidence, 'verified'), verified: coalesce(r.verified, true), source_document: r.source_document, page: r.page}}] AS path_rels
    ORDER BY hop_distance ASC, equipment_id ASC
    LIMIT 100
    """
    upstream_cypher = f"""
    MATCH p = (other:Equipment)-[rels:FEEDS|DISCHARGES_TO|CONNECTED_TO|INSTALLED_IN*1..{hops}]->(start:Equipment {start_props})
    WHERE other.id <> start.id {ws_other}
    RETURN other.id AS equipment_id, other.name AS name, other.equipment_type AS equipment_type,
           length(p) AS hop_distance,
           [n IN nodes(p) | n.id] AS path_node_ids,
           [r IN rels | {{type: type(r), edge_key: r.edge_key, line_tag: r.line_tag, evidence: r.evidence, confidence: coalesce(r.confidence, 'verified'), verified: coalesce(r.verified, true), source_document: r.source_document, page: r.page}}] AS path_rels
    ORDER BY hop_distance ASC, equipment_id ASC
    LIMIT 100
    """
    down_rows = client.execute_read(downstream_cypher, params)
    up_rows = client.execute_read(upstream_cypher, params)

    def dedup_cycle_free(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            pnodes = r.get("path_node_ids") or []
            # Skip paths containing cycles (repeated node IDs)
            if len(pnodes) != len(set(pnodes)):
                continue
            eid = r["equipment_id"]
            if eid not in seen:
                seen[eid] = r
        return list(seen.values())

    clean_down = dedup_cycle_free(down_rows)
    clean_up = dedup_cycle_free(up_rows)

    verified_relationships: List[Dict[str, Any]] = []
    unverified_connections: List[Dict[str, Any]] = []
    connected_pipelines: List[str] = []
    seen_edges = set()

    for direction, rows_dir in (("downstream", clean_down), ("upstream", clean_up)):
        for row in rows_dir:
            pnodes = row.get("path_node_ids") or []
            prels = row.get("path_rels") or []
            for idx, pr in enumerate(prels):
                src_n = pnodes[idx] if idx < len(pnodes) else ""
                dst_n = pnodes[idx + 1] if (idx + 1) < len(pnodes) else ""
                ek = pr.get("edge_key") or f"{src_n}->{pr.get('type')}->{dst_n}"
                if pr.get("line_tag") and pr["line_tag"] not in connected_pipelines:
                    connected_pipelines.append(pr["line_tag"])
                if ek in seen_edges:
                    continue
                seen_edges.add(ek)
                edge_info = {
                    "edge_key": ek,
                    "source": src_n,
                    "target": dst_n,
                    "rel_type": pr.get("type"),
                    "direction": direction,
                    "line_tag": pr.get("line_tag"),
                    "source_document": pr.get("source_document"),
                    "page": pr.get("page"),
                    "evidence": pr.get("evidence") or "",
                    "verified": bool(pr.get("verified", True)),
                    "confidence": pr.get("confidence", "verified"),
                }
                if edge_info["verified"] and edge_info["confidence"] != "uncertain" and (edge_info["source_document"] or edge_info["evidence"]):
                    verified_relationships.append(edge_info)
                else:
                    unverified_connections.append(edge_info)

    affected_eq_ids = list(
        dict.fromkeys(
            [equipment_id]
            + [r["equipment_id"] for r in clean_down]
            + [r["equipment_id"] for r in clean_up]
        )
    )
    maint_res = maintenance_lookup(equipment_ids=affected_eq_ids, client=client, workspace_id=workspace_id)
    hazop_res = hazop_lookup(equipment_ids=affected_eq_ids, client=client, workspace_id=workspace_id)
    safety_res = safety_lookup(equipment_ids=affected_eq_ids, client=client, workspace_id=workspace_id)
    docs_res = document_retrieval(equipment_id=equipment_id, client=client, workspace_id=workspace_id)

    inferred_impacts: List[Dict[str, str]] = []
    for row in clean_down:
        inferred_impacts.append(
            {
                "equipment_id": row["equipment_id"],
                "direction": "downstream",
                "hop_distance": str(row.get("hop_distance", 1)),
                "potential_effect": (
                    f"Potential downstream flow/process interruption at {row['equipment_id']} ({row.get('name', '')}) "
                    f"via path {' -> '.join(row.get('path_node_ids') or [])}. "
                    "(Inferred from graph topology; verify physical bypasses/valves before confirming failure.)"
                ),
            }
        )
    for row in clean_up:
        inferred_impacts.append(
            {
                "equipment_id": row["equipment_id"],
                "direction": "upstream",
                "hop_distance": str(row.get("hop_distance", 1)),
                "potential_effect": (
                    f"Potential upstream backpressure or suction loss affecting {row['equipment_id']} ({row.get('name', '')}) "
                    f"via path {' -> '.join(row.get('path_node_ids') or [])}. "
                    "(Inferred from graph topology; verify isolating valves.)"
                ),
            }
        )

    impact_report = {
        "anchor_equipment_id": equipment_id,
        "max_depth": hops,
        "verified_relationships": verified_relationships,
        "documented_dependencies": {
            "pipelines": connected_pipelines,
            "open_maintenance": [
                m for m in (maint_res.get("results") or []) if str(m.get("status", "")).lower() == "open"
            ],
            "all_maintenance": maint_res.get("results") or [],
            "hazop_items": hazop_res.get("results") or [],
            "safety_notes": safety_res.get("results") or [],
            "supporting_documents": [
                {"id": d.get("id"), "filename": d.get("filename"), "type": d.get("document_type")}
                for d in (docs_res.get("results") or [])
            ],
        },
        "inferred_potential_impacts": inferred_impacts,
        "unknown_or_unverified_connections": unverified_connections,
    }

    return {
        "tool": "impact_analysis_traversal",
        "cypher": downstream_cypher.strip(),
        "params": params,
        "downstream": clean_down,
        "upstream": clean_up,
        "impact_report": impact_report,
    }


def hybrid_document_search(
    query: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """Hybrid keyword + token-overlap BM25-style retrieval over workspace Document chunks in Relate."""
    docs_res = document_retrieval(query=None, client=client, workspace_id=workspace_id)
    q_tokens = {tok for tok in re.findall(r"[a-z0-9-]+", query.lower()) if len(tok) >= 2}
    if not q_tokens:
        return {
            "tool": "hybrid_document_search",
            "cypher": docs_res["cypher"],
            "results": [],
        }

    scored: List[Tuple[float, Dict[str, Any]]] = []
    for doc in docs_res["results"]:
        text = doc.get("extracted_text") or ""
        for idx, para in enumerate([p.strip() for p in re.split(r"\n{2,}", text) if p.strip()], start=1):
            p_low = para.lower()
            p_tokens = set(re.findall(r"[a-z0-9-]+", p_low))
            overlap = q_tokens & p_tokens
            if not overlap:
                continue
            score = len(overlap) / max(1.0, len(q_tokens) ** 0.5)
            # Boost exact tag matches (e.g., p-101)
            for tok in overlap:
                if "-" in tok:
                    score += 1.5
            scored.append(
                (
                    round(score, 3),
                    {
                        "document_id": doc["document_id"],
                        "filename": doc["filename"],
                        "document_type": doc["document_type"],
                        "chunk_index": idx,
                        "score": round(score, 3),
                        "snippet": para[:320],
                    },
                )
            )
    scored.sort(key=lambda x: x[0], reverse=True)
    return {
        "tool": "hybrid_document_search",
        "cypher": docs_res["cypher"],
        "results": [item for _, item in scored[:top_k]],
    }


def compare_document_versions(
    equipment_id: Optional[str] = None,
    filename: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare specification revisions across document versions in Relate."""
    if not client.store_exists():
        return {"tool": "compare_document_versions", "cypher": "", "comparisons": [], "documents": []}

    clauses: List[str] = ["coalesce(sp.archived, false) = false"]
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("sp.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if equipment_id:
        clauses.append("toLower(sp.equipment_id) = toLower($eq_id)")
        params["eq_id"] = equipment_id
    if filename:
        clauses.append("toLower(sp.source_document) CONTAINS toLower($filename)")
        params["filename"] = filename

    where_sql = f"WHERE {' AND '.join(clauses)}"
    cypher = f"""
    MATCH (sp:EngineeringSpecification)
    {where_sql}
    RETURN sp.id AS id, sp.equipment_id AS equipment_id, sp.spec_key AS spec_key,
           sp.value AS value, sp.source_document AS source_document,
           sp.version AS version, sp.page AS page, sp.evidence AS evidence,
           sp.status AS status
    ORDER BY sp.equipment_id ASC, sp.version ASC, sp.spec_key ASC
    """
    rows = client.execute_read(cypher, params)

    doc_clauses = ["coalesce(d.archived, false) = false"]
    if workspace_id:
        doc_clauses.append("d.workspace_id = $workspace_id")
    if filename:
        doc_clauses.append("toLower(d.filename) CONTAINS toLower($filename)")
    doc_where = f"WHERE {' AND '.join(doc_clauses)}"
    doc_rows = client.execute_read(
        f"""
        MATCH (d:Document)
        {doc_where}
        RETURN d.id AS document_id, d.filename AS filename, d.document_type AS document_type,
               d.ingested_at AS ingested_at, d.processing_status AS processing_status,
               d.document_version AS document_version
        ORDER BY d.ingested_at ASC
        """,
        params,
    )
    doc_meta_by_name: Dict[str, Dict[str, Any]] = {}
    for d in doc_rows:
        doc_meta_by_name[str(d.get("filename") or "")] = d

    # Group specifications by equipment_id and version to identify added / removed / changed / conflicting
    by_eq_ver: Dict[str, Dict[int, Dict[str, Dict[str, Any]]]] = {}
    for r in rows:
        eq = str(r.get("equipment_id") or "")
        ver = int(r.get("version") or 1)
        sk = str(r.get("spec_key") or "")
        by_eq_ver.setdefault(eq, {}).setdefault(ver, {})[sk] = r

    comparisons: List[Dict[str, Any]] = []
    missing_metadata: List[str] = []
    same_revision_conflict = False

    for eq_id, ver_map in sorted(by_eq_ver.items()):
        sorted_vers = sorted(ver_map.keys())
        if len(sorted_vers) >= 2:
            prev_v = sorted_vers[-2]
            curr_v = sorted_vers[-1]
            prev_specs = ver_map[prev_v]
            curr_specs = ver_map[curr_v]
            all_keys = sorted(set(prev_specs.keys()) | set(curr_specs.keys()))
            for sk in all_keys:
                pr = prev_specs.get(sk)
                cr = curr_specs.get(sk)
                if pr and cr:
                    status_str = str(cr.get("status") or "")
                    changed = str(pr.get("value")) != str(cr.get("value"))
                    change_type = "conflicting" if status_str in ("pending_conflict", "rejected_superseded") else ("changed" if changed else "unchanged")
                    comparisons.append({
                        "equipment_id": eq_id,
                        "spec_key": sk,
                        "previous_version": prev_v,
                        "previous_value": pr.get("value"),
                        "previous_source": pr.get("source_document"),
                        "previous_document_id": (doc_meta_by_name.get(str(pr.get("source_document") or "")) or {}).get("document_id"),
                        "previous_timestamp": (doc_meta_by_name.get(str(pr.get("source_document") or "")) or {}).get("ingested_at"),
                        "previous_status": pr.get("status"),
                        "latest_version": curr_v,
                        "latest_value": cr.get("value"),
                        "latest_source": cr.get("source_document"),
                        "latest_document_id": (doc_meta_by_name.get(str(cr.get("source_document") or "")) or {}).get("document_id"),
                        "latest_timestamp": (doc_meta_by_name.get(str(cr.get("source_document") or "")) or {}).get("ingested_at"),
                        "latest_status": cr.get("status"),
                        "page": cr.get("page"),
                        "evidence": cr.get("evidence") or pr.get("evidence"),
                        "change_type": change_type,
                        "changed": changed or change_type == "conflicting",
                    })
                elif cr and not pr:
                    comparisons.append({
                        "equipment_id": eq_id,
                        "spec_key": sk,
                        "previous_version": prev_v,
                        "previous_value": None,
                        "previous_source": None,
                        "latest_version": curr_v,
                        "latest_value": cr.get("value"),
                        "latest_source": cr.get("source_document"),
                        "latest_document_id": (doc_meta_by_name.get(str(cr.get("source_document") or "")) or {}).get("document_id"),
                        "latest_timestamp": (doc_meta_by_name.get(str(cr.get("source_document") or "")) or {}).get("ingested_at"),
                        "latest_status": cr.get("status"),
                        "page": cr.get("page"),
                        "evidence": cr.get("evidence"),
                        "change_type": "added",
                        "changed": True,
                    })
                elif pr and not cr:
                    comparisons.append({
                        "equipment_id": eq_id,
                        "spec_key": sk,
                        "previous_version": prev_v,
                        "previous_value": pr.get("value"),
                        "previous_source": pr.get("source_document"),
                        "previous_document_id": (doc_meta_by_name.get(str(pr.get("source_document") or "")) or {}).get("document_id"),
                        "previous_status": pr.get("status"),
                        "latest_version": curr_v,
                        "latest_value": None,
                        "latest_source": None,
                        "latest_status": "removed",
                        "page": pr.get("page"),
                        "evidence": pr.get("evidence"),
                        "change_type": "removed",
                        "changed": True,
                    })
        else:
            only_v = sorted_vers[0]
            for sk, rec in ver_map[only_v].items():
                comparisons.append({
                    "equipment_id": eq_id,
                    "spec_key": sk,
                    "previous_version": None,
                    "previous_value": None,
                    "previous_source": None,
                    "latest_version": only_v,
                    "latest_value": rec.get("value"),
                    "latest_source": rec.get("source_document"),
                    "latest_document_id": (doc_meta_by_name.get(str(rec.get("source_document") or "")) or {}).get("document_id"),
                    "latest_timestamp": (doc_meta_by_name.get(str(rec.get("source_document") or "")) or {}).get("ingested_at"),
                    "latest_status": rec.get("status"),
                    "page": rec.get("page"),
                    "evidence": rec.get("evidence"),
                    "change_type": "single_version",
                    "changed": False,
                })

    # Detect ambiguous same-revision documents without distinct version metadata
    ds_docs = [d for d in doc_rows if str(d.get("document_type") or "") == "datasheet"]
    if len(ds_docs) >= 2 and not any(c.get("previous_version") is not None for c in comparisons):
        vers = [d.get("document_version") for d in ds_docs]
        if len(set(v for v in vers if v is not None)) <= 1:
            same_revision_conflict = True
            missing_metadata.append(
                "Multiple datasheets exist with the same revision/version identifier and no version diff; cannot reliably establish previous vs latest without revision metadata."
            )

    has_multi_ver = any(c.get("previous_version") is not None for c in comparisons)
    insufficient_history = (not has_multi_ver) or same_revision_conflict
    if not rows:
        missing_metadata.append("No EngineeringSpecification records found in Relate for comparison.")
    elif not has_multi_ver:
        missing_metadata.append("Only one revision exists for the matched equipment specifications.")

    return {
        "tool": "compare_document_versions",
        "cypher": cypher.strip(),
        "params": params,
        "comparisons": comparisons,
        "documents": doc_rows,
        "insufficient_history": insufficient_history,
        "missing_metadata": missing_metadata,
    }


def graph_statistics_summary(
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return read-only Relate record counts by category for a workspace."""
    if not client.store_exists():
        return {"tool": "graph_statistics_summary", "cypher": "", "counts": {}}
    ws_clause = "{workspace_id: $workspace_id}" if workspace_id else ""
    params = {"workspace_id": workspace_id} if workspace_id else {}
    queries = {
        "equipment": f"MATCH (n:Equipment {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "documents": f"MATCH (n:Document {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "maintenance": f"MATCH (n:MaintenanceRecord {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "inspections": f"MATCH (n:InspectionRecord {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "hazop": f"MATCH (n:HazopHazard {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "safety_notes": f"MATCH (n:SafetyNote {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
        "pipelines": f"MATCH (n:Pipeline {ws_clause}) WHERE coalesce(n.archived, false) = false RETURN count(n) AS cnt",
    }
    counts: Dict[str, int] = {}
    for key, cypher in queries.items():
        rows = client.execute_read(cypher, params)
        counts[key] = int(rows[0]["cnt"]) if rows else 0
    return {
        "tool": "graph_statistics_summary",
        "cypher": queries["equipment"],
        "counts": counts,
    }


def telemetry_lookup(
    equipment_id: Optional[str] = None,
    metric: Optional[str] = None,
    limit: int = 30,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve real-time and historical time-series telemetry summaries for authorized equipment."""
    from app.telemetry.service import telemetry_service

    ws = workspace_id or "default"
    data = telemetry_service.query_equipment_telemetry(
        workspace_id=ws,
        equipment_id=equipment_id,
        metric=metric,
        limit=limit,
    )
    return {
        "tool": "telemetry_lookup",
        "workspace_id": ws,
        **data,
    }


def telemetry_alerts_lookup(
    equipment_id: Optional[str] = None,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve active/historical rule-based, statistical, and stale-feed telemetry alerts."""
    from app.telemetry.service import telemetry_service

    ws = workspace_id or "default"
    alerts = telemetry_service.list_alerts(
        workspace_id=ws,
        equipment_id=equipment_id,
        status=status,
        severity=severity,
        limit=50,
    )
    return {
        "tool": "telemetry_alerts_lookup",
        "workspace_id": ws,
        "alerts": alerts,
    }


def evidence_lookup(
    target_id: Optional[str] = None,
    target_type: Optional[str] = None,
    verification_status: Optional[str] = None,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve explicit node and relationship :Evidence provenance records from Relate."""
    if not client.store_exists():
        return {"tool": "evidence_lookup", "cypher": "", "params": {}, "results": []}

    clauses: List[str] = []
    params: Dict[str, Any] = {}
    if workspace_id:
        clauses.append("ev.workspace_id = $workspace_id")
        params["workspace_id"] = workspace_id
    if target_id:
        clauses.append("ev.target_id CONTAINS $target_id")
        params["target_id"] = target_id
    if target_type:
        clauses.append("ev.target_type = $target_type")
        params["target_type"] = target_type
    if verification_status:
        clauses.append("ev.verification_status = $verification_status")
        params["verification_status"] = verification_status

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cypher = f"""
    MATCH (ev:Evidence)
    {where_sql}
    RETURN ev.id AS evidence_id, ev.target_type AS target_type, ev.target_id AS target_id,
           ev.source_document AS source_document, ev.document_version AS document_version,
           ev.page_number AS page_number, ev.extracted_text AS extracted_text,
           ev.verification_status AS verification_status, ev.reviewer_id AS reviewer_id
    ORDER BY ev.created_at DESC
    LIMIT 50
    """
    rows = client.execute_read(cypher, params)
    return {
        "tool": "evidence_lookup",
        "cypher": cypher.strip(),
        "params": params,
        "results": rows,
    }


def knowledge_gap_lookup(
    workspace_id: Optional[str] = None,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    """Run live Relate + queue knowledge gap and integrity health scan."""
    from app.services.knowledge_health import compute_knowledge_health

    ws = workspace_id or "PLANT-01"
    health = compute_knowledge_health(workspace_id=ws, client=client)
    return {
        "tool": "knowledge_gap_lookup",
        "workspace_id": ws,
        "counts": health.counts,
        "integrity_metrics": [m.model_dump() for m in health.integrity_metrics],
    }


def conflict_lookup(
    workspace_id: Optional[str] = None,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    """List unresolved specification and evidence contradictions in the workspace."""
    from app.services.knowledge_health import list_workspace_conflicts

    ws = workspace_id or "PLANT-01"
    conflicts = list_workspace_conflicts(workspace_id=ws, client=client)
    return {
        "tool": "conflict_lookup",
        "workspace_id": ws,
        "conflicts": [c.model_dump() for c in conflicts],
    }
