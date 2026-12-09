from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    extract_safety_from_lines,
    infer_equipment_type,
    split_page_lines,
)
from app.schemas.models import (
    ExtractedEntityDraft,
    ExtractedMaintenanceDraft,
    ExtractedSafetyDraft,
    InspectionRecordDraft,
)


def extract_maintenance_or_inspection(
    *,
    filename: str,
    text: str,
    doc_type: str,
    is_pdf: bool = False,
) -> Tuple[
    List[ExtractedEntityDraft],
    List[ExtractedMaintenanceDraft],
    List[InspectionRecordDraft],
    List[ExtractedSafetyDraft],
    List[str],
]:
    line_records = split_page_lines(text, is_pdf=is_pdf)
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    maintenance: List[ExtractedMaintenanceDraft] = []
    inspections: List[InspectionRecordDraft] = []
    warnings: List[str] = []

    current_blk: Dict[str, Any] = {}
    mr_seq = 1
    ins_seq = 1

    def flush() -> None:
        nonlocal mr_seq, ins_seq
        eq_id = current_blk.get("equipment_id")
        finding = current_blk.get("issue") or current_blk.get("finding")
        if eq_id and finding:
            if eq_id not in entities_map:
                entities_map[eq_id] = ExtractedEntityDraft(
                    id=eq_id,
                    name=eq_id,
                    equipment_type=infer_equipment_type(eq_id),
                    source_document=filename,
                    page=current_blk.get("page"),
                    extraction_method=f"{doc_type}_parser",
                    evidence=f"Referenced in {filename} ({eq_id})",
                    confidence="medium",
                    confidence_score=0.80,
                )
            ev_text = " | ".join(current_blk.get("evidence_lines", [])) or finding
            if doc_type == "inspection_report" or current_blk.get("defect"):
                rid = f"INS-{Path(filename).stem[:6].upper()}-{ins_seq:03d}"
                ins_seq += 1
                inspections.append(
                    InspectionRecordDraft(
                        id=rid,
                        equipment_id=eq_id,
                        finding=finding,
                        defect=current_blk.get("defect", ""),
                        severity=current_blk.get("severity", "Medium"),
                        status=current_blk.get("status", "Open"),
                        inspection_date=current_blk.get("reported_date", ""),
                        recommendation=current_blk.get("recommended_action", ""),
                        source_document=filename,
                        page=current_blk.get("page"),
                        evidence=ev_text,
                        confidence="verified",
                    )
                )
            else:
                rid = f"MR-{Path(filename).stem[:8].upper()}-{mr_seq:03d}"
                mr_seq += 1
                maintenance.append(
                    ExtractedMaintenanceDraft(
                        id=rid,
                        equipment_id=eq_id,
                        issue=finding,
                        severity=current_blk.get("severity", "Medium"),
                        status=current_blk.get("status", "Open"),
                        reported_date=current_blk.get("reported_date", ""),
                        recommended_action=current_blk.get("recommended_action", ""),
                        source_document=filename,
                        page=current_blk.get("page"),
                        extraction_method="maintenance_report_parser",
                        evidence=ev_text,
                        confidence="verified",
                        confidence_score=0.95,
                    )
                )
        current_blk.clear()

    for pg, line in line_records:
        if re.match(r"^Page\s+\d+$", line, re.IGNORECASE):
            flush()
            continue

        eq_date_match = re.match(
            r"^Equipment:\s*([A-Z]{1,4}-\d{1,4}[A-Z]?)(?:\s*\|\s*(?:Inspection\s+)?Date:\s*([0-9-]+))?.*$",
            line,
            re.IGNORECASE,
        )
        if eq_date_match and re.match(r"^Equipment:\s*[A-Z]{1,4}-\d{1,4}[A-Z]?", line, re.IGNORECASE):
            flush()
            current_blk["equipment_id"] = eq_date_match.group(1).upper()
            if eq_date_match.group(2):
                current_blk["reported_date"] = eq_date_match.group(2)
            current_blk["page"] = pg
            current_blk["evidence_lines"] = [line]
            continue

        if current_blk:
            low = line.lower()
            if low.startswith(("inspection date:", "date:", "reported date:")):
                current_blk["reported_date"] = line.split(":", 1)[1].strip().rstrip(".")
                current_blk.setdefault("evidence_lines", []).append(line)
            elif low.startswith(("finding:", "issue:")):
                current_blk["issue"] = line.split(":", 1)[1].strip().rstrip(".")
                current_blk.setdefault("evidence_lines", []).append(line)
            elif low.startswith("defect:"):
                current_blk["defect"] = line.split(":", 1)[1].strip().rstrip(".")
                current_blk.setdefault("evidence_lines", []).append(line)
            elif low.startswith("severity:"):
                sev_m = re.search(r"Severity:\s*([A-Za-z]+)", line, re.IGNORECASE)
                stat_m = re.search(r"Status:\s*([A-Za-z]+)", line, re.IGNORECASE)
                if sev_m:
                    current_blk["severity"] = sev_m.group(1).capitalize()
                if stat_m:
                    current_blk["status"] = stat_m.group(1).capitalize()
                current_blk.setdefault("evidence_lines", []).append(line)
            elif low.startswith("status:"):
                current_blk["status"] = line.split(":", 1)[1].strip().rstrip(".").capitalize()
                current_blk.setdefault("evidence_lines", []).append(line)
            elif low.startswith(("recommended action:", "recommendation:")):
                current_blk["recommended_action"] = line.split(":", 1)[1].strip().rstrip(".")
                current_blk.setdefault("evidence_lines", []).append(line)
        else:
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
                        description=f"{name} ({eq_type})",
                        source_document=filename,
                        page=pg,
                        extraction_method=f"{doc_type}_header_parser",
                        evidence=line,
                        confidence="verified",
                        confidence_score=0.95,
                    )
                continue

            # Handle inline single-equipment tag references outside blocks
            for m in EQUIPMENT_TAG_RE.findall(line):
                tag = m.upper()
                if not tag.startswith(NON_EQUIPMENT_PREFIXES) and tag not in entities_map and not line.lower().startswith(("document:", "plant:")):
                    entities_map[tag] = ExtractedEntityDraft(
                        id=tag,
                        name=tag,
                        equipment_type=infer_equipment_type(tag, line),
                        source_document=filename,
                        page=pg,
                        extraction_method=f"{doc_type}_tag_scanner",
                        evidence=line,
                        confidence="medium",
                        confidence_score=0.75,
                    )

    flush()
    safety_notes = extract_safety_from_lines(line_records, filename, method=f"{doc_type}_safety_extractor")
    return list(entities_map.values()), maintenance, inspections, safety_notes, warnings
