from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Set, Tuple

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


def _segments_cross_in_interior(
    a1: Tuple[float, float],
    a2: Tuple[float, float],
    b1: Tuple[float, float],
    b2: Tuple[float, float],
) -> bool:
    """Return True if two straight segments cross strictly inside their interiors (not connected at endpoints)."""
    ax, ay = a2[0] - a1[0], a2[1] - a1[1]
    bx, by = b2[0] - b1[0], b2[1] - b1[1]
    denom = ax * by - ay * bx
    if abs(denom) < 1e-6:
        return False
    dx, dy = b1[0] - a1[0], b1[1] - a1[1]
    t = (dx * by - dy * bx) / denom
    u = (dx * ay - dy * ax) / denom
    return 0.05 < t < 0.95 and 0.05 < u < 0.95


def _chain_pipeline_segments(
    segments: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    join_tol: float = 8.0,
) -> List[Dict[str, Any]]:
    """
    Chain endpoint-connected segments (e.g., orthogonal L-bends) into traced polylines
    without merging crossing perpendicular lines. Flags junctions with degree >= 3 as ambiguous.
    """
    if not segments:
        return []

    n = len(segments)
    # Build endpoint adjacency list within join_tol
    adj: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}
    for i in range(n):
        for ei in (0, 1):
            adj[(i, ei)] = []
            pi = segments[i][ei]
            for j in range(n):
                if i == j:
                    continue
                for ej in (0, 1):
                    pj = segments[j][ej]
                    if math.hypot(pi[0] - pj[0], pi[1] - pj[1]) <= join_tol:
                        adj[(i, ei)].append((j, ej))

    visited: Set[int] = set()
    polylines: List[Dict[str, Any]] = []

    for i in range(n):
        if i in visited:
            continue
        # Only trace simple endpoints/elbows cleanly; junctions (>=2 neighbors at an endpoint) mark ambiguity
        start_neighbors = adj[(i, 0)]
        end_neighbors = adj[(i, 1)]

        visited.add(i)
        pts: List[Tuple[float, float]] = [segments[i][0], segments[i][1]]
        ambiguous = len(start_neighbors) > 1 or len(end_neighbors) > 1
        crossings_detected = 0

        # Extend forward from current tail
        curr_idx, curr_end = i, 1
        for _ in range(16):
            nbs = [nb for nb in adj[(curr_idx, curr_end)] if nb[0] not in visited]
            if len(nbs) > 1:
                ambiguous = True
            if len(nbs) != 1:
                break
            nxt_idx, nxt_end = nbs[0]
            other_end = 1 - nxt_end
            visited.add(nxt_idx)
            pts.append(segments[nxt_idx][other_end])
            curr_idx, curr_end = nxt_idx, other_end
            if len(adj[(curr_idx, curr_end)]) > 1:
                ambiguous = True

        # Extend backward from initial head
        curr_idx, curr_end = i, 0
        for _ in range(16):
            nbs = [nb for nb in adj[(curr_idx, curr_end)] if nb[0] not in visited]
            if len(nbs) > 1:
                ambiguous = True
            if len(nbs) != 1:
                break
            nxt_idx, nxt_end = nbs[0]
            other_end = 1 - nxt_end
            visited.add(nxt_idx)
            pts.insert(0, segments[nxt_idx][other_end])
            curr_idx, curr_end = nxt_idx, other_end
            if len(adj[(curr_idx, curr_end)]) > 1:
                ambiguous = True

        # Check if any segment in this polyline crosses another drawing segment in its interior
        for k in range(len(pts) - 1):
            for other_a, other_b in segments:
                if _segments_cross_in_interior(pts[k], pts[k + 1], other_a, other_b):
                    crossings_detected += 1

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        polylines.append(
            {
                "start": pts[0],
                "end": pts[-1],
                "points": pts,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "ambiguous": ambiguous,
                "crossings": crossings_detected,
            }
        )

    return polylines


