from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

from app.agent.checkpointing import PersistentSQLiteSaver, get_checkpointer, make_scoped_thread_id
from app.agent.llm_provider import (
    GeminiLangGraphClient,
    LLMProviderError,
    classify_provider_exception,
    get_active_provider,
    has_llm_configured,
)
from app.agent.memory import extract_memorable_facts, retrieve_relevant_memories
from app.agent.tools import (
    compare_document_versions,
    conflict_lookup,
    document_retrieval,
    equipment_lookup,
    evidence_lookup,
    graph_statistics_summary,
    hazop_lookup,
    hybrid_document_search,
    impact_analysis_traversal,
    inspection_lookup,
    knowledge_gap_lookup,
    maintenance_lookup,
    relate_graph_query,
    relationship_traversal,
    safety_lookup,
    telemetry_alerts_lookup,
    telemetry_lookup,
)
from app.config import settings
from app.database.graph_store import (
    find_shortest_path,
    get_full_graph,
    list_evidence_claims,
)
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    ActionStageRequest,
    AgentMemoryItem,
    AgentQueryResponse,
    AgentStep,
    ConfidenceAssessment,
    EvidenceReference,
    ExecutedQueryItem,
    PendingActionPreview,
    ReferencedEntityItem,
    RelationshipDetailItem,
    SourceDocumentRef,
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
    user_role: Optional[str]
    thread_id: Optional[str]
    messages: List[Dict[str, Any]]
    conversation_summary: str
    intent: str
    mentioned_tags: List[str]
    mentioned_documents: List[str]
    target_type: Optional[str]
    status_filter: Optional[str]
    severity_filter: Optional[str]
    needs_clarification: bool
    clarification_question: Optional[str]
    error_category: Optional[str]
    plan: List[str]
    graph_paths: List[Dict[str, Any]]
    version_comparison: List[Dict[str, Any]]
    impact_report: Optional[Dict[str, Any]]
    pending_action: Optional[Dict[str, Any]]
    mode: str
    steps: List[Dict[str, Any]]
    cypher_queries: List[str]
    executed_queries: List[Dict[str, Any]]
    highlighted_node_ids: List[str]
    highlighted_edge_ids: List[str]
    evidence: List[Dict[str, Any]]
    recalled_memories: List[Dict[str, Any]]
    findings: Dict[str, Any]
    answer: str


def _has_llm_configured() -> bool:
    return has_llm_configured()


