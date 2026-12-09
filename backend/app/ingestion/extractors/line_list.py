from __future__ import annotations

import csv
import io
import re
from typing import Dict, List, Optional, Tuple

from app.ingestion.extractors.common import infer_equipment_type, split_page_lines
from app.schemas.models import ExtractedEntityDraft, ExtractedRelationshipDraft


def extract_line_list(
    *,
    filename: str,
    text: str,
    is_csv: bool = False,
) -> Tuple[List[ExtractedEntityDraft], List[ExtractedRelationshipDraft], List[str]]:
    entities: Dict[str, ExtractedEntityDraft] = {}
    relationships: List[ExtractedRelationshipDraft] = []
    warnings: List[str] = []

    if is_csv:
        reader = csv.DictReader(io.StringIO(text))
        for idx, row in enumerate(reader, start=1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            line_num = norm.get("line_number") or norm.get("line_tag") or norm.get("line") or norm.get("id")
            if not line_num:
                continue
            line_id = line_num.upper()
            specs = {
                k: v
                for k, v in norm.items()
                if k not in {"line_number", "line_tag", "line", "id", "from", "to", "source", "target"} and v
            }
            entities[line_id] = ExtractedEntityDraft(
                id=line_id,
                name=f"Pipeline {line_id}" + (f" ({norm.get('fluid') or norm.get('service')})" if (norm.get("fluid") or norm.get("service")) else ""),
                equipment_type="Pipeline",
                description=f"Line {line_id}",
                specifications=specs,
                source_document=filename,
                page=1,
                extraction_method="line_list_csv_parser",
                evidence=f"Row {idx}: " + ", ".join(f"{k}={v}" for k, v in norm.items() if v),
                confidence="verified",
                confidence_score=0.95,
            )
            src = (norm.get("from") or norm.get("source") or "").upper()
            dst = (norm.get("to") or norm.get("target") or "").upper()
            if src and dst:
                for eq_id in (src, dst):
                    if eq_id not in entities:
                        entities[eq_id] = ExtractedEntityDraft(
                            id=eq_id,
                            name=eq_id,
                            equipment_type=infer_equipment_type(eq_id),
                            source_document=filename,
                            page=1,
                            extraction_method="line_list_csv_parser",
                            evidence=f"Referenced in line {line_id}",
                            confidence="medium",
                            confidence_score=0.80,
                        )
                relationships.append(
                    ExtractedRelationshipDraft(
                        source=src,
                        target=dst,
                        type=(norm.get("type") or "CONNECTED_TO").upper(),
                        line_tag=line_id,
                        source_document=filename,
                        page=1,
                        extraction_method="line_list_csv_parser",
                        evidence=f"Line list row {idx}: {src} -> {dst} via {line_id}",
                        confidence="verified",
                        confidence_score=0.95,
                        verified=True,
                    )
                )
        return list(entities.values()), relationships, warnings

    # Text / PDF line list extraction
    line_records = split_page_lines(text)
    for pg, line in line_records:
        m = re.match(
            r"^(L-\d{1,4}[A-Z]?)\s*[:|\-]\s*(.+)$",
            line,
            re.IGNORECASE,
        )
        if m:
            line_id = m.group(1).upper()
            rest = m.group(2).strip()
            entities[line_id] = ExtractedEntityDraft(
                id=line_id,
                name=f"Pipeline {line_id}",
                equipment_type="Pipeline",
                description=rest,
                specifications={"details": rest},
                source_document=filename,
                page=pg,
                extraction_method="line_list_text_parser",
                evidence=line,
                confidence="verified",
                confidence_score=0.90,
            )
    return list(entities.values()), relationships, warnings
