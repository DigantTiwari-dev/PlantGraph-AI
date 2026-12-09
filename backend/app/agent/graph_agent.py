from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

from app.agent.tools import (
    document_retrieval,
    equipment_lookup,
    maintenance_lookup,
    relate_graph_query,
    relationship_traversal,
    safety_lookup,
)
from app.config import settings
from app.database.graph_store import find_shortest_path, get_full_graph
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    AgentQueryResponse,
    AgentStep,
    EvidenceReference,
)

logger = logging.getLogger(__name__)

TAG_RE = re.compile(r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\b", re.IGNORECASE)

EQUIPMENT_TYPE_KEYWORDS = {
    "pump": "Pump",
    "pumps": "Pump",
    "tank": "Tank",
    "tanks": "Tank",
    "valve": "Valve",
    "valves": "Valve",
    "filter": "Filter",
    "filters": "Filter",
    "pipeline": "Pipeline",
    "pipelines": "Pipeline",
}


class AgentState(TypedDict, total=False):
    question: str
    workspace_id: Optional[str]
    intent: str
    mentioned_tags: List[str]
    target_type: Optional[str]
    status_filter: Optional[str]
    severity_filter: Optional[str]
    mode: str
    steps: List[Dict[str, Any]]
    cypher_queries: List[str]
    highlighted_node_ids: List[str]
    highlighted_edge_ids: List[str]
    evidence: List[Dict[str, Any]]
    findings: Dict[str, Any]
    answer: str


def _has_llm_configured() -> bool:
    if settings.openai_api_key.strip():
        return True
    if settings.gemini_api_key.strip():
        return True
    return False


def _create_llm_client():
    from langchain_openai import ChatOpenAI

    if settings.openai_api_key.strip():
        kwargs: Dict[str, Any] = {
            "model": settings.openai_model,
            "api_key": settings.openai_api_key.strip(),
            "temperature": 0,
        }
        if settings.openai_base_url.strip():
            kwargs["base_url"] = settings.openai_base_url.strip()
        return ChatOpenAI(**kwargs)

    if settings.gemini_api_key.strip():
        return ChatOpenAI(
            model=settings.gemini_model,
            api_key=settings.gemini_api_key.strip(),
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            temperature=0,
        )

    return None


def _understand_intent(state: AgentState) -> AgentState:
    question = state["question"].strip()
    q_lower = question.lower()

    mentioned_tags: List[str] = []
    for match in TAG_RE.findall(question):
        tag = match.upper()
        if tag not in mentioned_tags:
            mentioned_tags.append(tag)

    target_type: Optional[str] = None
    for kw, eq_type in EQUIPMENT_TYPE_KEYWORDS.items():
        if re.search(rf"\b{kw}\b", q_lower):
            # Avoid picking "Tank" as target_type when user explicitly says "Tank T-101" and asks for pumps
            if not (eq_type == "Tank" and any(t.startswith(("T-", "TK-")) for t in mentioned_tags) and "pump" in q_lower):
                target_type = eq_type
                break
    if re.search(r"\bpumps?\b", q_lower):
        target_type = "Pump"

    status_filter: Optional[str] = None
    if any(w in q_lower for w in ("open", "active", "unresolved", "issue", "issues", "fault", "problem")):
        if "closed" not in q_lower:
            status_filter = "Open"
    elif "closed" in q_lower:
        status_filter = "Closed"

    severity_filter: Optional[str] = None
    for sev in ("high", "medium", "low"):
        if re.search(rf"\b{sev}\b", q_lower):
            severity_filter = sev.capitalize()
            break

    if any(w in q_lower for w in ("path", "route", "between")) and len(mentioned_tags) >= 2:
        intent = "path_between"
    elif any(w in q_lower for w in ("safety", "hazard", "ppe", "lockout", "loto", "relief", "isolation", "warning", "max pressure")):
        intent = "safety_search"
    elif any(w in q_lower for w in ("document", "documents", "mention", "datasheet", "report", "source")):
        intent = "document_search"
    elif mentioned_tags and any(w in q_lower for w in ("connected", "feeds", "discharges", "upstream", "downstream", "attached", "linked")):
        intent = "connected_equipment_analysis"
    elif any(w in q_lower for w in ("maintenance", "issue", "issues", "severity", "vibration", "leak", "leakage", "inspection", "fault")):
        intent = "maintenance_search"
    elif mentioned_tags:
        intent = "equipment_detail"
    else:
        intent = "general_graph_search"

    steps = list(state.get("steps") or [])
    steps.append(
        {
            "step": "Intent Understanding & Entity Extraction",
            "tool": "langgraph_intent_parser",
            "summary": (
                f"Classified intent as '{intent}'. Detected tags: {mentioned_tags or ['none']}; "
                f"target type: {target_type or 'any'}; status filter: {status_filter or 'all'}; "
                f"severity filter: {severity_filter or 'all'}."
            ),
            "cypher": None,
        }
    )

    return {
        "intent": intent,
        "mentioned_tags": mentioned_tags,
        "target_type": target_type,
        "status_filter": status_filter,
        "severity_filter": severity_filter,
        "steps": steps,
    }


def _run_deterministic_investigation(state: AgentState, client: RelateClient) -> Dict[str, Any]:
    intent = state["intent"]
    ws_id = state.get("workspace_id")
    tags = state.get("mentioned_tags") or []
    target_type = state.get("target_type")
    status_filter = state.get("status_filter")
    severity_filter = state.get("severity_filter")
    question = state["question"]

    steps = list(state.get("steps") or [])
    cyphers: List[str] = list(state.get("cypher_queries") or [])
    node_ids: Set[str] = set()
    edge_ids: Set[str] = set()
    evidence: List[Dict[str, Any]] = []
    findings: Dict[str, Any] = {"intent": intent}

    def add_step(step_name: str, tool_name: str, summary: str, cypher: Optional[str] = None) -> None:
        steps.append({"step": step_name, "tool": tool_name, "summary": summary, "cypher": cypher})
        if cypher and cypher not in cyphers:
            cyphers.append(cypher)

    if intent == "path_between" and len(tags) >= 2:
        src_id, dst_id = tags[0], tags[1]
        src_res = equipment_lookup(src_id, client, workspace_id=ws_id)
        dst_res = equipment_lookup(dst_id, client, workspace_id=ws_id)
        add_step(
            "Resolve Endpoint Equipment",
            "equipment_lookup",
            f"Looked up {src_id} ({len(src_res['results'])} match) and {dst_id} ({len(dst_res['results'])} match) in Relate.",
            src_res["cypher"],
        )
        path_res = find_shortest_path(src_id, dst_id, client, workspace_id=ws_id)
        add_step(
            "Shortest Path Traversal",
            "relate_graph_query",
            (
                f"Found path {' -> '.join(path_res['node_ids'])}."
                if path_res["found"]
                else f"No graph path exists between {src_id} and {dst_id} in Relate."
            ),
            path_res["cypher"],
        )
        if path_res["found"]:
            node_ids.update(path_res["node_ids"])
            edge_ids.update(path_res["edge_ids"])
            for s in path_res["steps"]:
                evidence.append(
                    {
                        "type": "relationship",
                        "id": f"{s['from']}->{s['to']}",
                        "title": f"{s['from']} -[{s['type']}]-> {s['to']}",
                        "detail": s.get("evidence") or (f"Line {s['line_tag']}" if s.get("line_tag") else s["type"]),
                        "source_document": "relationships.csv",
                    }
                )
            maint_res = maintenance_lookup(equipment_ids=path_res["node_ids"], client=client, workspace_id=ws_id)
            add_step(
                "Path Maintenance Lookup",
                "maintenance_lookup",
                f"Checked maintenance records for path equipment ({len(maint_res['results'])} record(s)).",
                maint_res["cypher"],
            )
            findings["maintenance"] = maint_res["results"]
        findings["path"] = path_res
        findings["missing_tags"] = [
            tid for tid, res in ((src_id, src_res), (dst_id, dst_res)) if not res["results"]
        ]

    elif intent == "safety_search":
        saf_res = safety_lookup(
            equipment_ids=tags or None,
            severity=severity_filter,
            client=client,
            workspace_id=ws_id,
        )
        add_step(
            "Safety & Hazard Lookup",
            "safety_lookup",
            f"Queried Relate SafetyNote nodes; matched {len(saf_res['results'])} safety requirement(s).",
            saf_res["cypher"],
        )
        findings["safety"] = saf_res["results"]
        for sn in saf_res["results"]:
            node_ids.add(sn["safety_id"])
            if sn.get("equipment_id"):
                node_ids.add(sn["equipment_id"])
                edge_ids.add(f"{sn['equipment_id']}->HAS_SAFETY_NOTE->{sn['safety_id']}")
            evidence.append(
                {
                    "type": "safety",
                    "id": sn["safety_id"],
                    "title": f"{sn['safety_id']} — {sn.get('equipment_id') or 'Plant'} ({sn['hazard_type']} / {sn['severity']})",
                    "detail": sn["requirement"],
                    "source_document": sn.get("source_document"),
                    "page": sn.get("page"),
                }
            )
        if not saf_res["results"]:
            doc_res = document_retrieval(query="safety", client=client, workspace_id=ws_id)
            add_step(
                "Document Safety Search",
                "document_retrieval",
                f"Searched workspace documents for safety references ({len(doc_res['results'])} match(es)).",
                doc_res["cypher"],
            )
            findings["documents"] = doc_res["results"]

    elif intent == "connected_equipment_analysis" and tags:
        anchor_id = tags[0]
        anchor_res = equipment_lookup(anchor_id, client, workspace_id=ws_id)
        add_step(
            "Equipment Lookup",
            "equipment_lookup",
            f"Verified anchor equipment '{anchor_id}' in Relate ({len(anchor_res['results'])} record).",
            anchor_res["cypher"],
        )
        findings["anchor_equipment"] = anchor_res["results"]

        if anchor_res["results"]:
            node_ids.add(anchor_id)
            trav_res = relationship_traversal(
                anchor_id, max_hops=2, target_type=target_type, client=client, workspace_id=ws_id
            )
            connected = trav_res["results"]
            add_step(
                "Relate Graph Traversal",
                "relationship_traversal",
                f"Traversed up to 2 hops from {anchor_id}; found {len(connected)} matching connected equipment item(s).",
                trav_res["cypher"],
            )
            findings["connected"] = connected

            connected_ids = [row["connected_id"] for row in connected]
            for row in connected:
                node_ids.update(row.get("path_node_ids") or [row["connected_id"]])
                for rel in row.get("path_rels") or []:
                    if rel.get("edge_key"):
                        edge_ids.add(rel["edge_key"])
                    evidence.append(
                        {
                            "type": "relationship",
                            "id": rel.get("edge_key") or f"{anchor_id}->{row['connected_id']}",
                            "title": f"{anchor_id} -> {row['connected_id']} ({rel.get('type')})",
                            "detail": rel.get("evidence") or f"Line {rel.get('line_tag', '')}",
                            "source_document": rel.get("source_document") or "relationships.csv",
                        }
                    )

            if connected_ids:
                maint_res = maintenance_lookup(equipment_ids=connected_ids, client=client, workspace_id=ws_id)
                add_step(
                    "Connected Equipment Maintenance Lookup",
                    "maintenance_lookup",
                    f"Retrieved {len(maint_res['results'])} maintenance record(s) for connected equipment {connected_ids}.",
                    maint_res["cypher"],
                )
                findings["connected_maintenance"] = maint_res["results"]
                for m in maint_res["results"]:
                    node_ids.add(m["record_id"])
                    edge_ids.add(f"{m['equipment_id']}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
                    evidence.append(
                        {
                            "type": "maintenance",
                            "id": m["record_id"],
                            "title": f"{m['record_id']} ({m['equipment_id']} — {m['status']} / {m['severity']})",
                            "detail": m["issue"],
                            "source_document": m.get("source_document"),
                            "page": m.get("page"),
                        }
                    )
            else:
                findings["connected_maintenance"] = []

            if target_type:
                other_maint_res = maintenance_lookup(status="Open", client=client, workspace_id=ws_id)
                unconnected_same_type = [
                    m
                    for m in other_maint_res["results"]
                    if (m.get("equipment_type") or "").lower() == target_type.lower()
                    and m["equipment_id"] not in connected_ids
                ]
                findings["unconnected_open_same_type"] = unconnected_same_type
                if unconnected_same_type:
                    add_step(
                        "Cross-Check Unconnected Plant Assets",
                        "maintenance_lookup",
                        f"Checked remaining {target_type} assets in Relate; found {len(unconnected_same_type)} open issue(s) not connected to {anchor_id}.",
                        other_maint_res["cypher"],
                    )
                    for m in unconnected_same_type:
                        evidence.append(
                            {
                                "type": "maintenance",
                                "id": m["record_id"],
                                "title": f"{m['record_id']} ({m['equipment_id']} — Not connected to {anchor_id})",
                                "detail": f"{m['severity']} / {m['status']}: {m['issue']}",
                                "source_document": m.get("source_document"),
                                "page": m.get("page"),
                            }
                        )

            all_doc_targets = [anchor_id] + connected_ids
            ws_doc_cond = "AND e.workspace_id = $workspace_id AND d.workspace_id = $workspace_id" if ws_id else ""
            doc_query = f"""
                MATCH (e:Equipment)-[:DOCUMENTED_IN]->(d:Document)
                WHERE e.id IN $ids {ws_doc_cond}
                RETURN DISTINCT d.id AS document_id, d.filename AS filename,
                       d.document_type AS document_type, collect(DISTINCT e.id) AS eq_ids
                ORDER BY d.filename
                """
            doc_rows = relate_graph_query(doc_query, {"ids": all_doc_targets}, client, workspace_id=ws_id)
            add_step(
                "Source Document Verification",
                "document_retrieval",
                f"Verified {len(doc_rows['results'])} supporting document(s) in Relate.",
                doc_rows["cypher"],
            )
            findings["documents"] = doc_rows["results"]
            for d in doc_rows["results"]:
                evidence.append(
                    {
                        "type": "document",
                        "id": d["document_id"],
                        "title": d["filename"],
                        "detail": f"{d['document_type']} referencing {', '.join(d.get('eq_ids') or [])}",
                        "source_document": d["filename"],
                    }
                )

    elif intent == "document_search":
        target_tag = tags[0] if tags else None
        if target_tag:
            eq_res = equipment_lookup(target_tag, client, workspace_id=ws_id)
            add_step(
                "Equipment Lookup",
                "equipment_lookup",
                f"Checked equipment '{target_tag}' in Relate ({len(eq_res['results'])} match).",
                eq_res["cypher"],
            )
            doc_res = document_retrieval(equipment_id=target_tag, client=client, workspace_id=ws_id)
            add_step(
                "Document Retrieval",
                "document_retrieval",
                f"Retrieved {len(doc_res['results'])} document(s) linked via DOCUMENTED_IN to {target_tag}.",
                doc_res["cypher"],
            )
            text_res = document_retrieval(query=target_tag, client=client, workspace_id=ws_id)
            add_step(
                "Document Text Search",
                "document_retrieval",
                f"Searched extracted document text for '{target_tag}' ({len(text_res['results'])} match).",
                text_res["cypher"],
            )
            seen_docs: Dict[str, Dict[str, Any]] = {}
            for d in doc_res["results"] + text_res["results"]:
                seen_docs[d["document_id"]] = d
            docs = list(seen_docs.values())
            node_ids.add(target_tag)
            for d in docs:
                node_ids.add(d["document_id"])
                edge_ids.add(f"{target_tag}->DOCUMENTED_IN->{d['document_id']}")
                evidence.append(
                    {
                        "type": "document",
                        "id": d["document_id"],
                        "title": d["filename"],
                        "detail": d.get("extracted_text", "")[:160],
                        "source_document": d["filename"],
                    }
                )
            findings["documents"] = docs
            findings["target_tag"] = target_tag
        else:
            doc_res = document_retrieval(query=question, client=client, workspace_id=ws_id)
            add_step(
                "Document Retrieval",
                "document_retrieval",
                f"Listed {len(doc_res['results'])} matching documents.",
                doc_res["cypher"],
            )
            findings["documents"] = doc_res["results"]

    elif intent == "maintenance_search":
        maint_res = maintenance_lookup(
            equipment_ids=tags or None,
            status=status_filter,
            severity=severity_filter,
            client=client,
            workspace_id=ws_id,
        )
        add_step(
            "Maintenance Record Query",
            "maintenance_lookup",
            f"Queried Relate MaintenanceRecord nodes; matched {len(maint_res['results'])} record(s).",
            maint_res["cypher"],
        )
        findings["maintenance"] = maint_res["results"]
        for m in maint_res["results"]:
            node_ids.add(m["equipment_id"])
            node_ids.add(m["record_id"])
            edge_ids.add(f"{m['equipment_id']}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
            evidence.append(
                {
                    "type": "maintenance",
                    "id": m["record_id"],
                    "title": f"{m['record_id']} — {m['equipment_id']} ({m['equipment_name']})",
                    "detail": f"[{m['status']} / {m['severity']}] {m['issue']}",
                    "source_document": m.get("source_document"),
                    "page": m.get("page"),
                }
            )
        if maint_res["results"]:
            eq_ids = sorted({m["equipment_id"] for m in maint_res["results"]})
            trav_all: List[Dict[str, Any]] = []
            for eid in eq_ids:
                tr = relationship_traversal(eid, max_hops=1, client=client, workspace_id=ws_id)
                trav_all.extend(tr["results"])
            findings["connections"] = trav_all

    elif intent == "equipment_detail" and tags:
        tag = tags[0]
        eq_res = equipment_lookup(tag, client, workspace_id=ws_id)
        add_step(
            "Equipment Lookup",
            "equipment_lookup",
            f"Looked up '{tag}' in Relate ({len(eq_res['results'])} match).",
            eq_res["cypher"],
        )
        findings["equipment"] = eq_res["results"]
        if eq_res["results"]:
            node_ids.add(tag)
            trav = relationship_traversal(tag, max_hops=1, client=client, workspace_id=ws_id)
            add_step(
                "Neighbor Traversal",
                "relationship_traversal",
                f"Found {len(trav['results'])} directly connected asset(s).",
                trav["cypher"],
            )
            findings["connected"] = trav["results"]
            for row in trav["results"]:
                node_ids.update(row.get("path_node_ids") or [])
                for rel in row.get("path_rels") or []:
                    if rel.get("edge_key"):
                        edge_ids.add(rel["edge_key"])
            maint = maintenance_lookup(equipment_ids=[tag], client=client, workspace_id=ws_id)
            add_step(
                "Maintenance Lookup",
                "maintenance_lookup",
                f"Retrieved {len(maint['results'])} maintenance record(s) for {tag}.",
                maint["cypher"],
            )
            findings["maintenance"] = maint["results"]
            for m in maint["results"]:
                node_ids.add(m["record_id"])
                edge_ids.add(f"{tag}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
                evidence.append(
                    {
                        "type": "maintenance",
                        "id": m["record_id"],
                        "title": f"{m['record_id']} ({m['status']} / {m['severity']})",
                        "detail": m["issue"],
                        "source_document": m.get("source_document"),
                        "page": m.get("page"),
                    }
                )
            saf = safety_lookup(equipment_ids=[tag], client=client, workspace_id=ws_id)
            findings["safety"] = saf["results"]
            for sn in saf["results"]:
                node_ids.add(sn["safety_id"])
                edge_ids.add(f"{tag}->HAS_SAFETY_NOTE->{sn['safety_id']}")
                evidence.append(
                    {
                        "type": "safety",
                        "id": sn["safety_id"],
                        "title": f"{sn['safety_id']} ({sn['hazard_type']} / {sn['severity']})",
                        "detail": sn["requirement"],
                        "source_document": sn.get("source_document"),
                        "page": sn.get("page"),
                    }
                )
            docs = document_retrieval(equipment_id=tag, client=client, workspace_id=ws_id)
            add_step(
                "Document Retrieval",
                "document_retrieval",
                f"Found {len(docs['results'])} linked document(s).",
                docs["cypher"],
            )
            findings["documents"] = docs["results"]
            for d in docs["results"]:
                evidence.append(
                    {
                        "type": "document",
                        "id": d["document_id"],
                        "title": d["filename"],
                        "detail": f"{d['document_type']} documenting {tag}",
                        "source_document": d["filename"],
                    }
                )

    else:
        search_term = target_type or question
        eq_res = equipment_lookup(search_term, client, workspace_id=ws_id)
        if not eq_res["results"]:
            ws_inv_clause = "{workspace_id: $workspace_id}" if ws_id else ""
            inv_query = f"MATCH (e:Equipment {ws_inv_clause}) RETURN e.id AS id, e.name AS name, e.equipment_type AS equipment_type, e.location AS location, e.status AS status ORDER BY e.id"
            all_eq = relate_graph_query(inv_query, {}, client, workspace_id=ws_id)
            add_step(
                "Graph Inventory Query",
                "relate_graph_query",
                f"Queried Relate for '{search_term}' (0 exact matches); retrieved {len(all_eq['results'])} workspace equipment items.",
                all_eq["cypher"],
            )
            findings["equipment"] = all_eq["results"]
            findings["exact_match_found"] = False
        else:
            add_step(
                "Equipment Lookup",
                "equipment_lookup",
                f"Found {len(eq_res['results'])} equipment match(es) for '{search_term}'.",
                eq_res["cypher"],
            )
            findings["equipment"] = eq_res["results"]
            findings["exact_match_found"] = True
            eq_ids = [r["id"] for r in eq_res["results"]]
            node_ids.update(eq_ids)
            maint = maintenance_lookup(equipment_ids=eq_ids, client=client, workspace_id=ws_id)
            add_step(
                "Maintenance Lookup",
                "maintenance_lookup",
                f"Retrieved {len(maint['results'])} maintenance record(s) for matched equipment.",
                maint["cypher"],
            )
            findings["maintenance"] = maint["results"]

    return {
        "steps": steps,
        "cypher_queries": cyphers,
        "highlighted_node_ids": sorted(node_ids),
        "highlighted_edge_ids": sorted(edge_ids),
        "evidence": evidence,
        "findings": findings,
    }


def _compose_deterministic_answer(state: AgentState) -> str:
    intent = state["intent"]
    findings = state.get("findings") or {}
    tags = state.get("mentioned_tags") or []

    if intent == "connected_equipment_analysis":
        anchor = (findings.get("anchor_equipment") or [None])[0]
        if not anchor:
            tag = tags[0] if tags else "the requested equipment"
            return (
                f"I could not find equipment '{tag}' in the Relate knowledge graph. "
                "Please verify the equipment tag or ingest the datasheet/P&ID containing it."
            )
        connected = findings.get("connected") or []
        maint_by_eq: Dict[str, List[Dict[str, Any]]] = {}
        for m in findings.get("connected_maintenance") or []:
            maint_by_eq.setdefault(m["equipment_id"], []).append(m)

        if not connected:
            return (
                f"Equipment {anchor['id']} ({anchor['name']}) exists in the Relate graph, "
                f"but no connected {state.get('target_type') or 'equipment'} nodes were found within 2 hops."
            )

        lines = [
            f"Based on the Relate knowledge graph, **{len(connected)}** {state.get('target_type', 'equipment').lower()}(s) are connected to **{anchor['id']} ({anchor['name']})**:"
        ]
        for row in connected:
            cid = row["connected_id"]
            cname = row["connected_name"]
            rels = row.get("path_rels") or []
            rel_desc = ", ".join(
                f"{r['type']}" + (f" (line {r['line_tag']})" if r.get("line_tag") else "")
                for r in rels
            )
            records = maint_by_eq.get(cid, [])
            if records:
                for m in records:
                    lines.append(
                        f"- **{cid} ({cname})** — connected via {rel_desc}. "
                        f"Maintenance record **{m['record_id']}** is **{m['status']}** "
                        f"(**{m['severity']}** severity): {m['issue']} "
                        f"[Recommended action: {m['recommended_action']}] "
                        f"(Source: `{m.get('source_document')}`" + (f", page {m['page']}" if m.get("page") else "") + ")."
                    )
            else:
                lines.append(
                    f"- **{cid} ({cname})** — connected via {rel_desc}. No maintenance records are currently linked in Relate."
                )

        unconnected = findings.get("unconnected_open_same_type") or []
        if unconnected:
            lines.append("")
            lines.append(f"**Additional plant note (not connected to {anchor['id']}):**")
            for m in unconnected:
                lines.append(
                    f"- **{m['equipment_id']} ({m['equipment_name']})** has an **{m['status']}** "
                    f"**{m['severity']}**-severity issue ({m['issue']}), but is **not connected to {anchor['id']}**."
                )
        return "\n".join(lines)

    if intent == "path_between":
        missing = findings.get("missing_tags") or []
        if missing:
            return (
                f"Cannot trace path because the following equipment IDs were not found in Relate: {', '.join(missing)}."
            )
        path = findings.get("path") or {}
        if not path.get("found"):
            return f"No connected path exists between {tags[0]} and {tags[1]} in the Relate graph."
        step_text = " -> ".join(
            f"{s['from']} -[{s['type']}" + (f" ({s['line_tag']})" if s.get("line_tag") else "") + f"]-> {s['to']}"
            for s in path.get("steps", [])
        )
        return f"Path found in Relate between **{tags[0]}** and **{tags[1]}**:\n\n{step_text}"

    if intent == "safety_search":
        saf_list = findings.get("safety") or []
        if not saf_list:
            return (
                "No verified safety notes or hazard requirements were found in your Relate workspace "
                "matching that query."
            )
        lines = [f"Found **{len(saf_list)}** verified safety requirement(s) in your Relate workspace:"]
        for sn in saf_list:
            lines.append(
                f"- **{sn['safety_id']}** ({sn.get('equipment_id') or 'Plant'} — "
                f"**{sn['hazard_type']}** | **{sn['severity']}** severity): {sn['requirement']} "
                f"(Source: `{sn.get('source_document')}`" + (f", page {sn['page']}" if sn.get("page") else "") + ")."
            )
        return "\n".join(lines)

    if intent == "maintenance_search":
        records = findings.get("maintenance") or []
        if not records:
            return "No maintenance records in the Relate graph matched your filter criteria."
        lines = [f"Found **{len(records)}** matching maintenance record(s) in Relate:"]
        for m in records:
            lines.append(
                f"- **{m['record_id']}** on **{m['equipment_id']} ({m['equipment_name']})**: "
                f"**{m['status']}** | **{m['severity']}** severity — {m['issue']} "
                f"(Reported {m['reported_date']}; source: `{m.get('source_document')}`"
                + (f", page {m['page']}" if m.get("page") else "")
                + ")."
            )
        return "\n".join(lines)

    if intent == "document_search":
        docs = findings.get("documents") or []
        target_tag = findings.get("target_tag")
        if not docs:
            return (
                f"No documents in Relate mention {target_tag}."
                if target_tag
                else "No matching documents were found in Relate."
            )
        header = (
            f"Documents in Relate referencing **{target_tag}** ({len(docs)}):"
            if target_tag
            else f"Documents found in Relate ({len(docs)}):"
        )
        lines = [header]
        for d in docs:
            lines.append(f"- **{d['filename']}** (`{d['document_type']}`, path: `{d['source_path']}`)")
        return "\n".join(lines)

    if intent == "equipment_detail":
        eq_list = findings.get("equipment") or []
        if not eq_list:
            return f"Equipment '{tags[0]}' was not found in the Relate graph."
        eq = eq_list[0]
        connected = findings.get("connected") or []
        maint = findings.get("maintenance") or []
        saf = findings.get("safety") or []
        docs = findings.get("documents") or []
        lines = [
            f"**{eq['id']} — {eq['name']}** ({eq['equipment_type']}, Area: {eq['location'] or 'N/A'}, Status: {eq['status']})."
        ]
        if connected:
            lines.append("Connected equipment: " + ", ".join(f"{c['connected_id']} ({c['connected_name']})" for c in connected))
        if maint:
            lines.append("Maintenance records:")
            for m in maint:
                lines.append(f"- {m['record_id']}: [{m['status']} / {m['severity']}] {m['issue']}")
        else:
            lines.append("Maintenance records: None recorded.")
        if saf:
            lines.append("Safety requirements:")
            for s in saf:
                lines.append(f"- {s['safety_id']} [{s['severity']}]: {s['requirement']}")
        if docs:
            lines.append("Supporting documents: " + ", ".join(d["filename"] for d in docs))
        return "\n".join(lines)

    eq_list = findings.get("equipment") or []
    if not findings.get("exact_match_found"):
        return (
            "I could not match a specific equipment tag or filtered query in your question, "
            f"so I retrieved the current Relate inventory ({len(eq_list)} equipment items). "
            "Try asking about specific equipment tags (e.g., T-101, P-101, F-101), paths, maintenance records, or documents."
        )
    lines = [f"Found **{len(eq_list)}** matching equipment item(s) in Relate:"]
    for eq in eq_list:
        lines.append(f"- **{eq['id']}** ({eq['name']}, {eq['equipment_type']}, {eq['location']})")
    return "\n".join(lines)


def _run_llm_agent_investigation(state: AgentState, client: RelateClient) -> Optional[Dict[str, Any]]:
    """Run LangGraph LLM tool-calling agent when an API key is configured."""
    llm = _create_llm_client()
    if llm is None:
        return None

    ws_id = state.get("workspace_id")
    collected_steps: List[Dict[str, Any]] = list(state.get("steps") or [])
    collected_cyphers: List[str] = []
    node_ids: Set[str] = set()
    edge_ids: Set[str] = set()
    evidence: List[Dict[str, Any]] = []

    @tool
    def lc_equipment_lookup(query: str) -> str:
        """Find plant equipment by ID, name, or type in the Relate graph database."""
        res = equipment_lookup(query, client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Equipment Lookup",
            "tool": "equipment_lookup",
            "summary": f"Queried equipment matching '{query}' ({len(res['results'])} result(s)).",
            "cypher": res["cypher"],
        })
        for r in res["results"]:
            node_ids.add(r["id"])
        return json.dumps(res["results"])

    @tool
    def lc_relationship_traversal(equipment_id: str, max_hops: int = 2, target_type: Optional[str] = None) -> str:
        """Traverse connected equipment from equipment_id up to max_hops in Relate."""
        res = relationship_traversal(equipment_id, max_hops=max_hops, target_type=target_type, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Relationship Traversal",
            "tool": "relationship_traversal",
            "summary": f"Traversed {max_hops} hop(s) from {equipment_id} ({len(res['results'])} connected node(s)).",
            "cypher": res["cypher"],
        })
        node_ids.add(equipment_id)
        for row in res["results"]:
            node_ids.update(row.get("path_node_ids") or [row["connected_id"]])
            for rel in row.get("path_rels") or []:
                if rel.get("edge_key"):
                    edge_ids.add(rel["edge_key"])
                evidence.append({
                    "type": "relationship",
                    "id": rel.get("edge_key") or f"{equipment_id}->{row['connected_id']}",
                    "title": f"{equipment_id} -> {row['connected_id']} ({rel.get('type')})",
                    "detail": rel.get("evidence") or f"Line {rel.get('line_tag', '')}",
                    "source_document": rel.get("source_document") or "relationships.csv",
                })
        return json.dumps(res["results"])

    @tool
    def lc_maintenance_lookup(
        equipment_ids: Optional[List[str]] = None,
        status: Optional[str] = None,
        severity: Optional[str] = None,
    ) -> str:
        """Look up maintenance records for equipment IDs, status, or severity in Relate."""
        res = maintenance_lookup(equipment_ids=equipment_ids, status=status, severity=severity, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Maintenance Lookup",
            "tool": "maintenance_lookup",
            "summary": f"Queried maintenance records ({len(res['results'])} record(s)).",
            "cypher": res["cypher"],
        })
        for m in res["results"]:
            node_ids.add(m["equipment_id"])
            node_ids.add(m["record_id"])
            edge_ids.add(f"{m['equipment_id']}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
            evidence.append({
                "type": "maintenance",
                "id": m["record_id"],
                "title": f"{m['record_id']} ({m['equipment_id']} — {m['status']} / {m['severity']})",
                "detail": m["issue"],
                "source_document": m.get("source_document"),
                "page": m.get("page"),
            })
        return json.dumps(res["results"])

    @tool
    def lc_safety_lookup(
        equipment_ids: Optional[List[str]] = None,
        severity: Optional[str] = None,
        query: Optional[str] = None,
    ) -> str:
        """Look up safety requirements and hazards in Relate."""
        res = safety_lookup(equipment_ids=equipment_ids, severity=severity, query=query, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Safety Lookup",
            "tool": "safety_lookup",
            "summary": f"Queried safety notes ({len(res['results'])} record(s)).",
            "cypher": res["cypher"],
        })
        for sn in res["results"]:
            node_ids.add(sn["safety_id"])
            if sn.get("equipment_id"):
                node_ids.add(sn["equipment_id"])
                edge_ids.add(f"{sn['equipment_id']}->HAS_SAFETY_NOTE->{sn['safety_id']}")
            evidence.append({
                "type": "safety",
                "id": sn["safety_id"],
                "title": f"{sn['safety_id']} ({sn['hazard_type']} / {sn['severity']})",
                "detail": sn["requirement"],
                "source_document": sn.get("source_document"),
                "page": sn.get("page"),
            })
        return json.dumps(res["results"])

    @tool
    def lc_document_retrieval(query: Optional[str] = None, equipment_id: Optional[str] = None) -> str:
        """Retrieve source documents from Relate by equipment_id or text query."""
        res = document_retrieval(query=query, equipment_id=equipment_id, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Document Retrieval",
            "tool": "document_retrieval",
            "summary": f"Retrieved {len(res['results'])} supporting document(s).",
            "cypher": res["cypher"],
        })
        for d in res["results"]:
            evidence.append({
                "type": "document",
                "id": d["document_id"],
                "title": d["filename"],
                "detail": d.get("extracted_text", "")[:160],
                "source_document": d["filename"],
            })
        return json.dumps(res["results"])

    @tool
    def lc_relate_graph_query(cypher: str) -> str:
        """Run a read-only Cypher query against Relate (must filter by $workspace_id)."""
        res = relate_graph_query(cypher, {}, client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Relate Cypher Query",
            "tool": "relate_graph_query",
            "summary": f"Executed read-only Cypher query ({len(res['results'])} row(s)).",
            "cypher": res["cypher"],
        })
        return json.dumps(res["results"])

    tools = [
        lc_equipment_lookup,
        lc_relationship_traversal,
        lc_maintenance_lookup,
        lc_safety_lookup,
        lc_document_retrieval,
        lc_relate_graph_query,
    ]
    tool_map = {t.name: t for t in tools}
    llm_with_tools = llm.bind_tools(tools)

    system_msg = SystemMessage(
        content=(
            "You are PlantGraph AI, an industrial engineering graph investigator backed by Relate. "
            "Always query Relate tools before answering. Never invent equipment, relationships, or maintenance records. "
            "If information is missing from the graph, explicitly say what is missing. "
            "Cite exact record IDs, severity, status, and source documents."
        )
    )
    messages: List[Any] = [system_msg, HumanMessage(content=state["question"])]

    for _ in range(5):
        ai_msg = llm_with_tools.invoke(messages)
        messages.append(ai_msg)
        if not getattr(ai_msg, "tool_calls", None):
            break
        from langchain_core.messages import ToolMessage

        for tc in ai_msg.tool_calls:
            fn = tool_map.get(tc["name"])
            output = fn.invoke(tc["args"]) if fn else json.dumps({"error": "Unknown tool"})
            messages.append(ToolMessage(content=str(output), tool_call_id=tc["id"]))

    final_text = str(messages[-1].content) if messages else ""
    if not final_text.strip():
        return None

    return {
        "mode": "llm",
        "steps": collected_steps,
        "cypher_queries": list(dict.fromkeys(collected_cyphers)),
        "highlighted_node_ids": sorted(node_ids),
        "highlighted_edge_ids": sorted(edge_ids),
        "evidence": evidence,
        "answer": final_text,
    }


