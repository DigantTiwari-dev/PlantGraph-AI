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


def test_phase1_auth_register_login_logout_and_protected_routes(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "auth_plantgraph.rl"
    from app.database.relate_client import relate_client as singleton_client

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))

    with TestClient(app) as client:
        # Unauthenticated protected calls must fail with 401
        assert client.get("/api/dashboard/stats").status_code == 401
        assert client.get("/api/equipment").status_code == 401
        assert client.post("/api/agent/query", json={"question": "List pumps"}).status_code == 401

        # Register first user
        reg = client.post(
            "/api/auth/register",
            json={
                "email": "alice@plant.io",
                "password": "secure-password-123",
                "full_name": "Alice Engineer",
                "workspace_name": "Alpha Plant",
            },
        )
        assert reg.status_code == 201
        reg_data = reg.json()
        assert reg_data["access_token"]
        ws1 = reg_data["user"]["workspace_id"]
        assert ws1.startswith("WS-")

        # Duplicate registration rejected
        dup = client.post(
            "/api/auth/register",
            json={
                "email": "ALICE@plant.io",
                "password": "secure-password-123",
                "full_name": "Alice Duplicate",
            },
        )
        assert dup.status_code == 409

        # Register second user gets separate workspace
        reg2 = client.post(
            "/api/auth/register",
            json={
                "email": "bob@plant.io",
                "password": "bob-password-123",
                "full_name": "Bob Operator",
            },
        )
        assert reg2.status_code == 201
        assert reg2.json()["user"]["workspace_id"] != ws1

        # Invalid password rejected
        bad_login = client.post(
            "/api/auth/login",
            json={"email": "alice@plant.io", "password": "wrong-password"},
        )
        assert bad_login.status_code == 401

        # Valid login returns token
        login = client.post(
            "/api/auth/login",
            json={"email": "alice@plant.io", "password": "secure-password-123"},
        )
        assert login.status_code == 200
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["email"] == "alice@plant.io"
        assert me.json()["workspace_id"] == ws1

        # Logout revokes JWT
        out = client.post("/api/auth/logout", headers=headers)
        assert out.status_code == 200
        assert client.get("/api/auth/me", headers=headers).status_code == 401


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

        reg = client.post(
            "/api/auth/register",
            json={
                "email": "tester@plant.io",
                "password": "password123",
                "full_name": "Test Engineer",
            },
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # New workspace starts isolated & empty, and can load optional demo dataset
        empty_stats = client.get("/api/dashboard/stats", headers=headers)
        assert empty_stats.status_code == 200
        assert empty_stats.json()["total_equipment"] == 0

        seed_resp = client.post("/api/workspace/seed-demo", headers=headers)
        assert seed_resp.status_code == 200

        stats = client.get("/api/dashboard/stats", headers=headers)
        assert stats.status_code == 200
        assert stats.json()["total_equipment"] == 7
        assert stats.json()["active_maintenance_issues"] == 2

        eq = client.get("/api/equipment", headers=headers)
        assert eq.status_code == 200
        assert len(eq.json()) == 7

        graph = client.get("/api/graph", headers=headers)
        assert graph.status_code == 200
        assert len(graph.json()["nodes"]) >= 7

        maint = client.get("/api/maintenance", headers=headers)
        assert maint.status_code == 200
        assert len(maint.json()) == 3

        docs = client.get("/api/documents", headers=headers)
        assert docs.status_code == 200
        assert isinstance(docs.json(), list)

        agent = client.post(
            "/api/agent/query",
            headers=headers,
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
            q_resp = client.post("/api/agent/query", headers=headers, json={"question": q})
            assert q_resp.status_code == 200
            assert "P-101" in q_resp.json()["answer"]

        # Test document ingestion preview + confirm persistence via API
        sample_note = b"Equipment:\nP-305 - Auxiliary Pump\nConnections:\nT-101 feeds P-305 through line L-305.\n"
        prev = client.post(
            "/api/ingestion/preview",
            headers=headers,
            files={"file": ("aux_pump.txt", sample_note, "text/plain")},
        )
        assert prev.status_code == 200
        prev_json = prev.json()
        assert any(e["id"] == "P-305" for e in prev_json["entities"])

        conf = client.post(
            "/api/ingestion/confirm",
            headers=headers,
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

        eq_after = client.get("/api/equipment/P-305", headers=headers)
        assert eq_after.status_code == 200
        assert eq_after.json()["equipment"]["id"] == "P-305"


def test_phase2_document_management_multifile_excel_and_isolation(tmp_path: Path, monkeypatch):
    import io
    from openpyxl import Workbook
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "docs_plantgraph.rl"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "ws_uploads"))

    wb = Workbook()
    ws = wb.active
    ws.title = "Equipment"
    ws.append(["tag", "name", "type", "area", "status"])
    ws.append(["P-401", "Dosing Booster Pump", "Pump", "Chemical Dosing", "Operational"])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_bytes = xlsx_buf.getvalue()

    with TestClient(app) as client:
        u1 = client.post(
            "/api/auth/register",
            json={"email": "u1@plant.io", "password": "password123", "full_name": "User One"},
        ).json()
        u2 = client.post(
            "/api/auth/register",
            json={"email": "u2@plant.io", "password": "password123", "full_name": "User Two"},
        ).json()
        h1 = {"Authorization": f"Bearer {u1['access_token']}"}
        h2 = {"Authorization": f"Bearer {u2['access_token']}"}

        # Multi-file upload (.txt + .xlsx)
        up = client.post(
            "/api/documents/upload",
            headers=h1,
            files=[
                ("files", ("note.txt", b"Equipment:\nT-401 - Buffer Tank\nT-401 feeds P-401.\n", "text/plain")),
                ("files", ("equip.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
            ],
        )
        assert up.status_code == 200
        up_data = up.json()
        assert len(up_data["documents"]) == 2
        doc_ids = [d["document_id"] for d in up_data["documents"]]
        assert any(e["id"] == "P-401" for d in up_data["documents"] for e in d["entities"])

        # User 1 sees 2 documents in pending_review; User 2 sees 0
        list1 = client.get("/api/documents", headers=h1).json()
        list2 = client.get("/api/documents", headers=h2).json()
        assert len(list1) == 2
        assert all(d["processing_status"] == "pending_review" for d in list1)
        assert len(list2) == 0

        # User 2 cannot fetch or delete User 1's document
        assert client.get(f"/api/documents/{doc_ids[0]}", headers=h2).status_code == 404
        assert client.delete(f"/api/documents/{doc_ids[0]}", headers=h2).status_code == 404

        # User 1 can fetch draft & delete own document
        detail = client.get(f"/api/documents/{doc_ids[0]}", headers=h1)
        assert detail.status_code == 200
        assert detail.json()["draft_preview"] is not None

        stored_file = Path(up_data["documents"][0]["source_path"])
        assert stored_file.exists()

        dele = client.delete(f"/api/documents/{doc_ids[0]}", headers=h1)
        assert dele.status_code == 200
        assert not stored_file.exists()
        assert len(client.get("/api/documents", headers=h1).json()) == 1


def test_phase3_extraction_safety_page_evidence_and_confidence(tmp_path: Path):
    report_bytes = (
        "DOCUMENT: SAFETY-MAINT-01\n"
        "Page 1\n"
        "P-501 - High Pressure Feed Pump\n"
        "Safety: Lockout and isolation required before servicing P-501; wear chemical PPE.\n"
        "Page 2\n"
        "Equipment: P-501 | Date: 2026-12-01\n"
        "Finding: Minor pressure relief valve chatter observed.\n"
        "Severity: High | Status: Open\n"
        "Warning: Do not exceed maximum operating pressure of 14 bar on P-501.\n"
    ).encode("utf-8")

    preview = extract_document_preview(
        filename="safety_report.txt",
        file_bytes=report_bytes,
        upload_dir=tmp_path / "uploads",
        workspace_id="WS-TEST",
    )

    p501 = next(e for e in preview.entities if e.id == "P-501")
    assert p501.name == "High Pressure Feed Pump"
    assert p501.equipment_type == "Pump"
    assert p501.source_document == "safety_report.txt"
    assert p501.page == 1
    assert "P-501" in p501.evidence

    assert len(preview.maintenance_records) == 1
    mr = preview.maintenance_records[0]
    assert mr.equipment_id == "P-501"
    assert mr.page == 2
    assert mr.source_document == "safety_report.txt"
    assert mr.recommended_action == ""  # Not invented when absent
    assert "Minor pressure relief valve chatter" in mr.evidence

    assert len(preview.safety_notes) >= 2
    s1 = preview.safety_notes[0]
    assert s1.equipment_id == "P-501"
    assert s1.page == 1
    assert s1.source_document == "safety_report.txt"
    assert s1.confidence == "verified"
    assert "Lockout" in s1.evidence


def test_phase4_extraction_review_approve_reject_and_uncertain_confirm(tmp_path: Path, monkeypatch):
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "review_plantgraph.rl"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "review_uploads"))

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "reviewer@plant.io", "password": "password123", "full_name": "Reviewer"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Upload a P&ID PDF (creates uncertain relationships by default) + reject doc flow
        pdf_bytes = (PROJECT_ROOT / "sample_data" / "documents" / "synthetic_pid_drawing.pdf").read_bytes()
        up = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[
                ("files", ("synthetic_pid_drawing.pdf", pdf_bytes, "application/pdf")),
                ("files", ("junk.txt", b"P-999 - Bad Extraction\n", "text/plain")),
            ],
        )
        assert up.status_code == 200
        docs = up.json()["documents"]
        pid_doc = next(d for d in docs if d["filename"] == "synthetic_pid_drawing.pdf")
        junk_doc = next(d for d in docs if d["filename"] == "junk.txt")

        # Reject junk document
        rej = client.post(f"/api/documents/{junk_doc['document_id']}/reject", headers=headers)
        assert rej.status_code == 200
        junk_detail = client.get(f"/api/documents/{junk_doc['document_id']}", headers=headers).json()
        assert junk_detail["processing_status"] == "rejected"

        # Edit entity name, reject V-101, confirm first uncertain relationship, leave second unconfirmed
        entities = pid_doc["entities"]
        for ent in entities:
            if ent["id"] == "P-101":
                ent["name"] = "Edited Transfer Pump A"
                ent["approval_status"] = "approved"
            elif ent["id"] == "V-101":
                ent["approval_status"] = "rejected"
                ent["include"] = False
            else:
                ent["approval_status"] = "approved"
                ent["include"] = True

        rels = pid_doc["relationships"]
        assert len(rels) >= 2
        rels[0]["type"] = "FEEDS"
        rels[0]["approval_status"] = "approved"
        rels[0]["verified"] = True
        rels[0]["include"] = True
        # Leave rels[1] unconfirmed (uncertain)

        conf = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": pid_doc["document_id"],
                "filename": pid_doc["filename"],
                "document_type": pid_doc["document_type"],
                "source_path": pid_doc["source_path"],
                "extracted_text": pid_doc["extracted_text"],
                "entities": entities,
                "relationships": rels,
                "maintenance_records": pid_doc["maintenance_records"],
                "safety_notes": pid_doc["safety_notes"],
            },
        )
        assert conf.status_code == 200
        conf_data = conf.json()
        assert conf_data["ingested_relationships"] == 1
        assert client.get("/api/equipment/V-101", headers=headers).status_code == 404
        p101 = client.get("/api/equipment/P-101", headers=headers).json()
        assert p101["equipment"]["name"] == "Edited Transfer Pump A"


