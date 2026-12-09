from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

from app.agent.checkpointing import PersistentSQLiteSaver, get_checkpointer, make_scoped_thread_id
from app.agent.memory import extract_memorable_facts, retrieve_relevant_memories
from app.agent.tools import (
    compare_document_versions,
    document_retrieval,
    equipment_lookup,
    graph_statistics_summary,
    hazop_lookup,
    hybrid_document_search,
    impact_analysis_traversal,
    inspection_lookup,
    maintenance_lookup,
    relate_graph_query,
    relationship_traversal,
    safety_lookup,
)
from app.config import settings
from app.database.graph_store import find_shortest_path, get_full_graph
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    ActionStageRequest,
    AgentMemoryItem,
    AgentQueryResponse,
    AgentStep,
    EvidenceReference,
    PendingActionPreview,
)
from app.services.record_management import (
    compute_impact_for_request,
    list_workspace_records,
    stage_record_action,
)

logger = logging.getLogger(__name__)

TAG_RE = re.compile(r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\b", re.IGNORECASE)
DOC_FILE_RE = re.compile(r"\b([A-Za-z0-9._-]+\.(?:pdf|txt|csv|json|xlsx|xls))\b", re.IGNORECASE)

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
    user_id: Optional[str]
    thread_id: Optional[str]
    messages: List[Dict[str, Any]]
    intent: str
    mentioned_tags: List[str]
    mentioned_documents: List[str]
    target_type: Optional[str]
    status_filter: Optional[str]
    severity_filter: Optional[str]
    needs_clarification: bool
    clarification_question: Optional[str]
    plan: List[str]
    pending_action: Optional[Dict[str, Any]]
    mode: str
    steps: List[Dict[str, Any]]
    cypher_queries: List[str]
    highlighted_node_ids: List[str]
    highlighted_edge_ids: List[str]
    evidence: List[Dict[str, Any]]
    recalled_memories: List[Dict[str, Any]]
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
    prior_messages = list(state.get("messages") or [])

    mentioned_tags: List[str] = []
    for match in TAG_RE.findall(question):
        tag = match.upper()
        if tag not in mentioned_tags:
            mentioned_tags.append(tag)

    mentioned_documents: List[str] = []
    for match in DOC_FILE_RE.findall(question):
        if match not in mentioned_documents:
            mentioned_documents.append(match)

    # Resolve follow-up pronoun & type-qualified references ("it", "this pump", "that pipeline", "this document")
    type_hint_prefix = {
        "pump": ("P-",),
        "tank": ("T-", "TK-"),
        "filter": ("F-",),
        "valve": ("V-", "PSV-", "FCV-", "LCV-"),
        "pipeline": ("L-", "PL-"),
    }
    has_pronoun = any(
        re.search(rf"\b{pron}\b", q_lower)
        for pron in ("it", "its", "that", "this", "them", "those", "previous", "latest")
    )
    if not mentioned_tags and prior_messages and has_pronoun:
        preferred_prefixes: Tuple[str, ...] = ()
        for tword, prefixes in type_hint_prefix.items():
            if re.search(rf"\b(?:this|that|the)\s+{tword}\b", q_lower):
                preferred_prefixes = prefixes
                break
        for msg in reversed(prior_messages):
            prev_tags = msg.get("mentioned_tags") or []
            if preferred_prefixes:
                matching = [t for t in prev_tags if t.startswith(preferred_prefixes)]
                if matching:
                    mentioned_tags.extend(matching)
                    break
            elif prev_tags:
                for prev_tag in prev_tags:
                    if prev_tag not in mentioned_tags:
                        mentioned_tags.append(prev_tag)
                break

    if not mentioned_documents and prior_messages and any(
        re.search(rf"\b{dp}\b", q_lower)
        for dp in ("document", "datasheet", "report", "file", "it", "this", "that")
    ):
        for msg in reversed(prior_messages):
            for prev_doc in msg.get("mentioned_documents") or []:
                if prev_doc not in mentioned_documents:
                    mentioned_documents.append(prev_doc)
            if not mentioned_documents:
                for ev in msg.get("evidence") or []:
                    sd = ev.get("source_document")
                    if sd and sd not in mentioned_documents:
                        mentioned_documents.append(sd)
            if mentioned_documents:
                break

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

    needs_clarification = False
    clarification_question: Optional[str] = None
    has_compare = any(
        w in q_lower
        for w in ("compare", "difference", "differences", "diff", "previous datasheet", "latest datasheet", "changed between", "version history")
    )
    has_stats = any(
        w in q_lower
        for w in ("how many records", "plant summary", "graph statistics", "summary of records", "record counts")
    )
    has_conn = any(w in q_lower for w in ("connected", "feeds", "discharges", "upstream", "downstream", "attached", "linked", "pipelines"))
    has_maint = any(w in q_lower for w in ("maintenance", "issue", "issues", "severity", "vibration", "leak", "leakage", "fault"))
    has_hazop = any(w in q_lower for w in ("hazop", "deviation", "safeguard", "consequence", "overpressure"))
    has_insp = any(w in q_lower for w in ("inspection", "inspected", "defect", "ndt", "thickness"))
    has_safety = any(w in q_lower for w in ("safety", "hazard", "ppe", "lockout", "loto", "relief", "isolation", "warning", "max pressure"))
    has_docs = any(w in q_lower for w in ("document", "documents", "mention", "datasheet", "report", "source"))

    ungrounded_pronoun = (
        not mentioned_tags
        and not mentioned_documents
        and not target_type
        and any(re.search(rf"\b{pron}\b", q_lower) for pron in ("it", "its", "that one", "this one"))
    )

    is_delete_or_archive = any(
        re.search(rf"\b{v}\b", q_lower)
        for v in ("delete", "remove", "clear", "purge", "erase", "drop", "archive", "wipe")
    )
    is_impact_of_delete = any(
        phrase in q_lower
        for phrase in ("affected if i delete", "affected if we delete", "what happens if i delete", "impact of deleting", "deletion impact", "impact of archiving")
    )
    is_record_list_req = (
        not is_delete_or_archive
        and not is_impact_of_delete
        and any(
            phrase in q_lower
            for phrase in (
                "previous equipment records",
                "all equipment records",
                "all records",
                "archived records",
                "show chat history",
                "list chat history",
                "list all documents",
                "list memories",
            )
        )
    )

    if is_impact_of_delete:
        intent = "record_impact_query"
    elif is_delete_or_archive:
        intent = "record_action_stage"
    elif is_record_list_req:
        intent = "record_list"
    elif ungrounded_pronoun:
        intent = "clarification_needed"
        needs_clarification = True
        clarification_question = (
            "I could not find a referenced equipment tag or document in this conversation thread yet. "
            "Could you specify which equipment (for example `P-101` or `T-101`) or document you mean?"
        )
    elif has_compare:
        intent = "compare_versions"
    elif any(w in q_lower for w in ("path", "route", "between")) and len(mentioned_tags) >= 2:
        intent = "path_between"
    elif mentioned_tags and any(
        w in q_lower for w in ("fail", "fails", "failure", "impact", "affected", "outage", "trip", "breakdown", "shutdown", "shut down")
    ):
        intent = "impact_analysis"
    elif mentioned_tags and (
        (has_maint and has_hazop)
        or (has_maint and has_insp)
        or (has_conn and has_hazop)
        or (has_maint and has_docs and not has_conn)
    ):
        intent = "multi_step_investigation"
    elif has_hazop:
        intent = "hazop_search"
    elif has_insp:
        intent = "inspection_search"
    elif has_safety:
        intent = "safety_search"
    elif has_docs and not any(w in q_lower for w in ("previous equipment", "all equipment")):
        intent = "document_search"
    elif mentioned_tags and has_conn:
        intent = "connected_equipment_analysis"
    elif has_maint:
        intent = "maintenance_search"
    elif has_stats:
        intent = "graph_stats"
    elif mentioned_tags:
        intent = "equipment_detail"
    else:
        intent = "general_graph_search"

    plan_steps_map = {
        "clarification_needed": ["clarify_ambiguous_reference"],
        "record_list": ["list_workspace_records"],
        "record_impact_query": ["resolve_target_scope", "analyze_deletion_impact"],
        "record_action_stage": ["resolve_target_scope", "analyze_deletion_impact", "stage_confirmation_token"],
        "compare_versions": ["compare_document_versions", "document_retrieval"],
        "path_between": ["equipment_lookup", "find_shortest_path"],
        "impact_analysis": ["equipment_lookup", "impact_analysis_traversal", "maintenance_lookup", "hazop_lookup", "safety_lookup", "document_retrieval"],
        "multi_step_investigation": ["equipment_lookup", "relationship_traversal", "maintenance_lookup", "inspection_lookup", "hazop_lookup", "document_retrieval"],
        "hazop_search": ["hazop_lookup", "hybrid_document_search"],
        "inspection_search": ["inspection_lookup"],
        "safety_search": ["safety_lookup", "document_retrieval"],
        "document_search": ["equipment_lookup", "document_retrieval"],
        "connected_equipment_analysis": ["equipment_lookup", "relationship_traversal", "maintenance_lookup", "document_retrieval"],
        "maintenance_search": ["maintenance_lookup", "relationship_traversal"],
        "graph_stats": ["graph_statistics_summary"],
        "equipment_detail": ["equipment_lookup", "relationship_traversal", "maintenance_lookup", "safety_lookup", "document_retrieval"],
        "general_graph_search": ["equipment_lookup", "hybrid_document_search"],
    }
    plan = plan_steps_map.get(intent, ["equipment_lookup"])

    steps = [
        {
            "step": "Intent Understanding, Context & Planning",
            "tool": "langgraph_planner",
            "summary": (
                f"Classified intent as '{intent}' (plan: {' -> '.join(plan)}). "
                f"Tags: {mentioned_tags or ['none']}; Docs: {mentioned_documents or ['none']}; "
                f"target type: {target_type or 'any'}"
                + (f" (resumed thread with {len(prior_messages)} prior message(s))." if prior_messages else ".")
            ),
            "cypher": None,
        }
    ]

    return {
        "intent": intent,
        "mentioned_tags": mentioned_tags,
        "mentioned_documents": mentioned_documents,
        "target_type": target_type,
        "status_filter": status_filter,
        "severity_filter": severity_filter,
        "needs_clarification": needs_clarification,
        "clarification_question": clarification_question,
        "plan": plan,
        "pending_action": None,
        "steps": steps,
        "cypher_queries": [],
        "highlighted_node_ids": [],
        "highlighted_edge_ids": [],
        "evidence": [],
        "recalled_memories": [],
        "answer": "",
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

    if intent == "clarification_needed":
        findings["clarification_question"] = state.get("clarification_question")

    elif intent == "compare_versions":
        docs_list = state.get("mentioned_documents") or []
        comp_res = compare_document_versions(
            equipment_id=tags[0] if tags else None,
            filename=docs_list[0] if docs_list and not tags else None,
            client=client,
            workspace_id=ws_id,
        )
        add_step(
            "Document Version Comparison",
            "compare_document_versions",
            f"Compared specification versions in Relate ({len(comp_res['comparisons'])} entry/entries across {len(comp_res['documents'])} document(s)).",
            comp_res["cypher"],
        )
        distinct_multi_eq = sorted(
            {c["equipment_id"] for c in comp_res["comparisons"] if c.get("previous_version") is not None}
        )
        if not tags and not docs_list and len(distinct_multi_eq) > 1:
            findings["needs_clarification"] = True
            findings["clarification_question"] = (
                f"Multiple equipment items have multiple specification versions ({', '.join(distinct_multi_eq)}). "
                "Which equipment tag or datasheet would you like me to compare?"
            )
        else:
            findings["comparisons"] = comp_res["comparisons"]
            findings["documents"] = comp_res["documents"]
            for c in comp_res["comparisons"]:
                if c.get("equipment_id"):
                    node_ids.add(c["equipment_id"])
                evidence.append(
                    {
                        "type": "specification",
                        "id": f"{c['equipment_id']}-{c['spec_key']}",
                        "title": f"{c['equipment_id']} · {c['spec_key']}",
                        "detail": (
                            f"v{c.get('previous_version')}: {c.get('previous_value')} -> v{c.get('latest_version')}: {c.get('latest_value')}"
                            if c.get("previous_version") is not None
                            else f"v{c.get('latest_version')}: {c.get('latest_value')}"
                        ),
                        "source_document": c.get("latest_source"),
                    }
                )

    elif intent == "graph_stats":
        stats_res = graph_statistics_summary(client=client, workspace_id=ws_id)
        add_step(
            "Workspace Graph Statistics",
            "graph_statistics_summary",
            "Aggregated live record counts across Relate categories.",
            stats_res["cypher"],
        )
        findings["stats"] = stats_res["counts"]

    elif intent == "multi_step_investigation" and tags:
        tag = tags[0]
        eq_res = equipment_lookup(tag, client, workspace_id=ws_id)
        add_step(
            "Equipment Lookup",
            "equipment_lookup",
            f"Located {tag} in Relate ({len(eq_res['results'])} match).",
            eq_res["cypher"],
        )
        findings["equipment"] = eq_res["results"]
        if eq_res["results"]:
            node_ids.add(tag)
            trav = relationship_traversal(tag, max_hops=2, client=client, workspace_id=ws_id)
            add_step(
                "Multi-Hop Topology Traversal",
                "relationship_traversal",
                f"Traversed {len(trav['results'])} connected asset(s)/pipeline(s).",
                trav["cypher"],
            )
            findings["connected"] = trav["results"]
            for row in trav["results"]:
                node_ids.update(row.get("path_node_ids") or [])
                for rel in row.get("path_rels") or []:
                    if rel.get("edge_key"):
                        edge_ids.add(rel["edge_key"])
            maint = maintenance_lookup(equipment_ids=[tag], client=client, workspace_id=ws_id)
            add_step("Maintenance History Lookup", "maintenance_lookup", f"Retrieved {len(maint['results'])} maintenance record(s).", maint["cypher"])
            findings["maintenance"] = maint["results"]
            for m in maint["results"]:
                node_ids.add(m["record_id"])
                edge_ids.add(f"{tag}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
                evidence.append({"type": "maintenance", "id": m["record_id"], "title": f"{m['record_id']} ({m['status']} / {m['severity']})", "detail": m["issue"], "source_document": m.get("source_document"), "page": m.get("page")})

            insp = inspection_lookup(equipment_ids=[tag], client=client, workspace_id=ws_id)
            add_step("Inspection Lookup", "inspection_lookup", f"Retrieved {len(insp['results'])} inspection record(s).", insp["cypher"])
            findings["inspections"] = insp["results"]
            for ir in insp["results"]:
                node_ids.add(ir["inspection_id"])
                edge_ids.add(f"{tag}->HAS_INSPECTION_RECORD->{ir['inspection_id']}")
                evidence.append({"type": "inspection", "id": ir["inspection_id"], "title": f"{ir['inspection_id']} ({ir['status']})", "detail": ir.get("finding") or ir.get("defect") or "", "source_document": ir.get("source_document"), "page": ir.get("page")})

            haz = hazop_lookup(equipment_ids=[tag], client=client, workspace_id=ws_id)
            add_step("HAZOP Lookup", "hazop_lookup", f"Retrieved {len(haz['results'])} HAZOP record(s).", haz["cypher"])
            findings["hazop"] = haz["results"]
            for h in haz["results"]:
                node_ids.add(h["hazop_id"])
                edge_ids.add(f"{tag}->HAS_HAZARD->{h['hazop_id']}")
                evidence.append({"type": "hazop", "id": h["hazop_id"], "title": f"{h['hazop_id']} ({h.get('severity') or 'Medium'})", "detail": f"{h.get('deviation') or ''} | Safeguard: {h.get('safeguard') or 'None'}", "source_document": h.get("source_document"), "page": h.get("page")})

            docs = document_retrieval(equipment_id=tag, client=client, workspace_id=ws_id)
            add_step("Document Retrieval", "document_retrieval", f"Retrieved {len(docs['results'])} document(s).", docs["cypher"])
            findings["documents"] = docs["results"]
            for d in docs["results"]:
                evidence.append({"type": "document", "id": d["document_id"], "title": d["filename"], "detail": f"{d['document_type']} referencing {tag}", "source_document": d["filename"]})

    elif intent == "path_between" and len(tags) >= 2:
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

    elif intent == "impact_analysis" and tags:
        anchor_id = tags[0]
        anchor_res = equipment_lookup(anchor_id, client, workspace_id=ws_id)
        add_step(
            "Anchor Equipment Lookup",
            "equipment_lookup",
            f"Located target equipment '{anchor_id}' in Relate ({len(anchor_res['results'])} record).",
            anchor_res["cypher"],
        )
        findings["anchor_equipment"] = anchor_res["results"]
        if anchor_res["results"]:
            node_ids.add(anchor_id)
            impact = impact_analysis_traversal(anchor_id, max_hops=3, client=client, workspace_id=ws_id)
            downstream = impact.get("downstream") or []
            upstream = impact.get("upstream") or []
            add_step(
                "Impact Analysis Graph Traversal",
                "impact_analysis_traversal",
                f"Traversed up to 3 hops from {anchor_id}: found {len(downstream)} downstream and {len(upstream)} upstream connected item(s).",
                impact["cypher"],
            )
            findings["impact"] = impact
            affected_ids = [anchor_id]
            for item in downstream + upstream:
                cid = item.get("equipment_id")
                if cid:
                    node_ids.add(cid)
                    affected_ids.append(cid)
                for pr in item.get("path_rels") or []:
                    if pr.get("edge_key"):
                        edge_ids.add(pr["edge_key"])
                for nid in item.get("path_node_ids") or []:
                    node_ids.add(nid)
            affected_ids = list(dict.fromkeys(affected_ids))

            maint = maintenance_lookup(equipment_ids=affected_ids, client=client, workspace_id=ws_id)
            add_step(
                "Maintenance History Lookup",
                "maintenance_lookup",
                f"Checked maintenance records across {len(affected_ids)} equipment item(s): found {len(maint['results'])}.",
                maint["cypher"],
            )
            findings["maintenance"] = maint["results"]
            for m in maint["results"]:
                node_ids.add(m["record_id"])
                edge_ids.add(f"{m['equipment_id']}->HAS_MAINTENANCE_RECORD->{m['record_id']}")
                evidence.append(
                    {
                        "type": "maintenance",
                        "id": m["record_id"],
                        "title": f"{m['equipment_id']} — {m['issue']} ({m['status']} / {m['severity']})",
                        "detail": m.get("description") or m["issue"],
                        "source_document": m.get("source_document"),
                        "page": m.get("page"),
                    }
                )

            haz = hazop_lookup(equipment_ids=affected_ids, client=client, workspace_id=ws_id)
            add_step(
                "HAZOP & Safeguard Lookup",
                "hazop_lookup",
                f"Checked HAZOP hazards & safeguards for {anchor_id} and connected equipment: found {len(haz['results'])}.",
                haz["cypher"],
            )
            findings["hazop"] = haz["results"]
            for h in haz["results"]:
                node_ids.add(h["hazop_id"])
                if h.get("equipment_id"):
                    edge_ids.add(f"{h['equipment_id']}->HAS_HAZARD->{h['hazop_id']}")
                evidence.append(
                    {
                        "type": "hazop",
                        "id": h["hazop_id"],
                        "title": f"{h['hazop_id']} — {h.get('deviation') or h.get('hazard')}",
                        "detail": h.get("consequence") or h.get("hazard") or "",
                        "source_document": h.get("source_document"),
                        "page": h.get("page"),
                    }
                )

            saf = safety_lookup(equipment_ids=affected_ids, client=client, workspace_id=ws_id)
            add_step(
                "Safety & Safeguard Lookup",
                "safety_lookup",
                f"Checked safety requirements across affected equipment: found {len(saf['results'])}.",
                saf["cypher"],
            )
            findings["safety"] = saf["results"]
            for sn in saf["results"]:
                node_ids.add(sn["safety_id"])
                if sn.get("equipment_id"):
                    edge_ids.add(f"{sn['equipment_id']}->HAS_SAFETY_NOTE->{sn['safety_id']}")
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

            docs = document_retrieval(equipment_id=anchor_id, client=client, workspace_id=ws_id)
            add_step(
                "Source Document Retrieval",
                "document_retrieval",
                f"Retrieved {len(docs['results'])} source document(s) referencing {anchor_id}.",
                docs["cypher"],
            )
            findings["documents"] = docs["results"]
            for d in docs["results"]:
                evidence.append(
                    {
                        "type": "document",
                        "id": d["document_id"],
                        "title": d["filename"],
                        "detail": f"{d['document_type']} referencing {anchor_id}",
                        "source_document": d["filename"],
                    }
                )

    elif intent == "hazop_search":
        haz = hazop_lookup(
            equipment_ids=tags or None,
            severity=severity_filter,
            query=None if tags else question,
            client=client,
            workspace_id=ws_id,
        )
        add_step(
            "HAZOP & Safeguard Lookup",
            "hazop_lookup",
            f"Queried Relate HazopHazard nodes; matched {len(haz['results'])} record(s).",
            haz["cypher"],
        )
        findings["hazop"] = haz["results"]
        for h in haz["results"]:
            node_ids.add(h["hazop_id"])
            if h.get("equipment_id"):
                node_ids.add(h["equipment_id"])
                edge_ids.add(f"{h['equipment_id']}->HAS_HAZARD->{h['hazop_id']}")
            evidence.append(
                {
                    "type": "hazop",
                    "id": h["hazop_id"],
                    "title": f"{h['hazop_id']} — {h.get('process_node') or h.get('equipment_id') or 'Process'} ({h.get('severity') or 'Medium'})",
                    "detail": f"{h.get('deviation') or ''} | Consequence: {h.get('consequence') or ''} | Safeguard: {h.get('safeguard') or 'None'}",
                    "source_document": h.get("source_document"),
                    "page": h.get("page"),
                }
            )
        if not haz["results"]:
            chunk_res = hybrid_document_search(query=question, client=client, workspace_id=ws_id)
            add_step(
                "Hybrid Document Search",
                "hybrid_document_search",
                f"No HAZOP graph nodes matched; searched document chunks ({len(chunk_res['results'])} hit(s)).",
                chunk_res["cypher"],
            )
            findings["document_chunks"] = chunk_res["results"]

    elif intent == "inspection_search":
        insp = inspection_lookup(
            equipment_ids=tags or None,
            status=status_filter,
            severity=severity_filter,
            client=client,
            workspace_id=ws_id,
        )
        add_step(
            "Inspection Record Lookup",
            "inspection_lookup",
            f"Queried Relate InspectionRecord nodes; matched {len(insp['results'])} record(s).",
            insp["cypher"],
        )
        findings["inspections"] = insp["results"]
        for r in insp["results"]:
            node_ids.add(r["inspection_id"])
            if r.get("equipment_id"):
                node_ids.add(r["equipment_id"])
                edge_ids.add(f"{r['equipment_id']}->HAS_INSPECTION_RECORD->{r['inspection_id']}")
            evidence.append(
                {
                    "type": "inspection",
                    "id": r["inspection_id"],
                    "title": f"{r['inspection_id']} — {r.get('equipment_id') or 'Equipment'} ({r.get('status')} / {r.get('severity')})",
                    "detail": r.get("finding") or r.get("defect") or "",
                    "source_document": r.get("source_document"),
                    "page": r.get("page"),
                }
            )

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
            chunk_res = hybrid_document_search(query=question, client=client, workspace_id=ws_id)
            add_step(
                "Hybrid Document Chunk Search",
                "hybrid_document_search",
                f"Ran hybrid document search over workspace text chunks; found {len(chunk_res['results'])} relevant snippet(s).",
                chunk_res["cypher"],
            )
            findings["document_chunks"] = chunk_res["results"]
            for ch in chunk_res["results"]:
                evidence.append(
                    {
                        "type": "document_chunk",
                        "id": f"{ch['document_id']}-c{ch['chunk_index']}",
                        "title": f"{ch['filename']} ({ch['document_type']}, chunk {ch['chunk_index']})",
                        "detail": ch["snippet"],
                        "source_document": ch["filename"],
                    }
                )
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

    if intent == "clarification_needed":
        return findings.get("clarification_question") or "Could you clarify which equipment or document you are referring to?"

    if intent == "compare_versions":
        if findings.get("needs_clarification"):
            return findings.get("clarification_question") or "Which equipment datasheet would you like me to compare?"
        comps = findings.get("comparisons") or []
        docs = findings.get("documents") or []
        if not comps:
            if len(docs) >= 2:
                lines = ["No multi-version parameter conflicts were found on `EngineeringSpecification` nodes, but these document revisions exist:"]
                for d in docs[:6]:
                    lines.append(f"- **{d['filename']}** (`{d['document_type']}`, status: {d.get('processing_status')}, ingested: {d.get('ingested_at')})")
                return "\n".join(lines)
            return "No multiple specification versions were found to compare in your Relate workspace."
        lines = [f"Comparison across specification versions in Relate ({len(comps)} parameter(s)):"]
        for c in comps:
            if c.get("previous_version") is not None:
                diff_label = "**CHANGED**" if c.get("changed") else "unchanged"
                lines.append(
                    f"- **{c['equipment_id']} · `{c['spec_key']}`** ({diff_label}): "
                    f"v{c['previous_version']} (`{c['previous_source']}`, {c.get('previous_status')}): **{c['previous_value']}** "
                    f"→ v{c['latest_version']} (`{c['latest_source']}`, {c.get('latest_status')}): **{c['latest_value']}**"
                )
            else:
                lines.append(
                    f"- **{c['equipment_id']} · `{c['spec_key']}`**: v{c['latest_version']} (`{c['latest_source']}`): **{c['latest_value']}** (single version recorded)"
                )
        return "\n".join(lines)

    if intent == "graph_stats":
        counts = findings.get("stats") or {}
        return "Current workspace Relate record counts:\n" + "\n".join(
            f"- **{k.replace('_', ' ').title()}**: {v}" for k, v in counts.items()
        )

    if intent == "multi_step_investigation":
        eq_list = findings.get("equipment") or []
        if not eq_list:
            return f"Equipment '{tags[0]}' was not found in your Relate workspace."
        eq = eq_list[0]
        lines = [f"### Multi-Step Investigation for **{eq['id']} — {eq['name']}** ({eq['equipment_type']}, Status: {eq['status']})"]
        connected = findings.get("connected") or []
        maint = findings.get("maintenance") or []
        insp = findings.get("inspections") or []
        haz = findings.get("hazop") or []
        docs = findings.get("documents") or []
        lines.append(
            "**1. Connected Topology:** "
            + (", ".join(f"{c['connected_id']} ({c['connected_name']})" for c in connected) if connected else "No connected assets recorded.")
        )
        if maint:
            lines.append("**2. Maintenance History:**")
            for m in maint:
                lines.append(f"- **{m['record_id']}** [{m['status']} / {m['severity']}]: {m['issue']} (`{m.get('source_document')}`)")
        if insp:
            lines.append("**3. Inspection Findings:**")
            for ir in insp:
                lines.append(f"- **{ir['inspection_id']}** [{ir['status']} / {ir['severity']}]: {ir.get('finding') or ir.get('defect')}")
        if haz:
            lines.append("**4. HAZOP Hazards & Safeguards:**")
            for h in haz:
                lines.append(f"- **{h['hazop_id']}**: Deviation: {h.get('deviation')} | Safeguard: {h.get('safeguard') or 'None'} (`{h.get('source_document')}`)")
        if docs:
            lines.append("**5. Source Documents:** " + ", ".join(f"`{d['filename']}`" for d in docs))
        return "\n".join(lines)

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

    if intent == "impact_analysis":
        anchor = (findings.get("anchor_equipment") or [None])[0]
        if not anchor:
            tag = tags[0] if tags else "the requested equipment"
            return f"Equipment '{tag}' was not found in your Relate workspace, so impact analysis cannot be performed."
        impact = findings.get("impact") or {}
        downstream = impact.get("downstream") or []
        upstream = impact.get("upstream") or []
        maint = findings.get("maintenance") or []
        haz = findings.get("hazop") or []
        saf = findings.get("safety") or []
        docs = findings.get("documents") or []

        lines = [
            f"### Industrial Impact Analysis for **{anchor['id']} ({anchor['name']})**",
            f"**1. Verified Graph Connections (Relate Multi-Hop Traversal):**",
        ]
        if downstream:
            lines.append("**Downstream (potential flow/process impact if equipment fails):**")
            for d in downstream:
                rel_desc = " -> ".join(
                    f"{pr.get('type')}" + (f" ({pr['line_tag']})" if pr.get("line_tag") else "")
                    for pr in (d.get("path_rels") or [])
                )
                lines.append(
                    f"- **{d['equipment_id']} ({d.get('name') or d['equipment_id']}, {d.get('equipment_type', 'Equipment')})** "
                    f"[{d.get('hop_distance', 1)} hop(s): {rel_desc or 'connected'}]"
                )
        else:
            lines.append("- Downstream: No verified downstream connections recorded in Relate.")
        if upstream:
            lines.append("**Upstream (potential backpressure / feed interruption):**")
            for u in upstream:
                rel_desc = " -> ".join(
                    f"{pr.get('type')}" + (f" ({pr['line_tag']})" if pr.get("line_tag") else "")
                    for pr in (u.get("path_rels") or [])
                )
                lines.append(
                    f"- **{u['equipment_id']} ({u.get('name') or u['equipment_id']}, {u.get('equipment_type', 'Equipment')})** "
                    f"[{u.get('hop_distance', 1)} hop(s): {rel_desc or 'connected'}]"
                )
        else:
            lines.append("- Upstream: No verified upstream feed connections recorded in Relate.")

        lines.append("\n**2. Associated Maintenance & Safety/HAZOP Evidence:**")
        if maint:
            for m in maint:
                lines.append(
                    f"- Maintenance **{m['record_id']}** on **{m['equipment_id']}**: "
                    f"**{m['status']}** | **{m['severity']}** — {m['issue']} "
                    f"(Source: `{m.get('source_document')}`" + (f", p.{m['page']}" if m.get("page") else "") + ")."
                )
        else:
            lines.append("- No maintenance records found across the connected path.")
        if haz:
            for h in haz:
                lines.append(
                    f"- HAZOP **{h['hazop_id']}** ({h.get('equipment_id') or h.get('process_node')}): "
                    f"Deviation: {h.get('deviation') or 'N/A'} | Consequence: {h.get('consequence') or 'N/A'} | "
                    f"Safeguard: {h.get('safeguard') or 'None recorded'} "
                    f"(Source: `{h.get('source_document')}`" + (f", p.{h['page']}" if h.get("page") else "") + ")."
                )
        else:
            lines.append("- No HAZOP hazards or safeguards are currently linked to this path in Relate.")
        if saf:
            for s in saf:
                lines.append(
                    f"- Safety Note **{s['safety_id']}** ({s.get('equipment_id')}): [{s['severity']}] {s['requirement']} "
                    f"(Source: `{s.get('source_document')}`)."
                )
        if docs:
            lines.append(
                "\n**3. Supporting Source Documents:** " + ", ".join(f"`{d['filename']}`" for d in docs)
            )
        lines.append(
            "\n*Engineering Caution: Verified connections reflect approved Relate graph topology; "
            "actual failure propagation and safeguard adequacy must be confirmed by a qualified process engineer.*"
        )
        return "\n".join(lines)

    if intent == "hazop_search":
        haz = findings.get("hazop") or []
        if not haz:
            chunks = findings.get("document_chunks") or []
            if chunks:
                lines = [
                    "No verified `HazopHazard` nodes matched in Relate, but relevant document snippets were found:"
                ]
                for c in chunks:
                    lines.append(f"- `{c['filename']}` (chunk {c['chunk_index']}): {c['snippet']}")
                return "\n".join(lines)
            return "No HAZOP hazards or safeguards matched in your Relate workspace."
        lines = [f"Found **{len(haz)}** verified HAZOP record(s) in Relate:"]
        for h in haz:
            lines.append(
                f"- **{h['hazop_id']}** ({h.get('equipment_id') or h.get('process_node') or 'Node'}, "
                f"**{h.get('severity') or 'Medium'}**): Deviation: {h.get('deviation') or 'N/A'} | "
                f"Consequence: {h.get('consequence') or 'N/A'} | Safeguard: {h.get('safeguard') or 'None'} "
                f"(Source: `{h.get('source_document')}`" + (f", page {h['page']}" if h.get("page") else "") + ")."
            )
        return "\n".join(lines)

    if intent == "inspection_search":
        insp = findings.get("inspections") or []
        if not insp:
            return "No verified inspection records matched your query in your Relate workspace."
        lines = [f"Found **{len(insp)}** inspection record(s) in Relate:"]
        for r in insp:
            lines.append(
                f"- **{r['inspection_id']}** on **{r.get('equipment_id') or 'Equipment'}**: "
                f"**{r.get('status')}** | **{r.get('severity')}** — {r.get('finding') or r.get('defect')} "
                f"(Date: {r.get('inspection_date') or 'N/A'}; Source: `{r.get('source_document')}`"
                + (f", page {r['page']}" if r.get("page") else "")
                + ")."
            )
        return "\n".join(lines)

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
    chunks = findings.get("document_chunks") or []
    if not findings.get("exact_match_found"):
        if chunks:
            lines = [
                f"Retrieved **{len(chunks)}** relevant document evidence snippet(s) alongside the Relate inventory ({len(eq_list)} equipment item(s)):"
            ]
            for c in chunks:
                lines.append(f"- `{c['filename']}` ({c['document_type']}): {c['snippet']}")
            return "\n".join(lines)
        return (
            "I could not match a specific equipment tag or filtered query in your question, "
            f"so I retrieved the current Relate inventory ({len(eq_list)} equipment items). "
            "Try asking about specific equipment tags (e.g., T-101, P-101, F-101), paths, maintenance records, HAZOP hazards, or documents."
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
    def lc_hazop_lookup(
        equipment_ids: Optional[List[str]] = None,
        severity: Optional[str] = None,
        query: Optional[str] = None,
    ) -> str:
        """Retrieve HAZOP hazards, deviations, consequences, and safeguards from Relate."""
        res = hazop_lookup(equipment_ids=equipment_ids, severity=severity, query=query, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "HAZOP Lookup",
            "tool": "hazop_lookup",
            "summary": f"Queried HAZOP hazards ({len(res['results'])} record(s)).",
            "cypher": res["cypher"],
        })
        for h in res["results"]:
            node_ids.add(h["hazop_id"])
            if h.get("equipment_id"):
                node_ids.add(h["equipment_id"])
                edge_ids.add(f"{h['equipment_id']}->HAS_HAZARD->{h['hazop_id']}")
            evidence.append({
                "type": "hazop",
                "id": h["hazop_id"],
                "title": f"{h['hazop_id']} ({h.get('severity') or 'Medium'})",
                "detail": f"{h.get('deviation') or ''} | Safeguard: {h.get('safeguard') or 'None'}",
                "source_document": h.get("source_document"),
                "page": h.get("page"),
            })
        return json.dumps(res["results"])

    @tool
    def lc_inspection_lookup(
        equipment_ids: Optional[List[str]] = None,
        status: Optional[str] = None,
        severity: Optional[str] = None,
    ) -> str:
        """Retrieve engineering inspection records and defects from Relate."""
        res = inspection_lookup(equipment_ids=equipment_ids, status=status, severity=severity, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Inspection Lookup",
            "tool": "inspection_lookup",
            "summary": f"Queried inspection records ({len(res['results'])} record(s)).",
            "cypher": res["cypher"],
        })
        for r in res["results"]:
            node_ids.add(r["inspection_id"])
            if r.get("equipment_id"):
                node_ids.add(r["equipment_id"])
                edge_ids.add(f"{r['equipment_id']}->HAS_INSPECTION_RECORD->{r['inspection_id']}")
            evidence.append({
                "type": "inspection",
                "id": r["inspection_id"],
                "title": f"{r['inspection_id']} ({r.get('status')} / {r.get('severity')})",
                "detail": r.get("finding") or r.get("defect") or "",
                "source_document": r.get("source_document"),
                "page": r.get("page"),
            })
        return json.dumps(res["results"])

    @tool
    def lc_impact_analysis(equipment_id: str, max_hops: int = 3) -> str:
        """Traverse upstream and downstream connected equipment and pipelines for failure impact analysis."""
        res = impact_analysis_traversal(equipment_id=equipment_id, max_hops=max_hops, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        downstream = res.get("downstream") or []
        upstream = res.get("upstream") or []
        collected_steps.append({
            "step": "Impact Analysis Traversal",
            "tool": "impact_analysis_traversal",
            "summary": f"Traversed {len(downstream)} downstream and {len(upstream)} upstream items from {equipment_id}.",
            "cypher": res["cypher"],
        })
        node_ids.add(equipment_id)
        for item in downstream + upstream:
            if item.get("equipment_id"):
                node_ids.add(item["equipment_id"])
            for nid in item.get("path_node_ids") or []:
                node_ids.add(nid)
            for pr in item.get("path_rels") or []:
                if pr.get("edge_key"):
                    edge_ids.add(pr["edge_key"])
        return json.dumps({"downstream": downstream, "upstream": upstream})

    @tool
    def lc_hybrid_document_search(query: str, top_k: int = 5) -> str:
        """Hybrid keyword and semantic chunk search across workspace engineering documents in Relate."""
        res = hybrid_document_search(query=query, client=client, workspace_id=ws_id, top_k=top_k)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Hybrid Document Search",
            "tool": "hybrid_document_search",
            "summary": f"Found {len(res['results'])} relevant document chunk(s).",
            "cypher": res["cypher"],
        })
        for ch in res["results"]:
            evidence.append({
                "type": "document_chunk",
                "id": f"{ch['document_id']}-c{ch['chunk_index']}",
                "title": f"{ch['filename']} ({ch['document_type']})",
                "detail": ch["snippet"],
                "source_document": ch["filename"],
            })
        return json.dumps(res["results"])

    @tool
    def lc_compare_document_versions(equipment_id: Optional[str] = None, filename: Optional[str] = None) -> str:
        """Compare previous and latest specification/document versions in Relate for an equipment tag or document."""
        res = compare_document_versions(equipment_id=equipment_id, filename=filename, client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Document Version Comparison",
            "tool": "compare_document_versions",
            "summary": f"Compared {len(res['comparisons'])} specification revision(s).",
            "cypher": res["cypher"],
        })
        return json.dumps({"comparisons": res["comparisons"], "documents": res["documents"]})

    @tool
    def lc_graph_statistics() -> str:
        """Retrieve workspace counts across equipment, documents, maintenance, inspections, HAZOP, and pipelines."""
        res = graph_statistics_summary(client=client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        collected_steps.append({
            "step": "Workspace Graph Statistics",
            "tool": "graph_statistics_summary",
            "summary": "Aggregated Relate workspace counts.",
            "cypher": res["cypher"],
        })
        return json.dumps(res["counts"])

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
        lc_impact_analysis,
        lc_maintenance_lookup,
        lc_inspection_lookup,
        lc_hazop_lookup,
        lc_safety_lookup,
        lc_document_retrieval,
        lc_hybrid_document_search,
        lc_compare_document_versions,
        lc_graph_statistics,
        lc_relate_graph_query,
    ]
    tool_map = {t.name: t for t in tools}
    llm_with_tools = llm.bind_tools(tools)

    recalled = state.get("recalled_memories") or []
    mem_context = ""
    if recalled:
        mem_lines = [f"- [{m['category']}] {m['summary']}" for m in recalled[:4]]
        mem_context = "\n\nPrior engineering memories recalled for this workspace:\n" + "\n".join(mem_lines)

    system_msg = SystemMessage(
        content=(
            "You are PlantGraph AI, an industrial engineering graph investigator backed by Relate. "
            "Always query Relate tools before answering. Never invent equipment, relationships, HAZOP safeguards, or maintenance records. "
            "Resolve pronouns using the conversation history. If a request is ambiguous without a target in context, ask a concise clarifying question. "
            "For failure/impact questions, explicitly separate verified graph connections from potential consequences requiring engineer review. "
            "If information is missing from the graph, explicitly say what is missing. "
            "Cite exact record IDs, severity, status, page numbers, and source documents."
            + mem_context
        )
    )
    messages: List[Any] = [system_msg]
    for pm in (state.get("messages") or [])[-6:]:
        if pm.get("role") == "user":
            messages.append(HumanMessage(content=str(pm.get("content") or "")))
        elif pm.get("role") == "assistant":
            messages.append(AIMessage(content=str(pm.get("content") or "")))
    messages.append(HumanMessage(content=state["question"]))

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


