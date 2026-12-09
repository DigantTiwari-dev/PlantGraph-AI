from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent.graph_agent import run_agent_query
from app.config import settings
from app.database.relate_client import ReadOnlyViolationError, RelateClient
from app.ingestion.extractor import extract_document_preview
from app.main import app
from scripts.seed_dataset import seed_database


@pytest.fixture()
def seeded_test_db(tmp_path: Path) -> RelateClient:
    db_path = tmp_path / "test_plantgraph.rl"
    seed_database(db_path=db_path, sample_dir=PROJECT_ROOT / "sample_data")
    return RelateClient(db_path)


def test_seed_idempotency_and_persistence(tmp_path: Path):
    db_path = tmp_path / "persist.rl"
    first = seed_database(db_path=db_path, sample_dir=PROJECT_ROOT / "sample_data")
    second = seed_database(db_path=db_path, sample_dir=PROJECT_ROOT / "sample_data")

    assert first["validation_errors"] == []
    assert second["stats"]["nodes_created"] == 0
    assert second["stats"]["relationships_created"] == 0
    assert first["graph_totals"] == second["graph_totals"]

    reopened = RelateClient(db_path)
    health = reopened.health_check()
    assert health["node_count"] == first["graph_totals"]["nodes"]
    assert health["relationship_count"] == first["graph_totals"]["relationships"]


def test_readonly_cypher_enforcement(seeded_test_db: RelateClient):
    with pytest.raises(ReadOnlyViolationError):
        seeded_test_db.execute_read("CREATE (:FakeNode {id: 'X-999'})")

    with pytest.raises(ReadOnlyViolationError):
        seeded_test_db.execute_read("MATCH (n:Equipment {id: 'P-101'}) SET n.status = 'Broken'")

    rows = seeded_test_db.execute_read("MATCH (n:Equipment) RETURN n.id AS id ORDER BY id")
    assert len(rows) == 7


def test_agent_main_demo_scenario(seeded_test_db: RelateClient):
    res = run_agent_query(
        "Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.",
        client=seeded_test_db,
    )
    assert "P-101" in res.answer
    assert "P-102" in res.answer
    assert "High" in res.answer
    assert "Elevated vibration" in res.answer
    assert "Closed" in res.answer
    assert "P-201" in res.answer
    assert "not connected to T-101" in res.answer
    assert "T-101" in res.highlighted_node_ids
    assert "P-101" in res.highlighted_node_ids
    assert "P-102" in res.highlighted_node_ids
    assert len(res.cypher_queries) >= 2


def test_agent_path_and_document_queries(seeded_test_db: RelateClient):
    path_res = run_agent_query("Show the path between Tank T-101 and Filter F-101.", client=seeded_test_db)
    assert "T-101" in path_res.highlighted_node_ids
    assert "F-101" in path_res.highlighted_node_ids

    doc_res = run_agent_query("Which documents mention Pump P-101?", client=seeded_test_db)
    assert "pump_datasheet_P101.txt" in doc_res.answer
    assert "maintenance_report_nov2026.txt" in doc_res.answer

    missing_res = run_agent_query("What is the status of Pump P-999?", client=seeded_test_db)
    assert "not found" in missing_res.answer.lower()


def test_pdf_and_text_ingestion_preview(tmp_path: Path):
    pdf_path = PROJECT_ROOT / "sample_data" / "documents" / "synthetic_pid_drawing.pdf"
    preview = extract_document_preview(
        filename=pdf_path.name,
        file_bytes=pdf_path.read_bytes(),
        upload_dir=tmp_path / "uploads",
    )
    assert preview.filename == "synthetic_pid_drawing.pdf"
    assert any(e.id == "T-101" for e in preview.entities)
    assert any(e.id == "P-101" for e in preview.entities)
    assert any(r.confidence == "uncertain" for r in preview.relationships)
    assert len(preview.warnings) >= 1

    txt_sample = (
        "Equipment:\n"
        "P-301 - Booster Pump C\n"
        "Connections:\n"
        "T-101 feeds P-301 through line L-301.\n"
    ).encode("utf-8")
    txt_preview = extract_document_preview(
        filename="booster_note.txt",
        file_bytes=txt_sample,
        upload_dir=tmp_path / "uploads",
    )
    assert any(e.id == "P-301" for e in txt_preview.entities)
    assert any(
        r.source == "T-101" and r.target == "P-301" and r.type == "FEEDS" and r.verified
        for r in txt_preview.relationships
    )


def test_fastapi_endpoints_against_seeded_db(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "api_plantgraph.rl"
    seed_database(db_path=db_path, sample_dir=PROJECT_ROOT / "sample_data")

    from app.database.relate_client import relate_client as singleton_client

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "api_uploads"))

    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["node_count"] == 23

        stats = client.get("/api/dashboard/stats")
        assert stats.status_code == 200
        assert stats.json()["total_equipment"] == 7
        assert stats.json()["active_maintenance_issues"] == 2

        eq = client.get("/api/equipment")
        assert eq.status_code == 200
        assert len(eq.json()) == 7

        graph = client.get("/api/graph")
        assert graph.status_code == 200
        assert len(graph.json()["nodes"]) >= 7

        maint = client.get("/api/maintenance")
        assert maint.status_code == 200
        assert len(maint.json()) == 3

        docs = client.get("/api/documents")
        assert docs.status_code == 200
        assert len(docs.json()) == 6

        agent = client.post(
            "/api/agent/query",
            json={"question": "Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."},
        )
        assert agent.status_code == 200
        assert "P-101" in agent.json()["answer"]

        # Verify remaining example questions
        for q in (
            "Which pumps are connected to Tank T-101?",
            "Which connected pumps have active maintenance issues?",
            "Find equipment associated with open high-severity maintenance records.",
        ):
            q_resp = client.post("/api/agent/query", json={"question": q})
            assert q_resp.status_code == 200
            assert "P-101" in q_resp.json()["answer"]

        # Test document ingestion preview + confirm persistence via API
        sample_note = b"Equipment:\nP-305 - Auxiliary Pump\nConnections:\nT-101 feeds P-305 through line L-305.\n"
        prev = client.post(
            "/api/ingestion/preview",
            files={"file": ("aux_pump.txt", sample_note, "text/plain")},
        )
        assert prev.status_code == 200
        prev_json = prev.json()
        assert any(e["id"] == "P-305" for e in prev_json["entities"])

        conf = client.post(
            "/api/ingestion/confirm",
            json={
                "document_id": prev_json["document_id"],
                "filename": prev_json["filename"],
                "document_type": prev_json["document_type"],
                "source_path": prev_json["source_path"],
                "extracted_text": prev_json["extracted_text"],
                "entities": prev_json["entities"],
                "relationships": prev_json["relationships"],
                "maintenance_records": prev_json["maintenance_records"],
            },
        )
        assert conf.status_code == 200
        assert conf.json()["ingested_entities"] >= 1
        assert conf.json()["ingested_relationships"] >= 1

        eq_after = client.get("/api/equipment/P-305")
        assert eq_after.status_code == 200
        assert eq_after.json()["equipment"]["id"] == "P-305"

