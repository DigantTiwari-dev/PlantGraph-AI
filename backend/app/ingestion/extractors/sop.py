from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

from app.ingestion.extractors.common import (
    EQUIPMENT_TAG_RE,
    NON_EQUIPMENT_PREFIXES,
    extract_safety_from_lines,
    infer_equipment_type,
    split_page_lines,
)
from app.schemas.models import ExtractedEntityDraft, ExtractedSafetyDraft, SopStepDraft


def extract_sop(
    *,
    filename: str,
    text: str,
    is_pdf: bool = False,
) -> Tuple[List[ExtractedEntityDraft], List[SopStepDraft], List[ExtractedSafetyDraft], List[str]]:
    line_records = split_page_lines(text, is_pdf=is_pdf)
    steps: List[SopStepDraft] = []
    entities_map: Dict[str, ExtractedEntityDraft] = {}
    warnings: List[str] = []

    procedure_name = Path(filename).stem
    operating_limits = ""
    step_seq = 1

    for pg, line in line_records:
        if re.match(r"^(?:Procedure|Title|SOP)\s*:", line, re.IGNORECASE):
            procedure_name = line.split(":", 1)[1].strip() or procedure_name
            continue
        if re.match(r"^Operating\s+Limits?\s*:", line, re.IGNORECASE):
            operating_limits = line.split(":", 1)[1].strip()
            continue

        step_match = re.match(r"^(?:Step\s+)?(\d+)[.):]\s+(.+)$", line, re.IGNORECASE)
        if step_match:
            s_num = int(step_match.group(1))
            instr = step_match.group(2).strip()
            eq_tags = [
                m.upper()
                for m in EQUIPMENT_TAG_RE.findall(instr)
                if not m.upper().startswith(NON_EQUIPMENT_PREFIXES)
            ]
            for eq in eq_tags:
                if eq not in entities_map:
                    entities_map[eq] = ExtractedEntityDraft(
                        id=eq,
                        name=eq,
                        equipment_type=infer_equipment_type(eq, instr),
                        source_document=filename,
                        page=pg,
                        extraction_method="sop_parser",
                        evidence=line,
                        confidence="medium",
                        confidence_score=0.80,
                    )
            steps.append(
                SopStepDraft(
                    id=f"SOP-{Path(filename).stem[:6].upper()}-{step_seq:03d}",
                    procedure_name=procedure_name,
                    step_number=s_num,
                    equipment_id=eq_tags[0] if eq_tags else None,
                    instruction=instr,
                    operating_limits=operating_limits,
                    source_document=filename,
                    page=pg,
                    evidence=line,
                    confidence="verified",
                )
            )
            step_seq += 1

    safety_notes = extract_safety_from_lines(line_records, filename, method="sop_safety_extractor")
    return list(entities_map.values()), steps, safety_notes, warnings
