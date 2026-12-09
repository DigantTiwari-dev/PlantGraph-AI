from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple

from app.schemas.models import (
    EntityResolutionCandidate,
    EquipmentSummary,
    ExtractedEntityDraft,
    SpecificationConflictItem,
)

TAG_EXTRACT_RE = re.compile(r"\b([A-Z]{1,4})[-\s]?(\d{1,4}[A-Z]?)\b")
PROSE_EQUIP_RE = re.compile(
    r"\b(?:(Feed|Transfer|Dosing|Booster|Centrifugal|Raw\s+Water|Chemical|Inline|Discharge)\s+)*"
    r"(Pump|Tank|Valve|Filter|Compressor|Heat\s*Exchanger)\s+(\d{2,4}[A-Z]?)\b",
    re.IGNORECASE,
)


def normalize_tag(raw: str) -> str:
    cleaned = (raw or "").strip().upper()
    m = TAG_EXTRACT_RE.search(cleaned)
    if m:
        prefix, num = m.group(1), m.group(2)
        if prefix not in {"STEP", "PAGE", "UNIT", "LINE", "BAR"}:
            return f"{prefix}-{num}"
    return cleaned


def _extract_number_token(text: str) -> Optional[str]:
    m = re.search(r"\b(\d{2,4}[A-Z]?)\b", (text or "").upper())
    return m.group(1) if m else None


def detect_prose_entity_aliases(text: str, filename: str) -> List[ExtractedEntityDraft]:
    """Detect prose equipment references like 'Feed Pump 101' without inventing IDs."""
    found: Dict[str, ExtractedEntityDraft] = {}
    for match in PROSE_EQUIP_RE.finditer(text):
        full_phrase = match.group(0).strip()
        eq_type_raw = match.group(2).strip().lower()
        eq_type = "HeatExchanger" if "exchanger" in eq_type_raw else eq_type_raw.capitalize()
        num = match.group(3).upper()
        prefix = {"Pump": "P", "Tank": "T", "Valve": "V", "Filter": "F", "Compressor": "C", "HeatExchanger": "E"}.get(eq_type, "EQ")
        cand_id = f"{prefix}-{num}"
        if cand_id not in found:
            found[cand_id] = ExtractedEntityDraft(
                id=cand_id,
                name=full_phrase,
                equipment_type=eq_type,
                aliases=[full_phrase],
                description=f"Prose reference '{full_phrase}' in {filename}",
                source_document=filename,
                extraction_method="prose_entity_detector",
                evidence=full_phrase,
                confidence="medium",
                confidence_score=0.70,
            )
    return list(found.values())


