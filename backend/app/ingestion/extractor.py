from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import shutil
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pymupdf
from openpyxl import load_workbook

from app.config import settings
from app.ingestion.classifier import classify_document
from app.ingestion.entity_resolution import (
    detect_prose_entity_aliases,
    detect_specification_conflicts,
    resolve_entities_against_workspace,
)
from app.ingestion.extractors.common import (
    infer_equipment_type,
    infer_hazard_type,
    infer_safety_severity,
)
from app.ingestion.extractors.datasheet import extract_datasheet
from app.ingestion.extractors.hazop import extract_hazop
from app.ingestion.extractors.line_list import extract_line_list
from app.ingestion.extractors.maintenance_inspection import extract_maintenance_or_inspection
from app.ingestion.extractors.pfd import extract_pfd
from app.ingestion.extractors.pid import extract_pid
from app.ingestion.extractors.sop import extract_sop
from app.schemas.models import (
    EquipmentSummary,
    ExtractedEntityDraft,
    ExtractedMaintenanceDraft,
    ExtractedRelationshipDraft,
    ExtractedSafetyDraft,
    HazopHazardDraft,
    IngestionPreviewResponse,
    InspectionRecordDraft,
    SopStepDraft,
)

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".xls", ".csv", ".txt", ".json", ".dxf", ".svg"}
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB


def _extract_docx_text(file_bytes: bytes) -> str:
    """Extract paragraphs and table text from a .docx OOXML archive without external deps."""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX file: missing word/document.xml.")
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    lines: List[str] = []
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for elem in root.iter():
        if elem.tag == f"{ns}p":
            txt = "".join(t.text or "" for t in elem.iter(f"{ns}t")).strip()
            if txt:
                lines.append(txt)
    if not lines:
        raise ValueError("DOCX document contains no extractable text.")
    return "\n".join(lines)


def _extract_drawing_text(file_bytes: bytes, suffix: str) -> str:
    """Extract engineering tags and annotations from ASCII DXF or SVG CAD drawings."""
    raw = file_bytes.decode("utf-8", errors="ignore")
    if suffix == ".svg":
        try:
            root = ET.fromstring(raw)
            texts = [t.strip() for elem in root.iter() if elem.tag.endswith("text") or elem.tag.endswith("tspan") for t in ["".join(elem.itertext())] if t.strip()]
            if texts:
                return "\n".join(texts)
        except ET.ParseError:
            pass
    # DXF ASCII TEXT / MTEXT entities (group code 1 or 3) or fallback printable lines
    if suffix == ".dxf":
        lines = raw.splitlines()
        extracted: List[str] = []
        i = 0
        while i + 1 < len(lines):
            code = lines[i].strip()
            val = lines[i + 1].strip()
            if code in ("1", "3") and val and not val.startswith("$"):
                extracted.append(val)
            i += 2
        if extracted:
            return "\n".join(extracted)
    return raw