def _detect_arrowhead_direction(
    start_pt: Tuple[float, float],
    end_pt: Tuple[float, float],
    drawings: List[Dict[str, Any]],
) -> int:
    """
    Look for small triangle / arrowhead vector markers (span <= 20pt) near polyline ends.
    Returns +1 if flow points start->end, -1 if end->start, or 0 if not visually evidenced.
    """
    ARROW_TOL = 22.0
    near_end = 0
    near_start = 0
    for d in drawings:
        rect = d.get("rect")
        if rect is None:
            continue
        w = float(rect.x1 - rect.x0)
        h = float(rect.y1 - rect.y0)
        if not (3.0 <= max(w, h) <= 22.0):
            continue
        # Only consider compact triangle/polygon markers or tiny V-strokes
        items = d.get("items") or []
        is_triangle_like = len(items) in (2, 3, 4) and all(it[0] == "l" for it in items)
        if not is_triangle_like:
            continue
        cx, cy = (rect.x0 + rect.x1) / 2.0, (rect.y0 + rect.y1) / 2.0
        if math.hypot(cx - end_pt[0], cy - end_pt[1]) <= ARROW_TOL:
            near_end += 1
        elif math.hypot(cx - start_pt[0], cy - start_pt[1]) <= ARROW_TOL:
            near_start += 1
    if near_end > 0 and near_start == 0:
        return 1
    if near_start > 0 and near_end == 0:
        return -1
    return 0


