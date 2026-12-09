from __future__ import annotations

import math
import re
from typing import Dict, List, Optional, Set, Tuple

import pymupdf

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    INSTRUMENT_TAG_RE,
    LINE_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    VALVE_TAG_RE,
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


def _point_to_box_distance(px: float, py: float, box: Tuple[float, float, float, float]) -> float:
    x0, y0, x1, y1 = box
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return math.hypot(dx, dy)


def _extract_pdf_visual_pid(
    file_bytes: bytes,
    filename: str,
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedRelationshipDraft], List[str]]:
    """Inspect PyMuPDF text blocks with bounding boxes + vector drawing segments for P&ID connectivity."""
    entities: Dict[str, ExtractedEntityDraft] = {}
    relationships: List[ExtractedRelationshipDraft] = []
    warnings: List[str] = []
    seen_edges: Set[Tuple[str, str, str]] = set()

    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    try:
        for page_idx, page in enumerate(doc, start=1):
            blocks = page.get_text("blocks")
            drawings = page.get_drawings()

            tag_boxes: List[Tuple[str, Tuple[float, float, float, float], str]] = []
            line_tag_boxes: List[Tuple[str, Tuple[float, float, float, float]]] = []

            for b in blocks:
                x0, y0, x1, y1, block_text = float(b[0]), float(b[1]), float(b[2]), float(b[3]), str(b[4]).strip()
                if not block_text:
                    continue
                if block_text.lower().startswith(("plant-", "synthetic", "all tags")):
                    continue

                for m in EQUIPMENT_TAG_RE.finditer(block_text):
                    tag = m.group(1).upper()
                    if tag.startswith("L-"):
                        line_tag_boxes.append((tag, (x0, y0, x1, y1)))
                        continue
                    if tag.startswith(NON_EQUIPMENT_PREFIXES):
                        continue
                    tag_boxes.append((tag, (x0, y0, x1, y1), block_text))
                    if tag not in entities:
                        # Clean label from remaining lines in block
                        clean_desc = " ".join(ln.strip() for ln in block_text.splitlines() if ln.strip())
                        eq_type = infer_equipment_type(tag, clean_desc)
                        name_candidate = clean_desc.replace(tag, "").strip(" -–:\n") or tag
                        # Avoid long multi-tag concatenation
                        if len(name_candidate) > 48:
                            name_candidate = tag
                        entities[tag] = ExtractedEntityDraft(
                            id=tag,
                            name=name_candidate,
                            equipment_type=eq_type,
                            description=f"P&ID visual tag {tag} ({eq_type})",
                            source_document=filename,
                            page=page_idx,
                            bbox=[round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                            extraction_method="pid_pdf_bbox",
                            evidence=clean_desc[:180],
                            confidence="medium" if name_candidate == tag else "verified",
                            confidence_score=0.78 if name_candidate == tag else 0.90,
                        )

            # Extract straight vector line segments from PyMuPDF drawings (non-crossing endpoint tracing)
            segments: List[Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float, float, float]]] = []
            for d in drawings:
                rect = d.get("rect")
                for item in d.get("items", []):
                    if item[0] == "l":
                        p1, p2 = item[1], item[2]
                        seg_len = math.hypot(p2.x - p1.x, p2.y - p1.y)
                        if seg_len >= 25.0:  # ignore tiny symbol ticks
                            box = (
                                min(p1.x, p2.x),
                                min(p1.y, p2.y),
                                max(p1.x, p2.x),
                                max(p1.y, p2.y),
                            )
                            segments.append(((p1.x, p1.y), (p2.x, p2.y), box))

            # Match segments whose TWO endpoints lie near distinct equipment/valve/instrument tag boxes
            # Explicitly do NOT assume crossing segments are connected!
            ENDPOINT_RADIUS = 85.0
            for (p1, p2, seg_box) in segments:
                near_start = [
                    (t, _point_to_box_distance(p1[0], p1[1], b), b)
                    for t, b, _ in tag_boxes
                ]
                near_end = [
                    (t, _point_to_box_distance(p2[0], p2[1], b), b)
                    for t, b, _ in tag_boxes
                ]
                near_start = [x for x in near_start if x[1] <= ENDPOINT_RADIUS]
                near_end = [x for x in near_end if x[1] <= ENDPOINT_RADIUS]
                if not near_start or not near_end:
                    continue
                src_tag, d1, b1 = min(near_start, key=lambda x: x[1])
                dst_tag, d2, b2 = min(near_end, key=lambda x: x[1])
                if src_tag == dst_tag:
                    continue

                # Find nearest line tag near segment midpoint
                mid_x, mid_y = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                nearest_line: Optional[str] = None
                if line_tag_boxes:
                    cand_l, dist_l = min(
                        ((lt, _point_to_box_distance(mid_x, mid_y, lb)) for lt, lb in line_tag_boxes),
                        key=lambda x: x[1],
                    )
                    if dist_l <= 90.0:
                        nearest_line = cand_l

                pair_key = tuple(sorted((src_tag, dst_tag)) + [nearest_line or ""])
                if pair_key in seen_edges:
                    continue
                seen_edges.add(pair_key)

                # Flow direction cannot be confirmed from plain vector lines without arrowheads -> mark uncertain!
                rel_type = "MEASURED_BY" if (INSTRUMENT_TAG_RE.match(dst_tag) or INSTRUMENT_TAG_RE.match(src_tag)) else "CONNECTED_TO"
                if rel_type == "MEASURED_BY" and INSTRUMENT_TAG_RE.match(src_tag):
                    src_tag, dst_tag = dst_tag, src_tag

                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src_tag,
                        target=dst_tag,
                        type=rel_type,
                        line_tag=nearest_line,
                        source_document=filename,
                        page=page_idx,
                        bbox=[round(seg_box[0], 1), round(seg_box[1], 1), round(seg_box[2], 1), round(seg_box[3], 1)],
                        extraction_method="pid_vector_line_tracing",
                        evidence=(
                            f"Traced vector segment on p.{page_idx} between {src_tag} and {dst_tag}"
                            + (f" near line {nearest_line}" if nearest_line else "")
                            + " (direction unconfirmed without arrowhead)"
                        ),
                        confidence="uncertain",
                        confidence_score=0.58 if nearest_line else 0.45,
                        verified=False,
                        include=False,
                    )
                )
    finally:
        doc.close()

    if relationships:
        warnings.append(
            "P&ID vector line segments were traced between equipment tags without inferred flow arrowheads. "
            "Relationships are marked UNCERTAIN and disabled by default — verify direction and confirm before committing."
        )
    return list(entities.values()), relationships, warnings