def _extract_pdf_text_and_stats(
    file_bytes: bytes,
) -> Tuple[str, bool, List[str], str, int, Dict[int, List[Dict[str, Any]]]]:
    warnings: List[str] = []
    ocr_used = False
    method = "pymupdf_text"
    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    pages_text: List[str] = []
    low_text_pages: List[int] = []
    drawing_count = 0
    ocr_boxes_by_page: Dict[int, List[Dict[str, Any]]] = {}
    min_chars = max(1, int(settings.ocr_min_chars_per_page or 25))
    dpi = max(100, int(settings.ocr_dpi or 200))
    px_to_pt = 72.0 / float(dpi)

    try:
        for idx, page in enumerate(doc, start=1):
            drawing_count += len(page.get_drawings())
            text = page.get_text("text").strip()
            has_images = bool(page.get_images(full=False))
            if text:
                pages_text.append(f"--- Page {idx} ---\n{text}")
            if len(text) < min_chars and (len(text) == 0 or has_images):
                low_text_pages.append(idx)

        if low_text_pages:
            if not settings.enable_ocr:
                warnings.append(
                    f"Pages {low_text_pages} contain scanned or sparse text (<{min_chars} chars) and ENABLE_OCR is disabled."
                )
            else:
                tesseract_path = (settings.tesseract_cmd or "").strip() or shutil.which("tesseract")
                if tesseract_path:
                    try:
                        import pytesseract  # type: ignore
                        from PIL import Image  # type: ignore

                        if getattr(pytesseract, "pytesseract", None) is not None:
                            pytesseract.pytesseract.tesseract_cmd = tesseract_path

                        for page_num in low_text_pages:
                            page = doc[page_num - 1]
                            pix = page.get_pixmap(dpi=dpi)
                            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

                            page_ocr_boxes: List[Dict[str, Any]] = []
                            ocr_lines: List[str] = []
                            if hasattr(pytesseract, "image_to_data") and hasattr(pytesseract, "Output"):
                                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
                                texts = data.get("text") or []
                                lefts = data.get("left") or []
                                tops = data.get("top") or []
                                widths = data.get("width") or []
                                heights = data.get("height") or []
                                confs = data.get("conf") or []
                                line_buckets: Dict[Tuple[int, int, int], List[str]] = {}
                                block_nums = data.get("block_num") or [0] * len(texts)
                                par_nums = data.get("par_num") or [0] * len(texts)
                                line_nums = data.get("line_num") or [0] * len(texts)

                                for i, tok in enumerate(texts):
                                    clean_tok = str(tok or "").strip()
                                    if not clean_tok:
                                        continue
                                    x = float(lefts[i]) * px_to_pt if i < len(lefts) else 0.0
                                    y = float(tops[i]) * px_to_pt if i < len(tops) else 0.0
                                    w = float(widths[i]) * px_to_pt if i < len(widths) else 0.0
                                    h = float(heights[i]) * px_to_pt if i < len(heights) else 0.0
                                    try:
                                        raw_conf = float(confs[i]) if i < len(confs) else -1.0
                                    except (TypeError, ValueError):
                                        raw_conf = -1.0
                                    norm_conf = round(max(0.0, min(1.0, raw_conf / 100.0)), 2) if raw_conf >= 0 else 0.6
                                    page_ocr_boxes.append(
                                        {
                                            "text": clean_tok,
                                            "bbox": [round(x, 1), round(y, 1), round(x + w, 1), round(y + h, 1)],
                                            "confidence": norm_conf,
                                        }
                                    )
                                    lkey = (
                                        int(block_nums[i]) if i < len(block_nums) else 0,
                                        int(par_nums[i]) if i < len(par_nums) else 0,
                                        int(line_nums[i]) if i < len(line_nums) else i,
                                    )
                                    line_buckets.setdefault(lkey, []).append(clean_tok)
                                for _, toks in line_buckets.items():
                                    ocr_lines.append(" ".join(toks))

                            ocr_text = "\n".join(ocr_lines).strip()
                            if not ocr_text:
                                ocr_text = str(pytesseract.image_to_string(img) or "").strip()
                            if ocr_text:
                                ocr_used = True
                                method = "pymupdf_text+ocr"
                                ocr_boxes_by_page[page_num] = page_ocr_boxes
                                pages_text.append(f"--- Page {page_num} (OCR) ---\n{ocr_text}")
                    except Exception as exc:
                        warnings.append(f"OCR fallback failed on scanned/low-text pages {low_text_pages}: {exc}")
                else:
                    warnings.append(
                        f"Pages {low_text_pages} had sparse/no selectable text (<{min_chars} chars) and Tesseract OCR is not installed; install Tesseract for scanned PDF fallback."
                    )
    finally:
        doc.close()

    return "\n\n".join(pages_text).strip(), ocr_used, warnings, method, drawing_count, ocr_boxes_by_page


