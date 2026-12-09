from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    extract_safety_from_lines,
    infer_equipment_type,
    split_page_lines,
)
from app.schemas.models import ExtractedEntityDraft, ExtractedSafetyDraft

SPEC_EXCLUDE_KEYS = {"document", "equipment", "description", "plant", "status", "safety", "hazard", "warning", "area", "location"}


def extract_datasheet(
    *,
    filename: str,
    text: str,
    is_pdf: bool = False,
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedSafetyDraft], List[str]]:
    line_records = split_page_lines(text, is_pdf=is_pdf)
    entities: List[ExtractedEntityDraft] = []
    warnings: List[str] = []

    kv_blocks: Dict[str, str] = {}
    kv_pages: Dict[str, Optional[int]] = {}
    for pg, line in line_records:
        if ":" in line and "|" not in line:
            k, v = line.split(":", 1)
            k_low = k.strip().lower()
            kv_blocks[k_low] = v.strip()
            kv_pages[k_low] = pg

    if "equipment" in kv_blocks:
        eq_match = EQUIPMENT_TAG_RE.search(kv_blocks["equipment"])
        if eq_match:
            tag = eq_match.group(1).upper()
            if not tag.startswith(NON_EQUIPMENT_PREFIXES):
                name = kv_blocks.get("description") or kv_blocks.get("name") or tag
                eq_type_raw = kv_blocks.get("type") or name
                eq_type = infer_equipment_type(tag, eq_type_raw)
                specs: Dict[str, Any] = {}
                for k, v in kv_blocks.items():
                    if k not in SPEC_EXCLUDE_KEYS and v:
                        specs[k.replace(" ", "_")] = v
                entities.append(
                    ExtractedEntityDraft(
                        id=tag,
                        name=name,
                        equipment_type=eq_type,
                        description=name,
                        location=kv_blocks.get("area") or kv_blocks.get("location") or "",
                        status=kv_blocks.get("status") or "Operational",
                        specifications=specs,
                        source_document=filename,
                        page=kv_pages.get("equipment"),
                        extraction_method="datasheet_kv_parser",
                        evidence=f"Equipment: {kv_blocks['equipment']} | Description: {name}",
                        confidence="verified",
                        confidence_score=0.96,
                    )
                )

    default_eq = entities[0].id if len(entities) == 1 else None
    safety_notes = extract_safety_from_lines(
        line_records,
        filename,
        default_eq=default_eq,
        method="datasheet_safety_extractor",
    )
    return entities, safety_notes, warnings