def extract_pid(
    *,
    filename: str,
    text: str,
    file_bytes: Optional[bytes] = None,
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

    # Parse explicit "TAG - Name" lines
    for pg, line in line_records:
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
                    extraction_method="pid_text_parser",
                    evidence=line,
                    confidence="verified",
                    confidence_score=0.95,
                )

    relationships = extract_explicit_relationships(line_records, filename, method="pid_text_parser")

    # Visual PDF P&ID tracing if PDF bytes available
    if is_pdf and file_bytes:
        vis_entities, vis_rels, vis_warnings = _extract_pdf_visual_pid(file_bytes, filename)
        warnings.extend(vis_warnings)
        for ve in vis_entities:
            if ve.id not in entities_map:
                entities_map[ve.id] = ve
            elif not entities_map[ve.id].bbox and ve.bbox:
                entities_map[ve.id].bbox = ve.bbox
        if not relationships and vis_rels:
            relationships.extend(vis_rels)

    # Ensure remaining non-header equipment/valve/instrument tags are captured
    content_lines = [
        (pg, ln)
        for pg, ln in line_records
        if not ln.lower().startswith(("document:", "plant:", "reporting period:", "title:"))
    ]
    line_tags = {m.upper() for m in LINE_TAG_RE.findall(text)}
    for pg, ln in content_lines:
        for m in EQUIPMENT_TAG_RE.findall(ln):
            tag = m.upper()
            if tag in line_tags or tag.startswith(NON_EQUIPMENT_PREFIXES) or tag in entities_map:
                continue
            eq_type = infer_equipment_type(tag, ln)
            entities_map[tag] = ExtractedEntityDraft(
                id=tag,
                name=tag,
                equipment_type=eq_type,
                description=f"Extracted from {filename}: {ln[:120]}",
                source_document=filename,
                page=pg,
                extraction_method="pid_tag_scanner",
                evidence=ln,
                confidence="verified" if not is_pdf else "uncertain",
                confidence_score=0.85 if not is_pdf else 0.55,
            )

    # Fallback uncertain links if PDF had tags but vector tracing found none
    if is_pdf and not relationships:
        ordered_eq: List[str] = []
        for _, ln in content_lines:
            for m in EQUIPMENT_TAG_RE.findall(ln):
                tag = m.upper()
                if tag not in line_tags and not tag.startswith(NON_EQUIPMENT_PREFIXES) and tag not in ordered_eq:
                    ordered_eq.append(tag)
        ordered_lines = [m.upper() for m in LINE_TAG_RE.findall(text)]
        if len(ordered_eq) >= 2:
            warnings.append(
                "No explicit directional connection verbs or vector line traces found in PDF. "
                "Candidate sequence marked UNCERTAIN and disabled by default."
            )
            for idx in range(len(ordered_eq) - 1):
                src, dst = ordered_eq[idx], ordered_eq[idx + 1]
                ltag = ordered_lines[idx] if idx < len(ordered_lines) else None
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type="CONNECTED_TO",
                        line_tag=ltag,
                        source_document=filename,
                        page=1,
                        extraction_method="pid_tag_sequence_fallback",
                        evidence=f"Uncertain PDF tag sequence ({src}, {dst}" + (f", {ltag}" if ltag else "") + ")",
                        confidence="uncertain",
                        confidence_score=0.40,
                        verified=False,
                        include=False,
                    )
                )

    safety_notes = extract_safety_from_lines(line_records, filename, method="pid_safety_extractor")
    return list(entities_map.values()), relationships, safety_notes, warnings