def _parse_json_content(raw_text: str, filename: str) -> Tuple[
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
    safety_notes: List[ExtractedSafetyDraft] = []

    if isinstance(data, dict):
        for eq in data.get("equipment", []):
            tag = str(eq.get("tag") or eq.get("id") or "").strip()
            if not tag:
                continue
            eq_type = str(eq.get("type") or eq.get("equipment_type") or infer_equipment_type(tag)).strip()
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
                    source_document=filename,
                    extraction_method="json_parser",
                    evidence=f"JSON equipment entry: {tag}",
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
                        source_document=filename,
                        extraction_method="json_parser",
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
                        source_document=filename,
                        page=mr.get("page"),
                        extraction_method="json_parser",
                        evidence=f"JSON record {rid}: {mr.get('issue', '')}",
                        confidence="verified",
                    )
                )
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
                    source_document=filename,
                    page=sn.get("page"),
                    extraction_method="json_parser",
                    evidence=req,
                    confidence="verified",
                )
            )
    elif isinstance(data, list):
        warnings.append("JSON root is a list; attempting equipment detection by keys.")
        for item in data:
            if not isinstance(item, dict):
                continue
            if "tag" in item or ("id" in item and "equipment_type" in item):
                tag = str(item.get("tag") or item.get("id")).strip()
                eq_type = str(item.get("type") or item.get("equipment_type") or infer_equipment_type(tag))
                entities.append(
                    ExtractedEntityDraft(
                        id=tag,
                        name=str(item.get("name") or tag),
                        equipment_type=eq_type,
                        location=str(item.get("area") or item.get("location") or ""),
                        status=str(item.get("status") or "Operational"),
                        source_document=filename,
                        extraction_method="json_parser",
                        evidence=json.dumps(item, ensure_ascii=False)[:180],
                        confidence="verified",
                    )
                )
    return entities, relationships, maintenance, safety_notes, warnings


def _parse_csv_content(raw_text: str, filename: str) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    str,
    List[str],
    List[str],
]:
    warnings: List[str] = []
    reader = csv.DictReader(io.StringIO(raw_text))
    raw_headers = list(reader.fieldnames or [])
    headers = {h.strip().lower() for h in raw_headers}
    rows = list(reader)

    entities: List[ExtractedEntityDraft] = []
    relationships: List[ExtractedRelationshipDraft] = []
    maintenance: List[ExtractedMaintenanceDraft] = []
    safety_notes: List[ExtractedSafetyDraft] = []

    if {"line_number", "fluid"}.issubset(headers) or {"line_tag", "size_in"}.issubset(headers) or (
        "line" in " ".join(headers) and ("fluid" in headers or "service" in headers)
    ):
        ents, rels, l_warns = extract_line_list(filename=filename, text=raw_text, is_csv=True)
        return ents, rels, [], [], "line_list", l_warns, raw_headers

    if {"source", "target"}.issubset(headers):
        doc_type = "csv_relationships"
        for idx, row in enumerate(rows, start=1):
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
                        source_document=filename,
                        page=1,
                        extraction_method="csv_parser",
                        evidence=f"CSV row {idx}: {src} {rtype} {dst}" + (f" ({ltag})" if ltag else ""),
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
                    source_document=filename,
                    page=int(page_raw) if page_raw.isdigit() else None,
                    extraction_method="csv_parser",
                    evidence=f"CSV row {idx}: {row.get('issue', '')}",
                    confidence="verified",
                )
            )
    elif "tag" in headers or "id" in headers:
        doc_type = "csv_equipment"
        for idx, row in enumerate(rows, start=1):
            tag = (row.get("tag") or row.get("id") or "").strip()
            if not tag:
                continue
            eq_type = (row.get("type") or row.get("equipment_type") or infer_equipment_type(tag)).strip()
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
                    source_document=filename,
                    page=1,
                    extraction_method="csv_parser",
                    evidence=f"CSV row {idx}: {tag} ({eq_type})",
                    confidence="verified",
                )
            )
    elif {"hazard", "requirement"}.issubset(headers) or {"safety_id", "requirement"}.issubset(headers):
        doc_type = "csv_safety"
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
                    source_document=filename,
                    page=1,
                    extraction_method="csv_parser",
                    evidence=f"CSV safety row {idx}: {req}",
                    confidence="verified",
                )
            )
    else:
        doc_type = "csv_generic"
        warnings.append("CSV headers did not match standard equipment, relationship, line-list, maintenance, or safety columns.")

    return entities, relationships, maintenance, safety_notes, doc_type, warnings, raw_headers