def _create_llm_client():
    provider = get_active_provider()
    if provider == "gemini":
        if not settings.gemini_api_key.strip():
            return None
        return GeminiLangGraphClient(
            api_key=settings.gemini_api_key.strip(),
            model=settings.gemini_model,
        )

    if provider == "openai" and settings.openai_api_key.strip():
        from langchain_openai import ChatOpenAI

        kwargs: Dict[str, Any] = {
            "model": settings.openai_model,
            "api_key": settings.openai_api_key.strip(),
            "temperature": 0,
        }
        if settings.openai_base_url.strip():
            kwargs["base_url"] = settings.openai_base_url.strip()
        return ChatOpenAI(**kwargs)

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
    has_telemetry = any(
        w in q_lower
        for w in (
            "telemetry",
            "current pressure",
            "current temperature",
            "current vibration",
            "current level",
            "motor current",
            "sensor",
            "stale",
            "anomaly",
            "anomalies",
            "alert",
            "alerts",
            "live reading",
            "historical measurements",
        )
    )
    has_gaps = any(
        w in q_lower
        for w in (
            "knowledge gap",
            "knowledge gaps",
            "knowledge health",
            "missing evidence",
            "missing spec",
            "missing specifications",
            "orphaned",
            "orphan nodes",
            "integrity",
            "unverified connection",
            "incomplete extraction",
        )
    )
    has_conflicts = any(
        w in q_lower
        for w in (
            "conflict",
            "conflicts",
            "contradiction",
            "contradictions",
            "mismatch",
            "discrepancy",
            "discrepancies",
        )
    )
    has_provenance = any(
        w in q_lower
        for w in (
            "provenance",
            "evidence trace",
            "traceability",
            "where does evidence",
            "supporting evidence for",
        )
    )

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

    q_alpha = re.sub(r"[^a-z0-9\s]", "", q_lower).strip()
    is_greeting_msg = (
        not mentioned_tags
        and not mentioned_documents
        and not target_type
        and q_alpha in {
            "hi",
            "hey",
            "hello",
            "hiya",
            "yo",
            "good morning",
            "good afternoon",
            "good evening",
            "how are you",
            "how r u",
            "whats up",
            "what s up",
            "thanks",
            "thank you",
            "thx",
            "ok",
            "okay",
        }
    )
    is_capability_msg = (
        not mentioned_tags
        and not mentioned_documents
        and not target_type
        and (
            q_alpha == "help"
            or any(
                phrase in q_alpha
                for phrase in (
                    "what can you do",
                    "who are you",
                    "what are you",
                    "help me",
                    "how do i use",
                    "how does this work",
                    "what are your capabilities",
                    "how to use",
                )
            )
        )
    )

    if is_greeting_msg:
        intent = "conversation_greeting"
    elif is_capability_msg:
        intent = "conversation_capabilities"
    elif is_impact_of_delete:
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
    elif has_conflicts:
        intent = "conflicts"
    elif has_gaps:
        intent = "knowledge_gaps"
    elif has_provenance:
        intent = "evidence_trace"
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
    elif has_telemetry:
        intent = "telemetry_query"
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
        "conversation_greeting": ["conversational_response"],
        "conversation_capabilities": ["platform_capabilities_response"],
        "clarification_needed": ["clarify_ambiguous_reference"],
        "record_list": ["list_workspace_records"],
        "record_impact_query": ["resolve_target_scope", "analyze_deletion_impact"],
        "record_action_stage": ["resolve_target_scope", "analyze_deletion_impact", "stage_confirmation_token"],
        "compare_versions": ["compare_document_versions", "document_retrieval"],
        "conflicts": ["conflict_lookup", "document_retrieval"],
        "knowledge_gaps": ["knowledge_gap_lookup", "graph_statistics_summary"],
        "evidence_trace": ["evidence_lookup", "equipment_lookup", "document_retrieval"],
        "path_between": ["equipment_lookup", "find_shortest_path"],
        "impact_analysis": ["equipment_lookup", "impact_analysis_traversal", "maintenance_lookup", "hazop_lookup", "safety_lookup", "document_retrieval"],
        "multi_step_investigation": ["equipment_lookup", "relationship_traversal", "maintenance_lookup", "inspection_lookup", "hazop_lookup", "document_retrieval"],
        "hazop_search": ["hazop_lookup", "hybrid_document_search"],
        "inspection_search": ["inspection_lookup"],
        "safety_search": ["safety_lookup", "document_retrieval"],
        "telemetry_query": ["telemetry_lookup", "telemetry_alerts_lookup"],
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
        "error_category": "ambiguous_query" if needs_clarification else None,
        "plan": plan,
        "graph_paths": [],
        "version_comparison": [],
        "impact_report": None,
        "pending_action": None,
        "steps": steps,
        "cypher_queries": [],
        "executed_queries": [],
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
    for p_step in state.get("plan") or []:
        steps.append({
            "step": f"Planned: {p_step}",
            "tool": p_step,
            "summary": f"Queued '{p_step}' in LangGraph execution plan.",
            "cypher": None,
            "status": "planned",
            "stage": "planned",
        })
    cyphers: List[str] = list(state.get("cypher_queries") or [])
    executed_queries: List[Dict[str, Any]] = list(state.get("executed_queries") or [])
    node_ids: Set[str] = set()
    edge_ids: Set[str] = set()
    evidence: List[Dict[str, Any]] = []
    graph_paths: List[Dict[str, Any]] = []
    version_comparison: List[Dict[str, Any]] = []
    impact_report: Optional[Dict[str, Any]] = None
    error_category: Optional[str] = None
    findings: Dict[str, Any] = {"intent": intent}

    def add_step(
        step_name: str,
        tool_name: str,
        summary: str,
        cypher: Optional[str] = None,
        *,
        status: str = "succeeded",
        duration_ms: Optional[int] = None,
        error: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        row_count: int = 0,
    ) -> None:
        steps.append({
            "step": step_name,
            "tool": tool_name,
            "summary": summary,
            "cypher": cypher,
            "status": status,
            "stage": "executed",
            "duration_ms": duration_ms,
            "error": error,
        })
        if cypher:
            if cypher not in cyphers:
                cyphers.append(cypher)
            executed_queries.append({
                "tool": tool_name,
                "cypher": cypher,
                "params": dict(params or ({"workspace_id": ws_id} if ws_id else {})),
                "row_count": int(row_count),
                "status": status,
                "duration_ms": duration_ms,
            })

    if intent == "conversation_greeting":
        steps.append(
            {
                "step": "Conversational Reply",
                "tool": "conversational_router",
                "summary": "Handled casual greeting without unnecessary Relate graph queries.",
                "cypher": None,
                "status": "succeeded",
                "stage": "executed",
            }
        )
        findings["question_lower"] = state["question"].strip().lower()

    elif intent == "conversation_capabilities":
        steps.append(
            {
                "step": "Platform Capabilities Summary",
                "tool": "conversational_router",
                "summary": "Provided PlantGraph AI capabilities and workflow guidance without hitting Relate.",
                "cypher": None,
                "status": "succeeded",
                "stage": "executed",
            }
        )
        findings["question_lower"] = state["question"].strip().lower()

    elif intent == "clarification_needed":
        findings["clarification_question"] = state.get("clarification_question")

    elif intent == "compare_versions":
        docs_list = state.get("mentioned_documents") or []
        t0 = time.monotonic()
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
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        distinct_multi_eq = sorted(
            {c["equipment_id"] for c in comp_res["comparisons"] if c.get("previous_version") is not None}
        )
        if not tags and not docs_list and len(distinct_multi_eq) > 1:
            findings["needs_clarification"] = True
            error_category = "ambiguous_query"
            findings["clarification_question"] = (
                f"Multiple equipment items have multiple specification versions ({', '.join(distinct_multi_eq)}). "
                "Which equipment tag or datasheet would you like me to compare?"
            )
        else:
            findings["comparisons"] = comp_res["comparisons"]
            findings["documents"] = comp_res["documents"]
            findings["insufficient_history"] = comp_res.get("insufficient_history", False)
            findings["missing_metadata"] = comp_res.get("missing_metadata") or []
            version_comparison = list(comp_res["comparisons"])
            if comp_res.get("insufficient_history"):
                error_category = "incomplete_history"
            elif any(c.get("change_type") == "conflicting" for c in comp_res["comparisons"]):
                error_category = "conflicting_specs"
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
                        "page": c.get("page"),
                        "confidence_tier": "verified_graph" if c.get("change_type") != "conflicting" else "unverified",
                        "equipment_tag": c.get("equipment_id"),
                        "property_name": c.get("spec_key"),
                        "value": str(c.get("latest_value") or ""),
                        "revision": c.get("latest_version"),
                        "verification_status": str(c.get("latest_status") or "active"),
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
            path_text = " -> ".join(
                f"{s['from']} -[{s['type']}" + (f" ({s['line_tag']})" if s.get("line_tag") else "") + f"]-> {s['to']}"
                for s in path_res.get("steps", [])
            )
            graph_paths.append({
                "start": src_id,
                "end": dst_id,
                "path_text": path_text,
                "nodes": path_res["node_ids"],
                "steps": path_res.get("steps", []),
            })
            for s in path_res["steps"]:
                evidence.append(
                    {
                        "type": "relationship",
                        "id": f"{s['from']}->{s['to']}",
                        "title": f"{s['from']} -[{s['type']}]-> {s['to']}",
                        "detail": s.get("evidence") or (f"Line {s['line_tag']}" if s.get("line_tag") else s["type"]),
                        "source_document": "relationships.csv",
                        "confidence_tier": "verified_graph",
                        "equipment_tag": s["from"],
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
        else:
            error_category = "no_records"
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
            impact_report = impact.get("impact_report") or None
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
                p_nodes = item.get("path_node_ids") or []
                if p_nodes:
                    rel_chain = " -> ".join(
                        f"{pr.get('type')}" + (f" ({pr['line_tag']})" if pr.get("line_tag") else "")
                        for pr in (item.get("path_rels") or [])
                    )
                    graph_paths.append({
                        "start": anchor_id,
                        "end": cid,
                        "path_text": f"{' -> '.join(p_nodes)} [{rel_chain}]",
                        "nodes": p_nodes,
                        "steps": item.get("path_rels") or [],
                    })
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

    elif intent == "telemetry_query":
        eq_target = tags[0] if tags else None
        metric_hint = None
        for mword in ("pressure", "temperature", "vibration", "level", "current", "flow"):
            if mword in question.lower():
                metric_hint = "motor_current" if "motor current" in question.lower() else mword
                break
        t_res = telemetry_lookup(equipment_id=eq_target, metric=metric_hint, workspace_id=ws_id)
        add_step(
            "Telemetry Time-Series Lookup",
            "telemetry_lookup",
            f"Retrieved {len(t_res.get('summaries') or [])} telemetry stream summary/summaries for {eq_target or 'workspace'}.",
            None,
        )
        a_res = telemetry_alerts_lookup(equipment_id=eq_target, status="open" if "active" in question.lower() else None, workspace_id=ws_id)
        add_step(
            "Telemetry Alert Lookup",
            "telemetry_alerts_lookup",
            f"Checked telemetry anomaly & stale-feed alerts ({len(a_res.get('alerts') or [])} alert(s)).",
            None,
        )
        findings["telemetry"] = t_res
        findings["telemetry_alerts"] = a_res.get("alerts") or []
        for s in t_res.get("summaries") or []:
            node_ids.add(s["equipment_id"])
            evidence.append(
                {
                    "type": "telemetry",
                    "id": f"TEL-{s['equipment_id']}-{s['metric']}",
                    "title": f"{s['equipment_id']} · {s['metric']} ({s['latest_value']} {s['unit']})",
                    "detail": (
                        f"Status: {s['feed_status']} | Latest timestamp: {s['latest_timestamp']} | "
                        f"Historical min/avg/max: {s['historical_min']}/{s['historical_avg']}/{s['historical_max']} {s['unit']} "
                        f"({s['sample_count']} samples)"
                    ),
                    "source_document": s.get("source_id") or "telemetry_stream",
                    "equipment_tag": s["equipment_id"],
                    "property_name": s["metric"],
                    "value": f"{s['latest_value']} {s['unit']}",
                    "confidence_tier": "verified_graph",
                    "verification_status": s["feed_status"],
                }
            )
        for al in findings["telemetry_alerts"]:
            node_ids.add(al["equipment_id"])
            evidence.append(
                {
                    "type": "telemetry_alert",
                    "id": al["alert_id"],
                    "title": f"{al['alert_id']} [{al['severity']} / {al['status']}]",
                    "detail": al["message"],
                    "source_document": al.get("source_id") or "telemetry_rules",
                    "equipment_tag": al["equipment_id"],
                    "confidence_tier": "verified_graph",
                    "verification_status": al["status"],
                }
            )

    elif intent == "knowledge_gaps":
        t0 = time.monotonic()
        gap_res = knowledge_gap_lookup(workspace_id=ws_id, client=client)
        add_step(
            "Knowledge Gap & Integrity Scan",
            "knowledge_gap_lookup",
            f"Scanned workspace integrity across {gap_res['counts'].get('total_entities', 0)} equipment and {gap_res['counts'].get('total_relationships', 0)} relationship(s).",
            cypher=None,
            duration_ms=int((time.monotonic() - t0) * 1000),
            row_count=len(gap_res.get("integrity_metrics") or []),
        )
        findings["knowledge_health"] = gap_res

    elif intent == "conflicts":
        t0 = time.monotonic()
        conf_res = conflict_lookup(workspace_id=ws_id, client=client)
        conflicts_list = conf_res.get("conflicts") or []
        add_step(
            "Contradiction & Revision Check",
            "conflict_lookup",
            f"Inspected contradictions in Relate ({len(conflicts_list)} record(s)).",
            cypher=None,
            duration_ms=int((time.monotonic() - t0) * 1000),
            row_count=len(conflicts_list),
        )
        findings["conflicts"] = conflicts_list
        for c in conflicts_list:
            if c.get("equipment_id"):
                node_ids.add(c["equipment_id"])
            evidence.append(
                {
                    "type": "specification",
                    "id": c["id"],
                    "title": f"{c['equipment_id']}.{c['property_name']} ({c['conflict_status']})",
                    "detail": f"{c['previous_value']} (v{c['previous_version']}) vs {c['new_value']} (v{c['new_version']})",
                    "source_document": c.get("new_source") or c.get("previous_source"),
                    "page": c.get("page_number"),
                    "confidence_tier": "unverified" if c.get("conflict_status") == "unresolved" else "verified_graph",
                    "verification_status": c.get("verification_status", "pending"),
                }
            )

    elif intent == "evidence_trace":
        t0 = time.monotonic()
        target_tag = tags[0] if tags else None
        ev_res = evidence_lookup(target_id=target_tag, workspace_id=ws_id, client=client)
        ev_rows = ev_res.get("results") or []
        add_step(
            "Evidence Provenance Trace",
            "evidence_lookup",
            f"Retrieved {len(ev_rows)} (:Evidence) provenance claim(s) from Relate.",
            cypher=ev_res.get("cypher"),
            params=ev_res.get("params"),
            row_count=len(ev_rows),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
        findings["provenance_records"] = ev_rows
        for r in ev_rows:
            if r.get("target_type") == "node" and r.get("target_id"):
                node_ids.add(r["target_id"])
            elif r.get("target_type") == "relationship" and r.get("target_id"):
                edge_ids.add(r["target_id"])
            evidence.append(
                {
                    "type": "relationship" if r.get("target_type") == "relationship" else "equipment",
                    "id": r["evidence_id"],
                    "title": f"{r['target_id']} [{r.get('verification_status', 'verified')}]",
                    "detail": r.get("extracted_text") or "",
                    "source_document": r.get("source_document"),
                    "page": r.get("page_number") or None,
                    "confidence_tier": "verified_graph" if r.get("verification_status") == "verified" else "unverified",
                    "verification_status": r.get("verification_status", "verified"),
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
                p_nodes = row.get("path_node_ids") or [anchor_id, row["connected_id"]]
                p_rels = row.get("path_rels") or []
                if p_nodes:
                    rel_labels = " -> ".join(
                        f"{r.get('type')}" + (f" ({r['line_tag']})" if r.get("line_tag") else "")
                        for r in p_rels
                    )
                    graph_paths.append({
                        "start": anchor_id,
                        "end": row["connected_id"],
                        "path_text": f"{' -> '.join(p_nodes)}" + (f" [{rel_labels}]" if rel_labels else ""),
                        "nodes": p_nodes,
                        "steps": p_rels,
                    })
                for rel in p_rels:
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
        search_term = target_type or (tags[0] if tags else question)
        eq_res = equipment_lookup(search_term, client, workspace_id=ws_id)
        if not eq_res["results"]:
            if tags:
                # Specific tag queried with no match — never dump entire workspace inventory
                add_step(
                    "Equipment Lookup",
                    "equipment_lookup",
                    f"Looked up '{tags[0]}' in Relate (0 matching records).",
                    eq_res["cypher"],
                )
                findings["equipment"] = []
                findings["exact_match_found"] = False
                error_category = "no_records_found"
            else:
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

    if (
        error_category is None
        and not evidence
        and intent not in ("conversation_greeting", "conversation_capabilities", "graph_stats", "clarification_needed")
    ):
        has_any_data = any(
            bool(findings.get(k))
            for k in (
                "equipment",
                "maintenance",
                "hazop",
                "inspections",
                "connections",
                "connected",
                "paths",
                "comparisons",
                "documents",
                "document_chunks",
                "pumps",
                "telemetry",
                "telemetry_alerts",
                "knowledge_health",
                "conflicts",
                "provenance_records",
            )
        )
        if not has_any_data:
            error_category = "no_records_found"

    return {
        "steps": steps,
        "cypher_queries": cyphers,
        "executed_queries": executed_queries,
        "highlighted_node_ids": sorted(node_ids),
        "highlighted_edge_ids": sorted(edge_ids),
        "evidence": evidence,
        "graph_paths": graph_paths,
        "version_comparison": version_comparison,
        "impact_report": impact_report,
        "error_category": error_category,
        "findings": findings,
    }


def _compose_deterministic_answer(state: AgentState) -> str:
    intent = state["intent"]
    findings = state.get("findings") or {}
    tags = state.get("mentioned_tags") or []

    if intent == "conversation_greeting":
        ql = str(findings.get("question_lower") or state.get("question", "")).lower()
        if "how are you" in ql or "how r u" in ql:
            return "I'm doing great and ready to assist! How can I help you explore your industrial plant data or Relate knowledge graph today?"
        if "thank" in ql or "thx" in ql:
            return "You're welcome! Ask anytime if you want to trace equipment paths, check maintenance issues, or inspect engineering documents."
        if "hello" in ql:
            return "Hello! Welcome to **PlantGraph AI**. What would you like to explore in your plant knowledge graph?"
        return "Hey! Welcome to **PlantGraph AI**. How can I help you with your industrial plant data today?"

    if intent == "conversation_capabilities":
        ql = str(findings.get("question_lower") or state.get("question", "")).lower()
        if "help" in ql or "how do i use" in ql or "how to use" in ql or "how does this work" in ql:
            return (
                "### How to Use PlantGraph AI\n\n"
                "1. **Upload Engineering Documents**: Open **Document Ingestion** (single file with HITL review) or **Batch Review** (bulk multi-file upload with 6-dimension AI review) for PDFs, P&IDs, datasheets, maintenance reports, HAZOPs, DOCX, XLSX, CSV, DXF, and SVG files.\n"
                "2. **Explore the Knowledge Graph**: Use **Graph Explorer** in **2D View** (React Flow) or **3D View** (Three.js) to inspect equipment topology, maintenance alerts, and provenance.\n"
                "3. **Ask Natural-Language Questions Here**: Try:\n"
                "   - *\"Show me all pumps.\"*\n"
                "   - *\"Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.\"*\n"
                "   - *\"Show HAZOP hazards for P-101\"*\n"
                "   - *\"Compare the previous datasheet with the latest one.\"*"
            )
        return (
            "### What PlantGraph AI Can Do\n\n"
            "- **Equipment & Topology Discovery**: Find tanks, pumps, valves, filters, pipelines, and trace multi-hop upstream/downstream paths in **Relate**.\n"
            "- **Maintenance, Inspection & HAZOP Intelligence**: Surface active faults, severity levels, inspection defects, deviations, and safety safeguards backed by source documents and page citations.\n"
            "- **Document Version Comparison**: Compare datasheet revisions (`Changed`, `Added`, `Removed`, `Conflicting`) cleanly without overwriting historical values.\n"
            "- **Failure Impact & Safe Record Governance**: Analyze failure blast radius across connected systems and safely preview impact before archiving or deleting records."
        )

    if intent == "telemetry_query":
        t_data = findings.get("telemetry") or {}
        summaries = t_data.get("summaries") or []
        alerts = findings.get("telemetry_alerts") or []
        if not summaries and not alerts:
            target_desc = f" for **{tags[0]}**" if tags else ""
            return (
                f"No verified telemetry readings or active anomaly alerts were found{target_desc} in this workspace. "
                "Ingest sensor readings or import a CSV telemetry log in the **Telemetry** view first."
            )
        lines = ["### Equipment Telemetry & Anomaly Summary"]
        if summaries:
            lines.append("")
            lines.append("| Equipment | Metric | Latest Reading | Status | Timestamp (UTC) | Historical (Min / Avg / Max) | Source |")
            lines.append("|---|---|---|---|---|---|---|")
            for s in summaries:
                lines.append(
                    f"| `{s['equipment_id']}` | `{s['metric']}` | **{s['latest_value']} {s['unit']}** | `{s['feed_status']}` | "
                    f"`{s['latest_timestamp']}` | {s['historical_min']} / {s['historical_avg']} / {s['historical_max']} {s['unit']} | `{s.get('source_id') or 'telemetry'}` |"
                )
        if alerts:
            lines.append("")
            lines.append(f"**Telemetry Alerts ({len(alerts)}):**")
            for al in alerts[:10]:
                lines.append(
                    f"- **{al['alert_id']}** (`{al['equipment_id']}`, **{al['severity']}**, status=`{al['status']}`, type=`{al['detection_type']}`): {al['message']}"
                )
        return "\n".join(lines)

    if intent == "clarification_needed":
        return findings.get("clarification_question") or "Could you clarify which equipment or document you are referring to?"

    if intent == "compare_versions":
        if findings.get("needs_clarification"):
            return findings.get("clarification_question") or "Which equipment datasheet would you like me to compare?"
        comps = findings.get("comparisons") or []
        docs = findings.get("documents") or []
        missing_meta = findings.get("missing_metadata") or []
        insufficient = bool(findings.get("insufficient_history"))
        if not comps:
            lines = ["### Document Version Comparison"]
            if len(docs) >= 2:
                lines.append("A reliable specification comparison could not be established automatically because multi-revision parameter history is incomplete.")
                lines.append("\n**Document Metadata Found in Relate:**")
                for d in docs[:6]:
                    lines.append(
                        f"- **{d['filename']}** (ID: `{d.get('document_id')}`, Type: `{d['document_type']}`, "
                        f"Version: `v{d.get('document_version') or 1}`, Uploaded: `{d.get('ingested_at')}`)"
                    )
            else:
                lines.append("No multiple specification versions were found to compare in your Relate workspace.")
            if missing_meta:
                lines.append("\n**Missing Information / Limitations:** " + " ".join(missing_meta))
            return "\n".join(lines)

        lines = [
            "### Document Version Comparison",
            f"**Direct Answer:** Compared **{len(comps)}** specification parameter(s) from verified Relate revision history.",
            "",
            "| Equipment | Parameter | Previous | Latest | Change |",
            "|---|---|---|---|---|",
        ]
        sources: List[str] = []
        for c in comps:
            prev_cell = (
                f"v{c['previous_version']}: {c['previous_value']} (`{c.get('previous_source') or 'N/A'}`)"
                if c.get("previous_version") is not None and c.get("previous_value") is not None
                else "— (absent)"
            )
            latest_cell = (
                f"v{c['latest_version']}: {c['latest_value']} (`{c.get('latest_source') or 'N/A'}`)"
                if c.get("latest_value") is not None
                else "— (removed)"
            )
            ctype = str(c.get("change_type") or ("changed" if c.get("changed") else "unchanged")).upper()
            lines.append(f"| `{c['equipment_id']}` | `{c['spec_key']}` | {prev_cell} | {latest_cell} | **{ctype}** |")
            if c.get("previous_source"):
                sources.append(f"`{c['previous_source']}` (v{c.get('previous_version')})")
            if c.get("latest_source"):
                sources.append(f"`{c['latest_source']}` (v{c.get('latest_version')})")
        if sources:
            lines.append("\n**Supporting Sources:** " + ", ".join(dict.fromkeys(sources)))
        if insufficient or missing_meta:
            lines.append("\n**Missing Revision Metadata / Limitations:** " + (" ".join(missing_meta) or "Only single-version specs exist for one or more entries."))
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
            f"Based on the Relate knowledge graph, **{len(connected)}** {(state.get('target_type') or 'equipment').lower()}(s) are connected to **{anchor['id']} ({anchor['name']})**:"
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
        lines.append("\n**3. Inferred Potential Operational Impacts (Not Confirmed Failures):**")
        ir = impact.get("impact_report") or {}
        inferred = ir.get("inferred_potential_impacts") or []
        unverified_edges = ir.get("unknown_or_unverified_connections") or []
        if inferred:
            for item in inferred:
                lines.append(f"- **{item['equipment_id']}** ({item['direction']}, {item['hop_distance']} hop): {item['potential_effect']}")
        else:
            lines.append("- No downstream/upstream propagation targets found.")

        lines.append("\n**4. Unknown or Unverified Connections:**")
        if unverified_edges:
            for ue in unverified_edges:
                lines.append(f"- `{ue['source']} -[{ue['rel_type']}]-> {ue['target']}` (unverified / lacking confirmed evidence)")
        else:
            lines.append("- None detected on traversed hops (all traversed connections carry verified status).")

        if docs:
            lines.append(
                "\n**5. Supporting Source Documents:** " + ", ".join(f"`{d['filename']}`" for d in docs)
            )
        lines.append(
            "\n*Engineering Caution: Verified connections reflect approved Relate graph topology; "
            "graph dependency alone does not prove operational failure—confirm valves, bypasses, and safeguards with an engineer.*"
        )
        return "\n".join(lines)

    if intent == "knowledge_gaps":
        kh = findings.get("knowledge_health") or {}
        counts = kh.get("counts") or {}
        metrics = kh.get("integrity_metrics") or []
        lines = [
            "### Workspace Knowledge Health & Gap Summary",
            f"- Total Equipment: **{counts.get('total_entities', 0)}** | Total Process Relationships: **{counts.get('total_relationships', 0)}**",
            f"- Verified Relationships: **{counts.get('verified_relationships', 0)}** | Relationships Missing Evidence: **{counts.get('relationships_missing_evidence', 0)}**",
            f"- Equipment Without Specs: **{counts.get('equipment_without_specifications', 0)}** | Orphaned Nodes: **{counts.get('orphaned_nodes', 0)}**",
            f"- Unresolved Conflicts: **{counts.get('unresolved_conflicts', 0)}** | Unresolved Reviews: **{counts.get('unresolved_review_items', 0)}**",
        ]
        if metrics:
            lines.append("\n**Calculated Integrity Metrics:**")
            for m in metrics:
                lines.append(f"- **{m['label']}**: **{m['value_pct']}%** (`{m['numerator']}/{m['denominator']}`) — {m['formula']}")
        return "\n".join(lines)

    if intent == "conflicts":
        confs = findings.get("conflicts") or []
        if not confs:
            return "No conflicting specifications or contradictory evidence claims were found in your Relate workspace."
        lines = [f"Found **{len(confs)}** specification or evidence conflict record(s):"]
        for c in confs:
            lines.append(
                f"- **{c['equipment_id']}.{c['property_name']}**: `{c['previous_value']}` (`{c['previous_source']}`, v{c['previous_version']}) "
                f"vs `{c['new_value']}` (`{c['new_source']}`, v{c['new_version']}) — Status: **{c['conflict_status']}**"
            )
        lines.append("\n*Note: Contradictions are never resolved automatically. Review in Knowledge Health → Contradictions.*")
        return "\n".join(lines)

    if intent == "evidence_trace":
        evs = findings.get("provenance_records") or []
        if not evs:
            return "No explicit `(:Evidence)` provenance claims matched that query in your Relate workspace yet."
        lines = [f"Found **{len(evs)}** `(:Evidence)` provenance claim(s) in Relate:"]
        for r in evs[:15]:
            pg = f", p.{r['page_number']}" if r.get("page_number") else ""
            lines.append(
                f"- **{r['target_id']}** ({r['target_type']}, `{r.get('verification_status', 'verified')}`): "
                f"{r.get('extracted_text') or 'Verified extract'} "
                f"(Source: `{r.get('source_document')}` v{r.get('document_version', 1)}{pg})"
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
    collected_executed_queries: List[Dict[str, Any]] = []
    llm_impact_report: Dict[str, Any] = {}
    node_ids: Set[str] = set()
    edge_ids: Set[str] = set()
    evidence: List[Dict[str, Any]] = []

    def _record_llm_query(tool_name: str, res: Dict[str, Any], row_count: int) -> None:
        cyp = res.get("cypher")
        if cyp:
            collected_executed_queries.append({
                "tool": tool_name,
                "cypher": cyp,
                "params": dict(res.get("params") or ({"workspace_id": ws_id} if ws_id else {})),
                "row_count": int(row_count),
                "status": "succeeded",
                "duration_ms": None,
            })

    @tool
    def lc_equipment_lookup(query: str) -> str:
        """Find plant equipment by ID, name, or type in the Relate graph database."""
        res = equipment_lookup(query, client, workspace_id=ws_id)
        collected_cyphers.append(res["cypher"])
        _record_llm_query("equipment_lookup", res, len(res["results"]))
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
        _record_llm_query("relationship_traversal", res, len(res["results"]))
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

    @tool
    def lc_telemetry_lookup(equipment_id: Optional[str] = None, metric: Optional[str] = None) -> str:
        """Retrieve latest & historical equipment telemetry readings, timestamps, units, and stale status."""
        res = telemetry_lookup(equipment_id=equipment_id, metric=metric, workspace_id=ws_id)
        collected_steps.append({
            "step": "Telemetry Lookup",
            "tool": "telemetry_lookup",
            "summary": f"Retrieved {len(res.get('summaries') or [])} telemetry summary stream(s).",
            "cypher": None,
        })
        for s in res.get("summaries") or []:
            node_ids.add(s["equipment_id"])
            evidence.append({
                "type": "telemetry",
                "id": f"TEL-{s['equipment_id']}-{s['metric']}",
                "title": f"{s['equipment_id']} · {s['metric']} ({s['latest_value']} {s['unit']})",
                "detail": f"Status: {s['feed_status']} | Timestamp: {s['latest_timestamp']}",
                "source_document": s.get("source_id") or "telemetry_stream",
            })
        return json.dumps(res)

    @tool
    def lc_telemetry_alerts_lookup(equipment_id: Optional[str] = None, status: Optional[str] = None) -> str:
        """Retrieve rule-based, statistical, and stale-feed telemetry anomaly alerts."""
        res = telemetry_alerts_lookup(equipment_id=equipment_id, status=status, workspace_id=ws_id)
        collected_steps.append({
            "step": "Telemetry Alerts Lookup",
            "tool": "telemetry_alerts_lookup",
            "summary": f"Retrieved {len(res.get('alerts') or [])} telemetry alert(s).",
            "cypher": None,
        })
        for al in res.get("alerts") or []:
            node_ids.add(al["equipment_id"])
        return json.dumps(res)

    @tool
    def lc_knowledge_gap_lookup() -> str:
        """Run a live Relate + queue knowledge gap and integrity health scan."""
        res = knowledge_gap_lookup(workspace_id=ws_id, client=client)
        collected_steps.append({
            "step": "Knowledge Gap & Integrity Scan",
            "tool": "knowledge_gap_lookup",
            "summary": f"Evaluated {len(res.get('integrity_metrics') or [])} workspace integrity metric(s).",
            "cypher": None,
        })
        return json.dumps(res)

    @tool
    def lc_conflict_lookup() -> str:
        """Retrieve contradictory specification versions or conflicting evidence claims requiring review."""
        res = conflict_lookup(workspace_id=ws_id, client=client)
        collected_steps.append({
            "step": "Contradiction & Revision Check",
            "tool": "conflict_lookup",
            "summary": f"Checked workspace contradictions ({len(res.get('conflicts') or [])} found).",
            "cypher": None,
        })
        for c in res.get("conflicts") or []:
            if c.get("equipment_id"):
                node_ids.add(c["equipment_id"])
        return json.dumps(res)

    @tool
    def lc_evidence_lookup(target_id: Optional[str] = None, verification_status: Optional[str] = None) -> str:
        """Trace node and relationship :Evidence provenance records in Relate."""
        res = evidence_lookup(target_id=target_id, verification_status=verification_status, workspace_id=ws_id, client=client)
        if res.get("cypher"):
            collected_cyphers.append(res["cypher"])
            _record_llm_query("evidence_lookup", res, len(res.get("results") or []))
        collected_steps.append({
            "step": "Evidence Provenance Trace",
            "tool": "evidence_lookup",
            "summary": f"Retrieved {len(res.get('results') or [])} (:Evidence) provenance claim(s).",
            "cypher": res.get("cypher"),
        })
        for ev in res.get("results") or []:
            if ev.get("target_type") == "node" and ev.get("target_id"):
                node_ids.add(ev["target_id"])
            elif ev.get("target_type") == "relationship" and ev.get("target_id"):
                edge_ids.add(ev["target_id"])
        return json.dumps(res)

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
        lc_telemetry_lookup,
        lc_telemetry_alerts_lookup,
        lc_knowledge_gap_lookup,
        lc_conflict_lookup,
        lc_evidence_lookup,
        lc_relate_graph_query,
    ]
    tool_map = {t.name: t for t in tools}

    recalled = state.get("recalled_memories") or []
    mem_context = ""
    if recalled:
        mem_lines = [f"- [{m['category']}] {m['summary']}" for m in recalled[:4]]
        mem_context = "\n\nPrior engineering memories recalled for this workspace:\n" + "\n".join(mem_lines)

    sum_ctx = ""
    if (state.get("conversation_summary") or "").strip():
        sum_ctx = f"\n\nPrior thread context summary (remembered conversation state, not verified graph facts):\n{state['conversation_summary']}"

    system_prompt = (
        "You are PlantGraph AI, an industrial engineering graph investigator backed by Relate. "
        "Always query Relate tools before answering. Never invent equipment, relationships, HAZOP safeguards, or maintenance records. "
        "Resolve pronouns using the conversation history. If a request is ambiguous without a target in context, ask a concise clarifying question. "
        "For failure/impact questions, explicitly separate verified graph connections from potential consequences requiring engineer review. "
        "If information is missing from the graph, explicitly say what is missing. "
        "Cite exact record IDs, severity, status, page numbers, and source documents."
        + mem_context
        + sum_ctx
    )

    if isinstance(llm, GeminiLangGraphClient):
        is_casual = state.get("intent") in ("conversation_greeting", "conversation_capabilities")
        active_tools = [] if is_casual else tools
        conv_prompt = (
            "You are PlantGraph AI, a friendly industrial engineering assistant backed by Relate Knowledge Graph, Document Ingestion, Batch Review, and 2D/3D Graph Exploration. "
            "Respond naturally, clearly, and concisely to the user's greeting or help question."
            if is_casual
            else system_prompt
        )
        final_text = llm.invoke_with_tools(
            system_prompt=conv_prompt,
            history_messages=list(state.get("messages") or []),
            question=state["question"],
            tools=active_tools,
            max_turns=1 if is_casual else 6,
        )
        mode_label = f"gemini:{llm.model}"
    else:
        llm_with_tools = llm.bind_tools(tools)
        messages: List[Any] = [SystemMessage(content=system_prompt)]
        for pm in (state.get("messages") or [])[-6:]:
            if pm.get("role") == "user":
                messages.append(HumanMessage(content=str(pm.get("content") or "")))
            elif pm.get("role") == "assistant":
                messages.append(AIMessage(content=str(pm.get("content") or "")))
        messages.append(HumanMessage(content=state["question"]))

        for _ in range(5):
            try:
                ai_msg = llm_with_tools.invoke(messages)
            except Exception as exc:
                raise classify_provider_exception(
                    exc,
                    secret=settings.openai_api_key,
                    provider="openai",
                ) from exc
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
            raise LLMProviderError("malformed_response", "OpenAI returned an empty final response.")
        mode_label = "llm"

    return {
        "mode": mode_label,
        "steps": collected_steps,
        "cypher_queries": list(dict.fromkeys(collected_cyphers)),
        "executed_queries": collected_executed_queries,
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
            role_val = (state.get("user_role") or "admin").lower()
            if role_val != "admin":
                return {
                    "mode": "deterministic_fallback",
                    "error_category": "authorization_failure",
                    "steps": [
                        {
                            "step": "RBAC Authorization Check",
                            "tool": "rbac_guard",
                            "summary": f"Blocked destructive/archive staging: role '{role_val}' lacks admin permission.",
                            "cypher": None,
                            "status": "failed",
                            "stage": "executed",
                            "error": f"Role '{role_val}' cannot delete or archive workspace records.",
                        }
                    ],
                    "answer": (
                        f"Permission denied: your current workspace role (`{role_val}`) cannot archive or delete records. "
                        "Ask a workspace **Admin** to perform record mutations."
                    ),
                    "recalled_memories": [],
                }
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

        is_casual_intent = state.get("intent") in ("conversation_greeting", "conversation_capabilities")
        if ws_id and u_id and not is_casual_intent:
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

        provider_error_notice: Optional[LLMProviderError] = None
        if _has_llm_configured():
            try:
                llm_res = _run_llm_agent_investigation(working_state, client)
                if llm_res is not None:
                    llm_res["recalled_memories"] = recalled
                    return llm_res
            except LLMProviderError as exc:
                provider_error_notice = exc
                logger.warning("LLM provider %s error (%s): %s", get_active_provider(), exc.category, exc.user_message)
            except Exception as exc:
                provider_error_notice = classify_provider_exception(
                    exc,
                    secret=settings.gemini_api_key or settings.openai_api_key,
                    provider=get_active_provider(),
                )
                logger.warning("LLM agent execution failed (%s): %s", provider_error_notice.category, provider_error_notice.user_message)

        try:
            det = _run_deterministic_investigation(working_state, client)
            det["mode"] = "deterministic_fallback"
            det["recalled_memories"] = recalled
            if provider_error_notice is not None:
                det_steps = list(det.get("steps") or [])
                det_steps.insert(
                    0,
                    {
                        "step": f"{get_active_provider().title()} LLM Fallback",
                        "tool": f"{get_active_provider()}_llm",
                        "summary": provider_error_notice.user_message,
                        "cypher": None,
                        "status": "failed",
                        "stage": "executed",
                        "error": provider_error_notice.user_message,
                    },
                )
                det["steps"] = det_steps
                if det.get("error_category") is None:
                    det["error_category"] = provider_error_notice.category
                det_answer = _compose_deterministic_answer({**working_state, **det})
                det["answer"] = (
                    f"> **AI Provider Notice ({provider_error_notice.category}):** {provider_error_notice.user_message} "
                    "Answered safely using verified Relate graph tools.\n\n"
                    + det_answer
                )
            return det
        except Exception as exc:
            logger.exception("Deterministic Relate investigation failed: %s", exc)
            err_steps = list(working_state.get("steps") or [])
            err_steps.append({
                "step": "Relate Investigation Execution",
                "tool": "relate_graph_query",
                "summary": f"Execution failed: {exc}",
                "cypher": None,
                "status": "failed",
                "stage": "executed",
                "error": str(exc),
            })
            return {
                "mode": "deterministic_fallback",
                "steps": err_steps,
                "error_category": "tool_failure",
                "highlighted_node_ids": [],
                "highlighted_edge_ids": [],
                "evidence": [],
                "answer": f"A Relate database or tool execution failure occurred: {exc}. Please verify database availability and retry.",
                "recalled_memories": recalled,
            }

    def verify_and_answer_node(state: AgentState) -> AgentState:
        deduped_evidence: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()
        for ev in state.get("evidence") or []:
            key = f"{ev.get('type')}:{ev.get('id')}"
            if key not in seen_keys:
                seen_keys.add(key)
                if "confidence_tier" not in ev:
                    ev["confidence_tier"] = "extracted_document" if ev.get("type") == "document_chunk" else "verified_graph"
                if "verification_status" not in ev:
                    ev["verification_status"] = "unverified_excerpt" if ev.get("type") == "document_chunk" else "verified"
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
                "status": "succeeded",
                "stage": "executed",
            }
        )

        answer = str(state.get("answer") or "").strip()
        if not answer:
            answer = (_compose_deterministic_answer(state) or "").strip()
            recalled = state.get("recalled_memories") or []
            if recalled and not state.get("needs_clarification") and state.get("intent") not in ("conversation_greeting", "conversation_capabilities"):
                mem_bullets = "\n".join(
                    f"- [{m['category'].upper()}] {m['summary']}" for m in recalled[:3]
                )
                answer = f"{answer}\n\n**Recalled Prior Engineering Notes (Agent Memory Graph):**\n{mem_bullets}"
        if not answer:
            answer = "I processed your message, but no matching records or details were found. Ask about specific equipment tags (such as `P-101` or `T-101`), maintenance records, or type `Help me`."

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

        # Rolling conversation summary stored separately from verified Relate facts
        seen_tags: List[str] = []
        seen_docs: List[str] = []
        recent_topics: List[str] = []
        for msg in messages:
            for t in msg.get("mentioned_tags") or []:
                if t not in seen_tags:
                    seen_tags.append(t)
            for d in msg.get("mentioned_documents") or []:
                if d not in seen_docs:
                    seen_docs.append(d)
            if msg.get("role") == "user" and msg.get("content"):
                recent_topics.append(str(msg["content"]).strip()[:70])
        turn_count = max(1, len(messages) // 2)
        summary_parts = [f"{turn_count} turn(s)"]
        if seen_tags:
            summary_parts.append(f"Tags discussed: {', '.join(seen_tags[:8])}")
        if seen_docs:
            summary_parts.append(f"Docs referenced: {', '.join(seen_docs[:6])}")
        if len(recent_topics) > 1:
            summary_parts.append(f"Recent focus: {' -> '.join(recent_topics[-3:])}")
        conv_summary = " | ".join(summary_parts)

        return {
            "evidence": deduped_evidence,
            "steps": steps,
            "answer": answer,
            "messages": messages,
            "conversation_summary": conv_summary,
            "executed_queries": state.get("executed_queries") or [],
            "impact_report": state.get("impact_report"),
            "graph_paths": state.get("graph_paths") or [],
            "version_comparison": state.get("version_comparison") or [],
            "error_category": state.get("error_category"),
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
    user_role: str = "admin",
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
        "user_role": user_role,
        "thread_id": active_thread_id,
    }
    result = app.invoke(initial_state, config=invoke_config) if invoke_config else app.invoke(initial_state)

    final_answer = str(result.get("answer") or "").strip()
    if not final_answer:
        final_answer = "I processed your request, but could not generate a complete response. Please try again or specify an equipment tag."

    if workspace_id and user_id and result.get("intent") not in ("conversation_greeting", "conversation_capabilities"):
        try:
            extract_memorable_facts(
                workspace_id=workspace_id,
                user_id=user_id,
                question=question,
                answer=final_answer,
                mentioned_tags=result.get("mentioned_tags") or [],
                evidence=result.get("evidence") or [],
                thread_id=active_thread_id,
                client=client,
            )
        except Exception as exc:
            logger.warning("Agent memory extraction failed: %s", exc)

    try:
        graph_context = get_full_graph(
            client,
            include_documents=False,
            include_maintenance=True,
            include_safety=True,
            workspace_id=workspace_id,
        )
    except Exception as exc:
        if result.get("intent") in ("conversation_greeting", "conversation_capabilities"):
            logger.warning("Skipping graph_context on casual conversation turn: %s", exc)
            graph_context = None
        else:
            raise
    msg_list = result.get("messages") or []
    executed_query_items: List[ExecutedQueryItem] = []
    raw_eq_queries = result.get("executed_queries") or []
    if raw_eq_queries:
        for eqq in raw_eq_queries:
            executed_query_items.append(
                ExecutedQueryItem(
                    tool=str(eqq.get("tool") or "relate_graph_query"),
                    cypher=str(eqq.get("cypher") or ""),
                    params=dict(eqq.get("params") or {}),
                    row_count=int(eqq.get("row_count") or 0),
                    status=str(eqq.get("status") or "succeeded"),
                    duration_ms=eqq.get("duration_ms"),
                )
            )
    else:
        for cyp in result.get("cypher_queries") or []:
            executed_query_items.append(
                ExecutedQueryItem(
                    tool="relate_graph_query",
                    cypher=str(cyp),
                    params={"workspace_id": workspace_id} if workspace_id else {},
                )
            )

    highlighted_nids = set(result.get("highlighted_node_ids") or [])
    highlighted_eids = set(result.get("highlighted_edge_ids") or [])
    referenced_entities: List[ReferencedEntityItem] = []
    relationship_details: List[RelationshipDetailItem] = []
    evidence_claim_map: Dict[str, int] = {}
    if workspace_id and client.store_exists():
        try:
            for evc in list_evidence_claims(workspace_id=workspace_id, target_type="relationship", client=client):
                evidence_claim_map[evc.target_id] = evidence_claim_map.get(evc.target_id, 0) + 1
        except Exception:
            pass

    if graph_context is not None:
        for gn in graph_context.nodes:
            if gn.id in highlighted_nids and gn.node_category == "Equipment":
                props = gn.properties or {}
                referenced_entities.append(
                    ReferencedEntityItem(
                        id=gn.id,
                        name=gn.label or gn.id,
                        equipment_type=gn.equipment_type or "Equipment",
                        status=str(props.get("status") or "Operational"),
                        verification_status=str(props.get("review_status") or "verified"),
                        source_document=props.get("source_document") or None,
                    )
                )
        for ge in graph_context.edges:
            if ge.id in highlighted_eids or (ge.source in highlighted_nids and ge.target in highlighted_nids):
                ep = ge.properties or {}
                if ep.get("edge_key") or ge.type in {"FEEDS", "DISCHARGES_TO", "CONNECTED_TO", "INSTALLED_IN", "MEASURED_BY", "CONTROLLED_BY"}:
                    ek = str(ep.get("edge_key") or ge.id)
                    is_ver = bool(ep.get("verified", True)) and str(ep.get("confidence", "verified")) != "uncertain"
                    relationship_details.append(
                        RelationshipDetailItem(
                            edge_key=ek,
                            source=ge.source,
                            target=ge.target,
                            rel_type=ge.type,
                            line_tag=ep.get("line_tag") or None,
                            evidence=str(ep.get("evidence") or ""),
                            source_document=ep.get("source_document") or None,
                            page=int(ep["page"]) if ep.get("page") else None,
                            verification_status="verified" if is_ver else "unverified",
                            confidence=str(ep.get("confidence") or "verified"),
                            evidence_count=max(evidence_claim_map.get(ek, 0), 1 if ep.get("evidence") else 0),
                        )
                    )

    source_docs_map: Dict[str, SourceDocumentRef] = {}
    page_refs_set: Set[int] = set()
    verified_cnt = 0
    unverified_cnt = 0
    conflicting_cnt = 0
    uncertainty_notes: List[str] = []
    for ev in result.get("evidence") or []:
        st = str(ev.get("verification_status") or "verified")
        if st in ("verified", "approved"):
            verified_cnt += 1
        elif st == "conflicting":
            conflicting_cnt += 1
        else:
            unverified_cnt += 1
        pg = ev.get("page")
        if isinstance(pg, int) and pg > 0:
            page_refs_set.add(pg)
        sdoc = (ev.get("source_document") or "").strip()
        if sdoc:
            if sdoc not in source_docs_map:
                source_docs_map[sdoc] = SourceDocumentRef(
                    filename=sdoc,
                    pages=[pg] if isinstance(pg, int) and pg > 0 else [],
                    verification_status=st,
                )
            elif isinstance(pg, int) and pg > 0 and pg not in source_docs_map[sdoc].pages:
                source_docs_map[sdoc].pages.append(pg)
    for rd in relationship_details:
        if rd.page and rd.page > 0:
            page_refs_set.add(rd.page)
        if rd.verification_status != "verified":
            unverified_cnt += 1
            uncertainty_notes.append(f"Connection `{rd.source} -[{rd.rel_type}]-> {rd.target}` is `{rd.verification_status}`.")
        if rd.source_document and rd.source_document not in source_docs_map:
            source_docs_map[rd.source_document] = SourceDocumentRef(
                filename=rd.source_document,
                pages=[rd.page] if rd.page and rd.page > 0 else [],
                verification_status=rd.verification_status,
            )

    missing_info: List[str] = []
    if result.get("error_category") == "no_records_found":
        missing_info.append("No matching equipment or relationship records were found in the active Relate workspace.")
    if result.get("intent") not in ("conversation_greeting", "conversation_capabilities") and not source_docs_map:
        missing_info.append("No linked source document citations were present on retrieved items.")
    if result.get("needs_clarification"):
        uncertainty_notes.append("User reference is ambiguous or ungrounded; clarification requested.")
    if result.get("impact_report"):
        ir = result["impact_report"]
        for uc in ir.get("unknown_or_unverified_connections") or []:
            uncertainty_notes.append(f"Unverified impact link `{uc.get('source')} -> {uc.get('target')}` excluded from verified conclusions.")

    if verified_cnt == 0 and unverified_cnt == 0 and result.get("intent") not in ("conversation_greeting", "conversation_capabilities"):
        overall_conf = "no_data" if result.get("error_category") == "no_records_found" else "partial_evidence"
    elif unverified_cnt > 0 or conflicting_cnt > 0:
        overall_conf = "uncertain" if verified_cnt == 0 else "partial_evidence"
    else:
        overall_conf = "verified"

    confidence_obj = ConfidenceAssessment(
        overall_status=overall_conf,
        verified_facts_count=verified_cnt,
        unverified_count=unverified_cnt,
        conflicting_count=conflicting_cnt,
        uncertainty_notes=list(dict.fromkeys(uncertainty_notes)),
    )

    return AgentQueryResponse(
        question=question,
        answer=final_answer,
        thread_id=active_thread_id,
        conversation_turns=max(1, len(msg_list) // 2),
        conversation_summary=str(result.get("conversation_summary") or ""),
        mode=result.get("mode", "deterministic_fallback"),
        needs_clarification=bool(result.get("needs_clarification")),
        error_category=result.get("error_category"),
        plan=result.get("plan") or [],
        graph_paths=result.get("graph_paths") or [],
        version_comparison=result.get("version_comparison") or [],
        pending_action=PendingActionPreview(**result["pending_action"]) if result.get("pending_action") else None,
        steps=[AgentStep(**s) for s in (result.get("steps") or [])],
        cypher_queries=result.get("cypher_queries") or [],
        executed_queries=executed_query_items,
        referenced_entities=referenced_entities,
        relationship_details=relationship_details,
        source_documents=list(source_docs_map.values()),
        page_references=sorted(page_refs_set),
        confidence=confidence_obj,
        missing_information=missing_info,
        impact_report=result.get("impact_report"),
        highlighted_node_ids=result.get("highlighted_node_ids") or [],
        highlighted_edge_ids=result.get("highlighted_edge_ids") or [],
        evidence=[EvidenceReference(**e) for e in (result.get("evidence") or [])],
        recalled_memories=[AgentMemoryItem(**m) for m in (result.get("recalled_memories") or [])],
        graph_context=graph_context,
    )
