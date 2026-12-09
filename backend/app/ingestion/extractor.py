from __future__ import annotations

import csv
import io
import json
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pymupdf
from openpyxl import load_workbook

from app.config import settings
from app.schemas.models import (
    ExtractedEntityDraft,
    ExtractedMaintenanceDraft,
    ExtractedRelationshipDraft,
    ExtractedSafetyDraft,
    IngestionPreviewResponse,
)

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".pdf", ".csv", ".json", ".txt", ".xlsx"}
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB

EQUIPMENT_TAG_RE = re.compile(r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\b")
LINE_TAG_RE = re.compile(r"\b(L-\d{2,4}[A-Z]?)\b")
NON_EQUIPMENT_PREFIXES = ("L-", "PID-", "MR-", "DOC-", "DS-", "E2E-", "REV-", "PLT-", "SAF-")

_RELATION_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\s+(?:feeds|supplies|pumps\s+to)\s+([A-Z]{1,3}-\d{2,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{2,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "FEEDS",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\s+(?:discharges\s+to|flows\s+to|outputs\s+to)\s+([A-Z]{1,3}-\d{2,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{2,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "DISCHARGES_TO",
    ),
    (
        re.compile(
            r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\s+(?:connects\s+to|connected\s+to|routes\s+to)\s+([A-Z]{1,3}-\d{2,4}[A-Z]?)"
            r"(?:[^.\n]*?\bline\s+([A-Z]{1,3}-\d{2,4}[A-Z]?))?",
            re.IGNORECASE,
        ),
        "CONNECTED_TO",
    ),
]


def _infer_equipment_type(tag: str, context: str = "") -> str:
    ctx = context.lower()
    if "tank" in ctx or tag.startswith(("T-", "TK-")):
        return "Tank"
    if "pump" in ctx or tag.startswith("P-"):
        return "Pump"
    if "valve" in ctx or tag.startswith("V-"):
        return "Valve"
    if "filter" in ctx or tag.startswith("F-"):
        return "Filter"
    if "line" in ctx or "pipeline" in ctx or tag.startswith(("L-", "PL-")):
        return "Pipeline"
    if "compressor" in ctx or tag.startswith("C-"):
        return "Compressor"
    if "exchanger" in ctx or tag.startswith(("E-", "HX-")):
        return "HeatExchanger"
    return "Equipment"


def _extract_pdf_text(file_bytes: bytes) -> Tuple[str, bool, List[str], str]:
    warnings: List[str] = []
    ocr_used = False
    method = "pymupdf_text"
    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    pages_text: List[str] = []
    empty_pages: List[int] = []

    try:
        for idx, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                pages_text.append(f"--- Page {idx} ---\n{text}")
            else:
                empty_pages.append(idx)

        if empty_pages:
            tesseract_path = shutil.which("tesseract")
            if tesseract_path:
                try:
                    import pytesseract  # type: ignore
                    from PIL import Image  # type: ignore

                    for page_num in empty_pages:
                        page = doc[page_num - 1]
                        pix = page.get_pixmap(dpi=200)
                        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                        ocr_text = pytesseract.image_to_string(img).strip()
                        if ocr_text:
                            ocr_used = True
                            method = "pymupdf_text+ocr"
                            pages_text.append(f"--- Page {page_num} (OCR) ---\n{ocr_text}")
                except Exception as exc:
                    warnings.append(f"OCR fallback failed on image pages {empty_pages}: {exc}")
            else:
                warnings.append(
                    f"Pages {empty_pages} had no selectable text and tesseract OCR is not installed."
                )
    finally:
        doc.close()

    warnings.append(
        "PDF extraction uses embedded text extraction rather than full visual P&ID symbol/line recognition; "
        "review all extracted entities and any uncertain relationships before ingesting."
    )
    return "\n\n".join(pages_text).strip(), ocr_used, warnings, method


def _parse_json_content(raw_text: str) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    List[str],
]:
    warnings: List[str] = []
    data = json.loads(raw_text)
    entities: List[ExtractedEntityDraft] = []
    relationships: List[ExtractedRelationshipDraft] = []
    maintenance: List[ExtractedMaintenanceDraft] = []

    if isinstance(data, dict):
        for eq in data.get("equipment", []):
            tag = str(eq.get("tag") or eq.get("id") or "").strip()
            if not tag:
                continue
            eq_type = str(eq.get("type") or eq.get("equipment_type") or _infer_equipment_type(tag)).strip()
            specs = {
                k: v
                for k, v in eq.items()
                if k not in {"tag", "id", "name", "type", "equipment_type", "area", "location", "status", "description"}
                and v not in (None, "")
            }
            entities.append(
                ExtractedEntityDraft(
                    id=tag,
                    name=str(eq.get("name") or tag),
                    equipment_type=eq_type,
                    description=str(eq.get("description") or f"{eq.get('name', tag)} ({eq_type})"),
                    status=str(eq.get("status") or "Operational"),
                    location=str(eq.get("area") or eq.get("location") or ""),
                    specifications=specs,
                    confidence="verified",
                )
            )
        for rel in data.get("relationships", []):
            src = str(rel.get("source") or "").strip()
            dst = str(rel.get("target") or "").strip()
            rtype = str(rel.get("type") or "CONNECTED_TO").strip().upper()
            if src and dst:
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type=rtype,
                        line_tag=str(rel.get("line_tag") or "").strip() or None,
                        evidence=f"Structured JSON relationship: {src} -[{rtype}]-> {dst}",
                        confidence="verified",
                        verified=True,
                    )
                )
        for mr in data.get("maintenance_records", []):
            rid = str(mr.get("record_id") or mr.get("id") or "").strip()
            eq_id = str(mr.get("equipment_tag") or mr.get("equipment_id") or "").strip()
            if rid and eq_id:
                maintenance.append(
                    ExtractedMaintenanceDraft(
                        id=rid,
                        equipment_id=eq_id,
                        issue=str(mr.get("issue") or ""),
                        severity=str(mr.get("severity") or "Medium"),
                        status=str(mr.get("status") or "Open"),
                        reported_date=str(mr.get("date") or mr.get("reported_date") or ""),
                        recommended_action=str(mr.get("recommended_action") or ""),
                        page=mr.get("page"),
                        evidence=f"JSON record {rid}: {mr.get('issue', '')}",
                        confidence="verified",
                    )
                )
        safety_notes: List[ExtractedSafetyDraft] = []
        for idx, sn in enumerate(data.get("safety_notes", data.get("safety", [])), start=1):
            if not isinstance(sn, dict):
                continue
            req = str(sn.get("requirement") or sn.get("description") or sn.get("note") or "").strip()
            if not req:
                continue
            safety_notes.append(
                ExtractedSafetyDraft(
                    id=str(sn.get("id") or f"SAF-JSON-{idx:03d}"),
                    equipment_id=str(sn.get("equipment_id") or sn.get("equipment_tag") or "").strip() or None,
                    title=str(sn.get("title") or "Safety Requirement"),
                    hazard_type=str(sn.get("hazard_type") or "General Safety"),
                    severity=str(sn.get("severity") or "Medium"),
                    requirement=req,
                    page=sn.get("page"),
                    evidence=req,
                    confidence="verified",
                )
            )
    elif isinstance(data, list):
        safety_notes = []
        warnings.append("JSON root is a list; attempting equipment/maintenance detection by keys.")
        for item in data:
            if not isinstance(item, dict):
                continue
            if "tag" in item or ("id" in item and "equipment_type" in item):
                tag = str(item.get("tag") or item.get("id")).strip()
                eq_type = str(item.get("type") or item.get("equipment_type") or _infer_equipment_type(tag))
                entities.append(
                    ExtractedEntityDraft(
                        id=tag,
                        name=str(item.get("name") or tag),
                        equipment_type=eq_type,
                        location=str(item.get("area") or item.get("location") or ""),
                        status=str(item.get("status") or "Operational"),
                        evidence=json.dumps(item, ensure_ascii=False)[:180],
                        confidence="verified",
                    )
                )
    else:
        safety_notes = []
    return entities, relationships, maintenance, safety_notes, warnings


def _parse_csv_content(raw_text: str) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    str,
    List[str],
]:
    warnings: List[str] = []
    reader = csv.DictReader(io.StringIO(raw_text))
    headers = {h.strip().lower() for h in (reader.fieldnames or [])}
    rows = list(reader)

    entities: List[ExtractedEntityDraft] = []
    relationships: List[ExtractedRelationshipDraft] = []
    maintenance: List[ExtractedMaintenanceDraft] = []

    if {"source", "target"}.issubset(headers):
        doc_type = "csv_relationships"
        for row in rows:
            src = (row.get("source") or "").strip()
            dst = (row.get("target") or "").strip()
            rtype = (row.get("type") or "CONNECTED_TO").strip().upper()
            ltag = (row.get("line_tag") or "").strip() or None
            if src and dst:
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type=rtype,
                        line_tag=ltag,
                        evidence=f"CSV row: {src} {rtype} {dst}" + (f" ({ltag})" if ltag else ""),
                        confidence="verified",
                        verified=True,
                    )
                )
    elif {"record_id", "issue"}.issubset(headers) or {"equipment_tag", "issue"}.issubset(headers):
        doc_type = "csv_maintenance"
        for idx, row in enumerate(rows, start=1):
            eq_id = (row.get("equipment_tag") or row.get("equipment_id") or "").strip()
            rid = (row.get("record_id") or row.get("id") or f"M-UP-{idx:03d}").strip()
            if not eq_id:
                continue
            page_raw = (row.get("page") or "").strip()
            maintenance.append(
                ExtractedMaintenanceDraft(
                    id=rid,
                    equipment_id=eq_id,
                    issue=(row.get("issue") or "").strip(),
                    severity=(row.get("severity") or "Medium").strip(),
                    status=(row.get("status") or "Open").strip(),
                    reported_date=(row.get("date") or row.get("reported_date") or "").strip(),
                    recommended_action=(row.get("recommended_action") or "").strip(),
                    page=int(page_raw) if page_raw.isdigit() else None,
                    confidence="verified",
                )
            )
    elif "tag" in headers or "id" in headers:
        doc_type = "csv_equipment"
        for row in rows:
            tag = (row.get("tag") or row.get("id") or "").strip()
            if not tag:
                continue
            eq_type = (row.get("type") or row.get("equipment_type") or _infer_equipment_type(tag)).strip()
            specs = {
                k: v.strip()
                for k, v in row.items()
                if k and k.lower() not in {"tag", "id", "name", "type", "equipment_type", "area", "location", "status"}
                and v and v.strip()
            }
            entities.append(
                ExtractedEntityDraft(
                    id=tag,
                    name=(row.get("name") or tag).strip(),
                    equipment_type=eq_type,
                    description=f"{(row.get('name') or tag).strip()} ({eq_type})",
                    status=(row.get("status") or "Operational").strip(),
                    location=(row.get("area") or row.get("location") or "").strip(),
                    specifications=specs,
                    confidence="verified",
                )
            )
    elif {"hazard", "requirement"}.issubset(headers) or {"safety_id", "requirement"}.issubset(headers):
        doc_type = "csv_safety"
        safety_notes: List[ExtractedSafetyDraft] = []
        for idx, row in enumerate(rows, start=1):
            req = (row.get("requirement") or row.get("hazard") or "").strip()
            if not req:
                continue
            safety_notes.append(
                ExtractedSafetyDraft(
                    id=(row.get("safety_id") or row.get("id") or f"SAF-CSV-{idx:03d}").strip(),
                    equipment_id=(row.get("equipment_tag") or row.get("equipment_id") or "").strip() or None,
                    title=(row.get("title") or row.get("hazard") or "Safety Requirement").strip(),
                    hazard_type=(row.get("hazard_type") or "General Safety").strip(),
                    severity=(row.get("severity") or "Medium").strip(),
                    requirement=req,
                    evidence=f"CSV safety row: {req}",
                    confidence="verified",
                )
            )
        return entities, relationships, maintenance, safety_notes, doc_type, warnings
    else:
        doc_type = "csv_generic"
        warnings.append("CSV headers did not match standard equipment, relationship, or maintenance columns.")

    return entities, relationships, maintenance, [], doc_type, warnings


