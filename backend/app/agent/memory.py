from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from app.database.relate_client import RelateClient, relate_client

ALLOWED_MEMORY_CATEGORIES = {"decision", "observation", "task", "discussion"}

TRIVIAL_MESSAGES = {
    "hi",
    "hello",
    "hey",
    "thanks",
    "thank you",
    "ok",
    "okay",
    "bye",
    "help",
}

TAG_RE = re.compile(r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\b")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _token_set(text: str) -> Set[str]:
    return {t for t in _normalize_text(text).split() if len(t) > 2}


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _deserialize_memory_row(row: Dict[str, Any]) -> Dict[str, Any]:
    eq_ids: List[str] = []
    doc_names: List[str] = []
    threads: List[str] = []
    try:
        eq_ids = json.loads(row.get("equipment_ids_json") or "[]")
    except Exception:
        eq_ids = []
    try:
        doc_names = json.loads(row.get("document_names_json") or "[]")
    except Exception:
        doc_names = []
    try:
        threads = json.loads(row.get("source_threads_json") or "[]")
    except Exception:
        threads = []

    return {
        "id": row["id"],
        "workspace_id": row["workspace_id"],
        "user_id": row["user_id"],
        "category": row.get("category") or "observation",
        "summary": row.get("summary") or "",
        "equipment_ids": eq_ids,
        "document_names": doc_names,
        "source_thread_id": row.get("source_thread_id") or "",
        "source_threads": threads,
        "status": row.get("status") or "active",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
        "consolidated_count": int(row.get("consolidated_count") or 1),
    }


def list_memories(
    workspace_id: str,
    user_id: str,
    *,
    category: Optional[str] = None,
    equipment_id: Optional[str] = None,
    include_archived: bool = False,
    client: RelateClient = relate_client,
) -> List[Dict[str, Any]]:
    """Return authorized AgentMemory records for a user and workspace."""
    if not client.store_exists():
        return []

    clauses = ["m.workspace_id = $workspace_id", "m.user_id = $user_id"]
    if not include_archived:
        clauses.append("coalesce(m.archived, false) = false")
        clauses.append("coalesce(m.status, 'active') <> 'archived'")
    params: Dict[str, Any] = {"workspace_id": workspace_id, "user_id": user_id}
    if category and category in ALLOWED_MEMORY_CATEGORIES:
        clauses.append("m.category = $category")
        params["category"] = category

    where_sql = " AND ".join(clauses)
    cypher = f"""
    MATCH (m:AgentMemory)
    WHERE {where_sql}
    RETURN m.id AS id, m.workspace_id AS workspace_id, m.user_id AS user_id,
           m.category AS category, m.summary AS summary,
           m.equipment_ids_json AS equipment_ids_json,
           m.document_names_json AS document_names_json,
           m.source_thread_id AS source_thread_id,
           m.source_threads_json AS source_threads_json,
           m.status AS status, m.created_at AS created_at,
           m.updated_at AS updated_at, m.consolidated_count AS consolidated_count
    ORDER BY m.updated_at DESC, m.id ASC
    """
    rows = client.execute_read(cypher, params)
    items = [_deserialize_memory_row(r) for r in rows]
    if equipment_id:
        items = [it for it in items if equipment_id in it["equipment_ids"]]
    return items


def store_memory_record(
    *,
    workspace_id: str,
    user_id: str,
    category: str,
    summary: str,
    equipment_ids: Optional[Iterable[str]] = None,
    document_names: Optional[Iterable[str]] = None,
    source_thread_id: str = "",
    status: str = "active",
    client: RelateClient = relate_client,
) -> Optional[Dict[str, Any]]:
    """Persist or consolidate a structured long-term AgentMemory record in Relate."""
    clean_summary = re.sub(r"\s+", " ", (summary or "").strip())
    if len(clean_summary) < 8:
        return None
    norm = _normalize_text(clean_summary)
    if norm in TRIVIAL_MESSAGES:
        return None

    cat = category.lower().strip() if category else "observation"
    if cat not in ALLOWED_MEMORY_CATEGORIES:
        cat = "observation"

    eq_list = sorted({str(e).strip().upper() for e in (equipment_ids or []) if str(e).strip()})
    doc_list = sorted({str(d).strip() for d in (document_names or []) if str(d).strip()})
    now = _utc_now()

    # Ensure DB exists before consolidating/writing
    existing = list_memories(workspace_id, user_id, category=cat, client=client) if client.store_exists() else []
    new_tokens = _token_set(clean_summary)

    matched_existing: Optional[Dict[str, Any]] = None
    for row in existing:
        if _normalize_text(row["summary"]) == norm:
            matched_existing = row
            break
        if _jaccard(new_tokens, _token_set(row["summary"])) >= 0.78:
            matched_existing = row
            break

    if matched_existing is not None:
        merged_eq = sorted(set(matched_existing["equipment_ids"]) | set(eq_list))
        merged_docs = sorted(set(matched_existing["document_names"]) | set(doc_list))
        merged_threads = list(dict.fromkeys([t for t in matched_existing["source_threads"] + [source_thread_id] if t]))
        updated_summary = clean_summary if len(clean_summary) > len(matched_existing["summary"]) else matched_existing["summary"]
        new_count = matched_existing["consolidated_count"] + 1
        stmts = [
            (
                """
                MATCH (m:AgentMemory {id: $id, workspace_id: $workspace_id, user_id: $user_id})
                SET m.summary = $summary,
                    m.norm_text = $norm_text,
                    m.equipment_ids_json = $eq_json,
                    m.document_names_json = $doc_json,
                    m.source_threads_json = $threads_json,
                    m.updated_at = $updated_at,
                    m.consolidated_count = $consolidated_count
                """,
                {
                    "id": matched_existing["id"],
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "summary": updated_summary,
                    "norm_text": _normalize_text(updated_summary),
                    "eq_json": json.dumps(merged_eq),
                    "doc_json": json.dumps(merged_docs),
                    "threads_json": json.dumps(merged_threads),
                    "updated_at": now,
                    "consolidated_count": new_count,
                },
            )
        ]
        mem_id = matched_existing["id"]
        eq_to_link = merged_eq
        docs_to_link = merged_docs
    else:
        mem_id = f"MEM-{uuid.uuid4().hex[:8].upper()}"
        threads = [source_thread_id] if source_thread_id else []
        stmts = [
            (
                """
                MERGE (m:AgentMemory {id: $id, workspace_id: $workspace_id})
                SET m.user_id = $user_id,
                    m.category = $category,
                    m.summary = $summary,
                    m.norm_text = $norm_text,
                    m.equipment_ids_json = $eq_json,
                    m.document_names_json = $doc_json,
                    m.source_thread_id = $source_thread_id,
                    m.source_threads_json = $threads_json,
                    m.status = $status,
                    m.created_at = $created_at,
                    m.updated_at = $updated_at,
                    m.consolidated_count = 1
                """,
                {
                    "id": mem_id,
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "category": cat,
                    "summary": clean_summary,
                    "norm_text": norm,
                    "eq_json": json.dumps(eq_list),
                    "doc_json": json.dumps(doc_list),
                    "source_thread_id": source_thread_id,
                    "threads_json": json.dumps(threads),
                    "status": status,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        ]
        eq_to_link = eq_list
        docs_to_link = doc_list

    for eq_id in eq_to_link:
        stmts.append(
            (
                """
                MATCH (m:AgentMemory {id: $mem_id, workspace_id: $workspace_id, user_id: $user_id})
                MATCH (e:Equipment {id: $eq_id, workspace_id: $workspace_id})
                MERGE (m)-[:ABOUT_EQUIPMENT]->(e)
                """,
                {"mem_id": mem_id, "eq_id": eq_id, "workspace_id": workspace_id, "user_id": user_id},
            )
        )
    for fname in docs_to_link:
        stmts.append(
            (
                """
                MATCH (m:AgentMemory {id: $mem_id, workspace_id: $workspace_id, user_id: $user_id})
                MATCH (d:Document {filename: $filename, workspace_id: $workspace_id})
                MERGE (m)-[:REFERENCES_DOCUMENT]->(d)
                """,
                {"mem_id": mem_id, "filename": fname, "workspace_id": workspace_id, "user_id": user_id},
            )
        )

    client.execute_write_batch(stmts)
    records = list_memories(workspace_id, user_id, client=client)
    for rec in records:
        if rec["id"] == mem_id:
            return rec
    return None


def retrieve_relevant_memories(
    *,
    workspace_id: str,
    user_id: str,
    question: str,
    mentioned_tags: Optional[List[str]] = None,
    limit: int = 5,
    client: RelateClient = relate_client,
) -> List[Dict[str, Any]]:
    """Recall relevant AgentMemory nodes via Relate graph links + keyword overlap."""
    if not client.store_exists():
        return []

    tags = {t.upper() for t in (mentioned_tags or []) if t}
    q_tokens = _token_set(question)
    candidates = list_memories(workspace_id, user_id, client=client)
    if not candidates:
        return []

    # Also traverse 1-hop related equipment so memories on neighbors of mentioned tags are surfaced
    neighbor_tags: Set[str] = set()
    if tags:
        neighbor_rows = client.execute_read(
            """
            MATCH (e:Equipment {workspace_id: $workspace_id})-[:FEEDS|DISCHARGES_TO|CONNECTED_TO]-(n:Equipment {workspace_id: $workspace_id})
            WHERE e.id IN $tags
            RETURN DISTINCT n.id AS neighbor_id
            """,
            {"workspace_id": workspace_id, "tags": list(tags)},
        )
        neighbor_tags = {r["neighbor_id"] for r in neighbor_rows if r.get("neighbor_id")}

    scored: List[tuple[float, Dict[str, Any]]] = []
    for mem in candidates:
        if mem["status"] == "dismissed":
            continue
        score = 0.0
        mem_tags = set(mem["equipment_ids"])
        if tags & mem_tags:
            score += 5.0 * len(tags & mem_tags)
        if neighbor_tags & mem_tags:
            score += 2.0 * len(neighbor_tags & mem_tags)
        overlap = q_tokens & _token_set(mem["summary"])
        score += 1.2 * len(overlap)
        if mem["category"] in ("decision", "task") and mem["status"] == "active":
            score += 0.6
        if score > 0 or not tags:
            scored.append((score, mem))

    scored.sort(key=lambda pair: (-pair[0], pair[1]["updated_at"]), reverse=False)
    # Sort descending by score then updated_at descending
    scored.sort(key=lambda pair: (pair[0], pair[1]["updated_at"]), reverse=True)
    return [mem for score, mem in scored[:limit] if score > 0 or (not tags and mem["category"] in ("decision", "task", "observation"))]


def update_memory(
    *,
    memory_id: str,
    workspace_id: str,
    user_id: str,
    summary: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    client: RelateClient = relate_client,
) -> Optional[Dict[str, Any]]:
    existing = [m for m in list_memories(workspace_id, user_id, client=client) if m["id"] == memory_id]
    if not existing:
        return None
    cur = existing[0]
    new_summary = re.sub(r"\s+", " ", summary.strip()) if summary else cur["summary"]
    new_cat = category.lower().strip() if (category and category.lower().strip() in ALLOWED_MEMORY_CATEGORIES) else cur["category"]
    new_status = status.lower().strip() if status else cur["status"]

    client.execute_write_batch(
        [
            (
                """
                MATCH (m:AgentMemory {id: $id, workspace_id: $workspace_id, user_id: $user_id})
                SET m.summary = $summary,
                    m.norm_text = $norm_text,
                    m.category = $category,
                    m.status = $status,
                    m.updated_at = $updated_at
                """,
                {
                    "id": memory_id,
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "summary": new_summary,
                    "norm_text": _normalize_text(new_summary),
                    "category": new_cat,
                    "status": new_status,
                    "updated_at": _utc_now(),
                },
            )
        ]
    )
    updated = [m for m in list_memories(workspace_id, user_id, client=client) if m["id"] == memory_id]
    return updated[0] if updated else None


def delete_memory(
    *,
    memory_id: str,
    workspace_id: str,
    user_id: str,
    client: RelateClient = relate_client,
) -> bool:
    existing = [m for m in list_memories(workspace_id, user_id, client=client) if m["id"] == memory_id]
    if not existing:
        return False
    client.execute_write_batch(
        [
            (
                """
                MATCH (m:AgentMemory {id: $id, workspace_id: $workspace_id, user_id: $user_id})
                DETACH DELETE m
                """,
                {"id": memory_id, "workspace_id": workspace_id, "user_id": user_id},
            )
        ]
    )
    return True


def extract_memorable_facts(
    *,
    workspace_id: str,
    user_id: str,
    question: str,
    answer: str,
    mentioned_tags: List[str],
    evidence: List[Dict[str, Any]],
    thread_id: str,
    client: RelateClient = relate_client,
) -> Optional[Dict[str, Any]]:
    """Selectively persist high-value engineering memories without storing trivial chatter."""
    q_clean = question.strip()
    q_norm = _normalize_text(q_clean)
    if len(q_clean) < 12 or q_norm in TRIVIAL_MESSAGES:
        return None
    if not answer or "could not match a specific equipment tag" in answer.lower():
        return None

    q_low = q_clean.lower()
    tags = sorted({t.upper() for t in (mentioned_tags or []) if t})
    for m in TAG_RE.findall(answer):
        tags_set = set(tags)
        if m.upper() in answer and len(tags_set) < 5:
            tags_set.add(m.upper())
        tags = sorted(tags_set)

    docs = sorted({ev["source_document"] for ev in (evidence or []) if ev.get("source_document")})

    # Determine whether turn warrants memory storage & its category
    category: Optional[str] = None
    summary = ""

    if any(k in q_low for k in ("remember", "decision:", "decided", "we decided", "approved decision", "note that")):
        category = "decision"
        summary = q_clean
    elif any(k in q_low for k in ("action item", "follow up", "follow-up", "pending task", "todo", "schedule inspection", "need to inspect")):
        category = "task"
        summary = q_clean
    elif any(k in q_low for k in ("fail", "failure", "impact", "hazop", "safeguard", "leak", "vibration", "defect")):
        category = "observation"
        first_line = next((ln.strip().lstrip("#*- ") for ln in answer.splitlines() if ln.strip()), "")
        summary = f"Q: {q_clean[:120]} -> Finding: {first_line[:220]}"
    elif tags and evidence:
        category = "discussion"
        first_line = next((ln.strip().lstrip("#*- ") for ln in answer.splitlines() if ln.strip()), "")
        summary = f"Investigated {', '.join(tags[:3])}: {first_line[:220]}"

    if not category or not summary:
        return None

    return store_memory_record(
        workspace_id=workspace_id,
        user_id=user_id,
        category=category,
        summary=summary,
        equipment_ids=tags,
        document_names=docs,
        source_thread_id=thread_id,
        client=client,
    )
