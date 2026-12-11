from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

from app.schemas.models import ClassificationInfo

DOCUMENT_TYPES = (
    "pid",
    "pfd",
    "datasheet",
    "line_list",
    "hazop",
    "sop",
    "maintenance_report",
    "inspection_report",
    "json_dataset",
    "excel_workbook",
    "generic_engineering",
)


def classify_document(
    *,
    filename: str,
    text: str,
    suffix: str,
    pdf_drawing_count: int = 0,
    table_headers: Optional[List[str]] = None,
) -> ClassificationInfo:
    """Classify an engineering document using text, headings, tables, metadata, and drawing signals."""
    if suffix == ".json":
        return ClassificationInfo(
            document_type="json_dataset",
            confidence=0.98,
            needs_confirmation=False,
            signals=["JSON file structure"],
        )

    lower = text.lower()
    fname = Path(filename).name.lower()
    headers = {h.strip().lower() for h in (table_headers or [])}

    scores: Dict[str, float] = {t: 0.0 for t in DOCUMENT_TYPES}
    signals: Dict[str, List[str]] = {t: [] for t in DOCUMENT_TYPES}

    def add(dtype: str, pts: float, reason: str) -> None:
        scores[dtype] += pts
        signals[dtype].append(reason)

    # 1. P&ID signals
    if re.search(r"\bp\s*&\s*id\b|piping\s+and\s+instrumentation", lower):
        add("pid", 0.50, "P&ID title/heading detected")
    if pdf_drawing_count >= 5:
        add("pid", 0.25, f"Vector schematic drawings detected ({pdf_drawing_count} paths)")
    inst_tags = len(re.findall(r"\b(?:PT|FT|LT|TT|AT|PI|FI|CV|XV|PSV)-\d{2,4}\b", text))
    line_tags = len(re.findall(r"\bL-\d{2,4}[A-Z]?\b", text))
    if inst_tags >= 1:
        add("pid", 0.25, f"Instrument/valve tags detected ({inst_tags})")
    if line_tags >= 2:
        add("pid", 0.20, f"Pipeline line tags detected ({line_tags})")
    if "pid" in fname or "p&id" in fname:
        add("pid", 0.15, "Filename hint")

    # 2. PFD signals
    if re.search(r"\bpfd\b|process\s+flow\s+diagram|process\s+flow\s+scheme", lower):
        add("pfd", 0.55, "PFD title/heading detected")
    if re.search(r"\b(?:stream|stage|process\s+unit|unit-\d+)\b", lower):
        add("pfd", 0.30, "Process unit/stream terminology")
    if "pfd" in fname:
        add("pfd", 0.15, "Filename hint")

    # 3. Line list signals
    if "line list" in lower or "line schedule" in lower:
        add("line_list", 0.55, "Line list heading detected")
    if {"line_number", "fluid"}.issubset(headers) or {"line_tag", "size_in"}.issubset(headers) or (
        "line" in " ".join(headers) and ("service" in " ".join(headers) or "fluid" in " ".join(headers))
    ):
        add("line_list", 0.55, "Line list tabular columns")
    if "line_list" in fname or "linelist" in fname:
        add("line_list", 0.20, "Filename hint")

    # 4. HAZOP signals
    hazop_hits = sum(
        1
        for kw in ("hazop", "deviation", "safeguard", "consequence", "cause", "guide word", "process node")
        if kw in lower
    )
    if hazop_hits >= 3:
        add("hazop", 0.70, f"HAZOP structure keywords ({hazop_hits} matches)")
    elif hazop_hits >= 1:
        add("hazop", 0.25 * hazop_hits, f"HAZOP keyword(s) ({hazop_hits})")
    if "hazop" in fname:
        add("hazop", 0.15, "Filename hint")

    # 5. SOP signals
    if re.search(r"\bsop\b|standard\s+operating\s+procedure|operating\s+procedure", lower):
        add("sop", 0.55, "SOP heading detected")
    step_count = len(re.findall(r"(?m)^\s*(?:step\s+\d+|\d+\.)\s+", lower))
    if step_count >= 2:
        add("sop", 0.30, f"Numbered procedure steps ({step_count})")
    if any(k in lower for k in ("precaution", "operating limits", "startup", "shutdown procedure")):
        add("sop", 0.20, "Procedural operating limits/precautions")
    if "sop" in fname:
        add("sop", 0.15, "Filename hint")

    # 6. Equipment Datasheet signals
    if "datasheet" in lower or "data sheet" in lower or re.search(r"\bds-[a-z0-9]+\b", lower):
        add("datasheet", 0.50, "Datasheet heading/code")
    ds_fields = sum(
        1
        for kw in (
            "equipment:",
            "manufacturer:",
            "rated flow",
            "flow rate",
            "capacity:",
            "design pressure",
            "design temperature",
            "material:",
            "type:",
        )
        if kw in lower
    )
    if ds_fields >= 2:
        add("datasheet", 0.40, f"Equipment datasheet specification fields ({ds_fields})")
    if "datasheet" in fname:
        add("datasheet", 0.15, "Filename hint")

    # 7. Maintenance Report signals
    maint_hits = sum(
        1
        for kw in ("finding:", "severity:", "recommended action:", "maintenance", "work order", "repair")
        if kw in lower
    )
    if maint_hits >= 2:
        add("maintenance_report", 0.65, f"Maintenance report fields ({maint_hits})")
    if "maintenance" in fname:
        add("maintenance_report", 0.15, "Filename hint")

    # 8. Inspection Report signals
    insp_hits = sum(
        1
        for kw in ("inspection report", "inspection date", "defect", "ndt", "thickness", "visual inspection", "inspector")
        if kw in lower
    )
    if insp_hits >= 2:
        add("inspection_report", 0.65, f"Inspection terminology ({insp_hits})")
    if "inspection" in fname:
        add("inspection_report", 0.20, "Filename hint")

    # 9. Tabular CSV / Excel generic
    if suffix == ".csv" and {"source", "target"}.issubset(headers):
        return ClassificationInfo(
            document_type="pid",
            confidence=0.88,
            needs_confirmation=False,
            signals=["Directed relationship CSV table (source, target, type)"],
        )
    if suffix == ".csv" and ("tag" in headers or "id" in headers):
        add("datasheet", 0.72, "Equipment master CSV table")
    if suffix == ".csv" and ({"record_id", "issue"}.issubset(headers) or {"equipment_tag", "issue"}.issubset(headers)):
        add("maintenance_report", 0.85, "Maintenance CSV table")
    if suffix == ".xlsx" and max(scores.values()) < 0.50:
        add("excel_workbook", 0.60, "Multi-sheet Excel workbook")

    best_type = max(scores, key=lambda k: scores[k])
    best_score = min(0.99, round(scores[best_type], 2))

    if best_score < 0.35:
        return ClassificationInfo(
            document_type="generic_engineering",
            confidence=max(0.25, best_score),
            needs_confirmation=True,
            signals=["Low classification confidence; confirm document type before committing."],
        )

    return ClassificationInfo(
        document_type=best_type,
        confidence=best_score,
        needs_confirmation=best_score < 0.65,
        signals=signals[best_type] or ["Heuristic classification"],
    )