SAFETY_LINE_RE = re.compile(
    r"^(?:safety(?:\s+note|\s+warning|\s+requirement)?|hazard|warning|caution|ppe|loto|lockout|interlock|relief\s+valve)\s*:\s*(.+)$",
    re.IGNORECASE,
)
SAFETY_KEYWORD_RE = re.compile(
    r"\b(?:lockout|tagout|loto|ppe|relief\s+valve|overpressure|max(?:imum)?\s+(?:operating\s+)?pressure|"
    r"emergency\s+shutdown|esd|corrosive|toxic|flammable|isolation\s+required|hazard|protective\s+equipment)\b",
    re.IGNORECASE,
)


def _infer_hazard_type(text: str) -> str:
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


def _infer_safety_severity(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("critical", "emergency", "overpressure", "toxic", "high", "shutdown")):
        return "High"
    if any(k in lower for k in ("caution", "ppe", "warning", "lockout", "loto", "leak")):
        return "Medium"
    return "Low"


def _parse_text_content(text: str, filename: str, is_pdf: bool = False) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    str,
    List[str],
]:
    warnings: List[str] = []
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    relationships: List[ExtractedRelationshipDraft] = []
    seen_rel_keys: Set[Tuple[str, str, str]] = set()
    maintenance: List[ExtractedMaintenanceDraft] = []
    safety_notes: List[ExtractedSafetyDraft] = []
    seen_safety_text: Set[str] = set()

    # Build (page_number, line_text) pairs
    line_records: List[Tuple[Optional[int], str]] = []
    current_page: Optional[int] = 1 if is_pdf else None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pdf_page_match = re.match(r"^---\s*Page\s+(\d+)(?:\s*\(OCR\))?\s*---$", line, re.IGNORECASE)
        if pdf_page_match:
            current_page = int(pdf_page_match.group(1))
            continue
        txt_page_match = re.match(r"^Page\s+(\d+)$", line, re.IGNORECASE)
        if txt_page_match:
            current_page = int(txt_page_match.group(1))
            line_records.append((current_page, line))
            continue
        line_records.append((current_page, line))

    lines = [ln for _, ln in line_records]

    # Detect document type
    lower_text = text.lower()
    if "p&id" in lower_text or "pid" in filename.lower():
        doc_type = "pid"
    elif "finding:" in lower_text or "maintenance" in filename.lower():
        doc_type = "maintenance_report"
    elif "datasheet" in filename.lower() or "rated flow" in lower_text or "capacity:" in lower_text:
        doc_type = "datasheet"
    else:
        doc_type = "text"

    # 1. Parse equipment definitions: e.g. "T-101 - Raw Water Storage Tank" or "Equipment: P-101"
    kv_blocks: Dict[str, str] = {}
    kv_pages: Dict[str, Optional[int]] = {}
    for pg, line in line_records:
        if ":" in line and "|" not in line:
            k, v = line.split(":", 1)
            k_low = k.strip().lower()
            kv_blocks[k_low] = v.strip()
            kv_pages[k_low] = pg

        dash_match = re.match(r"^([A-Z]{1,3}-\d{2,4}[A-Z]?)\s*[-–:]\s*(.+)$", line)
        if dash_match:
            tag = dash_match.group(1).upper()
            name = dash_match.group(2).strip()
            if not tag.startswith("L-"):
                eq_type = _infer_equipment_type(tag, name)
                entities_map[tag] = ExtractedEntityDraft(
                    id=tag,
                    name=name,
                    equipment_type=eq_type,
                    description=f"{name} ({eq_type})",
                    source_document=filename,
                    page=pg,
                    evidence=line,
                    confidence="verified",
                )

    # Datasheet single-equipment block
    if "equipment" in kv_blocks:
        eq_tag_match = EQUIPMENT_TAG_RE.search(kv_blocks["equipment"])
        if eq_tag_match:
            tag = eq_tag_match.group(1).upper()
            name = kv_blocks.get("description") or tag
            eq_type_raw = kv_blocks.get("type") or name
            eq_type = _infer_equipment_type(tag, eq_type_raw)
            specs = {
                k: v
                for k, v in kv_blocks.items()
                if k not in {"document", "equipment", "description", "plant", "status", "safety", "hazard", "warning"}
            }
            entities_map[tag] = ExtractedEntityDraft(
                id=tag,
                name=name,
                equipment_type=eq_type,
                description=name,
                location=kv_blocks.get("area", ""),
                specifications=specs,
                source_document=filename,
                page=kv_pages.get("equipment"),
                evidence=f"Equipment: {kv_blocks['equipment']} | Description: {name}",
                confidence="verified",
            )

    # 2. Parse maintenance blocks (e.g. Page 2 / Equipment: P-101 | Date: 2026-11-18 / Finding: ...)
    current_mr: Dict[str, Any] = {}
    mr_seq = 1

    def flush_mr() -> None:
        nonlocal mr_seq
        if current_mr.get("equipment_id") and current_mr.get("issue"):
            rid = current_mr.get("id") or f"MR-{Path(filename).stem[:8].upper()}-{mr_seq:03d}"
            mr_seq += 1
            evidence_parts = [p for p in current_mr.get("evidence_lines", []) if p]
            maintenance.append(
                ExtractedMaintenanceDraft(
                    id=rid,
                    equipment_id=current_mr["equipment_id"],
                    issue=current_mr["issue"],
                    severity=current_mr.get("severity", "Medium"),
                    status=current_mr.get("status", "Open"),
                    reported_date=current_mr.get("reported_date", ""),
                    recommended_action=current_mr.get("recommended_action", ""),
                    source_document=filename,
                    page=current_mr.get("page"),
                    evidence=" | ".join(evidence_parts) if evidence_parts else current_mr["issue"],
                    confidence="verified",
                )
            )
        current_mr.clear()

    for pg, line in line_records:
        if re.match(r"^Page\s+\d+$", line, re.IGNORECASE):
            flush_mr()
            continue
        eq_date_match = re.match(
            r"^Equipment:\s*([A-Z]{1,3}-\d{2,4}[A-Z]?)\s*\|\s*Date:\s*([0-9-]+)",
            line,
            re.IGNORECASE,
        )
        if eq_date_match:
            flush_mr()
            current_mr["equipment_id"] = eq_date_match.group(1).upper()
            current_mr["reported_date"] = eq_date_match.group(2)
            current_mr["page"] = pg
            current_mr["evidence_lines"] = [line]
            continue
        if current_mr:
            if line.lower().startswith("finding:"):
                current_mr["issue"] = line.split(":", 1)[1].strip().rstrip(".")
                current_mr.setdefault("evidence_lines", []).append(line)
            elif line.lower().startswith("severity:"):
                sev_match = re.search(r"Severity:\s*([A-Za-z]+)", line, re.IGNORECASE)
                stat_match = re.search(r"Status:\s*([A-Za-z]+)", line, re.IGNORECASE)
                if sev_match:
                    current_mr["severity"] = sev_match.group(1).capitalize()
                if stat_match:
                    current_mr["status"] = stat_match.group(1).capitalize()
                current_mr.setdefault("evidence_lines", []).append(line)
            elif line.lower().startswith("recommended action:"):
                current_mr["recommended_action"] = line.split(":", 1)[1].strip().rstrip(".")
                current_mr.setdefault("evidence_lines", []).append(line)
    flush_mr()

    # 3. Parse explicit relationships
    for pg, line in line_records:
        for pattern, rtype in _RELATION_PATTERNS:
            for match in pattern.finditer(line):
                src = match.group(1).upper()
                dst = match.group(2).upper()
                ltag = match.group(3).upper() if match.group(3) else None
                if src == dst:
                    continue
                key = (src, rtype, dst)
                if key not in seen_rel_keys:
                    seen_rel_keys.add(key)
                    relationships.append(
                        ExtractedRelationshipDraft(
                            source=src,
                            target=dst,
                            type=rtype,
                            line_tag=ltag,
                            source_document=filename,
                            page=pg,
                            evidence=line,
                            confidence="verified",
                            verified=True,
                        )
                    )

    # 4. Extract explicit safety notes & hazards (grounded strictly in source lines)
    saf_seq = 1
    last_eq_in_context: Optional[str] = list(entities_map.keys())[0] if len(entities_map) == 1 else None
    for pg, line in line_records:
        eq_tags_in_line = [
            m.upper() for m in EQUIPMENT_TAG_RE.findall(line) if not m.upper().startswith("L-")
        ]
        if eq_tags_in_line:
            last_eq_in_context = eq_tags_in_line[0]

        explicit_match = SAFETY_LINE_RE.match(line)
        keyword_match = SAFETY_KEYWORD_RE.search(line)
        if explicit_match or keyword_match:
            req_text = explicit_match.group(1).strip() if explicit_match else line
            norm_key = req_text.lower()
            if norm_key in seen_safety_text:
                continue
            seen_safety_text.add(norm_key)
            eq_id = eq_tags_in_line[0] if eq_tags_in_line else last_eq_in_context
            hazard_type = _infer_hazard_type(line)
            safety_notes.append(
                ExtractedSafetyDraft(
                    id=f"SAF-{Path(filename).stem[:6].upper()}-{saf_seq:03d}",
                    equipment_id=eq_id,
                    title=f"{hazard_type} Note",
                    hazard_type=hazard_type,
                    severity=_infer_safety_severity(line),
                    requirement=req_text,
                    source_document=filename,
                    page=pg,
                    evidence=line,
                    confidence="verified" if explicit_match else "medium",
                )
            )
            saf_seq += 1

    # 5. Ensure all referenced non-line equipment tags are listed as draft entities
    content_lines = [
        (pg, ln)
        for pg, ln in line_records
        if not ln.lower().startswith(("document:", "plant:", "reporting period:", "title:"))
    ]
    all_tags = {
        m.upper()
        for _, ln in content_lines
        for m in EQUIPMENT_TAG_RE.findall(ln)
    }
    line_tags = {m.upper() for m in LINE_TAG_RE.findall(text)}
    for tag in sorted(all_tags - line_tags):
        if tag.startswith(NON_EQUIPMENT_PREFIXES):
            continue
        if tag not in entities_map:
            ctx_pg, ctx_line = next(((pg, ln) for pg, ln in content_lines if tag in ln), (current_page, tag))
            eq_type = _infer_equipment_type(tag, ctx_line)
            entities_map[tag] = ExtractedEntityDraft(
                id=tag,
                name=tag,
                equipment_type=eq_type,
                description=f"Extracted from {filename}: {ctx_line[:120]}",
                source_document=filename,
                page=ctx_pg,
                evidence=ctx_line,
                confidence="verified" if not is_pdf else "uncertain",
            )

    # 6. If PDF P&ID yielded tags + line tags but NO explicit textual relationships,
    # propose sequential candidate links marked UNCERTAIN requiring user review!
    if is_pdf and not relationships:
        ordered_eq_tags: List[str] = []
        for _, ln in line_records:
            for m in EQUIPMENT_TAG_RE.findall(ln):
                tag = m.upper()
                if tag not in line_tags and tag not in ordered_eq_tags:
                    ordered_eq_tags.append(tag)
        ordered_lines = [m.upper() for m in LINE_TAG_RE.findall(text)]
        if len(ordered_eq_tags) >= 2:
            warnings.append(
                "No explicit directional connection verbs found in PDF text. "
                "Proposed relationships are marked UNCERTAIN and disabled by default — inspect and confirm before ingesting."
            )
            for idx in range(len(ordered_eq_tags) - 1):
                src = ordered_eq_tags[idx]
                dst = ordered_eq_tags[idx + 1]
                ltag = ordered_lines[idx] if idx < len(ordered_lines) else None
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type="CONNECTED_TO",
                        line_tag=ltag,
                        source_document=filename,
                        page=1,
                        evidence=f"Uncertain PDF tag sequence ({src}, {dst}" + (f", {ltag}" if ltag else "") + ")",
                        confidence="uncertain",
                        verified=False,
                        include=False,
                    )
                )

    return list(entities_map.values()), relationships, maintenance, safety_notes, doc_type, warnings