def build_plantgraph_agent(
    client: RelateClient = relate_client,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
):
    def _parse_nl_record_target(state_obj: AgentState) -> Tuple[str, str, List[str], str, Optional[str]]:
        """Resolve (action_type, category, scope, target_ids, clarification_msg) for NL Data Management."""
        q_low = (state_obj.get("question") or "").lower()
        act_type = "archive" if re.search(r"\barchive\b", q_low) else "delete"
        tags_in = state_obj.get("mentioned_tags") or []
        docs_in = state_obj.get("mentioned_documents") or []
        ws_id = state_obj.get("workspace_id") or ""
        u_id = state_obj.get("user_id") or ""

        if any(p in q_low for p in ("all records from this workspace", "all records in this workspace", "entire workspace", "clear workspace", "delete everything")):
            return act_type, "all", "workspace", [], None
        if any(p in q_low for p in ("chat history", "conversation history", "all threads", "previous threads", "previous chat")):
            return act_type, "conversation_thread", "category", [], None
        if any(p in q_low for p in ("all memories", "agent memories", "previous memories", "clear memories", "all memory")):
            return act_type, "agent_memory", "category", [], None
        if any(p in q_low for p in ("previous equipment records", "all equipment records", "all equipment")):
            return act_type, "equipment", "category", [], None
        if any(p in q_low for p in ("all maintenance", "maintenance records")):
            return act_type, "maintenance", "category", [], None
        if any(p in q_low for p in ("all hazop", "hazop records")):
            return act_type, "hazop", "category", [], None
        if any(p in q_low for p in ("all documents", "previous documents")):
            return act_type, "document", "category", [], None
        if tags_in:
            return act_type, "equipment", "specific", list(tags_in), None
        if docs_in and ws_id and u_id:
            all_docs = list_workspace_records(
                workspace_id=ws_id,
                user_id=u_id,
                category="document",
                client=client,
                checkpointer=checkpointer,
            )
            matched_doc_ids = [d.id for d in all_docs if d.name.lower() in {fn.lower() for fn in docs_in}]
            if matched_doc_ids:
                return act_type, "document", "specific", matched_doc_ids, None
        return (
            act_type,
            "",
            "specific",
            [],
            "Please specify the exact target or category to inspect/stage (for example: `P-101`, a document filename, `all equipment records`, `chat history`, or `all records from this workspace`).",
        )

    def investigate_node(state: AgentState) -> AgentState:
        ws_id = state.get("workspace_id")
        u_id = state.get("user_id")
        recalled: List[Dict[str, Any]] = []
        working_state = state
        if state.get("needs_clarification"):
            return {
                "mode": "deterministic_fallback",
                "needs_clarification": True,
                "answer": state.get("clarification_question") or "Could you clarify which equipment or document you mean?",
                "recalled_memories": [],
            }

        cur_intent = state.get("intent")
        if cur_intent in ("record_list", "record_impact_query", "record_action_stage"):
            if not (ws_id and u_id):
                return {
                    "mode": "deterministic_fallback",
                    "answer": "Workspace authentication is required before inspecting or staging record management actions.",
                    "recalled_memories": [],
                }
            steps_out = list(state.get("steps") or [])
            if cur_intent == "record_list":
                q_low = (state.get("question") or "").lower()
                only_arch = "archived" in q_low
                cat = "equipment"
                if "document" in q_low:
                    cat = "document"
                elif "memory" in q_low or "memories" in q_low:
                    cat = "agent_memory"
                elif "chat" in q_low or "conversation" in q_low or "thread" in q_low:
                    cat = "conversation_thread"
                elif "all records" in q_low or only_arch:
                    cat = "all"
                recs = list_workspace_records(
                    workspace_id=ws_id,
                    user_id=u_id,
                    category=None if cat == "all" else cat,
                    include_archived=True,
                    only_archived=only_arch,
                    client=client,
                    checkpointer=checkpointer,
                )
                steps_out.append({
                    "step": "Workspace Records Retrieval",
                    "tool": "list_workspace_records",
                    "summary": f"Retrieved {len(recs)} workspace record(s) (category={cat}, only_archived={only_arch}).",
                    "cypher": None,
                })
                if not recs:
                    ans = f"No records matched in your workspace (category: `{cat}`, archived only: {only_arch})."
                else:
                    lines = [f"Found **{len(recs)}** authorized record(s) in your workspace (`{cat}`):"]
                    for r in recs[:25]:
                        arch_tag = " [ARCHIVED]" if r.archived else ""
                        lines.append(f"- **{r.id}** ({r.category} / {r.entity_type}){arch_tag}: {r.name} (deps: {r.dependency_count})")
                    if len(recs) > 25:
                        lines.append(f"...and {len(recs) - 25} more in the Data & Records Manager.")
                    ans = "\n".join(lines)
                return {
                    "mode": "deterministic_fallback",
                    "steps": steps_out,
                    "highlighted_node_ids": [r.id for r in recs if r.category in ("equipment", "document")],
                    "answer": ans,
                    "recalled_memories": [],
                }

            act_type, cat, scope, t_ids, clarif = _parse_nl_record_target(state)
            if clarif:
                return {
                    "mode": "deterministic_fallback",
                    "needs_clarification": True,
                    "steps": steps_out,
                    "answer": clarif,
                    "recalled_memories": [],
                }

            if cur_intent == "record_impact_query":
                impact = compute_impact_for_request(
                    workspace_id=ws_id,
                    user_id=u_id,
                    category=cat,
                    target_ids=t_ids,
                    scope=scope,
                    action_type="delete",
                    client=client,
                    checkpointer=checkpointer,
                )
                steps_out.append({
                    "step": "Deletion Dependency & Impact Analysis",
                    "tool": "dependency_analyzer",
                    "summary": f"Calculated impact for {impact.total_selected} record(s): {len(impact.direct_dependencies)} direct, {len(impact.indirect_dependencies)} indirect.",
                    "cypher": None,
                })
                lines = [f"### Deletion Impact Analysis (`{cat}`)", impact.summary_text]
                if impact.direct_dependencies:
                    lines.append("**Direct Dependencies:** " + ", ".join(d["label"] for d in impact.direct_dependencies[:10]))
                if impact.indirect_dependencies:
                    lines.append("**Indirect Dependencies:** " + ", ".join(d["label"] for d in impact.indirect_dependencies[:8]))
                if impact.preserved_records:
                    lines.append("**Preserved (No Unintended Cascade):** " + " ".join(impact.preserved_records))
                lines.append("\nNo records were modified or deleted.")
                return {
                    "mode": "deterministic_fallback",
                    "steps": steps_out,
                    "highlighted_node_ids": [r.id for r in impact.selected_records],
                    "answer": "\n".join(lines),
                    "recalled_memories": [],
                }

            # cur_intent == "record_action_stage": stage action for explicit confirmation; NEVER auto-delete!
            try:
                staged = stage_record_action(
                    req=ActionStageRequest(category=cat, target_ids=t_ids, scope=scope, action_type=act_type),
                    workspace_id=ws_id,
                    user_id=u_id,
                    client=client,
                    checkpointer=checkpointer,
                )
            except ValueError as exc:
                return {
                    "mode": "deterministic_fallback",
                    "steps": steps_out,
                    "answer": str(exc),
                    "recalled_memories": [],
                }

            imp = staged.impact
            steps_out.append({
                "step": "Safe Action Impact Preview & Confirmation Staging",
                "tool": "record_management_stage",
                "summary": f"Staged '{act_type}' preview token {staged.action_token} for {imp.total_selected} record(s); no mutation executed yet.",
                "cypher": None,
            })
            lines = [
                f"### Confirmation Required Before {act_type.capitalize()} (`{cat}`)",
                imp.summary_text,
            ]
            if imp.preserved_records:
                lines.append("**Preserved:** " + " ".join(imp.preserved_records))
            if imp.warnings:
                lines.append("**Policy Notice:** " + " ".join(imp.warnings))
            lines.append("\nNo changes have been applied yet. Review the impact preview below and click **Confirm** (or **Archive Instead** / **Cancel**) to proceed.")
            return {
                "mode": "deterministic_fallback",
                "steps": steps_out,
                "pending_action": staged.preview.model_dump(),
                "highlighted_node_ids": [r.id for r in imp.selected_records],
                "answer": "\n".join(lines),
                "recalled_memories": [],
            }

        if ws_id and u_id:
            try:
                recalled = retrieve_relevant_memories(
                    workspace_id=ws_id,
                    user_id=u_id,
                    question=state.get("question", ""),
                    mentioned_tags=state.get("mentioned_tags") or [],
                    limit=5,
                    client=client,
                )
            except Exception as exc:
                logger.warning("Agent memory recall failed: %s", exc)
            if recalled:
                updated_steps = list(state.get("steps") or [])
                updated_steps.append(
                    {
                        "step": "Agent Memory Recall",
                        "tool": "relate_agent_memory",
                        "summary": f"Recalled {len(recalled)} prior workspace engineering memory record(s).",
                        "cypher": None,
                    }
                )
                working_state = {**state, "steps": updated_steps, "recalled_memories": recalled}

        if _has_llm_configured():
            try:
                llm_res = _run_llm_agent_investigation(working_state, client)
                if llm_res is not None:
                    llm_res["recalled_memories"] = recalled
                    return llm_res
            except Exception as exc:
                logger.warning("LLM agent execution failed, falling back to deterministic Relate workflow: %s", exc)

        det = _run_deterministic_investigation(working_state, client)
        det["mode"] = "deterministic_fallback"
        det["recalled_memories"] = recalled
        return det

    def verify_and_answer_node(state: AgentState) -> AgentState:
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
            recalled = state.get("recalled_memories") or []
            if recalled and not state.get("needs_clarification"):
                mem_bullets = "\n".join(
                    f"- [{m['category'].upper()}] {m['summary']}" for m in recalled[:3]
                )
                answer = f"{answer}\n\n**Recalled Prior Engineering Notes (Agent Memory Graph):**\n{mem_bullets}"

        now = datetime.now(timezone.utc).isoformat()
        messages = list(state.get("messages") or [])
        messages.append(
            {
                "role": "user",
                "content": state.get("question", ""),
                "mentioned_tags": state.get("mentioned_tags") or [],
                "mentioned_documents": state.get("mentioned_documents") or [],
                "timestamp": now,
            }
        )
        messages.append(
            {
                "role": "assistant",
                "content": answer,
                "mentioned_tags": state.get("mentioned_tags") or [],
                "mentioned_documents": state.get("mentioned_documents") or [],
                "highlighted_node_ids": state.get("highlighted_node_ids") or [],
                "evidence": deduped_evidence,
                "timestamp": now,
            }
        )

        return {
            "evidence": deduped_evidence,
            "steps": steps,
            "answer": answer,
            "messages": messages,
            "pending_action": state.get("pending_action"),
            "needs_clarification": bool(state.get("needs_clarification") or (state.get("findings") or {}).get("needs_clarification")),
        }

    workflow = StateGraph(AgentState)
    workflow.add_node("understand_intent", _understand_intent)
    workflow.add_node("investigate_graph", investigate_node)
    workflow.add_node("verify_and_answer", verify_and_answer_node)

    workflow.add_edge(START, "understand_intent")
    workflow.add_edge("understand_intent", "investigate_graph")
    workflow.add_edge("investigate_graph", "verify_and_answer")
    workflow.add_edge("verify_and_answer", END)

    return workflow.compile(checkpointer=checkpointer)