def _parse_excel_content(file_bytes: bytes, filename: str) -> Tuple[
    str,
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    str,
    List[str],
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
    all_headers: List[str] = []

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
            ents, rels, maint, saf, dtype, s_warns, hdrs = _parse_csv_content(sheet_csv, filename)
            all_entities.extend(ents)
            all_rels.extend(rels)
            all_maint.extend(maint)
            all_safety.extend(saf)
            detected_types.append(dtype)
            all_headers.extend(hdrs)
            warnings.extend(f"[{sheet_name}] {w}" for w in s_warns)
    finally:
        wb.close()

    doc_type = detected_types[0] if len(detected_types) == 1 else "excel_workbook"
    return "\n\n".join(text_blocks), all_entities, all_rels, all_maint, all_safety, doc_type, warnings, all_headers


def _dispatch_text_or_pdf_extractor(
    *,
    doc_type: str,
    filename: str,
    text: str,
    file_bytes: Optional[bytes],
    is_pdf: bool,
    ocr_boxes_by_page: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedRelationshipDraft],
    List[ExtractedMaintenanceDraft],
    List[ExtractedSafetyDraft],
    List[HazopHazardDraft],
    List[InspectionRecordDraft],
    List[SopStepDraft],
    List[str],
]:
    entities: List[ExtractedEntityDraft] = []
    relationships: List[ExtractedRelationshipDraft] = []
    maintenance: List[ExtractedMaintenanceDraft] = []
    safety_notes: List[ExtractedSafetyDraft] = []
    hazop_items: List[HazopHazardDraft] = []
    inspections: List[InspectionRecordDraft] = []
    sop_steps: List[SopStepDraft] = []
    warnings: List[str] = []

    if doc_type == "pid":
        entities, relationships, safety_notes, warnings = extract_pid(
            filename=filename,
            text=text,
            file_bytes=file_bytes,
            is_pdf=is_pdf,
            ocr_boxes_by_page=ocr_boxes_by_page,
        )
    elif doc_type == "pfd":
        entities, relationships, safety_notes, warnings = extract_pfd(
            filename=filename, text=text, is_pdf=is_pdf
        )
    elif doc_type == "datasheet":
        entities, safety_notes, warnings = extract_datasheet(
            filename=filename, text=text, is_pdf=is_pdf
        )
    elif doc_type == "line_list":
        entities, relationships, warnings = extract_line_list(
            filename=filename, text=text, is_csv=False
        )
    elif doc_type == "hazop":
        entities, hazop_items, warnings = extract_hazop(
            filename=filename, text=text, is_pdf=is_pdf
        )
    elif doc_type == "sop":
        entities, sop_steps, safety_notes, warnings = extract_sop(
            filename=filename, text=text, is_pdf=is_pdf
        )
    elif doc_type in {"maintenance_report", "inspection_report"}:
        entities, maintenance, inspections, safety_notes, warnings = extract_maintenance_or_inspection(
            filename=filename, text=text, doc_type=doc_type, is_pdf=is_pdf
        )
    else:
        # Generic engineering document: extract explicit relationships, tags, maintenance blocks & safety
        entities, relationships, safety_notes, warnings = extract_pid(
            filename=filename,
            text=text,
            file_bytes=file_bytes,
            is_pdf=is_pdf,
            ocr_boxes_by_page=ocr_boxes_by_page,
        )
        m_ents, maintenance, inspections, _, _ = extract_maintenance_or_inspection(
            filename=filename, text=text, doc_type="maintenance_report", is_pdf=is_pdf
        )
        seen_e = {e.id for e in entities}
        for me in m_ents:
            if me.id not in seen_e:
                entities.append(me)

    # Also detect prose equipment aliases (e.g. "Feed Pump 101") in unstructured/report docs
    if doc_type not in ("datasheet", "line_list"):
        existing_ids = {e.id for e in entities}
        for prose_ent in detect_prose_entity_aliases(text, filename):
            if prose_ent.id not in existing_ids and not any(prose_ent.name in e.aliases for e in entities):
                entities.append(prose_ent)
                existing_ids.add(prose_ent.id)

    return entities, relationships, maintenance, safety_notes, hazop_items, inspections, sop_steps, warnings