def _try_llm_enrich(
    *,
    filename: str,
    extracted_text: str,
    entities: List[ExtractedEntityDraft],
    relationships: List[ExtractedRelationshipDraft],
    safety_notes: List[ExtractedSafetyDraft],
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedRelationshipDraft], List[ExtractedSafetyDraft], bool]:
    """Optionally enrich text/PDF extraction via configured LLM, keeping only text-grounded evidence."""
    if not (settings.openai_api_key.strip() or settings.gemini_api_key.strip()):
        return entities, relationships, safety_notes, False

    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_openai import ChatOpenAI

        if settings.openai_api_key.strip():
            kwargs: Dict[str, Any] = {
                "model": settings.openai_model,
                "api_key": settings.openai_api_key.strip(),
                "temperature": 0,
            }
            if settings.openai_base_url.strip():
                kwargs["base_url"] = settings.openai_base_url.strip()
            llm = ChatOpenAI(**kwargs)
        else:
            llm = ChatOpenAI(
                model=settings.gemini_model,
                api_key=settings.gemini_api_key.strip(),
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                temperature=0,
            )

        prompt = (
            "Extract ONLY facts explicitly stated in the document text as strict JSON with keys "
            "`entities`, `relationships`, `safety_notes`. Do NOT invent IDs, specs, or relationships. "
            "Every item MUST include an exact `evidence` quote present in the text.\n\n"
            f"Document ({filename}):\n{extracted_text[:6000]}"
        )
        resp = llm.invoke(
            [
                SystemMessage(content="Return valid JSON only. Never fabricate facts not present in the source text."),
                HumanMessage(content=prompt),
            ]
        )
        raw = str(resp.content).strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        parsed = json.loads(raw)

        lower_src = extracted_text.lower()
        existing_ids = {e.id for e in entities}
        for item in parsed.get("entities", []):
            ev = str(item.get("evidence") or "").strip()
            tag = str(item.get("id") or "").strip().upper()
            if tag and tag not in existing_ids and ev and ev.lower() in lower_src:
                existing_ids.add(tag)
                entities.append(
                    ExtractedEntityDraft(
                        id=tag,
                        name=str(item.get("name") or tag),
                        equipment_type=str(item.get("equipment_type") or _infer_equipment_type(tag)),
                        description=str(item.get("description") or ""),
                        specifications=item.get("specifications") if isinstance(item.get("specifications"), dict) else {},
                        source_document=filename,
                        evidence=ev,
                        confidence="medium",
                    )
                )

        existing_rels = {(r.source, r.type, r.target) for r in relationships}
        for rel in parsed.get("relationships", []):
            ev = str(rel.get("evidence") or "").strip()
            src = str(rel.get("source") or "").strip().upper()
            dst = str(rel.get("target") or "").strip().upper()
            rtype = str(rel.get("type") or "CONNECTED_TO").strip().upper()
            if src and dst and (src, rtype, dst) not in existing_rels and ev and ev.lower() in lower_src:
                existing_rels.add((src, rtype, dst))
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type=rtype,
                        line_tag=rel.get("line_tag"),
                        source_document=filename,
                        evidence=ev,
                        confidence="medium",
                        verified=False,
                    )
                )

        existing_saf = {s.requirement.lower() for s in safety_notes}
        for idx, sn in enumerate(parsed.get("safety_notes", []), start=len(safety_notes) + 1):
            ev = str(sn.get("evidence") or "").strip()
            req = str(sn.get("requirement") or "").strip()
            if req and req.lower() not in existing_saf and ev and ev.lower() in lower_src:
                existing_saf.add(req.lower())
                safety_notes.append(
                    ExtractedSafetyDraft(
                        id=f"SAF-LLM-{idx:03d}",
                        equipment_id=sn.get("equipment_id"),
                        title=str(sn.get("title") or "Safety Requirement"),
                        hazard_type=str(sn.get("hazard_type") or _infer_hazard_type(req)),
                        severity=str(sn.get("severity") or _infer_safety_severity(req)),
                        requirement=req,
                        source_document=filename,
                        evidence=ev,
                        confidence="medium",
                    )
                )
        return entities, relationships, safety_notes, True
    except Exception as exc:
        logger.warning("LLM extraction enrichment skipped for %s: %s", filename, exc)
        return entities, relationships, safety_notes, False


