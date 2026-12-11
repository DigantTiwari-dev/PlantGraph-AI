"""Seed the persistent Relate graph database from sample_data/."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import pymupdf

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.database.graph_store import (
    upsert_document_statements,
    upsert_equipment_statements,
    upsert_evidence_statements,
    upsert_maintenance_statements,
    upsert_plant_statement,
    upsert_relationship_statements,
)
from app.database.relate_client import RelateClient


KNOWN_SPEC_KEYS = (
    "manufacturer",
    "capacity_m3",
    "capacity_m3_hr",
    "pressure_bar",
    "size_in",
    "flow_capacity_m3_hr",
    "capacity_l_hr",
)


def _clean_number(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text) if "." not in text else float(text)
    except ValueError:
        return text


def _extract_document_text(file_path: Path) -> Tuple[str, str]:
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        doc = pymupdf.open(str(file_path))
        try:
            pages = [page.get_text("text").strip() for page in doc]
        finally:
            doc.close()
        return "\n\n".join(p for p in pages if p), "pid"
    text = file_path.read_text(encoding="utf-8").strip()
    name_lower = file_path.name.lower()
    if "maintenance" in name_lower:
        doc_type = "maintenance_report"
    elif "pid" in name_lower:
        doc_type = "pid"
    elif "datasheet" in name_lower:
        doc_type = "datasheet"
    else:
        doc_type = "text"
    return text, doc_type


def load_and_validate_sample_data(sample_dir: Path) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    plant_json_path = sample_dir / "plant_data.json"
    eq_csv_path = sample_dir / "equipment.csv"
    rel_csv_path = sample_dir / "relationships.csv"
    maint_csv_path = sample_dir / "maintenance.csv"
    docs_dir = sample_dir / "documents"

    for required in (plant_json_path, eq_csv_path, rel_csv_path, maint_csv_path, docs_dir):
        if not required.exists():
            raise FileNotFoundError(f"Required dataset path missing: {required}")

    plant_data = json.loads(plant_json_path.read_text(encoding="utf-8"))
    plant_id = plant_data.get("plant_id", "PLANT-01")
    plant_name = plant_data.get("plant_name", "Demo Water Treatment Plant")

    with eq_csv_path.open("r", encoding="utf-8", newline="") as f:
        eq_rows = list(csv.DictReader(f))
    with rel_csv_path.open("r", encoding="utf-8", newline="") as f:
        rel_rows = list(csv.DictReader(f))
    with maint_csv_path.open("r", encoding="utf-8", newline="") as f:
        maint_rows = list(csv.DictReader(f))

    # Cross-check CSV vs JSON counts
    if len(eq_rows) != len(plant_data.get("equipment", [])):
        warnings.append(
            f"equipment.csv count ({len(eq_rows)}) differs from plant_data.json ({len(plant_data.get('equipment', []))})."
        )
    if len(rel_rows) != len(plant_data.get("relationships", [])):
        warnings.append(
            f"relationships.csv count ({len(rel_rows)}) differs from plant_data.json ({len(plant_data.get('relationships', []))})."
        )
    if len(maint_rows) != len(plant_data.get("maintenance_records", [])):
        warnings.append(
            f"maintenance.csv count ({len(maint_rows)}) differs from plant_data.json ({len(plant_data.get('maintenance_records', []))})."
        )

    equipment_ids: Set[str] = set()
    validated_equipment: List[Dict[str, Any]] = []
    for row in eq_rows:
        tag = (row.get("tag") or "").strip()
        name = (row.get("name") or "").strip()
        eq_type = (row.get("type") or "").strip()
        if not tag or not name or not eq_type:
            errors.append(f"Invalid equipment row missing tag/name/type: {row}")
            continue
        if tag in equipment_ids:
            warnings.append(f"Duplicate equipment tag in CSV: {tag}")
            continue
        equipment_ids.add(tag)
        specs: Dict[str, Any] = {}
        for key in KNOWN_SPEC_KEYS:
            val = _clean_number(row.get(key))
            if val is not None:
                specs[key] = val
        validated_equipment.append(
            {
                "id": tag,
                "name": name,
                "equipment_type": eq_type,
                "location": (row.get("area") or "").strip(),
                "status": (row.get("status") or "Operational").strip(),
                "description": f"{name} in {(row.get('area') or 'Plant').strip()}",
                "specifications": specs,
                "source_document": (row.get("source_document") or "").strip(),
            }
        )

    validated_relationships: List[Dict[str, Any]] = []
    for row in rel_rows:
        src = (row.get("source") or "").strip()
        dst = (row.get("target") or "").strip()
        rtype = (row.get("type") or "").strip()
        line_tag = (row.get("line_tag") or "").strip()
        if src not in equipment_ids or dst not in equipment_ids:
            errors.append(f"Relationship references unknown equipment: {row}")
            continue
        validated_relationships.append(
            {
                "source": src,
                "target": dst,
                "type": rtype or "CONNECTED_TO",
                "line_tag": line_tag,
                "evidence": f"{src} {rtype} {dst}" + (f" via line {line_tag}" if line_tag else ""),
                "source_document": "relationships.csv",
            }
        )

    validated_maintenance: List[Dict[str, Any]] = []
    for row in maint_rows:
        rec_id = (row.get("record_id") or "").strip()
        eq_tag = (row.get("equipment_tag") or "").strip()
        if not rec_id or eq_tag not in equipment_ids:
            errors.append(f"Invalid maintenance record: {row}")
            continue
        page_val = _clean_number(row.get("page"))
        validated_maintenance.append(
            {
                "record_id": rec_id,
                "equipment_id": eq_tag,
                "reported_date": (row.get("date") or "").strip(),
                "issue": (row.get("issue") or "").strip(),
                "severity": (row.get("severity") or "Low").strip(),
                "status": (row.get("status") or "Open").strip(),
                "recommended_action": (row.get("recommended_action") or "").strip(),
                "source_document": (row.get("source_document") or "").strip(),
                "page": int(page_val) if isinstance(page_val, int) else None,
            }
        )

    validated_documents: List[Dict[str, Any]] = []
    for doc_path in sorted(docs_dir.iterdir()):
        if not doc_path.is_file() or doc_path.name.startswith("."):
            continue
        text, doc_type = _extract_document_text(doc_path)
        mentioned = [eq_id for eq_id in sorted(equipment_ids) if eq_id in text]
        validated_documents.append(
            {
                "id": f"DOC-{doc_path.stem}",
                "filename": doc_path.name,
                "document_type": doc_type,
                "extracted_text": text,
                "source_path": str(doc_path.relative_to(sample_dir.parent)),
                "mentioned_equipment_ids": mentioned,
            }
        )

    return {
        "plant_id": plant_id,
        "plant_name": plant_name,
        "equipment": validated_equipment,
        "relationships": validated_relationships,
        "maintenance_records": validated_maintenance,
        "documents": validated_documents,
        "errors": errors,
        "warnings": warnings,
    }


def seed_database(
    db_path: Path | None = None,
    sample_dir: Path | None = None,
    workspace_id: str = "PLANT-01",
    include_evidence: bool = False,
) -> Dict[str, Any]:
    target_db = db_path or settings.db_file
    source_dir = sample_dir or settings.sample_data_path

    data = load_and_validate_sample_data(source_dir)
    if data["errors"]:
        raise ValueError(f"Dataset validation failed: {data['errors']}")

    statements: List[Tuple[str, Dict[str, Any]]] = [
        upsert_plant_statement(
            data["plant_id"],
            data["plant_name"],
            "Synthetic industrial water treatment and chemical dosing plant",
            workspace_id=workspace_id,
        )
    ]

    for eq in data["equipment"]:
        statements.extend(
            upsert_equipment_statements(
                plant_id=data["plant_id"],
                eq_id=eq["id"],
                name=eq["name"],
                equipment_type=eq["equipment_type"],
                description=eq["description"],
                status=eq["status"],
                location=eq["location"],
                specifications=eq["specifications"],
                source_document=eq["source_document"],
                workspace_id=workspace_id,
            )
        )

    for rel in data["relationships"]:
        statements.extend(
            upsert_relationship_statements(
                source_id=rel["source"],
                target_id=rel["target"],
                rel_type=rel["type"],
                line_tag=rel["line_tag"],
                evidence=rel["evidence"],
                source_document=rel["source_document"],
                confidence="verified",
                verified=True,
                plant_id=data["plant_id"],
                workspace_id=workspace_id,
            )
        )

    for mr in data["maintenance_records"]:
        statements.extend(
            upsert_maintenance_statements(
                record_id=mr["record_id"],
                equipment_id=mr["equipment_id"],
                issue=mr["issue"],
                severity=mr["severity"],
                status=mr["status"],
                reported_date=mr["reported_date"],
                recommended_action=mr["recommended_action"],
                source_document=mr["source_document"],
                page=mr["page"],
                workspace_id=workspace_id,
            )
        )

    doc_map = {doc["filename"]: doc for doc in data["documents"]}
    for doc in data["documents"]:
        doc["checksum"] = hashlib.sha256((doc.get("extracted_text") or "").encode("utf-8")).hexdigest()
        statements.extend(
            upsert_document_statements(
                doc_id=doc["id"],
                filename=doc["filename"],
                document_type=doc["document_type"],
                extracted_text=doc["extracted_text"],
                source_path=doc["source_path"],
                mentioned_equipment_ids=doc["mentioned_equipment_ids"],
                workspace_id=workspace_id,
                processing_status="ingested",
                document_checksum=doc["checksum"],
            )
        )

    if include_evidence:
        for eq in data["equipment"]:
            doc_obj = doc_map.get(eq["source_document"], {})
            statements.extend(
                upsert_evidence_statements(
                    workspace_id=workspace_id,
                    target_type="node",
                    target_id=eq["id"],
                    target_label=f"{eq['id']} ({eq['name']})",
                    source_document_id=doc_obj.get("id", ""),
                    source_document=eq["source_document"],
                    document_version=1,
                    page_number=1,
                    extracted_text=eq["description"],
                    extraction_method="synthetic_seed",
                    confidence_label="verified",
                    verification_status="verified",
                    reviewer_id="seed_validator",
                    document_checksum=doc_obj.get("checksum", ""),
                )
            )
        for rel in data["relationships"]:
            doc_obj = doc_map.get(rel["source_document"], {})
            edge_key = f"{rel['source']}->{rel['type']}->{rel['target']}->{rel['line_tag'] or ''}"
            statements.extend(
                upsert_evidence_statements(
                    workspace_id=workspace_id,
                    target_type="relationship",
                    target_id=edge_key,
                    target_label=f"{rel['source']} -> {rel['type']} -> {rel['target']}",
                    source_document_id=doc_obj.get("id", ""),
                    source_document=rel["source_document"],
                    document_version=1,
                    page_number=1,
                    extracted_text=rel["evidence"],
                    extraction_method="synthetic_seed",
                    confidence_label="verified",
                    verification_status="verified",
                    reviewer_id="seed_validator",
                    document_checksum=doc_obj.get("checksum", ""),
                )
            )

    client = RelateClient(target_db)
    tx_result = client.execute_write_batch(statements)
    health = client.health_check()

    return {
        "database": str(target_db),
        "bookmark": tx_result["bookmark"],
        "stats": tx_result["stats"],
        "validation_errors": data["errors"],
        "validation_warnings": data["warnings"],
        "source_counts": {
            "equipment": len(data["equipment"]),
            "relationships": len(data["relationships"]),
            "maintenance_records": len(data["maintenance_records"]),
            "documents": len(data["documents"]),
        },
        "graph_totals": {
            "nodes": health["node_count"],
            "relationships": health["relationship_count"],
        },
    }


def main() -> None:
    result = seed_database()
    print("=== PlantGraph AI — Relate Database Seed Report ===")
    print(f"Database path      : {result['database']}")
    print(f"Commit bookmark    : {result['bookmark']}")
    print(f"Validation errors  : {len(result['validation_errors'])}")
    print(f"Validation warnings: {len(result['validation_warnings'])}")
    for warn in result["validation_warnings"]:
        print(f"  [WARN] {warn}")
    print("Source record counts:")
    for k, v in result["source_counts"].items():
        print(f"  - {k}: {v}")
    print("Transaction mutation stats:")
    for k, v in result["stats"].items():
        print(f"  - {k}: {v}")
    print(
        f"Persisted Relate totals: {result['graph_totals']['nodes']} nodes, "
        f"{result['graph_totals']['relationships']} relationships"
    )


if __name__ == "__main__":
    main()