def test_phase5_relate_workspace_isolation_and_safety_persistence(tmp_path: Path, monkeypatch):
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "ws_iso_plantgraph.rl"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "ws_iso_uploads"))

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "alice2@plant.io", "password": "password123", "full_name": "Alice"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "bob2@plant.io", "password": "password123", "full_name": "Bob"},
        ).json()
        h_alice = {"Authorization": f"Bearer {alice['access_token']}"}
        h_bob = {"Authorization": f"Bearer {bob['access_token']}"}

        # Alice uploads a pump + safety note
        up_a = client.post(
            "/api/documents/upload",
            headers=h_alice,
            files=[(
                "files",
                (
                    "alice_pump.txt",
                    b"P-101 - Alice Booster Pump\nSafety: Lockout required on P-101 before maintenance.\n",
                    "text/plain",
                ),
            )],
        ).json()["documents"][0]
        conf_a = client.post(
            "/api/ingestion/confirm",
            headers=h_alice,
            json={
                "document_id": up_a["document_id"],
                "filename": up_a["filename"],
                "document_type": up_a["document_type"],
                "source_path": up_a["source_path"],
                "extracted_text": up_a["extracted_text"],
                "entities": up_a["entities"],
                "relationships": up_a["relationships"],
                "maintenance_records": up_a["maintenance_records"],
                "safety_notes": up_a["safety_notes"],
            },
        )
        assert conf_a.status_code == 200
        assert conf_a.json()["ingested_safety_notes"] >= 1

        # Bob uploads a completely different P-101 in his workspace
        up_b = client.post(
            "/api/documents/upload",
            headers=h_bob,
            files=[("files", ("bob_pump.txt", b"P-101 - Bob Slurry Pump\n", "text/plain"))],
        ).json()["documents"][0]
        client.post(
            "/api/ingestion/confirm",
            headers=h_bob,
            json={
                "document_id": up_b["document_id"],
                "filename": up_b["filename"],
                "document_type": up_b["document_type"],
                "source_path": up_b["source_path"],
                "extracted_text": up_b["extracted_text"],
                "entities": up_b["entities"],
                "relationships": up_b["relationships"],
                "maintenance_records": up_b["maintenance_records"],
                "safety_notes": up_b["safety_notes"],
            },
        )

        # Verify workspace isolation across graph, equipment, and safety endpoints
        alice_eq = client.get("/api/equipment/P-101", headers=h_alice).json()
        bob_eq = client.get("/api/equipment/P-101", headers=h_bob).json()
        assert alice_eq["equipment"]["name"] == "Alice Booster Pump"
        assert bob_eq["equipment"]["name"] == "Bob Slurry Pump"
        assert len(alice_eq["safety_notes"]) >= 1
        assert len(bob_eq["safety_notes"]) == 0

        alice_graph = client.get("/api/graph", headers=h_alice).json()
        bob_graph = client.get("/api/graph", headers=h_bob).json()
        assert any(n["node_category"] == "SafetyNote" for n in alice_graph["nodes"])
        assert not any(n["node_category"] == "SafetyNote" for n in bob_graph["nodes"])
        assert len(client.get("/api/safety", headers=h_alice).json()) >= 1
        assert len(client.get("/api/safety", headers=h_bob).json()) == 0