def _extract_pdf_visual_pid(
    file_bytes: bytes,
    filename: str,
    ocr_boxes_by_page: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedRelationshipDraft], List[str]]:
    """Inspect PyMuPDF text/OCR blocks with bounding boxes + geometric non-crossing P&ID polyline tracing."""
    entities: Dict[str, ExtractedEntityDraft] = {}
    relationships: List[ExtractedRelationshipDraft] = []
    warnings: List[str] = []
    seen_edges: Set[Tuple[str, str, str]] = set()
    has_ambiguous_junctions = False
    has_ocr_tags = False

    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    try:
        for page_idx, page in enumerate(doc, start=1):
            blocks = page.get_text("blocks")
            drawings = page.get_drawings()

            tag_boxes: List[Tuple[str, Tuple[float, float, float, float], str, float, bool]] = []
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
                    tag_boxes.append((tag, (x0, y0, x1, y1), block_text, 0.90, False))
                    if tag not in entities:
                        clean_desc = " ".join(ln.strip() for ln in block_text.splitlines() if ln.strip())
                        eq_type = infer_equipment_type(tag, clean_desc)
                        name_candidate = clean_desc.replace(tag, "").strip(" -–:\n") or tag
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

            # Incorporate OCR token boxes from scanned PDF pages (preserve bbox & OCR confidence)
            for ob in (ocr_boxes_by_page or {}).get(page_idx, []):
                otext = str(ob.get("text") or "").strip()
                obbox = ob.get("bbox") or [0.0, 0.0, 0.0, 0.0]
                oconf = float(ob.get("confidence") or 0.6)
                obox_tuple = (float(obbox[0]), float(obbox[1]), float(obbox[2]), float(obbox[3]))
                for m in EQUIPMENT_TAG_RE.finditer(otext):
                    tag = m.group(1).upper()
                    if tag.startswith("L-"):
                        line_tag_boxes.append((tag, obox_tuple))
                        continue
                    if tag.startswith(NON_EQUIPMENT_PREFIXES):
                        continue
                    has_ocr_tags = True
                    tag_boxes.append((tag, obox_tuple, otext, oconf, True))
                    if tag not in entities:
                        eq_type = infer_equipment_type(tag, otext)
                        entities[tag] = ExtractedEntityDraft(
                            id=tag,
                            name=tag,
                            equipment_type=eq_type,
                            description=f"Scanned P&ID OCR tag {tag} ({eq_type})",
                            source_document=filename,
                            page=page_idx,
                            bbox=list(obox_tuple),
                            extraction_method="pid_ocr_bbox",
                            evidence=f"OCR p.{page_idx} (conf={oconf:.2f}): {otext}",
                            confidence="uncertain",
                            confidence_score=min(0.70, oconf),
                        )

            # Extract vector line segments and chain connected non-crossing elbows
            raw_segments: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
            for d in drawings:
                for item in d.get("items", []):
                    if item[0] == "l":
                        p1, p2 = item[1], item[2]
                        seg_len = math.hypot(p2.x - p1.x, p2.y - p1.y)
                        if seg_len >= 22.0:  # ignore arrowhead/symbol ticks
                            raw_segments.append(((p1.x, p1.y), (p2.x, p2.y)))

            polylines = _chain_pipeline_segments(raw_segments, join_tol=8.0)

            ENDPOINT_RADIUS = 85.0
            for poly in polylines:
                p1, p2, seg_box = poly["start"], poly["end"], poly["bbox"]
                if poly["ambiguous"]:
                    has_ambiguous_junctions = True
                near_start = [
                    (t, _point_to_box_distance(p1[0], p1[1], b), b, conf, from_ocr)
                    for t, b, _, conf, from_ocr in tag_boxes
                ]
                near_end = [
                    (t, _point_to_box_distance(p2[0], p2[1], b), b, conf, from_ocr)
                    for t, b, _, conf, from_ocr in tag_boxes
                ]
                near_start = [x for x in near_start if x[1] <= ENDPOINT_RADIUS]
                near_end = [x for x in near_end if x[1] <= ENDPOINT_RADIUS]
                if not near_start or not near_end:
                    continue
                src_tag, _, _, src_conf, src_ocr = min(near_start, key=lambda x: x[1])
                dst_tag, _, _, dst_conf, dst_ocr = min(near_end, key=lambda x: x[1])
                if src_tag == dst_tag:
                    continue

                pts = poly["points"]
                mid_pt = pts[len(pts) // 2]
                nearest_line: Optional[str] = None
                if line_tag_boxes:
                    cand_l, dist_l = min(
                        ((lt, _point_to_box_distance(mid_pt[0], mid_pt[1], lb)) for lt, lb in line_tag_boxes),
                        key=lambda x: x[1],
                    )
                    if dist_l <= 95.0:
                        nearest_line = cand_l

                flow_dir = _detect_arrowhead_direction(p1, p2, drawings)
                if flow_dir == -1:
                    src_tag, dst_tag = dst_tag, src_tag

                pair_key = tuple(sorted((src_tag, dst_tag)) + [nearest_line or ""])
                if pair_key in seen_edges:
                    continue
                seen_edges.add(pair_key)

                is_instrument = INSTRUMENT_TAG_RE.match(dst_tag) or INSTRUMENT_TAG_RE.match(src_tag)
                if is_instrument:
                    rel_type = "MEASURED_BY"
                    if INSTRUMENT_TAG_RE.match(src_tag):
                        src_tag, dst_tag = dst_tag, src_tag
                elif flow_dir != 0 and not poly["ambiguous"]:
                    rel_type = "DISCHARGES_TO" if (src_tag.startswith("P-") or VALVE_TAG_RE.match(src_tag)) else "FEEDS"
                else:
                    rel_type = "CONNECTED_TO"

                is_uncertain = poly["ambiguous"] or flow_dir == 0 or src_ocr or dst_ocr or poly["crossings"] > 0
                base_conf = min(src_conf, dst_conf)
                conf_score = round(min(base_conf, 0.80 if not is_uncertain else (0.58 if nearest_line else 0.45)), 2)

                ev_parts = [f"Traced P&ID polyline ({len(pts) - 1} segment(s)) on p.{page_idx} between {src_tag} and {dst_tag}"]
                if nearest_line:
                    ev_parts.append(f"near line {nearest_line}")
                if flow_dir != 0:
                    ev_parts.append("(arrowhead direction detected)")
                else:
                    ev_parts.append("(direction unconfirmed without arrowhead)")
                if poly["ambiguous"]:
                    ev_parts.append("[AMBIGUOUS JUNCTION]")
                if poly["crossings"] > 0:
                    ev_parts.append(f"[{poly['crossings']} non-merging line crossing(s) preserved]")

                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src_tag,
                        target=dst_tag,
                        type=rel_type,
                        line_tag=nearest_line,
                        source_document=filename,
                        page=page_idx,
                        bbox=[round(seg_box[0], 1), round(seg_box[1], 1), round(seg_box[2], 1), round(seg_box[3], 1)],
                        extraction_method="pid_ocr_polyline_tracing" if (src_ocr or dst_ocr) else "pid_vector_line_tracing",
                        evidence=" ".join(ev_parts),
                        confidence="uncertain" if is_uncertain else "medium",
                        confidence_score=conf_score,
                        verified=False,
                        include=False,
                    )
                )
    finally:
        doc.close()

    if relationships:
        warnings.append(
            "P&ID traced geometric relationships require human verification before committing to Relate "
            "(crossing intersections are NOT merged as connections; ambiguous junctions/scanned OCR links remain UNCERTAIN)."
        )
    if has_ambiguous_junctions:
        warnings.append("Detected multi-branch tee/junction intersections in P&ID vector geometry; confirm connectivity manually.")
    if has_ocr_tags:
        warnings.append("Extracted equipment tags via OCR on scanned PDF page(s); verify bounding-box tags and connections before approval.")
    return list(entities.values()), relationships, warnings


def extract_pid(
    *,
    filename: str,
    text: str,
    file_bytes: Optional[bytes] = None,
    is_pdf: bool = False,
    ocr_boxes_by_page: Optional[Dict[int, List[Dict[str, Any]]]] = None,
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
        vis_entities, vis_rels, vis_warnings = _extract_pdf_visual_pid(
            file_bytes, filename, ocr_boxes_by_page=ocr_boxes_by_page
        )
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