def resolve_entities_against_workspace(
    entities: List[ExtractedEntityDraft],
    existing_equipment: List[EquipmentSummary],
) -> Tuple[List[ExtractedEntityDraft], List[EntityResolutionCandidate]]:
    """Compare extracted entities against existing workspace equipment without auto-merging uncertain matches."""
    by_norm_id: Dict[str, EquipmentSummary] = {
        normalize_tag(eq.id): eq for eq in existing_equipment
    }
    candidates: List[EntityResolutionCandidate] = []

    for ent in entities:
        if ent.name and ent.name != ent.id and ent.name not in ent.aliases:
            ent.aliases.append(ent.name)

        norm_ent = normalize_tag(ent.id)
        # 1. Exact tag match (only for explicit tag extractions, never prose guesses)
        if ent.extraction_method != "prose_entity_detector" and norm_ent in by_norm_id:
            matched = by_norm_id[norm_ent]
            if ent.id != matched.id:
                # Tag normalization alias (e.g., "P101" vs "P-101"): ambiguous if names differ significantly
                sim = SequenceMatcher(None, ent.name.lower(), matched.name.lower()).ratio()
                is_ambig = ent.name != ent.id and sim < 0.70
                candidates.append(
                    EntityResolutionCandidate(
                        extracted_id=ent.id,
                        extracted_name=ent.name,
                        matched_equipment_id=matched.id,
                        matched_equipment_name=matched.name,
                        match_confidence=round(0.75 + 0.2 * sim, 2),
                        status="ambiguous" if is_ambig else "exact",
                        reason=(
                            f"Normalized tag '{ent.id}' matches existing '{matched.id}' ({matched.name}), "
                            "but descriptions differ — confirm merge."
                            if is_ambig
                            else f"Normalized tag '{ent.id}' matches existing '{matched.id}'."
                        ),
                        resolved_id=matched.id if not is_ambig else ent.id,
                        approved_merge=not is_ambig,
                    )
                )
                if not is_ambig:
                    ent.id = matched.id
            else:
                # Same exact tag ID; check if name conflicts noticeably
                sim = SequenceMatcher(None, ent.name.lower(), matched.name.lower()).ratio()
                if ent.name != ent.id and sim < 0.55:
                    candidates.append(
                        EntityResolutionCandidate(
                            extracted_id=ent.id,
                            extracted_name=ent.name,
                            matched_equipment_id=matched.id,
                            matched_equipment_name=matched.name,
                            match_confidence=0.80,
                            status="ambiguous",
                            reason=f"Tag '{ent.id}' matches existing '{matched.id}', but name '{ent.name}' differs from '{matched.name}'.",
                            resolved_id=matched.id,
                            approved_merge=False,
                        )
                    )
                else:
                    candidates.append(
                        EntityResolutionCandidate(
                            extracted_id=ent.id,
                            extracted_name=ent.name,
                            matched_equipment_id=matched.id,
                            matched_equipment_name=matched.name,
                            match_confidence=0.99,
                            status="exact",
                            reason=f"Exact equipment tag match with existing {matched.id}.",
                            resolved_id=matched.id,
                            approved_merge=True,
                        )
                    )
            continue

        # 2. Check number/type or fuzzy name match for ambiguous cross-document links
        ent_num = _extract_number_token(ent.id) or _extract_number_token(ent.name)
        best_match: Optional[EquipmentSummary] = None
        best_score = 0.0
        best_reason = ""
        for ex in existing_equipment:
            if ex.equipment_type.lower() != ent.equipment_type.lower():
                continue
            ex_num = _extract_number_token(ex.id)
            name_sim = SequenceMatcher(None, ent.name.lower(), ex.name.lower()).ratio()
            score = name_sim
            reason = f"Name similarity ({name_sim:.2f}) within type {ent.equipment_type}"
            if ent_num and ex_num and ent_num == ex_num:
                score = max(score, 0.78)
                reason = f"Shared numeric identifier '{ent_num}' and type '{ent.equipment_type}' with '{ex.id} ({ex.name})'"
            if score > best_score:
                best_score = score
                best_match = ex
                best_reason = reason

        if best_match is not None and best_score >= 0.72:
            candidates.append(
                EntityResolutionCandidate(
                    extracted_id=ent.id,
                    extracted_name=ent.name,
                    matched_equipment_id=best_match.id,
                    matched_equipment_name=best_match.name,
                    match_confidence=round(best_score, 2),
                    status="ambiguous",
                    reason=best_reason,
                    resolved_id=ent.id,
                    approved_merge=False,
                )
            )
        else:
            candidates.append(
                EntityResolutionCandidate(
                    extracted_id=ent.id,
                    extracted_name=ent.name,
                    match_confidence=0.0,
                    status="new",
                    reason="New equipment entity in workspace.",
                    resolved_id=ent.id,
                    approved_merge=False,
                )
            )

    return entities, candidates


def _norm_spec_key(key: str) -> str:
    return re.sub(r"\s+", "_", key.strip().lower())


def _norm_spec_val(val: object) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip().lower())


def detect_specification_conflicts(
    entities: List[ExtractedEntityDraft],
    existing_equipment: List[EquipmentSummary],
    *,
    incoming_source: str,
    incoming_version: int = 1,
) -> List[SpecificationConflictItem]:
    """Compare incoming equipment specifications against verified Relate values to surface conflicts."""
    if not existing_equipment:
        return []

    by_id: Dict[str, EquipmentSummary] = {ex.id: ex for ex in existing_equipment}
    conflicts: List[SpecificationConflictItem] = []
    seen_ids: set[str] = set()

    for ent in entities:
        existing = by_id.get(ent.id)
        if existing is None or not existing.specifications or not ent.specifications:
            continue

        existing_norm_map: Dict[str, tuple[str, object]] = {
            _norm_spec_key(k): (k, v)
            for k, v in existing.specifications.items()
            if v not in (None, "")
        }

        for in_key, in_val in ent.specifications.items():
            if in_val in (None, ""):
                continue
            norm_k = _norm_spec_key(in_key)
            if norm_k not in existing_norm_map:
                continue
            orig_k, ex_val = existing_norm_map[norm_k]
            if _norm_spec_val(ex_val) == _norm_spec_val(in_val):
                continue

            conf_id = f"CONF-{ent.id}-{norm_k}"
            if conf_id in seen_ids:
                continue
            seen_ids.add(conf_id)
            conflicts.append(
                SpecificationConflictItem(
                    id=conf_id,
                    equipment_id=ent.id,
                    spec_key=orig_k,
                    existing_value=ex_val,
                    existing_source=existing.source_document or "Verified Relate Graph",
                    existing_version=existing.document_version,
                    incoming_value=in_val,
                    incoming_source=incoming_source,
                    incoming_version=incoming_version,
                    incoming_page=ent.page,
                    evidence=ent.evidence or f"{orig_k}: existing '{ex_val}' vs incoming '{in_val}'",
                    resolution="pending",
                )
            )

    return conflicts
