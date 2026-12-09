from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pymupdf

from app.schemas.models import (
    ExtractedEntityDraft,
    ExtractedMaintenanceDraft,
    ExtractedRelationshipDraft,
    IngestionPreviewResponse,
)

ALLOWED_EXTENSIONS = {".pdf", ".csv", ".json", ".txt"}
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB

EQUIPMENT_TAG_RE = re.compile(r"\b([A-Z]{1,3}-\d{2,4}[A-Z]?)\b")
LINE_TAG_RE = re.compile(r"\b(L-\d{2,4}[A-Z]?)\b")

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
                        confidence="verified",
                    )
                )
    elif isinstance(data, list):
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
                        confidence="verified",
                    )
                )
    return entities, relationships, maintenance, warnings


def _parse_csv_content(raw_text: str) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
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
    else:
        doc_type = "csv_generic"
        warnings.append("CSV headers did not match standard equipment, relationship, or maintenance columns.")

    return entities, relationships, maintenance, doc_type, warnings


def _parse_text_content(text: str, filename: str, is_pdf: bool = False) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    str,
    List[str],
]:
    warnings: List[str] = []
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    relationships: List[ExtractedRelationshipDraft] = []
    seen_rel_keys: Set[Tuple[str, str, str]] = set()
    maintenance: List[ExtractedMaintenanceDraft] = []

    lines = [line.strip() for line in text.splitlines() if line.strip()]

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
    for line in lines:
        if ":" in line and "|" not in line:
            k, v = line.split(":", 1)
            kv_blocks[k.strip().lower()] = v.strip()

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
                if k not in {"document", "equipment", "description", "plant", "status"}
            }
            entities_map[tag] = ExtractedEntityDraft(
                id=tag,
                name=name,
                equipment_type=eq_type,
                description=name,
                location=kv_blocks.get("area", ""),
                specifications=specs,
                confidence="verified",
            )

    # 2. Parse maintenance blocks (e.g. Page 2 / Equipment: P-101 | Date: 2026-11-18 / Finding: ...)
    current_page: Optional[int] = None
    current_mr: Dict[str, Any] = {}
    mr_seq = 1

    def flush_mr() -> None:
        nonlocal mr_seq
        if current_mr.get("equipment_id") and current_mr.get("issue"):
            rid = current_mr.get("id") or f"MR-{Path(filename).stem[:8].upper()}-{mr_seq:03d}"
            mr_seq += 1
            maintenance.append(
                ExtractedMaintenanceDraft(
                    id=rid,
                    equipment_id=current_mr["equipment_id"],
                    issue=current_mr["issue"],
                    severity=current_mr.get("severity", "Medium"),
                    status=current_mr.get("status", "Open"),
                    reported_date=current_mr.get("reported_date", ""),
                    recommended_action=current_mr.get("recommended_action", ""),
                    page=current_mr.get("page"),
                    confidence="verified",
                )
            )
        current_mr.clear()

    for line in lines:
        page_match = re.match(r"^Page\s+(\d+)$", line, re.IGNORECASE)
        if page_match:
            flush_mr()
            current_page = int(page_match.group(1))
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
            current_mr["page"] = current_page
            continue
        if current_mr:
            if line.lower().startswith("finding:"):
                current_mr["issue"] = line.split(":", 1)[1].strip().rstrip(".")
            elif line.lower().startswith("severity:"):
                sev_match = re.search(r"Severity:\s*([A-Za-z]+)", line, re.IGNORECASE)
                stat_match = re.search(r"Status:\s*([A-Za-z]+)", line, re.IGNORECASE)
                if sev_match:
                    current_mr["severity"] = sev_match.group(1).capitalize()
                if stat_match:
                    current_mr["status"] = stat_match.group(1).capitalize()
            elif line.lower().startswith("recommended action:"):
                current_mr["recommended_action"] = line.split(":", 1)[1].strip().rstrip(".")
    flush_mr()

    # 3. Parse explicit relationships
    for line in lines:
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
                            evidence=line,
                            confidence="verified",
                            verified=True,
                        )
                    )

    # 4. Ensure all referenced non-line equipment tags are listed as draft entities
    all_tags = {m.upper() for m in EQUIPMENT_TAG_RE.findall(text)}
    line_tags = {m.upper() for m in LINE_TAG_RE.findall(text)}
    for tag in sorted(all_tags - line_tags):
        if tag not in entities_map:
            # Find nearby line text for context
            ctx_line = next((ln for ln in lines if tag in ln), tag)
            eq_type = _infer_equipment_type(tag, ctx_line)
            entities_map[tag] = ExtractedEntityDraft(
                id=tag,
                name=tag,
                equipment_type=eq_type,
                description=f"Extracted from {filename}: {ctx_line[:120]}",
                confidence="verified" if not is_pdf else "uncertain",
            )

    # 5. If PDF P&ID yielded tags + line tags but NO explicit textual relationships,
    # propose sequential candidate links marked UNCERTAIN requiring user review!
    if is_pdf and not relationships:
        ordered_eq_tags: List[str] = []
        for ln in lines:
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
                        evidence=f"Uncertain PDF tag sequence ({src}, {dst}" + (f", {ltag}" if ltag else "") + ")",
                        confidence="uncertain",
                        verified=False,
                        include=False,
                    )
                )

    return list(entities_map.values()), relationships, maintenance, doc_type, warnings


def extract_document_preview(
    *,
    filename: str,
    file_bytes: bytes,
    upload_dir: Path,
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

    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    stored_path = upload_dir / safe_name
    stored_path.write_bytes(file_bytes)

    doc_id = f"DOC-{Path(safe_name).stem}-{uuid.uuid4().hex[:6]}"
    ocr_used = False
    warnings: List[str] = []

    if suffix == ".pdf":
        extracted_text, ocr_used, pdf_warnings, extraction_method = _extract_pdf_text(file_bytes)
        warnings.extend(pdf_warnings)
        entities, relationships, maintenance, doc_type, parse_warnings = _parse_text_content(
            extracted_text, safe_name, is_pdf=True
        )
        warnings.extend(parse_warnings)
    elif suffix == ".json":
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "json_parser"
        doc_type = "json_dataset"
        entities, relationships, maintenance, parse_warnings = _parse_json_content(extracted_text)
        warnings.extend(parse_warnings)
    elif suffix == ".csv":
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "csv_parser"
        entities, relationships, maintenance, doc_type, parse_warnings = _parse_csv_content(extracted_text)
        warnings.extend(parse_warnings)
    else:  # .txt
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "text_parser"
        entities, relationships, maintenance, doc_type, parse_warnings = _parse_text_content(
            extracted_text, safe_name, is_pdf=False
        )
        warnings.extend(parse_warnings)

    preview_text = extracted_text[:1200] + ("..." if len(extracted_text) > 1200 else "")
    return IngestionPreviewResponse(
        document_id=doc_id,
        filename=safe_name,
        document_type=doc_type,
        source_path=str(stored_path),
        file_size_bytes=len(file_bytes),
        extraction_method=extraction_method,
        ocr_used=ocr_used,
        warnings=warnings,
        extracted_text_preview=preview_text,
        extracted_text=extracted_text,
        entities=entities,
        relationships=relationships,
        maintenance_records=maintenance,
    )