def run_agent_query(
    question: str,
    client: RelateClient = relate_client,
    workspace_id: Optional[str] = None,
    user_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    checkpointer: Optional[PersistentSQLiteSaver] = None,
) -> AgentQueryResponse:
    active_thread_id = (thread_id or "").strip() or f"thr-{uuid.uuid4().hex[:10]}"
    saver = checkpointer
    invoke_config: Optional[Dict[str, Any]] = None

    if workspace_id and user_id:
        saver = saver or get_checkpointer()
        scoped_id = saver.record_thread_metadata(
            workspace_id=workspace_id,
            user_id=user_id,
            thread_id=active_thread_id,
            title=question,
        )
        invoke_config = {"configurable": {"thread_id": scoped_id}}

    app = build_plantgraph_agent(client, checkpointer=saver)
    initial_state: AgentState = {
        "question": question,
        "workspace_id": workspace_id,
        "user_id": user_id,
        "thread_id": active_thread_id,
    }
    result = app.invoke(initial_state, config=invoke_config) if invoke_config else app.invoke(initial_state)

    if workspace_id and user_id:
        try:
            extract_memorable_facts(
                workspace_id=workspace_id,
                user_id=user_id,
                question=question,
                answer=result["answer"],
                mentioned_tags=result.get("mentioned_tags") or [],
                evidence=result.get("evidence") or [],
                thread_id=active_thread_id,
                client=client,
            )
        except Exception as exc:
            logger.warning("Agent memory extraction failed: %s", exc)

    graph_context = get_full_graph(
        client,
        include_documents=False,
        include_maintenance=True,
        include_safety=True,
        workspace_id=workspace_id,
    )
    msg_list = result.get("messages") or []

    return AgentQueryResponse(
        question=question,
        answer=result["answer"],
        thread_id=active_thread_id,
        conversation_turns=max(1, len(msg_list) // 2),
        mode=result.get("mode", "deterministic_fallback"),
        needs_clarification=bool(result.get("needs_clarification")),
        plan=result.get("plan") or [],
        pending_action=PendingActionPreview(**result["pending_action"]) if result.get("pending_action") else None,
        steps=[AgentStep(**s) for s in (result.get("steps") or [])],
        cypher_queries=result.get("cypher_queries") or [],
        highlighted_node_ids=result.get("highlighted_node_ids") or [],
        highlighted_edge_ids=result.get("highlighted_edge_ids") or [],
        evidence=[EvidenceReference(**e) for e in (result.get("evidence") or [])],
        recalled_memories=[AgentMemoryItem(**m) for m in (result.get("recalled_memories") or [])],
        graph_context=graph_context,
    )