def test_phase6_agent_workspace_isolation_and_safety_qa(tmp_path: Path, monkeypatch):
    from app.agent.tools import relate_graph_query
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "agent_ws_plantgraph.rl"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "agent_ws_uploads"))

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "agent_a@plant.io", "password": "password123", "full_name": "Agent A"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "agent_b@plant.io", "password": "password123", "full_name": "Agent B"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        # Seed demo only for User A
        assert client.post("/api/workspace/seed-demo", headers=h_a).status_code == 200

        # User A's agent finds T-101 & P-101
        res_a = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."},
        ).json()
        assert "P-101" in res_a["answer"]
        assert len(res_a["graph_context"]["nodes"]) > 0

        # User B's agent has an empty workspace and MUST NOT see User A's T-101 or P-101
        res_b = client.post(
            "/api/agent/query",
            headers=h_b,
            json={"question": "Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues."},
        ).json()
        assert "could not find" in res_b["answer"].lower()
        assert res_b["graph_context"]["nodes"] == []

        # Direct relate_graph_query guard blocks User/Workspace labels and unscoped Cypher
        blocked_user = relate_graph_query(
            "MATCH (u:User) RETURN u.email",
            {},
            RelateClient(db_path),
            workspace_id=bob["user"]["workspace_id"],
        )
        assert "error" in blocked_user
        assert blocked_user["results"] == []

        blocked_unscoped = relate_graph_query(
            "MATCH (e:Equipment) RETURN e.id",
            {},
            RelateClient(db_path),
            workspace_id=bob["user"]["workspace_id"],
        )
        assert "error" in blocked_unscoped
        assert blocked_unscoped["results"] == []


