from __future__ import annotations

import logging
import re
from typing import List

from app.config import settings
from app.schemas.models import (
    BatchAiReviewResult,
    BatchReviewDimension,
    IngestionPreviewResponse,
)

logger = logging.getLogger(__name__)

VALID_ID_RE = re.compile(r"^[A-Za-z0-9._-]{2,40}$")


def review_extracted_document(
    preview: IngestionPreviewResponse,
    *,
    is_duplicate: bool = False,
    duplicate_of_id: str | None = None,
) -> BatchAiReviewResult:
    """AI + deterministic policy reviewer evaluating 6 validation dimensions before bulk approval."""
    blocking: List[str] = []
    warnings: List[str] = list(preview.warnings or [])
    dimensions: List[BatchReviewDimension] = []

    # 1. Document Classification
    cls = preview.classification
    cls_findings: List[str] = []
    cls_status = "pass"
    cls_conf = float(cls.confidence) if cls else 0.75
    if cls is None:
        cls_status = "warn"
        cls_findings.append("No classifier metadata attached; relying on extension parser.")
    else:
        if cls.needs_confirmation or cls_conf < 0.55:
            cls_status = "fail"
            msg = f"Classification '{preview.document_type}' has low confidence ({cls_conf:.0%}); human confirmation required."
            cls_findings.append(msg)
            blocking.append(msg)
        else:
            cls_findings.append(f"Classified as '{preview.document_type}' ({cls_conf:.0%}) matching document content.")
    dimensions.append(BatchReviewDimension(name="Document Classification", status=cls_status, findings=cls_findings))

    # 2. Extraction Quality
    ext_findings: List[str] = []
    ext_status = "pass"
    total_extracted = (
        len(preview.entities)
        + len(preview.relationships)
        + len(preview.maintenance_records)
        + len(preview.safety_notes)
        + len(preview.hazop_items)
        + len(preview.inspection_records)
        + len(preview.sop_steps)
    )
    if len((preview.extracted_text or "").strip()) < 10:
        ext_status = "fail"
        msg = "Extracted text is empty or below minimum readable threshold."
        ext_findings.append(msg)
        blocking.append(msg)
    elif total_extracted == 0:
        ext_status = "fail"
        msg = "Critical extraction failure: 0 industrial entities, relationships, or records were extracted."
        ext_findings.append(msg)
        blocking.append(msg)
    else:
        invalid_tags = [e.id for e in preview.entities if not VALID_ID_RE.match(e.id or "")]
        if invalid_tags:
            ext_status = "fail"
            msg = f"Invalid equipment tag format detected: {', '.join(invalid_tags[:4])}."
            ext_findings.append(msg)
            blocking.append(msg)
        else:
            ext_findings.append(
                f"Extracted {len(preview.entities)} entities, {len(preview.relationships)} relationships, "
                f"{len(preview.maintenance_records)} maintenance, {len(preview.hazop_items)} HAZOP, "
                f"{len(preview.inspection_records)} inspection, and {len(preview.sop_steps)} SOP items."
            )
    dimensions.append(BatchReviewDimension(name="Extraction Quality", status=ext_status, findings=ext_findings))

    # 3. Entity Resolution
    res_findings: List[str] = []
    res_status = "pass"
    ambig = [c for c in preview.resolution_candidates if c.status == "ambiguous" and not c.approved_merge]
    dup_ids: List[str] = []
    seen_eids = set()
    for e in preview.entities:
        if e.id in seen_eids:
            dup_ids.append(e.id)
        seen_eids.add(e.id)
    if ambig:
        res_status = "fail"
        msg = f"{len(ambig)} ambiguous cross-document equipment match(es) require engineer merge confirmation."
        res_findings.append(msg)
        blocking.append(msg)
    if dup_ids:
        res_status = "fail"
        msg = f"Duplicate entity IDs extracted within document: {', '.join(sorted(set(dup_ids)))}."
        res_findings.append(msg)
        blocking.append(msg)
    if res_status == "pass":
        res_findings.append(f"All {len(preview.entities)} entity reference(s) resolved cleanly without ambiguity.")
    dimensions.append(BatchReviewDimension(name="Entity Resolution", status=res_status, findings=res_findings))

    # 4. Relationship Validation
    rel_findings: List[str] = []
    rel_status = "pass"
    uncertain_rels = [
        r for r in preview.relationships
        if r.include and r.approval_status != "rejected" and (r.confidence == "uncertain" or not r.verified)
    ]
    self_loops = [r for r in preview.relationships if r.source == r.target]
    missing_rel_ev = [r for r in preview.relationships if r.include and not (r.evidence or "").strip()]
    if uncertain_rels:
        rel_status = "fail"
        msg = f"{len(uncertain_rels)} relationship(s) are marked 'uncertain' and require human verification."
        rel_findings.append(msg)
        blocking.append(msg)
    if self_loops:
        rel_status = "fail"
        msg = f"{len(self_loops)} invalid self-loop relationship(s) detected."
        rel_findings.append(msg)
        blocking.append(msg)
    if missing_rel_ev:
        rel_status = "fail"
        msg = f"{len(missing_rel_ev)} relationship(s) lack supporting source evidence."
        rel_findings.append(msg)
        blocking.append(msg)
    if rel_status == "pass":
        rel_findings.append(f"Validated {len(preview.relationships)} extracted relationship(s) with directional evidence.")
    dimensions.append(BatchReviewDimension(name="Relationship Validation", status=rel_status, findings=rel_findings))

    # 5. Cross-Document Validation
    cross_findings: List[str] = []
    cross_status = "pass"
    unresolved_conflicts = [c for c in preview.conflicts if c.resolution == "pending"]
    if is_duplicate:
        cross_status = "fail"
        msg = f"Duplicate file content matches existing workspace document ({duplicate_of_id or 'previous upload'})."
        cross_findings.append(msg)
        blocking.append(msg)
    if unresolved_conflicts:
        cross_status = "fail"
        msg = f"{len(unresolved_conflicts)} conflicting specification value(s) across versions require human resolution."
        cross_findings.append(msg)
        blocking.append(msg)
    if cross_status == "pass":
        cross_findings.append("No duplicate uploads or unresolved cross-document specification conflicts detected.")
    dimensions.append(BatchReviewDimension(name="Cross-Document Validation", status=cross_status, findings=cross_findings))

    # 6. Evidence Validation
    ev_findings: List[str] = []
    ev_status = "pass"
    missing_ev_items = [
        item.id
        for item in (*preview.entities, *preview.maintenance_records, *preview.safety_notes, *preview.hazop_items, *preview.inspection_records)
        if getattr(item, "include", True) and (not getattr(item, "source_document", None) or not (getattr(item, "evidence", "") or "").strip())
    ]
    if missing_ev_items:
        ev_status = "fail"
        msg = f"{len(missing_ev_items)} extracted item(s) lack source document or text evidence."
        ev_findings.append(msg)
        blocking.append(msg)
    else:
        is_pdf = preview.filename.lower().endswith(".pdf")
        missing_pages = [
            e.id for e in preview.entities if e.page is None
        ] if is_pdf else []
        if missing_pages:
            ev_status = "warn"
            ev_findings.append(f"PDF page number missing on {len(missing_pages)} item(s), though text evidence is present.")
        else:
            ev_findings.append("All extracted entities and records carry source document & provenance evidence.")
    dimensions.append(BatchReviewDimension(name="Evidence Validation", status=ev_status, findings=ev_findings))

    # Optional grounded LLM review note when key configured (policy eligibility ALWAYS stays deterministic!)
    reviewed_by = "deterministic_batch_reviewer"
    summary_text = (
        f"Eligible for bulk approval: passed all 6 validation dimensions ({len(preview.entities)} entities, "
        f"{len(preview.relationships)} verified relationships)."
        if not blocking
        else f"Requires human review ({len(blocking)} blocker(s)): " + "; ".join(blocking[:3])
    )
    if (settings.openai_api_key.strip() or settings.gemini_api_key.strip()) and total_extracted > 0:
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from langchain_openai import ChatOpenAI

            if settings.openai_api_key.strip():
                llm = ChatOpenAI(
                    model=settings.openai_model,
                    api_key=settings.openai_api_key.strip(),
                    base_url=settings.openai_base_url.strip() or None,
                    temperature=0,
                )
            else:
                llm = ChatOpenAI(
                    model=settings.gemini_model,
                    api_key=settings.gemini_api_key.strip(),
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                    temperature=0,
                )
            resp = llm.invoke([
                SystemMessage(content="Summarize this deterministic industrial extraction audit in 1-2 factual sentences without inventing any facts."),
                HumanMessage(content=f"File: {preview.filename} ({preview.document_type}), Summary: {summary_text}"),
            ])
            llm_note = str(resp.content).strip()
            if llm_note:
                summary_text = llm_note
                reviewed_by = "langgraph_ai+policy_reviewer"
        except Exception as exc:
            logger.debug("Optional LLM batch review summary skipped: %s", exc)

    eligible = len(blocking) == 0
    return BatchAiReviewResult(
        eligible_for_bulk_approval=eligible,
        overall_status="ready_for_approval" if eligible else "needs_attention",
        classification_confidence=cls_conf,
        dimensions=dimensions,
        blocking_reasons=blocking,
        warnings=warnings,
        summary=summary_text,
        reviewed_by=reviewed_by,
    )
