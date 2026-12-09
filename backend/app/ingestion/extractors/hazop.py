from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    infer_equipment_type,
    split_page_lines,
)
from app.schemas.models import ExtractedEntityDraft, HazopHazardDraft


def extract_hazop(
    *,
    filename: str,
    text: str,
    is_pdf: bool = False,
) -> Tuple[List[ExtractedEntityDraft], List[HazopHazardDraft], List[str]]:
    line_records = split_page_lines(text, is_pdf=is_pdf)
    hazop_items: List[HazopHazardDraft] = []
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    warnings: List[str] = []

    current: Dict[str, str] = {}
    current_page: Optional[int] = None
    seq = 1

    def flush() -> None:
        nonlocal seq
        if current.get("hazard") or current.get("deviation") or current.get("consequence"):
            eq_id = current.get("equipment_id")
            if eq_id and eq_id not in entities_map:
                entities_map[eq_id] = ExtractedEntityDraft(
                    id=eq_id,
                    name=eq_id,
                    equipment_type=infer_equipment_type(eq_id),
                    source_document=filename,
                    page=current_page,
                    extraction_method="hazop_parser",
                    evidence=f"Referenced in HAZOP node {current.get('process_node', '')}",
                    confidence="medium",
                    confidence_score=0.80,
                )
            hid = f"HAZ-{Path(filename).stem[:6].upper()}-{seq:03d}"
            seq += 1
            hazop_items.append(
                HazopHazardDraft(
                    id=hid,
                    process_node=current.get("process_node", ""),
                    equipment_id=eq_id,
                    deviation=current.get("deviation", ""),
                    hazard=current.get("hazard") or current.get("deviation") or "Process Hazard",
                    cause=current.get("cause", ""),
                    consequence=current.get("consequence", ""),
                    safeguard=current.get("safeguard", ""),
                    recommendation=current.get("recommendation", ""),
                    severity=current.get("severity", "High" if "high" in current.get("consequence", "").lower() else "Medium"),
                    source_document=filename,
                    page=current_page,
                    evidence=" | ".join(
                        f"{k}: {v}"
                        for k, v in current.items()
                        if k in {"process_node", "deviation", "hazard", "cause", "consequence", "safeguard"} and v
                    ),
                    confidence="verified",
                )
            )
        current.clear()

    for pg, line in line_records:
        if re.match(r"^(?:Process\s+Node|Node)\s*:", line, re.IGNORECASE):
            flush()
            current_page = pg
            val = line.split(":", 1)[1].strip()
            current["process_node"] = val
            eq_m = [m.upper() for m in EQUIPMENT_TAG_RE.findall(val) if not m.upper().startswith(NON_EQUIPMENT_PREFIXES)]
            if eq_m:
                current["equipment_id"] = eq_m[0]
            continue

        if ":" in line:
            key_raw, val = line.split(":", 1)
            k = key_raw.strip().lower()
            v = val.strip()
            if k in {"equipment", "equipment id", "tag"}:
                eq_m = [m.upper() for m in EQUIPMENT_TAG_RE.findall(v) if not m.upper().startswith(NON_EQUIPMENT_PREFIXES)]
                if eq_m:
                    current["equipment_id"] = eq_m[0]
                current_page = current_page or pg
            elif k in {"deviation", "guide word"}:
                if current.get("deviation"):
                    flush()
                current["deviation"] = v
                current_page = current_page or pg
            elif k in {"hazard", "risk"}:
                current["hazard"] = v
                current_page = current_page or pg
            elif k == "cause":
                current["cause"] = v
            elif k in {"consequence", "consequences"}:
                current["consequence"] = v
            elif k in {"safeguard", "safeguards", "existing safeguard", "existing safeguards"}:
                current["safeguard"] = v
            elif k in {"recommendation", "recommendations", "action"}:
                current["recommendation"] = v
            elif k == "severity":
                current["severity"] = v.capitalize()

    flush()
    return list(entities_map.values()), hazop_items, warnings