def build_plantgraph_agent(client: RelateClient = relate_client):
    def investigate_node(state: AgentState) -> AgentState:
        if _has_llm_configured():
            try:
                llm_res = _run_llm_agent_investigation(state, client)
                if llm_res is not None:
                    return llm_res
            except Exception as exc:
                logger.warning("LLM agent execution failed, falling back to deterministic Relate workflow: %s", exc)

        det = _run_deterministic_investigation(state, client)
        det["mode"] = "deterministic_fallback"
        return det

    def verify_and_answer_node(state: AgentState) -> AgentState:
        # Deduplicate evidence references cleanly
        deduped_evidence: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()
        for ev in state.get("evidence") or []:
            key = f"{ev.get('type')}:{ev.get('id')}"
            if key not in seen_keys:
                seen_keys.add(key)
                deduped_evidence.append(ev)

        steps = list(state.get("steps") or [])
        steps.append(
            {
                "step": "Evidence Verification & Answer Synthesis",
                "tool": "evidence_verifier",
                "summary": (
                    f"Verified {len(deduped_evidence)} evidence item(s), "
                    f"{len(state.get('highlighted_node_ids') or [])} graph node(s), and "
                    f"{len(state.get('highlighted_edge_ids') or [])} relationship(s)."
                ),
                "cypher": None,
            }
        )

        answer = state.get("answer")
        if not answer:
            answer = _compose_deterministic_answer(state)

        return {
            "evidence": deduped_evidence,
            "steps": steps,
            "answer": answer,
        }

    workflow = StateGraph(AgentState)
    workflow.add_node("understand_intent", _understand_intent)
    workflow.add_node("investigate_graph", investigate_node)
    workflow.add_node("verify_and_answer", verify_and_answer_node)

    workflow.add_edge(START, "understand_intent")
    workflow.add_edge("understand_intent", "investigate_graph")
    workflow.add_edge("investigate_graph", "verify_and_answer")
    workflow.add_edge("verify_and_answer", END)

    return workflow.compile()


def run_agent_query(
    question: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
) -> AgentQueryResponse:
    app = build_plantgraph_agent(client)
    result = app.invoke({"question": question, "workspace_id": workspace_id})
    graph_context = get_full_graph(
        client,
        include_documents=False,
        include_maintenance=True,
        include_safety=True,
        workspace_id=workspace_id,
    )

    return AgentQueryResponse(
        question=question,
        answer=result["answer"],
        mode=result.get("mode", "deterministic_fallback"),
        steps=[AgentStep(**s) for s in (result.get("steps") or [])],
        cypher_queries=result.get("cypher_queries") or [],
        highlighted_node_ids=result.get("highlighted_node_ids") or [],
        highlighted_edge_ids=result.get("highlighted_edge_ids") or [],
        evidence=[EvidenceReference(**e) for e in (result.get("evidence") or [])],
        graph_context=graph_context,
    )
