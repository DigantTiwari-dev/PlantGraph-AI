from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Set, Tuple

from app.schemas.models import (
    ExtractedEntityDraft,
    ExtractedRelationshipDraft,
    ExtractedSafetyDraft,
)

EQUIPMENT_TAG_RE = re.compile(r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\b")
LINE_TAG_RE = re.compile(r"\b(L-\d{1,4}[A-Z]?)\b")
INSTRUMENT_TAG_RE = re.compile(r"\b((?:PT|FT|LT|TT|AT|PI|FI|LI|TI|AIC|FIC|LIC|PIC|TIC)-\d{1,4}[A-Z]?)\b")
VALVE_TAG_RE = re.compile(r"\b((?:V|XV|CV|HV|MOV|PSV|PRV|PCV|FCV|LCV)-\d{1,4}[A-Z]?)\b")
PROCESS_UNIT_RE = re.compile(r"\b(UNIT-\d{1,4}[A-Z]?|U-\d{1,4}[A-Z]?)\b")
NON_EQUIPMENT_PREFIXES = ("L-", "PID-", "PFD-", "MR-", "DOC-", "DS-", "E2E-", "REV-", "PLT-", "SAF-", "HAZ-", "SOP-", "INS-")

RELATION_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\s+(?:feeds|supplies|pumps\s+to)\s+([A-Z]{1,4}-\d{1,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{1,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "FEEDS",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\s+(?:discharges\s+to|flows\s+to|outputs\s+to)\s+([A-Z]{1,4}-\d{1,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{1,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "DISCHARGES_TO",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\s+(?:connects\s+to|connected\s+to|routes\s+to)\s+([A-Z]{1,4}-\d{1,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{1,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "CONNECTED_TO",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\s+(?:is\s+)?(?:measured\s+by|monitored\s+by)\s+([A-Z]{1,4}-\d{1,4}[A-Z]?)",
            re.IGNORECASE,
        ),
        "MEASURED_BY",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,4}-\d{1,4}[A-Z]?)\s+(?:is\s+)?(?:controlled\s+by|actuated\s+by)\s+([A-Z]{1,4}-\d{1,4}[A-Z]?)",
            re.IGNORECASE,
        ),
        "CONTROLLED_BY",
    ),
]

SAFETY_LINE_RE = re.compile(
    r"^(?:safety(?:\s+note|\s+warning|\s+requirement)?|hazard|warning|caution|ppe|loto|lockout|interlock|relief\s+valve)\s*:\s*(.+)$",
    re.IGNORECASE,
)
SAFETY_KEYWORD_RE = re.compile(
    r"\b(?:lockout|tagout|loto|ppe|relief\s+valve|overpressure|max(?:imum)?\s+(?:operating\s+)?pressure|"
    r"emergency\s+shutdown|esd|corrosive|toxic|flammable|isolation\s+required|hazard|protective\s+equipment)\b",
    re.IGNORECASE,
)


def infer_equipment_type(tag: str, context: str = "") -> str:
    ctx = context.lower()
    t = tag.upper()
    if INSTRUMENT_TAG_RE.match(t) or any(w in ctx for w in ("transmitter", "indicator", "sensor", "gauge", "analyzer", "instrument")):
        return "Instrument"
    if VALVE_TAG_RE.match(t) or "valve" in ctx:
        return "Valve"
    if "tank" in ctx or t.startswith(("T-", "TK-")):
        return "Tank"
    if "pump" in ctx or t.startswith("P-"):
        return "Pump"
    if "filter" in ctx or t.startswith("F-"):
        return "Filter"
    if "line" in ctx or "pipeline" in ctx or t.startswith(("L-", "PL-")):
        return "Pipeline"
    if "compressor" in ctx or t.startswith("C-"):
        return "Compressor"
    if "exchanger" in ctx or t.startswith(("E-", "HX-")):
        return "HeatExchanger"
    if "unit" in ctx or t.startswith(("UNIT-", "U-")):
        return "ProcessUnit"
    return "Equipment"


def infer_hazard_type(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("pressure", "relief", "overpressure")):
        return "Pressure/Relief"
    if any(k in lower for k in ("lockout", "tagout", "loto", "isolation")):
        return "Lockout/Isolation"
    if any(k in lower for k in ("ppe", "corrosive", "toxic", "chemical", "spill")):
        return "Chemical/PPE"
    if any(k in lower for k in ("vibration", "bearing", "seal", "leak")):
        return "Mechanical Integrity"
    return "General Safety"


def infer_safety_severity(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("critical", "emergency", "overpressure", "toxic", "high", "shutdown")):
        return "High"
    if any(k in lower for k in ("caution", "ppe", "warning", "lockout", "loto", "leak")):
        return "Medium"
    return "Low"


def split_page_lines(text: str, is_pdf: bool = False) -> List[Tuple[Optional[int], str]]:
    records: List[Tuple[Optional[int], str]] = []
    current_page: Optional[int] = 1 if is_pdf else None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pdf_pm = re.match(r"^---\s*Page\s+(\d+)(?:\s*\(OCR\))?\s*---$", line, re.IGNORECASE)
        if pdf_pm:
            current_page = int(pdf_pm.group(1))
            continue
        txt_pm = re.match(r"^Page\s+(\d+)$", line, re.IGNORECASE)
        if txt_pm:
            current_page = int(txt_pm.group(1))
            records.append((current_page, line))
            continue
        records.append((current_page, line))
    return records


def extract_safety_from_lines(
    line_records: List[Tuple[Optional[int], str]],
    filename: str,
    default_eq: Optional[str] = None,
    method: str = "text_safety_extractor",
) -> List[ExtractedSafetyDraft]:
    notes: List[ExtractedSafetyDraft] = []
    seen: Set[str] = set()
    seq = 1
    last_eq = default_eq
    for pg, line in line_records:
        eq_tags = [
            m.upper()
            for m in EQUIPMENT_TAG_RE.findall(line)
            if not m.upper().startswith(NON_EQUIPMENT_PREFIXES)
        ]
        if eq_tags:
            last_eq = eq_tags[0]

        explicit = SAFETY_LINE_RE.match(line)
        kw = SAFETY_KEYWORD_RE.search(line)
        if explicit or kw:
            req = explicit.group(1).strip() if explicit else line
            key = req.lower()
            if key in seen:
                continue
            seen.add(key)
            ht = infer_hazard_type(line)
            notes.append(
                ExtractedSafetyDraft(
                    id=f"SAF-{Path(filename).stem[:6].upper()}-{seq:03d}",
                    equipment_id=eq_tags[0] if eq_tags else last_eq,
                    title=f"{ht} Note",
                    hazard_type=ht,
                    severity=infer_safety_severity(line),
                    requirement=req,
                    source_document=filename,
                    page=pg,
                    extraction_method=method,
                    evidence=line,
                    confidence="verified" if explicit else "medium",
                    confidence_score=0.95 if explicit else 0.72,
                )
            )
            seq += 1
    return notes


def extract_explicit_relationships(
    line_records: List[Tuple[Optional[int], str]],
    filename: str,
    method: str = "text_relation_extractor",
) -> List[ExtractedRelationshipDraft]:
    rels: List[ExtractedRelationshipDraft] = []
    seen: Set[Tuple[str, str, str]] = set()
    for pg, line in line_records:
        for pattern, rtype in RELATION_PATTERNS:
            for match in pattern.finditer(line):
                src = match.group(1).upper()
                dst = match.group(2).upper()
                ltag = match.group(3).upper() if match.lastindex and match.lastindex >= 3 and match.group(3) else None
                if src == dst or src.startswith(NON_EQUIPMENT_PREFIXES) or dst.startswith(NON_EQUIPMENT_PREFIXES):
                    continue
                key = (src, rtype, dst)
                if key not in seen:
                    seen.add(key)
                    rels.append(
                        ExtractedRelationshipDraft(
                            source=src,
                            target=dst,
                            type=rtype,
                            line_tag=ltag,
                            source_document=filename,
                            page=pg,
                            extraction_method=method,
                            evidence=line,
                            confidence="verified",
                            confidence_score=0.95,
                            verified=True,
                        )
                    )
    return rels