def _try_llm_enrich(
    *,
    filename: str,
    extracted_text: str,
    entities: List[ExtractedEntityDraft],
    relationships: List[ExtractedRelationshipDraft],
    safety_notes: List[ExtractedSafetyDraft],
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedRelationshipDraft], List[ExtractedSafetyDraft], bool]:
    """Optionally enrich extraction via configured LLM, keeping only text-grounded evidence."""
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
                        equipment_type=str(item.get("equipment_type") or infer_equipment_type(tag)),
                        description=str(item.get("description") or ""),
                        specifications=item.get("specifications") if isinstance(item.get("specifications"), dict) else {},
                        source_document=filename,
                        extraction_method="llm_grounded_extractor",
                        evidence=ev,
                        confidence="medium",
                        confidence_score=0.75,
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
                        extraction_method="llm_grounded_extractor",
                        evidence=ev,
                        confidence="medium",
                        confidence_score=0.75,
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
                        hazard_type=str(sn.get("hazard_type") or infer_hazard_type(req)),
                        severity=str(sn.get("severity") or infer_safety_severity(req)),
                        requirement=req,
                        source_document=filename,
                        extraction_method="llm_grounded_extractor",
                        evidence=ev,
                        confidence="medium",
                        confidence_score=0.75,
                    )
                )
        return entities, relationships, safety_notes, True
    except Exception as exc:
        logger.warning("LLM extraction enrichment skipped for %s: %s", filename, exc)
        return entities, relationships, safety_notes, False


