from __future__ import annotations

import re
from typing import Dict, List, Tuple

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    PROCESS_UNIT_RE,
    extract_explicit_relationships,
    extract_safety_from_lines,
    infer_equipment_type,
    split_page_lines,
)
from app.schemas.models import (
    ExtractedEntityDraft,
    ExtractedRelationshipDraft,
    ExtractedSafetyDraft,
)


def extract_pfd(
    *,
    filename: str,
    text: str,
    is_pdf: bool = False,
) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedSafetyDraft],
    List[str],
]:
    line_records = split_page_lines(text, is_pdf=is_pdf)
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    warnings: List[str] = []

    current_unit: str | None = None
    for pg, line in line_records:
        unit_match = re.match(r"^(?:Process\s+Unit|Unit)\s*[:\-–]\s*([A-Z0-9-]+)\s*(?:[-–]\s*(.+))?$", line, re.IGNORECASE)
        if unit_match:
            uid = unit_match.group(1).upper()
            uname = (unit_match.group(2) or uid).strip()
            current_unit = uid
            entities_map[uid] = ExtractedEntityDraft(
                id=uid,
                name=uname,
                equipment_type="ProcessUnit",
                description=f"Process Unit {uname}",
                source_document=filename,
                page=pg,
                extraction_method="pfd_unit_parser",
                evidence=line,
                confidence="verified",
                confidence_score=0.95,
            )
            continue

        dash_match = re.match(r"^([A-Z]{1,4}-\d{1,4}[A-Z]?)\s*[-–:]\s*(.+)$", line)
        if dash_match:
            tag = dash_match.group(1).upper()
            name = dash_match.group(2).strip()
            if not tag.startswith(NON_EQUIPMENT_PREFIXES):
                eq_type = infer_equipment_type(tag, name)
                entities_map[tag] = ExtractedEntityDraft(
                    id=tag,
                    name=name,
                    equipment_type=eq_type,
                    location=current_unit or "",
                    description=f"{name} ({eq_type})",
                    source_document=filename,
                    page=pg,
                    extraction_method="pfd_text_parser",
                    evidence=line,
                    confidence="verified",
                    confidence_score=0.95,
                )

    relationships = extract_explicit_relationships(line_records, filename, method="pfd_text_parser")

    # Link equipment to current ProcessUnit if detected
    if current_unit and current_unit in entities_map:
        for eq_id, ent in entities_map.items():
            if eq_id != current_unit and ent.location == current_unit:
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=eq_id,
                        target=current_unit,
                        type="INSTALLED_IN",
                        source_document=filename,
                        page=ent.page,
                        extraction_method="pfd_unit_parser",
                        evidence=f"{eq_id} listed under Process Unit {current_unit}",
                        confidence="verified",
                        confidence_score=0.90,
                        verified=True,
                    )
                )

    for pg, line in line_records:
        if line.lower().startswith(("document:", "plant:", "title:")):
            continue
        for m in PROCESS_UNIT_RE.findall(line):
            uid = m.upper()
            if uid not in entities_map:
                entities_map[uid] = ExtractedEntityDraft(
                    id=uid,
                    name=uid,
                    equipment_type="ProcessUnit",
                    source_document=filename,
                    page=pg,
                    extraction_method="pfd_unit_parser",
                    evidence=line,
                    confidence="medium",
                    confidence_score=0.75,
                )
        for m in EQUIPMENT_TAG_RE.findall(line):
            tag = m.upper()
            if not tag.startswith(NON_EQUIPMENT_PREFIXES) and tag not in entities_map:
                entities_map[tag] = ExtractedEntityDraft(
                    id=tag,
                    name=tag,
                    equipment_type=infer_equipment_type(tag, line),
                    source_document=filename,
                    page=pg,
                    extraction_method="pfd_tag_scanner",
                    evidence=line,
                    confidence="medium",
                    confidence_score=0.75,
                )

    safety_notes = extract_safety_from_lines(line_records, filename, method="pfd_safety_extractor")
    return list(entities_map.values()), relationships, safety_notes, warnings