def _parse_excel_content(file_bytes: bytes) -> Tuple[
    str,
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    str,
    List[str],
]:
    wb = load_workbook(filename=io.BytesIO(file_bytes), read_only=True, data_only=True)
    all_entities: List[ExtractedEntityDraft] = []
    all_rels: List[ExtractedRelationshipDraft] = []
    all_maint: List[ExtractedMaintenanceDraft] = []
    all_safety: List[ExtractedSafetyDraft] = []
    warnings: List[str] = []
    text_blocks: List[str] = []
    detected_types: List[str] = []

    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            buf = io.StringIO()
            writer = csv.writer(buf)
            for row in rows:
                if any(cell is not None and str(cell).strip() != "" for cell in row):
                    writer.writerow(["" if c is None else str(c) for c in row])
            sheet_csv = buf.getvalue().strip()
            if not sheet_csv:
                continue
            text_blocks.append(f"--- Sheet: {sheet_name} ---\n{sheet_csv}")
            ents, rels, maint, saf, dtype, s_warns = _parse_csv_content(sheet_csv)
            all_entities.extend(ents)
            all_rels.extend(rels)
            all_maint.extend(maint)
            all_safety.extend(saf)
            detected_types.append(dtype)
            warnings.extend(f"[{sheet_name}] {w}" for w in s_warns)
    finally:
        wb.close()

    doc_type = detected_types[0] if len(detected_types) == 1 else "excel_workbook"
    return "\n\n".join(text_blocks), all_entities, all_rels, all_maint, all_safety, doc_type, warnings