def test_phase7_complete_end_to_end_user_workflow(tmp_path: Path, monkeypatch):
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e2e_plantgraph.rl"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "e2e_uploads"))

    pid_text = (
        "DOCUMENT: E2E-PID-01\n"
        "Equipment:\n"
        "T-701 - Raw Brine Tank\n"
        "P-701 - Brine Feed Pump\n"
        "P-702 - Standby Brine Pump\n"
        "F-701 - Cartridge Filter\n"
        "Connections:\n"
        "T-701 feeds P-701 through line L-701.\n"
        "T-701 feeds P-702 through line L-702.\n"
        "P-701 discharges to F-701 through line L-703.\n"
    ).encode("utf-8")

    maint_report = (
        "DOCUMENT: E2E-MR-2026\n"
        "Page 1\n"
        "Safety: Lockout and tagout required before servicing P-701; maximum pressure 12 bar.\n"
        "Page 2\n"
        "Equipment: P-701 | Date: 2026-12-05\n"
        "Finding: Mechanical seal weeping observed at coupling.\n"
        "Severity: High | Status: Open\n"
        "Recommended action: Isolate P-701 and replace mechanical seal.\n"
        "Page 3\n"
        "Equipment: P-702 | Date: 2026-12-06\n"
        "Finding: Routine standby test normal.\n"
        "Severity: Low | Status: Closed\n"
        "Recommended action: Continue normal rotation.\n"
    ).encode("utf-8")

    with TestClient(app) as client:
        # 1. Register new user
        reg = client.post(
            "/api/auth/register",
            json={
                "email": "e2e@plant.io",
                "password": "strong-password-99",
                "full_name": "E2E Engineer",
                "workspace_name": "Brine Unit 7",
            },
        )
        assert reg.status_code == 201

        # 2. Log in
        login = client.post(
            "/api/auth/login",
            json={"email": "e2e@plant.io", "password": "strong-password-99"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # 3 & 4. Upload P&ID and maintenance report & extract
        upload = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[
                ("files", ("e2e_pid.txt", pid_text, "text/plain")),
                ("files", ("e2e_maint.txt", maint_report, "text/plain")),
            ],
        )
        assert upload.status_code == 200
        uploaded_docs = upload.json()["documents"]
        assert len(uploaded_docs) == 2

        pid_doc = next(d for d in uploaded_docs if d["filename"] == "e2e_pid.txt")
        mr_doc = next(d for d in uploaded_docs if d["filename"] == "e2e_maint.txt")
        assert len(mr_doc["maintenance_records"]) == 2
        assert len(mr_doc["safety_notes"]) >= 1

        # 5 & 6. Review, edit, approve & commit to Relate
        for ent in pid_doc["entities"]:
            if ent["id"] == "P-701":
                ent["name"] = "Primary Brine Feed Pump"
            ent["approval_status"] = "approved"
            ent["include"] = True
        for rel in pid_doc["relationships"]:
            rel["approval_status"] = "approved"
            rel["verified"] = True
            rel["include"] = True

        conf_pid = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": pid_doc["document_id"],
                "filename": pid_doc["filename"],
                "document_type": pid_doc["document_type"],
                "source_path": pid_doc["source_path"],
                "extracted_text": pid_doc["extracted_text"],
                "entities": pid_doc["entities"],
                "relationships": pid_doc["relationships"],
                "maintenance_records": [],
                "safety_notes": [],
            },
        )
        assert conf_pid.status_code == 200
        assert conf_pid.json()["ingested_entities"] == 4
        assert conf_pid.json()["ingested_relationships"] == 3

        for mr in mr_doc["maintenance_records"]:
            mr["approval_status"] = "approved"
            mr["include"] = True
        for sn in mr_doc["safety_notes"]:
            sn["approval_status"] = "approved"
            sn["include"] = True

        conf_mr = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": mr_doc["document_id"],
                "filename": mr_doc["filename"],
                "document_type": mr_doc["document_type"],
                "source_path": mr_doc["source_path"],
                "extracted_text": mr_doc["extracted_text"],
                "entities": [],
                "relationships": [],
                "maintenance_records": mr_doc["maintenance_records"],
                "safety_notes": mr_doc["safety_notes"],
            },
        )
        assert conf_mr.status_code == 200
        assert conf_mr.json()["ingested_maintenance_records"] == 2
        assert conf_mr.json()["ingested_safety_notes"] >= 1

        # 7. View dynamically generated graph from persistent Relate DB
        graph = client.get("/api/graph", headers=headers).json()
        node_ids = {n["id"] for n in graph["nodes"]}
        assert {"T-701", "P-701", "P-702", "F-701"}.issubset(node_ids)
        assert any(n["node_category"] == "SafetyNote" for n in graph["nodes"])

        # 8 & 9. Ask AI agent & verify answers against source documents
        q_pumps = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Find all pumps connected to Tank T-701 and identify which pumps have maintenance issues."},
        ).json()
        assert "P-701" in q_pumps["answer"]
        assert "Primary Brine Feed Pump" in q_pumps["answer"]
        assert "Mechanical seal weeping" in q_pumps["answer"]
        assert "e2e_maint.txt" in q_pumps["answer"]
        assert "P-702" in q_pumps["answer"]
        assert "Closed" in q_pumps["answer"]

        q_safety = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "What safety requirements apply to P-701?"},
        ).json()
        assert "Lockout" in q_safety["answer"]
        assert "e2e_maint.txt" in q_safety["answer"]
        assert any(ev["source_document"] == "e2e_maint.txt" and ev["page"] == 1 for ev in q_safety["evidence"])