def extract_document_preview(
    *,
    filename: str,
    file_bytes: bytes,
    upload_dir: Path,
    workspace_id: str = "default",
    existing_equipment: Optional[List[EquipmentSummary]] = None,
    doc_type_override: Optional[str] = None,
    document_version: int = 1,
    existing_stored_path: Optional[Path] = None,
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
    raw_name = Path(filename).name
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).lstrip(".") or "uploaded_file"
    doc_id = f"DOC-{Path(safe_name).stem[:24]}-{uuid.uuid4().hex[:6]}"
    if existing_stored_path is not None:
        stored_path = Path(existing_stored_path).resolve()
    else:
        stored_path = (ws_upload_dir / f"{doc_id}_{safe_name}").resolve()
        if ws_upload_dir.resolve() not in stored_path.parents:
            raise ValueError("Invalid filename path.")
        stored_path.write_bytes(file_bytes)

    ocr_used = False
    warnings: List[str] = []
    entities: List[ExtractedEntityDraft] = []
    relationships: List[ExtractedRelationshipDraft] = []
    maintenance: List[ExtractedMaintenanceDraft] = []
    safety_notes: List[ExtractedSafetyDraft] = []
    hazop_items: List[HazopHazardDraft] = []
    inspections: List[InspectionRecordDraft] = []
    sop_steps: List[SopStepDraft] = []
    classification = None

    if suffix == ".pdf":
        extracted_text, ocr_used, pdf_warnings, extraction_method, drawing_count, ocr_boxes_by_page = _extract_pdf_text_and_stats(file_bytes)
        warnings.extend(pdf_warnings)
        classification = classify_document(
            filename=safe_name,
            text=extracted_text,
            suffix=suffix,
            pdf_drawing_count=drawing_count,
        )
        doc_type = doc_type_override or classification.document_type
        (
            entities,
            relationships,
            maintenance,
            safety_notes,
            hazop_items,
            inspections,
            sop_steps,
            parse_warnings,
        ) = _dispatch_text_or_pdf_extractor(
            doc_type=doc_type,
            filename=safe_name,
            text=extracted_text,
            file_bytes=file_bytes,
            is_pdf=True,
            ocr_boxes_by_page=ocr_boxes_by_page,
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
        classification = classify_document(filename=safe_name, text=extracted_text, suffix=suffix)
        doc_type = doc_type_override or classification.document_type
        entities, relationships, maintenance, safety_notes, parse_warnings = _parse_json_content(
            extracted_text, safe_name
        )
        warnings.extend(parse_warnings)
    elif suffix == ".csv":
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "csv_parser"
        entities, relationships, maintenance, safety_notes, csv_dtype, parse_warnings, hdrs = _parse_csv_content(
            extracted_text, safe_name
        )
        classification = classify_document(
            filename=safe_name,
            text=extracted_text,
            suffix=suffix,
            table_headers=hdrs,
        )
        doc_type = doc_type_override or csv_dtype
        warnings.extend(parse_warnings)
    elif suffix in (".xlsx", ".xls"):
        if suffix == ".xls":
            try:
                extracted_text = file_bytes.decode("utf-8")
                entities, relationships, maintenance, safety_notes, xl_dtype, parse_warnings, hdrs = _parse_csv_content(
                    extracted_text, safe_name
                )
                extraction_method = "xls_text_fallback_parser"
            except Exception as exc:
                raise ValueError("Legacy binary .xls format requires conversion to .xlsx or .csv.") from exc
        else:
            (
                extracted_text,
                entities,
                relationships,
                maintenance,
                safety_notes,
                xl_dtype,
                parse_warnings,
                hdrs,
            ) = _parse_excel_content(file_bytes, safe_name)
            extraction_method = "openpyxl_excel_parser"
        classification = classify_document(
            filename=safe_name,
            text=extracted_text,
            suffix=suffix,
            table_headers=hdrs,
        )
        doc_type = doc_type_override or xl_dtype
        warnings.extend(parse_warnings)
    elif suffix == ".docx":
        extracted_text = _extract_docx_text(file_bytes)
        extraction_method = "docx_ooxml_parser"
        classification = classify_document(filename=safe_name, text=extracted_text, suffix=suffix)
        doc_type = doc_type_override or classification.document_type
        (
            entities,
            relationships,
            maintenance,
            safety_notes,
            hazop_items,
            inspections,
            sop_steps,
            parse_warnings,
        ) = _dispatch_text_or_pdf_extractor(
            doc_type=doc_type,
            filename=safe_name,
            text=extracted_text,
            file_bytes=None,
            is_pdf=False,
        )
        warnings.extend(parse_warnings)
    elif suffix in (".dxf", ".svg"):
        extracted_text = _extract_drawing_text(file_bytes, suffix)
        extraction_method = f"{suffix.lstrip('.')}_drawing_parser"
        classification = classify_document(filename=safe_name, text=extracted_text, suffix=suffix, pdf_drawing_count=10)
        doc_type = doc_type_override or "pid"
        entities, relationships, safety_notes, parse_warnings = extract_pid(
            filename=safe_name, text=extracted_text, file_bytes=None, is_pdf=False
        )
        warnings.extend(parse_warnings)
    else:  # .txt
        extracted_text = file_bytes.decode("utf-8")
        extraction_method = "text_parser"
        classification = classify_document(filename=safe_name, text=extracted_text, suffix=suffix)
        doc_type = doc_type_override or classification.document_type
        (
            entities,
            relationships,
            maintenance,
            safety_notes,
            hazop_items,
            inspections,
            sop_steps,
            parse_warnings,
        ) = _dispatch_text_or_pdf_extractor(
            doc_type=doc_type,
            filename=safe_name,
            text=extracted_text,
            file_bytes=None,
            is_pdf=False,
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

    if classification and classification.needs_confirmation:
        warnings.insert(
            0,
            f"Document classification confidence is low ({classification.confidence:.0%}). "
            f"Please confirm or override document type '{doc_type}' before committing.",
        )

    # Cross-document entity resolution against existing workspace equipment
    entities, resolution_candidates = resolve_entities_against_workspace(
        entities, existing_equipment or []
    )
    ambiguous_count = sum(1 for c in resolution_candidates if c.status == "ambiguous")
    if ambiguous_count:
        warnings.append(
            f"{ambiguous_count} entity resolution match(es) are ambiguous across documents and require engineer confirmation."
        )

    for item in (*entities, *relationships, *maintenance, *safety_notes, *hazop_items, *inspections, *sop_steps):
        if not item.source_document:
            item.source_document = safe_name
        if hasattr(item, "document_version"):
            item.document_version = document_version

    conflicts = detect_specification_conflicts(
        entities,
        existing_equipment or [],
        incoming_source=safe_name,
        incoming_version=document_version,
    )
    if conflicts:
        warnings.append(
            f"{len(conflicts)} specification conflict(s) detected against existing verified Relate values; "
            "engineer resolution required before updating production graph."
        )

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
        document_version=document_version,
        document_checksum=hashlib.sha256(file_bytes).hexdigest(),
        classification=classification,
        warnings=warnings,
        extracted_text_preview=preview_text,
        extracted_text=extracted_text,
        entities=entities,
        relationships=relationships,
        maintenance_records=maintenance,
        safety_notes=safety_notes,
        hazop_items=hazop_items,
        inspection_records=inspections,
        sop_steps=sop_steps,
        resolution_candidates=resolution_candidates,
        conflicts=conflicts,
    )