def extract_document_preview(
    *,
    filename: str,
    file_bytes: bytes,
    upload_dir: Path,
    workspace_id: str = "default",
) -> IngestionPreviewResponse:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{suffix}'. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
        )
    if len(file_bytes) == 0:
        raise ValueError("Uploaded file is empty.")
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise ValueError(
            f"File exceeds maximum size of {MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB."
        )

    ws_upload_dir = upload_dir / workspace_id
    ws_upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    doc_id = f"DOC-{Path(safe_name).stem}-{uuid.uuid4().hex[:6]}"
    stored_path = ws_upload_dir / f"{doc_id}_{safe_name}"
    stored_path.write_bytes(file_bytes)

    ocr_used = False
    warnings: List[str] = []
    safety_notes: List[ExtractedSafetyDraft] = []

    if suffix == ".pdf":
        extracted_text, ocr_used, pdf_warnings, extraction_method = _extract_pdf_text(file_bytes)
        warnings.extend(pdf_warnings)
        entities, relationships, maintenance, safety_notes, doc_type, parse_warnings = _parse_text_content(
            extracted_text, safe_name, is_pdf=True
        )
        warnings.extend(parse_warnings)
        entities, relationships, safety_notes, llm_used = _try_llm_enrich(
            filename=safe_name,
            extracted_text=extracted_text,
            entities=entities,
            relationships=relationships,
            safety_notes=safety_notes,
        )
        if llm_used:
            extraction_method = f"{extraction_method}+llm"
    elif suffix == ".json":
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "json_parser"
        doc_type = "json_dataset"
        entities, relationships, maintenance, safety_notes, parse_warnings = _parse_json_content(extracted_text)
        warnings.extend(parse_warnings)
    elif suffix == ".csv":
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "csv_parser"
        entities, relationships, maintenance, safety_notes, doc_type, parse_warnings = _parse_csv_content(extracted_text)
        warnings.extend(parse_warnings)
    elif suffix == ".xlsx":
        (
            extracted_text,
            entities,
            relationships,
            maintenance,
            safety_notes,
            doc_type,
            parse_warnings,
        ) = _parse_excel_content(file_bytes)
        extraction_method = "openpyxl_excel_parser"
        warnings.extend(parse_warnings)
    else:  # .txt
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "text_parser"
        entities, relationships, maintenance, safety_notes, doc_type, parse_warnings = _parse_text_content(
            extracted_text, safe_name, is_pdf=False
        )
        warnings.extend(parse_warnings)
        entities, relationships, safety_notes, llm_used = _try_llm_enrich(
            filename=safe_name,
            extracted_text=extracted_text,
            entities=entities,
            relationships=relationships,
            safety_notes=safety_notes,
        )
        if llm_used:
            extraction_method = f"{extraction_method}+llm"

    for item in (*entities, *relationships, *maintenance, *safety_notes):
        if not item.source_document:
            item.source_document = safe_name

    preview_text = extracted_text[:1200] + ("..." if len(extracted_text) > 1200 else "")
    return IngestionPreviewResponse(
        document_id=doc_id,
        filename=safe_name,
        document_type=doc_type,
        source_path=str(stored_path),
        file_size_bytes=len(file_bytes),
        extraction_method=extraction_method,
        ocr_used=ocr_used,
        processing_status="pending_review",
        workspace_id=workspace_id,
        warnings=warnings,
        extracted_text_preview=preview_text,
        extracted_text=extracted_text,
        entities=entities,
        relationships=relationships,
        maintenance_records=maintenance,
        safety_notes=safety_notes,
    )
