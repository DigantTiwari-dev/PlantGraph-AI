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


def test_edit1_relate_storage_modes_and_hardened_cypher(tmp_path: Path):
    from app.agent.tools import relate_graph_query

    # 1. Directory storage mode persists across reconnects
    dir_store = tmp_path / "relate_dir_store"
    seed_dir = seed_database(db_path=dir_store, sample_dir=PROJECT_ROOT / "sample_data")
    assert seed_dir["graph_totals"]["nodes"] == 23

    dir_client = RelateClient(dir_store, storage_mode="directory")
    startup = dir_client.validate_storage_on_startup()
    assert startup["status"] == "connected"
    assert startup["storage_mode"] == "directory"
    assert startup["node_count"] == 23

    # 2. Memory storage mode works for isolated ephemeral tests
    mem_client = RelateClient(":memory:")
    mem_client.execute_write_batch([("CREATE (:Equipment:Pump {id: 'P-MEM', workspace_id: 'WS-M'})", {})])
    assert len(mem_client.execute_read("MATCH (e:Equipment) RETURN e.id AS id")) == 1
    mem_client.close_memory()

    # 3. Hardened Cypher injection checks block comments / OR true / non-bound workspace_id
    inj = relate_graph_query(
        "MATCH (e:Equipment) WHERE e.workspace_id = $workspace_id OR true RETURN e",
        {},
        dir_client,
        workspace_id="PLANT-01",
    )
    assert "error" in inj and inj["results"] == []

    cmt = relate_graph_query(
        "MATCH (e:Equipment {workspace_id: $workspace_id}) RETURN e // comment",
        {},
        dir_client,
        workspace_id="PLANT-01",
    )
    assert "error" in cmt and cmt["results"] == []


def test_edit1_persistent_langgraph_checkpointing_and_thread_isolation(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import PersistentSQLiteSaver, _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "cp_plantgraph.rl"
    cp_path = tmp_path / "checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "cp_alice@plant.io", "password": "password123", "full_name": "CP Alice"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "cp_bob@plant.io", "password": "password123", "full_name": "CP Bob"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        assert client.post("/api/workspace/seed-demo", headers=h_a).status_code == 200

        # Turn 1
        t1 = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Tell me about Pump P-101.", "thread_id": "session-alpha"},
        )
        assert t1.status_code == 200
        assert t1.json()["thread_id"] == "session-alpha"
        assert t1.json()["conversation_turns"] == 1

        # Simulate backend restart by clearing in-memory checkpointer cache & re-opening SQLite DB
        _checkpointer_cache.clear()
        fresh_saver = PersistentSQLiteSaver(cp_path)
        restored = fresh_saver.get_user_thread_messages(
            workspace_id=alice["user"]["workspace_id"],
            user_id=alice["user"]["id"],
            thread_id="session-alpha",
        )
        assert restored is not None and len(restored) == 2

        # Turn 2 uses pronoun "it" resolved from restored checkpoint!
        t2 = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Which documents mention it?", "thread_id": "session-alpha"},
        )
        assert t2.status_code == 200
        assert t2.json()["conversation_turns"] == 2
        assert "pump_datasheet_P101.txt" in t2.json()["answer"]

        # Thread listing & cross-user isolation
        assert len(client.get("/api/agent/threads", headers=h_a).json()) == 1
        assert len(client.get("/api/agent/threads", headers=h_b).json()) == 0
        assert client.get("/api/agent/threads/session-alpha", headers=h_b).status_code == 404
        assert client.delete("/api/agent/threads/session-alpha", headers=h_b).status_code == 404

        # User A deletes own thread cleanly
        assert client.delete("/api/agent/threads/session-alpha", headers=h_a).status_code == 200
        assert client.get("/api/agent/threads/session-alpha", headers=h_a).status_code == 404


def test_edit3_classifier_modular_extractors_pid_bbox_and_entity_resolution(tmp_path: Path):
    from app.schemas.models import EquipmentSummary

    # 1. P&ID PDF yields bounding boxes & vector line-traced uncertain links
    pdf_bytes = (PROJECT_ROOT / "sample_data" / "documents" / "synthetic_pid_drawing.pdf").read_bytes()
    pid_prev = extract_document_preview(
        filename="synthetic_pid_drawing.pdf",
        file_bytes=pdf_bytes,
        upload_dir=tmp_path / "u",
        workspace_id="WS-4",
    )
    assert pid_prev.classification is not None
    assert pid_prev.classification.document_type == "pid"
    assert any(e.bbox is not None for e in pid_prev.entities)
    assert any(r.confidence == "uncertain" and not r.verified for r in pid_prev.relationships)

    # 2. HAZOP document classification & extraction
    hazop_bytes = (
        "HAZOP STUDY REPORT — WATER TREATMENT\n"
        "Process Node: Node 1 - Raw Water Transfer (P-101)\n"
        "Deviation: High Flow / High Pressure\n"
        "Hazard: Pump discharge overpressure\n"
        "Cause: Closed discharge valve V-101\n"
        "Consequence: Pipe rupture or seal failure\n"
        "Safeguard: Pressure safety valve PSV-101 and high pressure interlock PT-101\n"
        "Recommendation: Verify PSV-101 setpoint annually.\n"
    ).encode("utf-8")
    haz_prev = extract_document_preview(
        filename="unit1_study.txt",  # deliberately generic filename to test content classification
        file_bytes=hazop_bytes,
        upload_dir=tmp_path / "u",
        workspace_id="WS-4",
    )
    assert haz_prev.classification.document_type == "hazop"
    assert len(haz_prev.hazop_items) == 1
    assert haz_prev.hazop_items[0].equipment_id == "P-101"
    assert "PSV-101" in haz_prev.hazop_items[0].safeguard

    # 3. SOP extraction
    sop_bytes = (
        "STANDARD OPERATING PROCEDURE\n"
        "Procedure: Pump P-101 Startup\n"
        "Operating Limits: Max discharge pressure 10 bar\n"
        "1. Verify suction valve V-100 on T-101 is open.\n"
        "2. Start Transfer Pump P-101 and monitor flow FT-101.\n"
    ).encode("utf-8")
    sop_prev = extract_document_preview(
        filename="startup_doc.txt",
        file_bytes=sop_bytes,
        upload_dir=tmp_path / "u",
        workspace_id="WS-4",
    )
    assert sop_prev.classification.document_type == "sop"
    assert len(sop_prev.sop_steps) == 2

    # 4. Line list CSV extraction
    ll_bytes = (
        "line_number,fluid,size_in,material,from,to,type\n"
        "L-101,Raw Water,6,Carbon Steel,T-101,P-101,FEEDS\n"
    ).encode("utf-8")
    ll_prev = extract_document_preview(
        filename="lines.csv",
        file_bytes=ll_bytes,
        upload_dir=tmp_path / "u",
        workspace_id="WS-4",
    )
    assert ll_prev.classification.document_type == "line_list"
    assert any(e.id == "L-101" and e.equipment_type == "Pipeline" for e in ll_prev.entities)
    assert any(r.source == "T-101" and r.target == "P-101" and r.line_tag == "L-101" for r in ll_prev.relationships)

    # 5. Cross-document entity resolution detects ambiguous prose match ('Feed Pump 101' vs existing 'P-101')
    existing = [EquipmentSummary(id="P-101", name="Transfer Pump A", equipment_type="Pump")]
    prose_prev = extract_document_preview(
        filename="shift_log.txt",
        file_bytes=b"Note: Feed Pump 101 showed slight coupling noise during shift 2.\n",
        upload_dir=tmp_path / "u",
        workspace_id="WS-4",
        existing_equipment=existing,
    )
    assert prose_prev.classification.needs_confirmation is True
    assert any(
        c.status == "ambiguous" and c.matched_equipment_id == "P-101" and not c.approved_merge
        for c in prose_prev.resolution_candidates
    )



def test_edit2_edit3_hazop_inspection_sop_graph_and_impact_analysis(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "impact_plantgraph.rl"
    cp_path = tmp_path / "impact_checkpoints.db"
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "eng_e2e@plant.io", "password": "password123", "full_name": "Plant Engineer"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        assert client.post("/api/workspace/seed-demo", headers=headers).status_code == 200

        # 1. Upload & confirm HAZOP study
        hazop_text = (
            "HAZOP STUDY REPORT — UNIT 100\n"
            "Process Node: Node 1 - Raw Water Transfer (P-101)\n"
            "Deviation: High Pressure / Blocked Discharge\n"
            "Hazard: Discharge casing overpressure\n"
            "Cause: Valve V-101 closed while P-101 running\n"
            "Consequence: Seal blowout and process release\n"
            "Safeguard: PSV-101 pressure relief valve and PT-101 high trip\n"
            "Recommendation: Test PT-101 interlock quarterly.\n"
        ).encode("utf-8")
        up_haz = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("unit100_hazop.txt", hazop_text, "text/plain"))],
        )
        assert up_haz.status_code == 200
        haz_doc = up_haz.json()["documents"][0]
        assert haz_doc["classification"]["document_type"] == "hazop"
        assert len(haz_doc["hazop_items"]) == 1
        for item in haz_doc["hazop_items"]:
            item["approval_status"] = "approved"
            item["include"] = True

        conf_haz = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": haz_doc["document_id"],
                "filename": haz_doc["filename"],
                "document_type": haz_doc["document_type"],
                "source_path": haz_doc["source_path"],
                "extracted_text": haz_doc["extracted_text"],
                "hazop_items": haz_doc["hazop_items"],
            },
        )
        assert conf_haz.status_code == 200
        assert conf_haz.json()["ingested_hazop_items"] == 1

        # 2. Upload & confirm Inspection report
        insp_text = (
            "FIELD INSPECTION REPORT\n"
            "Equipment: P-101\n"
            "Inspection Date: 2026-04-01\n"
            "Finding: Ultrasonic thickness normal; minor coupling guard misalignment observed\n"
            "Defect: Coupling guard rub\n"
            "Severity: Medium\n"
            "Status: Open\n"
            "Recommendation: Re-shim guard at next turnaround.\n"
        ).encode("utf-8")
        up_insp = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("p101_inspection.txt", insp_text, "text/plain"))],
        )
        assert up_insp.status_code == 200
        insp_doc = up_insp.json()["documents"][0]
        assert insp_doc["classification"]["document_type"] == "inspection_report"
        for rec in insp_doc["inspection_records"]:
            rec["approval_status"] = "approved"
            rec["include"] = True

        conf_insp = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": insp_doc["document_id"],
                "filename": insp_doc["filename"],
                "document_type": insp_doc["document_type"],
                "source_path": insp_doc["source_path"],
                "extracted_text": insp_doc["extracted_text"],
                "inspection_records": insp_doc["inspection_records"],
            },
        )
        assert conf_insp.status_code == 200
        assert conf_insp.json()["ingested_inspection_records"] == 1

        # 3. Upload & confirm SOP
        sop_text = (
            "STANDARD OPERATING PROCEDURE\n"
            "Procedure: P-101 Startup Checklist\n"
            "1. Confirm T-101 outlet valve is open.\n"
            "2. Start P-101 and monitor F-101 differential pressure.\n"
        ).encode("utf-8")
        up_sop = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("sop_p101.txt", sop_text, "text/plain"))],
        )
        assert up_sop.status_code == 200
        sop_doc = up_sop.json()["documents"][0]
        for s in sop_doc["sop_steps"]:
            s["approval_status"] = "approved"
            s["include"] = True
        conf_sop = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": sop_doc["document_id"],
                "filename": sop_doc["filename"],
                "document_type": sop_doc["document_type"],
                "source_path": sop_doc["source_path"],
                "extracted_text": sop_doc["extracted_text"],
                "sop_steps": sop_doc["sop_steps"],
            },
        )
        assert conf_sop.status_code == 200
        assert conf_sop.json()["ingested_sop_steps"] == 2

        # 4. Upload shift log with ambiguous prose reference 'Feed Pump 101' -> confirm merge to P-101
        log_text = b"Shift Log 2026-04-02: Feed Pump 101 coupling noise monitored continuously.\n"
        up_log = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("shift_notes.txt", log_text, "text/plain"))],
        )
        assert up_log.status_code == 200
        log_doc = up_log.json()["documents"][0]
        merge_cands = [
            c for c in log_doc["resolution_candidates"]
            if c["matched_equipment_id"] == "P-101"
        ]
        assert len(merge_cands) >= 1
        merge_cands[0]["approved_merge"] = True
        conf_log = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": log_doc["document_id"],
                "filename": log_doc["filename"],
                "document_type": log_doc["document_type"],
                "source_path": log_doc["source_path"],
                "extracted_text": log_doc["extracted_text"],
                "entities": [],
                "relationships": [],
                "resolution_candidates": [merge_cands[0]],
            },
        )
        assert conf_log.status_code == 200

        # Verify graph contains HazopHazard and InspectionRecord nodes, and no duplicate Feed Pump 101 node
        graph = client.get("/api/graph", headers=headers).json()
        cats = {n["node_category"] for n in graph["nodes"]}
        assert "HazopHazard" in cats
        assert "InspectionRecord" in cats
        eq_ids = {n["id"] for n in graph["nodes"] if n["node_category"] == "Equipment"}
        assert "P-101" in eq_ids

        # 5. Industrial Impact Analysis query on P-101 failure
        q_impact = client.post(
            "/api/agent/query",
            headers=headers,
            json={
                "question": "If Pump P-101 fails, which connected equipment and safeguards could be affected?",
                "thread_id": "impact-thread",
            },
        )
        assert q_impact.status_code == 200
        imp = q_impact.json()
        assert "impact_analysis" in imp["steps"][0]["summary"]
        assert "F-101" in imp["answer"]
        assert "T-101" in imp["answer"]
        assert "PSV-101" in imp["answer"]
        assert "Engineering Caution" in imp["answer"]
        assert "P-101" in imp["highlighted_node_ids"]
        assert "F-101" in imp["highlighted_node_ids"]

        # 6. HAZOP & Inspection queries
        q_haz = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Show HAZOP hazards for P-101"},
        ).json()
        assert "hazop_search" in q_haz["steps"][0]["summary"]
        assert "PSV-101" in q_haz["answer"]
        assert "unit100_hazop.txt" in q_haz["answer"]

        q_insp = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "List inspection findings for P-101"},
        ).json()
        assert "inspection_search" in q_insp["steps"][0]["summary"]
        assert "Coupling guard" in q_insp["answer"] or "coupling guard" in q_insp["answer"].lower()

        # 7. Hybrid document chunk search for semantic/keyword snippet
        q_hybrid = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "What did the shift log say about coupling noise monitored continuously?"},
        ).json()
        assert "shift_notes.txt" in q_hybrid["answer"]


def test_edit2_long_term_agent_memory_graph_and_mcp(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.agent.tools import relate_graph_query
    from app.database.relate_client import relate_client as singleton_client
    from app.mcp_server import McpAuthorizationError, dispatch_mcp_tool

    db_path = tmp_path / "mem_plantgraph.rl"
    cp_path = tmp_path / "mem_checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "mem_alice@plant.io", "password": "password123", "full_name": "Alice"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "mem_bob@plant.io", "password": "password123", "full_name": "Bob"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        assert client.post("/api/workspace/seed-demo", headers=h_a).status_code == 200

        # 1. Trivial turn must NOT be stored as permanent memory
        r_hi = client.post("/api/agent/query", headers=h_a, json={"question": "hi", "thread_id": "t-1"})
        assert r_hi.status_code == 200
        assert len(client.get("/api/memory", headers=h_a).json()) == 0

        # 2. Decision & task turns persist into Relate (:AgentMemory) and consolidate duplicates
        q_dec = "Remember our approved decision: inspect P-101 mechanical seal during Saturday shutdown."
        assert client.post("/api/agent/query", headers=h_a, json={"question": q_dec, "thread_id": "t-1"}).status_code == 200
        assert client.post("/api/agent/query", headers=h_a, json={"question": q_dec, "thread_id": "t-2"}).status_code == 200

        mems = client.get("/api/memory", headers=h_a).json()
        assert len(mems) == 1
        assert mems[0]["category"] == "decision"
        assert mems[0]["consolidated_count"] == 2
        assert "P-101" in mems[0]["equipment_ids"]
        assert set(mems[0]["source_threads"]) == {"t-1", "t-2"}
        mem_id = mems[0]["id"]

        # 3. Starting a BRAND NEW thread recalls memory linked via P-101 or neighbor T-101
        r_new = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "What equipment is connected to Tank T-101?", "thread_id": "t-fresh"},
        )
        assert r_new.status_code == 200
        new_body = r_new.json()
        assert len(new_body["recalled_memories"]) >= 1
        assert "Agent Memory Graph" in new_body["answer"]

        # 4. Standard read-only Cypher tool CANNOT query AgentMemory directly (strict separation)
        blocked_mem = relate_graph_query(
            "MATCH (m:AgentMemory {workspace_id: $workspace_id}) RETURN m",
            {},
            singleton_client,
            workspace_id=alice["user"]["workspace_id"],
        )
        assert "error" in blocked_mem and blocked_mem["results"] == []

        # 5. Cross-user isolation + PATCH / DELETE authorization
        assert len(client.get("/api/memory", headers=h_b).json()) == 0
        assert client.patch(f"/api/memory/{mem_id}", headers=h_b, json={"summary": "Tampered note"}).status_code == 404
        assert client.delete(f"/api/memory/{mem_id}", headers=h_b).status_code == 404

        upd = client.patch(
            f"/api/memory/{mem_id}",
            headers=h_a,
            json={"summary": "Updated decision: inspect P-101 bearing and seal Saturday.", "status": "resolved"},
        )
        assert upd.status_code == 200
        assert upd.json()["status"] == "resolved"

        # 6. Optional MCP read-only dispatcher enforces JWT & workspace bounds
        mcp_ok = dispatch_mcp_tool(
            token=alice["access_token"],
            tool_name="plantgraph_equipment_lookup",
            arguments={"query": "P-101"},
            client=singleton_client,
        )
        assert any(r["id"] == "P-101" for r in mcp_ok["results"])

        import pytest as _pytest

        with _pytest.raises(McpAuthorizationError):
            dispatch_mcp_tool(
                token=bob["access_token"],
                tool_name="plantgraph_equipment_lookup",
                arguments={"query": "P-101", "workspace_id": alice["user"]["workspace_id"]},
                client=singleton_client,
            )

        assert client.delete(f"/api/memory/{mem_id}", headers=h_a).status_code == 200
        assert client.delete(f"/api/memory/{mem_id}", headers=h_a).status_code == 404


def test_edit3_specification_conflict_and_version_history(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "conf_plantgraph.rl"
    cp_path = tmp_path / "conf_checkpoints.db"
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "conf_eng@plant.io", "password": "password123", "full_name": "Conflict Eng"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # 1. Upload v1 datasheet (Design Pressure: 10 bar)
        ds_v1 = (
            "EQUIPMENT DATASHEET\n"
            "Equipment: P-501\n"
            "Description: Feed Pump P-501\n"
            "Type: Pump\n"
            "Area: Unit 5\n"
            "Design Pressure: 10 bar\n"
            "Flow Rate: 120 m3/h\n"
        ).encode("utf-8")
        up1 = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("p501_datasheet.txt", ds_v1, "text/plain"))],
        )
        assert up1.status_code == 200
        d1 = up1.json()["documents"][0]
        assert d1["document_version"] == 1
        assert d1["conflicts"] == []
        for e in d1["entities"]:
            e["approval_status"] = "approved"
            e["include"] = True
        conf1 = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": d1["document_id"],
                "filename": d1["filename"],
                "document_type": d1["document_type"],
                "source_path": d1["source_path"],
                "extracted_text": d1["extracted_text"],
                "document_version": d1["document_version"],
                "entities": d1["entities"],
            },
        )
        assert conf1.status_code == 200

        # 2. Upload v2 datasheet (Design Pressure: 12 bar) -> detects conflict!
        ds_v2 = (
            "EQUIPMENT DATASHEET REV 2\n"
            "Equipment: P-501\n"
            "Description: Feed Pump P-501\n"
            "Type: Pump\n"
            "Area: Unit 5\n"
            "Design Pressure: 12 bar\n"
            "Flow Rate: 120 m3/h\n"
        ).encode("utf-8")
        up2 = client.post(
            "/api/documents/upload",
            headers=headers,
            files=[("files", ("p501_datasheet.txt", ds_v2, "text/plain"))],
        )
        assert up2.status_code == 200
        d2 = up2.json()["documents"][0]
        assert d2["document_version"] == 2
        assert len(d2["conflicts"]) == 1
        conflict = d2["conflicts"][0]
        assert conflict["equipment_id"] == "P-501"
        assert str(conflict["existing_value"]) == "10 bar"
        assert str(conflict["incoming_value"]) == "12 bar"
        assert conflict["existing_version"] == 1
        assert conflict["incoming_version"] == 2
        assert conflict["resolution"] == "pending"

        # 3. Submitting with resolution="pending" MUST NOT silently overwrite 10 bar!
        for e in d2["entities"]:
            e["approval_status"] = "approved"
            e["include"] = True
        client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": d2["document_id"],
                "filename": d2["filename"],
                "document_type": d2["document_type"],
                "source_path": d2["source_path"],
                "extracted_text": d2["extracted_text"],
                "document_version": d2["document_version"],
                "entities": d2["entities"],
                "conflicts": d2["conflicts"],
            },
        )
        eq_detail_before = client.get("/api/equipment/P-501", headers=headers).json()
        assert eq_detail_before["equipment"]["specifications"]["design_pressure"] == "10 bar"

        # 4. Now engineer resolves conflict with accept_incoming -> updates to 12 bar & preserves v1 history!
        d2["conflicts"][0]["resolution"] = "accept_incoming"
        conf2_accept = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": d2["document_id"],
                "filename": d2["filename"],
                "document_type": d2["document_type"],
                "source_path": d2["source_path"],
                "extracted_text": d2["extracted_text"],
                "document_version": d2["document_version"],
                "entities": d2["entities"],
                "conflicts": d2["conflicts"],
            },
        )
        assert conf2_accept.status_code == 200
        eq_detail_after = client.get("/api/equipment/P-501", headers=headers).json()
        assert eq_detail_after["equipment"]["specifications"]["design_pressure"] == "12 bar"
        dp_hist = [h for h in eq_detail_after["spec_history"] if h["spec_key"] == "design_pressure"]
        assert len(dp_hist) >= 2
        assert any(h["value"] == "10 bar" and h["status"] == "superseded" and h["version"] == 1 for h in dp_hist)
        assert any(h["value"] == "12 bar" and h["status"] == "active" and h["version"] == 2 for h in dp_hist)


def test_edit4_nl_agent_and_records_manager_workflow(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e4_plantgraph.rl"
    cp_path = tmp_path / "e4_checkpoints.db"
    upload_dir = tmp_path / "e4_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "e4_alice@plant.io", "password": "password123", "full_name": "Alice E4"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "e4_bob@plant.io", "password": "password123", "full_name": "Bob E4"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        assert client.post("/api/workspace/seed-demo", headers=h_a).status_code == 200

        # 1. Ambiguous pronoun with zero prior thread context triggers clarification (no guessing!)
        q_amb = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Find its maintenance history.", "thread_id": "fresh-ambig"},
        ).json()
        assert q_amb["needs_clarification"] is True

        # 2. Natural-language queries & multi-turn context ("Show me all the pumps", P-101 -> its maintenance -> connected pipelines)
        q_pumps = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Show me all the pumps in this plant.", "thread_id": "nl-ctx"},
        ).json()
        assert "P-101" in q_pumps["answer"] and "P-102" in q_pumps["answer"]

        client.post("/api/agent/query", headers=h_a, json={"question": "Tell me about P-101.", "thread_id": "nl-ctx"})
        q_maint = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Find its maintenance history.", "thread_id": "nl-ctx"},
        ).json()
        assert "M-0001" in q_maint["answer"] or "vibration" in q_maint["answer"].lower()

        # Multi-step composite query
        q_multi = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "For P-101, check maintenance history and source documents.", "thread_id": "nl-ctx"},
        ).json()
        assert "multi_step_investigation" in q_multi["steps"][0]["summary"]
        assert len(q_multi["plan"]) >= 4

        # 3. Upload v1 & v2 datasheets with conflict resolution, then compare versions via NL
        for ver, press in ((1, "10 bar"), (2, "12 bar")):
            ds = (
                f"EQUIPMENT DATASHEET\nEquipment: P-901\nDescription: Booster Pump 901\n"
                f"Type: Pump\nDesign Pressure: {press}\n"
            ).encode("utf-8")
            up = client.post("/api/documents/upload", headers=h_a, files=[("files", ("p901_ds.txt", ds, "text/plain"))]).json()
            doc = up["documents"][0]
            for e in doc["entities"]:
                e["approval_status"] = "approved"
                e["include"] = True
            for c in doc.get("conflicts") or []:
                c["resolution"] = "accept_incoming"
            assert client.post(
                "/api/ingestion/confirm",
                headers=h_a,
                json={
                    "document_id": doc["document_id"],
                    "filename": doc["filename"],
                    "document_type": doc["document_type"],
                    "source_path": doc["source_path"],
                    "extracted_text": doc["extracted_text"],
                    "document_version": doc["document_version"],
                    "entities": doc["entities"],
                    "conflicts": doc.get("conflicts") or [],
                },
            ).status_code == 200

        q_cmp = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Compare the previous datasheet with the latest one.", "thread_id": "cmp-thr"},
        ).json()
        assert "10 bar" in q_cmp["answer"] and "12 bar" in q_cmp["answer"]

        # 4. NL Data Management: Impact of deleting document in thread context + staging equipment delete WITHOUT deleting yet
        client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Which documents mention P-101?", "thread_id": "doc-ctx"},
        )
        q_doc_imp = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "What will be affected if I delete this document?", "thread_id": "doc-ctx"},
        ).json()
        assert "Deletion Impact Analysis" in q_doc_imp["answer"]
        assert "Preserved" in q_doc_imp["answer"]

        q_del_all_eq = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Delete all previous equipment records.", "thread_id": "nl-ctx"},
        ).json()
        pa_all = q_del_all_eq["pending_action"]
        assert pa_all is not None and pa_all["status"] == "pending_confirmation"
        assert pa_all["total_targeted"] >= 7
        # Confirm ZERO equipment deleted before confirmation!
        assert len(client.get("/api/equipment", headers=h_a).json()) >= 7

        # User cancels staged deletion
        cancel_res = client.post(
            "/api/agent/actions/confirm",
            headers=h_a,
            json={"action_token": pa_all["action_token"], "confirm": False},
        )
        assert cancel_res.status_code == 200 and cancel_res.json()["status"] == "cancelled"
        assert len(client.get("/api/equipment", headers=h_a).json()) >= 7

        # 5. Cross-user protection & Scope-Mismatch Conflict Guard (409)
        q_del_p101 = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Delete only P-101.", "thread_id": "nl-ctx"},
        ).json()
        tok_p101 = q_del_p101["pending_action"]["action_token"]

        # Bob cannot execute Alice's token (404) or see Alice's records
        assert client.post("/api/records/execute-action", headers=h_b, json={"action_token": tok_p101, "confirm": True}).status_code == 404
        assert len(client.get("/api/records", headers=h_b).json()) == 0

        # Modify scope around P-101 (create a memory about P-101) -> stale token must reject with 409!
        client.post(
            "/api/memory",
            headers=h_a,
            json={"category": "observation", "summary": "New bearing temperature spike noted on P-101.", "equipment_ids": ["P-101"]},
        )
        stale_resp = client.post(
            "/api/records/execute-action",
            headers=h_a,
            json={"action_token": tok_p101, "confirm": True},
        )
        assert stale_resp.status_code == 409

        # 6. Records Manager API: archive P-101 -> verify hidden from live APIs -> restore -> permanent delete preserving documents!
        stage_p101 = client.post(
            "/api/records/stage-action",
            headers=h_a,
            json={"category": "equipment", "target_ids": ["P-101"], "scope": "specific", "action_type": "delete"},
        )
        assert stage_p101.status_code == 200
        tok2 = stage_p101.json()["action_token"]

        # Archive instead of permanent delete
        arch_res = client.post(
            "/api/records/execute-action",
            headers=h_a,
            json={"action_token": tok2, "confirm": True, "action_type_override": "archive"},
        )
        assert arch_res.status_code == 200 and arch_res.json()["verified_remaining"] == 0
        assert all(eq["id"] != "P-101" for eq in client.get("/api/equipment", headers=h_a).json())
        assert any(r["id"] == "P-101" and r["archived"] for r in client.get("/api/records?only_archived=true", headers=h_a).json())

        # Restore P-101
        stage_rest = client.post(
            "/api/records/stage-action",
            headers=h_a,
            json={"category": "equipment", "target_ids": ["P-101"], "scope": "specific", "action_type": "restore"},
        ).json()
        rest_exec = client.post(
            "/api/records/execute-action",
            headers=h_a,
            json={"action_token": stage_rest["action_token"], "confirm": True},
        )
        assert rest_exec.status_code == 200 and rest_exec.json()["verified_remaining"] == 1
        assert any(eq["id"] == "P-101" for eq in client.get("/api/equipment", headers=h_a).json())

        # Permanently delete ONLY P-101 and verify source documents are preserved!
        docs_before = len(client.get("/api/documents", headers=h_a).json())
        stage_perm = client.post(
            "/api/records/stage-action",
            headers=h_a,
            json={"category": "equipment", "target_ids": ["P-101"], "scope": "specific", "action_type": "delete"},
        ).json()
        perm_exec = client.post(
            "/api/records/execute-action",
            headers=h_a,
            json={"action_token": stage_perm["action_token"], "confirm": True},
        )
        assert perm_exec.status_code == 200 and perm_exec.json()["verified_remaining"] == 0
        assert all(eq["id"] != "P-101" for eq in client.get("/api/equipment", headers=h_a).json())
        assert len(client.get("/api/documents", headers=h_a).json()) == docs_before

        # 7. Clear all previous chat history via NL + confirmation
        q_clr = client.post(
            "/api/agent/query",
            headers=h_a,
            json={"question": "Clear all previous chat history.", "thread_id": "nl-ctx"},
        ).json()
        clr_tok = q_clr["pending_action"]["action_token"]
        clr_exec = client.post(
            "/api/agent/actions/confirm",
            headers=h_a,
            json={"action_token": clr_tok, "confirm": True},
        )
        assert clr_exec.status_code == 200 and clr_exec.json()["verified_remaining"] == 0
        assert len(client.get("/api/agent/threads", headers=h_a).json()) == 0

        # Audit logs recorded every preview, cancel, archive, restore, and delete
        audits = client.get("/api/audit", headers=h_a).json()
        assert len(audits) >= 6
        statuses = {a["status"] for a in audits}
        assert {"staged_preview", "cancelled", "executed"}.issubset(statuses)


def test_edit5_batch_upload_ai_review_resume_and_bulk_approval(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    db_path = tmp_path / "e5_plantgraph.rl"
    cp_path = tmp_path / "e5_checkpoints.db"
    upload_dir = tmp_path / "e5_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "e5_alice@plant.io", "password": "password123", "full_name": "Alice E5"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "e5_bob@plant.io", "password": "password123", "full_name": "Bob E5"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        # 1. Create batch & upload 204 files (200 valid datasheets + 1 duplicate + 1 uncertain P&ID + 1 invalid ext + 1 empty)
        create_res = client.post("/api/batches/create", headers=h_a)
        assert create_res.status_code == 200
        batch_id = create_res.json()["batch_id"]

        files_chunk_1 = []
        for idx in range(1, 105):
            content = (
                f"EQUIPMENT DATASHEET\n"
                f"Equipment: P-{1000 + idx}\n"
                f"Description: Process Pump {idx}\n"
                f"Type: Pump\n"
                f"Area: Unit {idx % 5 + 1}\n"
                f"Design Pressure: {10 + (idx % 3)} bar\n"
            ).encode("utf-8")
            files_chunk_1.append(("files", (f"ds_p_{1000 + idx}.txt", content, "text/plain")))

        files_chunk_2 = []
        for idx in range(105, 201):
            content = (
                f"EQUIPMENT DATASHEET\n"
                f"Equipment: P-{1000 + idx}\n"
                f"Description: Process Pump {idx}\n"
                f"Type: Pump\n"
                f"Area: Unit {idx % 5 + 1}\n"
                f"Design Pressure: {10 + (idx % 3)} bar\n"
            ).encode("utf-8")
            files_chunk_2.append(("files", (f"ds_p_{1000 + idx}.txt", content, "text/plain")))

        # Exact duplicate of ds_p_1001.txt + uncertain prose + bad ext + empty file
        dup_bytes = files_chunk_1[0][1][1]
        files_chunk_2.append(("files", ("ds_p_1001_copy.txt", dup_bytes, "text/plain")))
        files_chunk_2.append(("files", ("ambig_note.txt", b"General note mentioning Feed Pump 1001 slight vibration.", "text/plain")))
        files_chunk_2.append(("files", ("bad_binary.exe", b"MZ\x90\x00", "application/octet-stream")))
        files_chunk_2.append(("files", ("empty_doc.txt", b"", "text/plain")))

        r1 = client.post(f"/api/batches/{batch_id}/files", headers=h_a, files=files_chunk_1)
        assert r1.status_code == 200
        r2 = client.post(f"/api/batches/{batch_id}/files", headers=h_a, files=files_chunk_2)
        assert r2.status_code == 200

        batch_manager.wait_for_batch(batch_id, timeout=45.0)
        detail = client.get(f"/api/batches/{batch_id}", headers=h_a).json()
        counts = detail["batch"]["counts"]
        assert counts["total_uploaded"] == 204
        assert counts["ready_for_approval"] == 200
        assert counts["duplicates"] == 1
        assert counts["needs_attention"] == 2  # duplicate + ambig_note.txt
        assert counts["failed"] == 2  # bad_binary.exe + empty_doc.txt

        # Cross-workspace isolation
        assert client.get(f"/api/batches/{batch_id}", headers=h_b).status_code == 404

        # 2. Retry failed only (does NOT reprocess the 200 eligible docs)
        retry_res = client.post(f"/api/batches/{batch_id}/retry-failed", headers=h_a)
        assert retry_res.status_code == 200 and retry_res.json()["retried_count"] == 2
        batch_manager.wait_for_batch(batch_id, timeout=20.0)
        detail_after_retry = client.get(f"/api/batches/{batch_id}", headers=h_a).json()
        ready_docs = [d for d in detail_after_retry["documents"] if d["status"] == "Ready for Approval"]
        assert all(d["retry_count"] == 0 for d in ready_docs)

        # 3. Preview bulk approval (all_eligible excludes duplicates, uncertain, and failed)
        prev = client.post(
            f"/api/batches/{batch_id}/approve-preview",
            headers=h_a,
            json={"mode": "all_eligible"},
        ).json()
        assert prev["eligible_count"] == 200
        assert prev["excluded_count"] == 4

        # Require confirm=True
        assert client.post(
            f"/api/batches/{batch_id}/approve",
            headers=h_a,
            json={"mode": "all_eligible", "confirm": False},
        ).status_code == 400

        # Execute safe bulk approval for all 200 eligible docs -> persisted to Relate!
        app_res = client.post(
            f"/api/batches/{batch_id}/approve",
            headers=h_a,
            json={"mode": "all_eligible", "confirm": True},
        )
        assert app_res.status_code == 200
        body = app_res.json()
        assert body["approved_count"] == 200
        assert body["failed_count"] == 0

        # Verify persisted equipment & documents exist in Relate
        eqs = client.get("/api/equipment", headers=h_a).json()
        assert len(eqs) == 200
        assert len(client.get("/api/equipment", headers=h_b).json()) == 0

        # 4. Reject failed/duplicate docs with reason
        needs_ids = [d["doc_record_id"] for d in detail_after_retry["documents"] if d["status"] == "Needs Attention"]
        rej = client.post(
            f"/api/batches/{batch_id}/reject",
            headers=h_a,
            json={"doc_record_ids": [needs_ids[0]], "reason": "Duplicate or ambiguous note"},
        )
        assert rej.status_code == 200 and rej.json()["rejected_count"] == 1


def test_edit5_docx_drawing_ingestion_and_restart_recovery_idempotent(tmp_path: Path, monkeypatch):
    import io
    import zipfile

    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    db_path = tmp_path / "e5b_plantgraph.rl"
    cp_path = tmp_path / "e5b_checkpoints.db"
    upload_dir = tmp_path / "e5b_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    # Build valid minimal .docx archive and .dxf drawing
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>EQUIPMENT DATASHEET</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Equipment: P-301</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Description: Booster Feed Pump</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Type: Pump</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Design Pressure: 14 bar</w:t></w:r></w:p>'
                '</w:body></w:document>'
            ),
        )
    dxf_bytes = (
        "0\nSECTION\n2\nENTITIES\n0\nTEXT\n1\nPIPING AND INSTRUMENTATION DIAGRAM T-301 -> P-301 LINE-301\n"
        "0\nENDSEC\n0\nEOF\n"
    ).encode("utf-8")

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "e5b@plant.io", "password": "password123", "full_name": "E5B Tester"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        batch_id = client.post("/api/batches/create", headers=headers).json()["batch_id"]
        res = client.post(
            f"/api/batches/{batch_id}/files",
            headers=headers,
            files=[
                ("files", ("p301_datasheet.docx", docx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
                ("files", ("pid_unit3.dxf", dxf_bytes, "application/dxf")),
            ],
        )
        assert res.status_code == 200
        batch_manager.wait_for_batch(batch_id, timeout=20.0)
        detail = client.get(f"/api/batches/{batch_id}", headers=headers).json()
        assert detail["batch"]["counts"]["total_uploaded"] == 2

        docx_row = next(d for d in detail["documents"] if d["filename"] == "p301_datasheet.docx")
        assert docx_row["document_type"] == "datasheet"
        assert docx_row["entity_count"] >= 1

        # Simulate interrupted server state in SQLite & run restart recovery
        conn = batch_manager._connect()
        try:
            conn.execute(
                "UPDATE batch_documents SET status = 'Processing' WHERE doc_record_id = ?",
                (docx_row["doc_record_id"],),
            )
            conn.execute(
                "UPDATE batch_jobs SET status = 'processing' WHERE batch_id = ?",
                (batch_id,),
            )
            conn.commit()
        finally:
            conn.close()

        recovered = batch_manager.recover_interrupted_batches()
        assert recovered >= 1
        batch_manager.wait_for_batch(batch_id, timeout=20.0)
        recovered_detail = client.get(f"/api/batches/{batch_id}", headers=headers).json()
        assert recovered_detail["batch"]["status"] in {"completed", "completed_with_errors"}

        # Resolve any Needs Attention exception (e.g. .dxf drawing low confidence/uncertain rel) and approve idempotently
        for doc in recovered_detail["documents"]:
            if doc["status"] == "Needs Attention":
                full_doc = client.get(
                    f"/api/batches/{batch_id}/documents/{doc['doc_record_id']}",
                    headers=headers,
                ).json()
                prev_payload = full_doc["preview"]
                prev_payload["confirmed_document_type"] = prev_payload.get("document_type") or "pid"
                for rel in prev_payload.get("relationships", []):
                    rel["review_status"] = "verified"
                    rel["approved"] = True
                client.post(
                    f"/api/batches/{batch_id}/documents/{doc['doc_record_id']}/resolve",
                    headers=headers,
                    json=prev_payload,
                )

        app1 = client.post(
            f"/api/batches/{batch_id}/approve",
            headers=headers,
            json={"mode": "all_eligible", "confirm": True},
        )
        assert app1.status_code == 200 and app1.json()["approved_count"] >= 1

        # Idempotent second approval must skip already-approved docs without creating duplicates
        app2 = client.post(
            f"/api/batches/{batch_id}/approve",
            headers=headers,
            json={"mode": "all_eligible", "confirm": True},
        )
        assert app2.status_code == 200
        assert app2.json()["approved_count"] == 0
        eqs = client.get("/api/equipment", headers=headers).json()
        p301_matches = [e for e in eqs if e["id"] == "P-301"]
        assert len(p301_matches) == 1


def test_edit6_agent_response_quality_markdown_paths_tiers_and_steps(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client
    from app.services.plant_service import seed_demo_for_workspace

    db_path = tmp_path / "e6a_plantgraph.rl"
    cp_path = tmp_path / "e6a_checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "openai_api_key", "")
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "e6a@plant.io", "password": "password123", "full_name": "E6A Tester"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        ws_id = reg["user"]["workspace_id"]

        seed_demo_for_workspace(workspace_id=ws_id, client=singleton_client)

        # 1. Path query returns real Relate path, tiered evidence, and status-tracked steps
        res = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Show the path between Tank T-101 and Filter F-101."},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["error_category"] is None
        assert len(body["graph_paths"]) >= 1
        assert "T-101" in body["highlighted_node_ids"]
        assert "F-101" in body["highlighted_node_ids"]
        assert any(s.get("status") in {"succeeded", "executed", "planned"} for s in body["steps"])
        assert any(ev.get("confidence_tier") in {"verified_graph", "extracted_document"} for ev in body["evidence"])

        # 2. Missing entity returns clear no_records_found / missing info without dumping inventory
        miss = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Show equipment XYZ-999 maintenance"},
        )
        assert miss.status_code == 200
        m_body = miss.json()
        assert m_body["error_category"] in {"no_records_found", "insufficient_evidence"}
        assert "T-101" not in m_body["highlighted_node_ids"]


def test_edit6_document_version_comparison_and_same_revision_ambiguity(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e6b_plantgraph.rl"
    cp_path = tmp_path / "e6b_checkpoints.db"
    upload_dir = tmp_path / "e6b_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(settings, "openai_api_key", "")
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "e6b@plant.io", "password": "password123", "full_name": "E6B Tester"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Upload & confirm Rev A then Rev B for P-101
        rev_a = (
            "EQUIPMENT DATASHEET\n"
            "Revision: Rev A\n"
            "Equipment: P-101\n"
            "Description: Main Feed Pump\n"
            "Type: Pump\n"
            "Design Pressure: 10 bar\n"
            "Design Flow: 100 m3/h\n"
        ).encode("utf-8")
        rev_b = (
            "EQUIPMENT DATASHEET\n"
            "Revision: Rev B\n"
            "Equipment: P-101\n"
            "Description: Main Feed Pump\n"
            "Type: Pump\n"
            "Design Pressure: 12 bar\n"
            "Seal Plan: API 53A\n"
        ).encode("utf-8")

        for fname, raw in [("p101_rev_a.txt", rev_a), ("p101_rev_b.txt", rev_b)]:
            prev = client.post(
                "/api/ingestion/preview",
                headers=headers,
                files={"file": (fname, raw, "text/plain")},
            ).json()
            prev["confirmed_document_type"] = "datasheet"
            for cf in prev.get("conflicts", []):
                cf["approved"] = True
            conf = client.post("/api/ingestion/confirm", headers=headers, json=prev)
            assert conf.status_code == 200

        cmp_res = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Compare the previous datasheet with the latest one for P-101."},
        )
        assert cmp_res.status_code == 200
        cmp_body = cmp_res.json()
        assert "| Equipment | Parameter | Previous | Latest | Change |" in cmp_body["answer"]
        assert "10 bar" in cmp_body["answer"] and "12 bar" in cmp_body["answer"]
        assert len(cmp_body["version_comparison"]) >= 1
        assert any(c.get("changed") for c in cmp_body["version_comparison"])

        # Same-revision ambiguity: two documents with Rev X on P-202 must warn instead of assuming previous/latest
        dup_rev_1 = (
            "EQUIPMENT DATASHEET\nRevision: Rev X\nEquipment: P-202\nType: Pump\nDesign Pressure: 8 bar\n"
        ).encode("utf-8")
        dup_rev_2 = (
            "EQUIPMENT DATASHEET\nRevision: Rev X\nEquipment: P-202\nType: Pump\nDesign Pressure: 9 bar\n"
        ).encode("utf-8")
        for fname, raw in [("p202_a.txt", dup_rev_1), ("p202_b.txt", dup_rev_2)]:
            prev = client.post(
                "/api/ingestion/preview",
                headers=headers,
                files={"file": (fname, raw, "text/plain")},
            ).json()
            prev["confirmed_document_type"] = "datasheet"
            for cf in prev.get("conflicts", []):
                cf["approved"] = True
            client.post("/api/ingestion/confirm", headers=headers, json=prev)

        amb = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Compare the previous datasheet with the latest one for P-202."},
        )
        assert amb.status_code == 200
        amb_body = amb.json()
        assert amb_body["error_category"] in {"incomplete_history", "conflicting_specifications"}


def test_edit7_graph_progressive_loading_search_focus_and_workspace_isolation(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client
    from app.services.plant_service import seed_demo_for_workspace

    db_path = tmp_path / "e7_plantgraph.rl"
    cp_path = tmp_path / "e7_checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post(
            "/api/auth/register",
            json={"email": "e7_alice@plant.io", "password": "password123", "full_name": "Alice E7"},
        ).json()
        bob = client.post(
            "/api/auth/register",
            json={"email": "e7_bob@plant.io", "password": "password123", "full_name": "Bob E7"},
        ).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        seed_demo_for_workspace(workspace_id=alice["user"]["workspace_id"], client=singleton_client)

        # Full graph vs capped graph (API enforces ge=10 limit)
        assert client.get("/api/graph?limit=3", headers=h_a).status_code == 422
        full_g = client.get("/api/graph", headers=h_a).json()
        assert full_g["metadata"]["node_count"] >= 11

        capped_g = client.get("/api/graph?limit=10", headers=h_a).json()
        assert len(capped_g["nodes"]) <= 10
        assert capped_g["metadata"]["truncated"] is True

        # Focus neighborhood around T-101
        focused_g = client.get("/api/graph?focus_id=T-101&depth=1", headers=h_a).json()
        focused_ids = {n["id"] for n in focused_g["nodes"]}
        assert "T-101" in focused_ids and "P-101" in focused_ids

        # Search filtering
        searched_g = client.get("/api/graph?search=F-101", headers=h_a).json()
        assert any(n["id"] == "F-101" for n in searched_g["nodes"])

        # Strict workspace isolation
        bob_g = client.get("/api/graph", headers=h_b).json()
        assert len(bob_g["nodes"]) == 0


def test_gemini_sdk_tool_calling_model_config_provider_switching_and_errors(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from google.genai import errors as genai_errors

    from app.agent.checkpointing import _checkpointer_cache
    from app.agent.llm_provider import classify_provider_exception, get_active_provider, has_llm_configured
    from app.database.relate_client import relate_client as singleton_client
    from app.services.plant_service import seed_demo_for_workspace

    db_path = tmp_path / "gem_plantgraph.rl"
    cp_path = tmp_path / "gem_checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    _checkpointer_cache.clear()

    # 1. Verify default provider switching
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "fake-gemini-key-xyz-999")
    monkeypatch.setattr(settings, "gemini_model", "gemini-2.5-flash")
    monkeypatch.setattr(settings, "openai_api_key", "")
    assert get_active_provider() == "gemini"
    assert has_llm_configured() is True

    monkeypatch.setattr(settings, "llm_provider", "openai")
    assert get_active_provider() == "openai"
    assert has_llm_configured() is False
    monkeypatch.setattr(settings, "openai_api_key", "fake-openai-key")
    assert has_llm_configured() is True

    # Switch back to Gemini primary
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "openai_api_key", "")

    observed_tool_names = []
    call_counter = {"n": 0}

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                assert model == "gemini-2.5-flash"
                decls = config.tools[0].function_declarations
                observed_tool_names.extend([d.name for d in decls])
                fc = SimpleNamespace(id="call-1", name="lc_equipment_lookup", args={"query": "P-101"})
                cand = SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))
                return SimpleNamespace(candidates=[cand], function_calls=[fc], text="")
            # Second call receives real Relate tool output
            last_parts = contents[-1].parts
            fn_resp = last_parts[0].function_response
            assert fn_resp.name == "lc_equipment_lookup"
            assert "Transfer Pump A" in str(fn_resp.response)
            cand = SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))
            return SimpleNamespace(
                candidates=[cand],
                function_calls=[],
                text="Verified from Relate: **P-101** is `Transfer Pump A` located in Water Treatment.",
            )

    class _FakeGenAIClient:
        def __init__(self, api_key: str, **_kwargs):
            self.api_key = api_key
            self.models = _FakeModels()

    monkeypatch.setattr("app.agent.llm_provider.genai.Client", _FakeGenAIClient)

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "gem@plant.io", "password": "password123", "full_name": "Gemini Eng"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        ws_id = reg["user"]["workspace_id"]
        seed_demo_for_workspace(workspace_id=ws_id, client=singleton_client)

        res = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Tell me about Pump P-101."},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["mode"] == "gemini:gemini-2.5-flash"
        assert "Transfer Pump A" in body["answer"]
        assert "P-101" in body["highlighted_node_ids"]
        for expected_tool in (
            "lc_equipment_lookup",
            "lc_relationship_traversal",
            "lc_maintenance_lookup",
            "lc_safety_lookup",
            "lc_document_retrieval",
            "lc_relate_graph_query",
        ):
            assert expected_tool in observed_tool_names

        # 2. Verify error handling (invalid API key, quota, unavailable model, network, malformed) & secret redaction
        class _InvalidKeyModels:
            def generate_content(self, **_kwargs):
                raise genai_errors.APIError(401, {"error": {"message": "API_KEY_INVALID fake-gemini-key-xyz-999"}})

        class _FakeBadClient:
            def __init__(self, api_key: str, **_kwargs):
                self.models = _InvalidKeyModels()

        monkeypatch.setattr("app.agent.llm_provider.genai.Client", _FakeBadClient)
        err_res = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Tell me about Pump P-101."},
        )
        assert err_res.status_code == 200
        err_body = err_res.json()
        assert err_body["mode"] == "deterministic_fallback"
        assert err_body["error_category"] == "invalid_api_key"
        assert "fake-gemini-key-xyz-999" not in err_body["answer"]
        assert "Transfer Pump A" in err_body["answer"]

        # Quota, unavailable model, network, malformed error classifications
        q_err = classify_provider_exception(genai_errors.APIError(429, {"error": {"message": "RESOURCE_EXHAUSTED"}}), secret="sec", provider="gemini")
        assert q_err.category == "quota_exceeded"
        m_err = classify_provider_exception(genai_errors.APIError(404, {"error": {"message": "model not found"}}), secret="sec", provider="gemini")
        assert m_err.category == "model_unavailable"
        n_err = classify_provider_exception(TimeoutError("Request timed out"), secret="sec", provider="gemini")
        assert n_err.category == "network_error"
        mal_err = classify_provider_exception(ValueError("No candidates in JSON response"), secret="sec", provider="gemini")
        assert mal_err.category == "malformed_response"


def test_unlimited_scalable_batch_streaming_backpressure_idempotency_and_cleanup(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    db_path = tmp_path / "scale_plantgraph.rl"
    cp_path = tmp_path / "scale_checkpoints.db"
    upload_dir = tmp_path / "scale_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(settings, "batch_worker_count", 2)
    monkeypatch.setattr(settings, "batch_max_retries", 2)
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "scale@plant.io", "password": "password123", "full_name": "Scale Eng"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # 1. Dynamic batch config & queue telemetry report unlimited file count
        cfg = client.get("/api/batches/config", headers=headers).json()
        assert cfg["unlimited_file_count"] is True
        assert cfg["worker_count"] == 2

        qstat = client.get("/api/batches/queue/status", headers=headers).json()
        assert qstat["backpressure_active"] is False

        # 2. Create batch + upload chunk with idempotency keys & replay identical chunk (must not duplicate!)
        batch_id = client.post("/api/batches/create", headers=headers).json()["batch_id"]
        doc_bytes = (
            "EQUIPMENT DATASHEET\nEquipment: P-901\nDescription: High Head Pump\nType: Pump\nDesign Pressure: 18 bar\n"
        ).encode("utf-8")
        res1 = client.post(
            f"/api/batches/{batch_id}/files?idempotency_keys=k-chunk0-0",
            headers=headers,
            files=[("files", ("p901.txt", doc_bytes, "text/plain"))],
        )
        assert res1.status_code == 200
        # Simulated interrupted chunk retry with identical idempotency key
        res_retry = client.post(
            f"/api/batches/{batch_id}/files?idempotency_keys=k-chunk0-0",
            headers=headers,
            files=[("files", ("p901.txt", doc_bytes, "text/plain"))],
        )
        assert res_retry.status_code == 200
        batch_manager.wait_for_batch(batch_id, timeout=15.0)
        detail = client.get(f"/api/batches/{batch_id}", headers=headers).json()
        assert detail["batch"]["counts"]["total_uploaded"] == 1
        assert detail["batch"]["counts"]["ready_for_approval"] == 1

        # 3. Queue backpressure returns HTTP 429 + Retry-After when pending jobs reach ceiling
        monkeypatch.setattr(settings, "batch_max_inflight_queue", 10)
        conn = batch_manager._connect()
        try:
            now = datetime.now(timezone.utc).isoformat()
            for i in range(10):
                conn.execute(
                    """
                    INSERT INTO batch_documents (
                        doc_record_id, batch_id, workspace_id, user_id, filename, file_hash,
                        file_path, file_size_bytes, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 10, 'Queued', ?, ?)
                    """,
                    (f"BP-{i}", "BP-BATCH", reg["user"]["workspace_id"], reg["user"]["id"], f"bp_{i}.txt", f"h{i}", "/tmp/none", now, now),
                )
            conn.commit()
        finally:
            conn.close()

        bp_res = client.post(
            f"/api/batches/{batch_id}/files",
            headers=headers,
            files=[("files", ("overflow.txt", b"EQUIPMENT DATASHEET\nEquipment: P-902\nType: Pump\n", "text/plain"))],
        )
        assert bp_res.status_code == 429
        assert bp_res.headers.get("retry-after") == "5"

        # Clean up synthetic backpressure rows
        conn = batch_manager._connect()
        try:
            conn.execute("DELETE FROM batch_documents WHERE batch_id = 'BP-BATCH'")
            conn.commit()
        finally:
            conn.close()

        # 4. Stale abandoned temporary batch upload cleanup
        empty_batch = client.post("/api/batches/create", headers=headers).json()["batch_id"]
        stale_dir = (upload_dir / reg["user"]["workspace_id"] / "batches" / empty_batch).resolve()
        stale_dir.mkdir(parents=True, exist_ok=True)
        (stale_dir / "partial.tmp").write_bytes(b"half")
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
        conn = batch_manager._connect()
        try:
            conn.execute("UPDATE batch_jobs SET updated_at = ? WHERE batch_id = ?", (old_ts, empty_batch))
            conn.commit()
        finally:
            conn.close()
        cleaned = batch_manager.cleanup_abandoned_uploads(max_age_hours=24)
        assert cleaned >= 1
        assert not stale_dir.exists()


def test_chat_conversation_routing_thread_persistence_and_error_resilience(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import RelateDatabaseError, relate_client as singleton_client
    from app.services.plant_service import seed_demo_for_workspace

    db_path = tmp_path / "conv_plantgraph.rl"
    cp_path = tmp_path / "conv_checkpoints.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "conv@plant.io", "password": "password123", "full_name": "Conv User"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        ws_id = reg["user"]["workspace_id"]

        # 0. Status endpoint exposes config without leaking secrets
        st = client.get("/api/agent/status", headers=headers)
        assert st.status_code == 200 and st.json()["provider"] == "gemini"
        assert "api_key" not in st.text

        # 1. Conversational messages work even on unseeded workspace without Relate queries
        r_hey = client.post("/api/agent/query", headers=headers, json={"question": "Hey"})
        assert r_hey.status_code == 200
        hey_body = r_hey.json()
        assert "Welcome to **PlantGraph AI**" in hey_body["answer"]
        assert hey_body["cypher_queries"] == []
        tid = hey_body["thread_id"]

        for msg, expected_substr in [
            ("Hello", "Hello!"),
            ("How are you?", "ready to assist"),
            ("What can you do?", "What PlantGraph AI Can Do"),
            ("Help me", "How to Use PlantGraph AI"),
        ]:
            res = client.post(
                "/api/agent/query",
                headers=headers,
                json={"question": msg, "thread_id": tid},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["thread_id"] == tid
            assert body["cypher_queries"] == []
            assert expected_substr in body["answer"]

        # Casual conversation does not pollute AgentMemory
        mems = client.get("/api/memory", headers=headers).json()
        assert len(mems) == 0

        # 2. Seed industrial data & ask follow-up industrial questions on same thread
        seed_demo_for_workspace(workspace_id=ws_id, client=singleton_client)
        r_pumps = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Show me all pumps.", "thread_id": tid},
        )
        assert r_pumps.status_code == 200
        assert "P-101" in r_pumps.json()["answer"]

        r_conn = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "What is connected to P-101?", "thread_id": tid},
        )
        assert r_conn.status_code == 200
        assert len(r_conn.json()["cypher_queries"]) >= 1

        # 3. Malformed / empty Gemini response never yields an empty answer to user
        monkeypatch.setattr(settings, "gemini_api_key", "fake-key-for-empty-test")

        class _EmptyModels:
            def generate_content(self, **_kwargs):
                return SimpleNamespace(candidates=[], function_calls=[], text="")

        class _FakeEmptyClient:
            def __init__(self, **_kwargs):
                self.models = _EmptyModels()

        monkeypatch.setattr("app.agent.llm_provider.genai.Client", _FakeEmptyClient)
        r_empty_llm = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "Hey", "thread_id": tid},
        )
        assert r_empty_llm.status_code == 200
        assert r_empty_llm.json()["answer"].strip() != ""
        assert r_empty_llm.json()["error_category"] == "malformed_response"

        # 4. Relate DB failure on industrial query returns clean 503 without stack trace
        monkeypatch.setattr(settings, "gemini_api_key", "")
        monkeypatch.setattr(
            "app.api.routes.run_agent_query",
            lambda *a, **kw: (_ for _ in ()).throw(RelateDatabaseError("store locked")),
        )
        r_db_down = client.post(
            "/api/agent/query",
            headers=headers,
            json={"question": "What is connected to P-101?"},
        )
        assert r_db_down.status_code == 503
        assert "temporarily unavailable" in r_db_down.json()["detail"]


def test_edit8_pid_computer_vision_polyline_crossings_ocr_and_human_confirmation(tmp_path: Path, monkeypatch):
    import sys
    import types
    import pymupdf

    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e8_pid.rl"
    cp_path = tmp_path / "e8_pid_cp.db"
    upload_dir = tmp_path / "e8_pid_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    _checkpointer_cache.clear()

    # 1. Build real vector P&ID PDF with orthogonal L-bend (T-401 -> P-401), arrowhead, and crossing line
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=400)
    page.insert_text((40, 60), "PIPING AND INSTRUMENTATION DIAGRAM\nP&ID Drawing Unit-4")
    page.insert_text((60, 140), "T-401\nSurge Tank")
    page.insert_text((360, 260), "P-401\nFeed Pump")
    page.insert_text((210, 125), "L-401")
    page.insert_text((260, 340), "V-499\nUnconnected Valve")

    shape = page.new_shape()
    # L-bend polyline from T-401 (100,145) -> (380,145) -> P-401 (380,245)
    shape.draw_line((100, 145), (380, 145))
    shape.draw_line((380, 145), (380, 245))
    # Crossing perpendicular decorative/grid line that MUST NOT falsely connect V-499 into L-401
    shape.draw_line((270, 80), (270, 320))
    # Small triangle arrowhead at P-401 endpoint
    shape.draw_polyline([(375, 232), (385, 232), (380, 244), (375, 232)])
    shape.finish(color=(0, 0, 0), width=1.5)
    shape.commit()
    pid_pdf_bytes = doc.tobytes()
    doc.close()

    # 2. Build scanned blank-text PDF (1 image/rect, 0 text) for OCR fallback tests
    scan_doc = pymupdf.open()
    spage = scan_doc.new_page(width=400, height=300)
    spage.draw_rect(pymupdf.Rect(10, 10, 390, 290))
    scanned_pdf_bytes = scan_doc.tobytes()
    scan_doc.close()

    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": "pid_cv@plant.io", "password": "password123", "full_name": "P&ID Engineer"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Preview vector P&ID -> verify bbox, page, polyline trace, and mandatory human confirmation
        prev = client.post(
            "/api/ingestion/preview",
            headers=headers,
            files={"file": ("unit4_pid.pdf", pid_pdf_bytes, "application/pdf")},
        )
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["document_type"] == "pid"
        eq_by_id = {e["id"]: e for e in pdata["entities"]}
        assert "T-401" in eq_by_id and eq_by_id["T-401"]["page"] == 1
        assert eq_by_id["T-401"]["bbox"] is not None

        traced_t_p = [
            r for r in pdata["relationships"]
            if {r["source"], r["target"]} == {"T-401", "P-401"}
        ]
        assert len(traced_t_p) >= 1
        assert traced_t_p[0]["verified"] is False
        assert traced_t_p[0]["include"] is False

        # Before confirmation, Relate graph must NOT contain unconfirmed T-401 -> P-401 edge
        before_conns = client.get("/api/equipment", headers=headers).json()
        assert all(e["id"] != "T-401" for e in before_conns)

        # Human confirms P&ID entities & traced relationship -> persisted to Relate!
        for ent in pdata["entities"]:
            ent["approval_status"] = "approved"
            ent["include"] = True
        for rel in pdata["relationships"]:
            if {rel["source"], rel["target"]} == {"T-401", "P-401"}:
                rel["verified"] = True
                rel["include"] = True
                rel["approval_status"] = "approved"
        conf = client.post(
            "/api/ingestion/confirm",
            headers=headers,
            json={
                "document_id": pdata["document_id"],
                "filename": pdata["filename"],
                "document_type": "pid",
                "source_path": pdata["source_path"],
                "extracted_text": pdata["extracted_text"],
                "entities": pdata["entities"],
                "relationships": pdata["relationships"],
            },
        )
        assert conf.status_code == 200 and conf.json()["ingested_relationships"] >= 1

        # 3. Missing Tesseract continues safely without crashing & warns clearly
        monkeypatch.setattr("app.ingestion.extractor.shutil.which", lambda _cmd: None)
        monkeypatch.setattr(settings, "tesseract_cmd", "")
        no_ocr_prev = client.post(
            "/api/ingestion/preview",
            headers=headers,
            files={"file": ("scanned_no_tess.pdf", scanned_pdf_bytes, "application/pdf")},
        )
        assert no_ocr_prev.status_code == 200
        assert any("Tesseract OCR is not installed" in w for w in no_ocr_prev.json()["warnings"])

        # 4. Mock Tesseract + Pillow OCR fallback preserves coordinates, OCR confidence & uncertain status
        monkeypatch.setattr("app.ingestion.extractor.shutil.which", lambda _cmd: "/usr/bin/tesseract")
        fake_pil = types.ModuleType("PIL")
        fake_img_mod = types.ModuleType("PIL.Image")
        fake_img_mod.frombytes = lambda mode, size, data: types.SimpleNamespace(mode=mode, size=size)
        fake_pil.Image = fake_img_mod

        class _FakeOutput:
            DICT = "dict"

        fake_tess = types.ModuleType("pytesseract")
        fake_tess.Output = _FakeOutput
        fake_tess.pytesseract = types.SimpleNamespace(tesseract_cmd="/usr/bin/tesseract")
        fake_tess.image_to_data = lambda _img, output_type=None: {
            "text": ["PIPING", "AND", "INSTRUMENTATION", "DIAGRAM", "P-402", "V-402"],
            "left": [20, 80, 120, 260, 100, 300],
            "top": [20, 20, 20, 20, 150, 150],
            "width": [50, 30, 120, 70, 55, 55],
            "height": [20, 20, 20, 20, 22, 22],
            "conf": [92, 90, 88, 91, 68, 65],
            "block_num": [1, 1, 1, 1, 2, 3],
            "par_num": [1, 1, 1, 1, 1, 1],
            "line_num": [1, 1, 1, 1, 1, 1],
        }
        fake_tess.image_to_string = lambda _img: "PIPING AND INSTRUMENTATION DIAGRAM\nP-402 V-402"

        monkeypatch.setitem(sys.modules, "PIL", fake_pil)
        monkeypatch.setitem(sys.modules, "PIL.Image", fake_img_mod)
        monkeypatch.setitem(sys.modules, "pytesseract", fake_tess)

        ocr_prev = client.post(
            "/api/ingestion/preview",
            headers=headers,
            files={"file": ("scanned_pid.pdf", scanned_pdf_bytes, "application/pdf")},
        )
        assert ocr_prev.status_code == 200
        odata = ocr_prev.json()
        assert odata["ocr_used"] is True
        ocr_eq = {e["id"]: e for e in odata["entities"]}
        assert "P-402" in ocr_eq and "V-402" in ocr_eq
        assert ocr_eq["P-402"]["extraction_method"] == "pid_ocr_bbox"
        assert ocr_eq["P-402"]["bbox"] is not None
        assert all(r["confidence"] == "uncertain" and r["verified"] is False for r in odata["relationships"])


def test_edit8_team_workspaces_rbac_isolation_and_enforcement(tmp_path: Path, monkeypatch):
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e8_rbac.rl"
    cp_path = tmp_path / "e8_rbac_cp.db"
    upload_dir = tmp_path / "e8_rbac_uploads"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(settings, "gemini_api_key", "")
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post("/api/auth/register", json={"email": "rbac_alice@plant.io", "password": "password123", "full_name": "Alice Admin"}).json()
        bob = client.post("/api/auth/register", json={"email": "rbac_bob@plant.io", "password": "password123", "full_name": "Bob Viewer"}).json()
        carol = client.post("/api/auth/register", json={"email": "rbac_carol@plant.io", "password": "password123", "full_name": "Carol Reviewer"}).json()

        h_alice = {"Authorization": f"Bearer {alice['access_token']}"}
        h_bob = {"Authorization": f"Bearer {bob['access_token']}"}
        h_carol = {"Authorization": f"Bearer {carol['access_token']}"}

        # Personal workspaces remain isolated & owner=admin
        assert alice["user"]["workspace_role"] == "admin"
        assert len(client.get("/api/workspaces", headers=h_alice).json()) == 1

        # Alice creates a shared team workspace -> switched token
        team_res = client.post("/api/workspaces", headers=h_alice, json={"name": "Unit 7 Operations"})
        assert team_res.status_code == 201
        team_id = team_res.json()["user"]["workspace_id"]
        h_alice_team = {"Authorization": f"Bearer {team_res.json()['access_token']}"}

        # Seed demo data into the team workspace (Alice = admin)
        assert client.post("/api/workspace/seed-demo", headers=h_alice_team).status_code == 200

        # Bob is NOT a member yet -> cannot switch or use X-Workspace-Id!
        assert client.post(f"/api/workspaces/{team_id}/switch", headers=h_bob).status_code == 403
        assert client.get("/api/equipment", headers={**h_bob, "X-Workspace-Id": team_id}).status_code == 403

        # Alice invites Bob as viewer & Carol as reviewer
        inv_b = client.post(f"/api/workspaces/{team_id}/invite", headers=h_alice_team, json={"email": "rbac_bob@plant.io", "role": "viewer"})
        assert inv_b.status_code == 200 and inv_b.json()["role"] == "viewer"
        inv_c = client.post(f"/api/workspaces/{team_id}/invite", headers=h_alice_team, json={"email": "rbac_carol@plant.io", "role": "reviewer"})
        assert inv_c.status_code == 200 and inv_c.json()["role"] == "reviewer"

        # Bob & Carol switch into the shared team workspace
        bob_sw = client.post(f"/api/workspaces/{team_id}/switch", headers=h_bob).json()
        h_bob_team = {"Authorization": f"Bearer {bob_sw['access_token']}"}
        carol_sw = client.post(f"/api/workspaces/{team_id}/switch", headers=h_carol).json()
        h_carol_team = {"Authorization": f"Bearer {carol_sw['access_token']}"}

        # VIEWER checks: read allowed, AI read allowed, mutations + AI delete staging BLOCKED
        assert client.get("/api/equipment", headers=h_bob_team).status_code == 200
        assert client.get("/api/graph", headers=h_bob_team).status_code == 200
        assert client.post("/api/agent/query", headers=h_bob_team, json={"question": "Show me all pumps."}).status_code == 200
        nl_del = client.post("/api/agent/query", headers=h_bob_team, json={"question": "Delete only P-101."}).json()
        assert nl_del["error_category"] == "authorization_failure"
        assert client.post("/api/batches/create", headers=h_bob_team).status_code == 403
        assert client.post(
            "/api/ingestion/preview",
            headers=h_bob_team,
            files={"file": ("v.txt", b"EQUIPMENT DATASHEET\nEquipment: P-99\nType: Pump\n", "text/plain")},
        ).status_code == 403
        assert client.post("/api/records/stage-action", headers=h_bob_team, json={"category": "equipment", "action_type": "delete", "scope": "specific", "target_ids": ["P-101"]}).status_code == 403

        # REVIEWER checks: document preview/batch allowed, admin-only records delete / invite / audit BLOCKED
        rev_prev = client.post(
            "/api/ingestion/preview",
            headers=h_carol_team,
            files={"file": ("r_ds.txt", b"EQUIPMENT DATASHEET\nEquipment: P-701\nType: Pump\nArea: Unit 7\nDesign Pressure: 11 bar\n", "text/plain")},
        )
        assert rev_prev.status_code == 200
        assert client.post("/api/batches/create", headers=h_carol_team).status_code == 200
        assert client.post("/api/records/stage-action", headers=h_carol_team, json={"category": "equipment", "action_type": "delete", "scope": "specific", "target_ids": ["P-101"]}).status_code == 403
        assert client.get("/api/audit", headers=h_carol_team).status_code == 403
        assert client.post(f"/api/workspaces/{team_id}/invite", headers=h_carol_team, json={"email": "rbac_bob@plant.io", "role": "admin"}).status_code == 403

        # Role upgrade + Immediate removal enforcement (existing JWT rejected immediately!)
        assert client.delete(f"/api/workspaces/{team_id}/members/{bob['user']['id']}", headers=h_alice_team).status_code == 200
        assert client.get("/api/equipment", headers=h_bob_team).status_code == 403

        # Carol leaves team cleanly; Alice transfers ownership or deletes team workspace
        assert client.delete(f"/api/workspaces/{team_id}/leave", headers=h_carol_team).status_code == 200
        assert client.delete(f"/api/workspaces/{team_id}", headers=h_alice_team).status_code == 200


def test_edit8_streaming_telemetry_validation_alerts_and_ai_assistant(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.agent.checkpointing import _checkpointer_cache
    from app.database.relate_client import relate_client as singleton_client

    db_path = tmp_path / "e8_tel.rl"
    cp_path = tmp_path / "e8_tel_cp.db"
    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(cp_path))
    monkeypatch.setattr(settings, "gemini_api_key", "")
    _checkpointer_cache.clear()

    with TestClient(app) as client:
        alice = client.post("/api/auth/register", json={"email": "tel_alice@plant.io", "password": "password123", "full_name": "Tel Alice"}).json()
        bob = client.post("/api/auth/register", json={"email": "tel_bob@plant.io", "password": "password123", "full_name": "Tel Bob"}).json()
        h_a = {"Authorization": f"Bearer {alice['access_token']}"}
        h_b = {"Authorization": f"Bearer {bob['access_token']}"}

        assert client.post("/api/workspace/seed-demo", headers=h_a).status_code == 200

        # 1. Invalid timestamp & unknown equipment tag rejected safely
        assert client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"sensor_id": "PT-101", "equipment_id": "P-101", "metric": "pressure", "value": 9.0, "unit": "bar", "timestamp": "bad-ts"},
        ).status_code == 400
        assert client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"sensor_id": "PT-999", "equipment_id": "P-999", "metric": "pressure", "value": 9.0, "unit": "bar", "timestamp": datetime.now(timezone.utc).isoformat()},
        ).status_code == 400

        # 2. Configure threshold rule on P-101 pressure (max 10.0 bar)
        r_rule = client.post(
            "/api/telemetry/rules",
            headers=h_a,
            json={"equipment_id": "P-101", "metric": "pressure", "max_threshold": 10.0, "stale_after_seconds": 60, "severity": "High", "detection_type": "rule_based"},
        )
        assert r_rule.status_code == 200

        t2 = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        t1 = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        t0 = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()

        # Ingest kPa event (800 kPa -> normalized 8.0 bar) + duplicate check
        e1 = client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"source_id": "scada-1", "sensor_id": "PT-101", "equipment_id": "P-101", "metric": "pressure", "value": 800.0, "unit": "kPa", "timestamp": t2},
        )
        assert e1.status_code == 200 and e1.json()["normalized_value"] == 8.0 and e1.json()["normalized_unit"] == "bar"

        e1_dup = client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"source_id": "scada-1", "sensor_id": "PT-101", "equipment_id": "P-101", "metric": "pressure", "value": 800.0, "unit": "kPa", "timestamp": t2},
        )
        assert e1_dup.status_code == 200 and e1_dup.json()["status"] == "duplicate_ignored"

        # Out-of-order event (t1 < t2)
        e_ooo = client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"source_id": "scada-1", "sensor_id": "PT-101", "equipment_id": "P-101", "metric": "pressure", "value": 7.5, "unit": "bar", "timestamp": t1},
        )
        assert e_ooo.status_code == 200 and e_ooo.json()["is_out_of_order"] is True

        # Threshold violation (1250 kPa -> 12.5 bar > 10.0 bar) triggers alert
        e_alert = client.post(
            "/api/telemetry/events",
            headers=h_a,
            json={"source_id": "scada-1", "sensor_id": "PT-101", "equipment_id": "P-101", "metric": "pressure", "value": 1250.0, "unit": "kPa", "timestamp": t0},
        )
        assert e_alert.status_code == 200 and len(e_alert.json()["alerts_triggered"]) == 1
        alert_id = e_alert.json()["alerts_triggered"][0]["alert_id"]

        # CSV import creates stale feed reading for T-101 (15 minutes old > 300s default stale window)
        stale_ts = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        csv_data = f"equipment_id,sensor_id,metric,value,unit,timestamp\nT-101,LT-101,level,62.4,%,{stale_ts}\n".encode("utf-8")
        csv_res = client.post("/api/telemetry/import-csv", headers=h_a, files={"file": ("hist.csv", csv_data, "text/csv")})
        assert csv_res.status_code == 200 and csv_res.json()["ingested"] == 1

        # Acknowledge pressure alert
        ack = client.post(f"/api/telemetry/alerts/{alert_id}/acknowledge", headers=h_a, json={"status": "acknowledged", "note": "Verified on field gauge"})
        assert ack.status_code == 200 and ack.json()["status"] == "acknowledged"

        # AI Assistant answers live & stale telemetry queries backed by real timestamps and units
        q1 = client.post("/api/agent/query", headers=h_a, json={"question": "What is the current pressure of P-101?"})
        assert q1.status_code == 200 and "12.5 bar" in q1.json()["answer"]

        q2 = client.post("/api/agent/query", headers=h_a, json={"question": "Is T-101 telemetry stale?"})
        assert q2.status_code == 200 and "stale" in q2.json()["answer"].lower()

        # Workspace isolation: Bob sees zero telemetry or alerts from Alice
        assert client.get("/api/telemetry/summary", headers=h_b).json()["summaries"] == []
        assert client.get("/api/telemetry/alerts", headers=h_b).json() == []


def test_upgrade_evidence_provenance_multi_source_and_status(tmp_path: Path, monkeypatch):
    """Phase 2: Multi-source (:Evidence) nodes preserved for nodes & relationships + RBAC status updates."""
    db_path = tmp_path / "provenance.rl"
    ckpt_path = tmp_path / "provenance_ckpt.db"
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(ckpt_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(batch_manager, "_explicit_path", ckpt_path)

    with TestClient(app) as client:
        reg_a = client.post(
            "/api/auth/register",
            json={"email": "prov_admin@plant.io", "password": "password123", "full_name": "Prov Admin"},
        )
        reg_v = client.post(
            "/api/auth/register",
            json={"email": "prov_viewer@plant.io", "password": "password123", "full_name": "Prov Viewer"},
        )
        h_admin = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        h_view = {"Authorization": f"Bearer {reg_v.json()['access_token']}"}

        # Admin creates team & adds Viewer
        team = client.post("/api/workspaces", headers=h_admin, json={"name": "Prov Team"}).json()
        twid = team["user"]["workspace_id"]
        h_admin_team = {"Authorization": f"Bearer {team['access_token']}"}
        client.post(f"/api/workspaces/{twid}/invite", headers=h_admin_team, json={"email": "prov_viewer@plant.io", "role": "viewer"})
        h_view_team = {**h_view, "X-Workspace-Id": twid}

        # Doc A establishes verified relationship P-501 -> CONNECTED_TO -> T-501
        doc_a = b"Equipment:\nP-501 - Charge Pump\nT-501 - Feed Tank\nP-501 discharges to T-501 via L-501.\n"
        prev_a = client.post("/api/ingestion/preview", headers=h_admin_team, files={"file": ("doc_a.txt", doc_a, "text/plain")}).json()
        assert len(prev_a["document_checksum"]) == 64
        for e in prev_a["entities"]:
            e["approval_status"] = "approved"
        for r in prev_a["relationships"]:
            r["approval_status"] = "approved"
            r["verified"] = True
            r["include"] = True
        conf_a = client.post(
            "/api/ingestion/confirm",
            headers=h_admin_team,
            json={
                "document_id": prev_a["document_id"],
                "filename": prev_a["filename"],
                "document_type": prev_a["document_type"],
                "source_path": prev_a["source_path"],
                "extracted_text": prev_a["extracted_text"],
                "document_checksum": prev_a["document_checksum"],
                "entities": prev_a["entities"],
                "relationships": prev_a["relationships"],
            },
        )
        assert conf_a.status_code == 200 and conf_a.json()["ingested_relationships"] >= 1

        # Doc B corroborates the exact same fact from an independent source without overwriting Doc A
        doc_b = b"P-501 - Charge Pump\nT-501 - Feed Tank\nP-501 connected to T-501 via line L-501.\n"
        prev_b = client.post("/api/ingestion/preview", headers=h_admin_team, files={"file": ("doc_b.txt", doc_b, "text/plain")}).json()
        for e in prev_b["entities"]:
            e["approval_status"] = "approved"
        for r in prev_b["relationships"]:
            r["approval_status"] = "approved"
            r["verified"] = True
            r["include"] = True
        conf_b = client.post(
            "/api/ingestion/confirm",
            headers=h_admin_team,
            json={
                "document_id": prev_b["document_id"],
                "filename": prev_b["filename"],
                "document_type": prev_b["document_type"],
                "source_path": prev_b["source_path"],
                "extracted_text": prev_b["extracted_text"],
                "document_checksum": prev_b["document_checksum"],
                "entities": prev_b["entities"],
                "relationships": prev_b["relationships"],
            },
        )
        assert conf_b.status_code == 200

        evs = client.get("/api/evidence", headers=h_admin_team, params={"target_type": "relationship"}).json()
        sources = {ev["source_document"] for ev in evs}
        assert "doc_a.txt" in sources and "doc_b.txt" in sources
        assert all(ev["reviewer_id"] == reg_a.json()["user"]["id"] for ev in evs)
        assert all(len(ev["document_checksum"]) == 64 for ev in evs)

        # Viewer cannot change evidence verification status (403); Admin can
        ev_id = evs[0]["id"]
        denied = client.post(f"/api/evidence/{ev_id}/status", headers=h_view_team, json={"verification_status": "conflicting"})
        assert denied.status_code == 403
        upd = client.post(f"/api/evidence/{ev_id}/status", headers=h_admin_team, json={"verification_status": "superseded", "note": "Replaced by PID Rev 2"})
        assert upd.status_code == 200 and upd.json()["verification_status"] == "superseded"


def test_upgrade_explainable_investigation_impact_and_memory_summary(tmp_path: Path, monkeypatch):
    """Phases 3, 4 & 7: Structured investigation payload, impact separation & multi-turn thread summary."""
    db_path = tmp_path / "explain.rl"
    ckpt_path = tmp_path / "explain_ckpt.db"
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(ckpt_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(batch_manager, "_explicit_path", ckpt_path)

    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"email": "impact@plant.io", "password": "password123", "full_name": "Impact Eng"})
        h = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        client.post("/api/workspace/seed-demo", headers=h)

        # Turn 1: Industrial failure impact analysis
        r1 = client.post("/api/agent/query", headers=h, json={"question": "What happens if Pump P-101 fails?"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert len(d1["executed_queries"]) >= 1
        assert all(q["cypher"] for q in d1["executed_queries"])
        assert any(ent["id"] == "P-101" for ent in d1["referenced_entities"])
        assert d1["confidence"]["overall_status"] in {"verified", "partial_evidence"}
        assert d1["impact_report"] is not None
        assert "verified_relationships" in d1["impact_report"]
        assert "inferred_potential_impacts" in d1["impact_report"]
        assert "unknown_or_unverified_connections" in d1["impact_report"]
        assert "does not prove operational failure" in d1["answer"].lower() or "inferred" in d1["answer"].lower()

        # Direct impact endpoint also honors max_depth clamp
        imp = client.get("/api/impact/P-101", headers=h, params={"max_depth": 2})
        assert imp.status_code == 200 and imp.json()["impact_report"]["max_depth"] == 2

        # Turn 2 in same thread resolves pronoun & builds conversation_summary
        r2 = client.post(
            "/api/agent/query",
            headers=h,
            json={"question": "What about its maintenance history?", "thread_id": d1["thread_id"]},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["conversation_turns"] >= 2
        assert "P-101" in d2["conversation_summary"]
        assert "M-0001" in d2["answer"] or "vibration" in d2["answer"].lower()


def test_upgrade_knowledge_health_gaps_and_conflict_resolution(tmp_path: Path, monkeypatch):
    """Phases 5, 6 & 9: Real Knowledge Health math, clickable metric items & human conflict resolution."""
    db_path = tmp_path / "khealth.rl"
    ckpt_path = tmp_path / "khealth_ckpt.db"
    from app.database.relate_client import relate_client as singleton_client
    from app.database.graph_store import upsert_equipment_statements, upsert_relationship_statements, upsert_specification_statements
    from app.services.batch_service import batch_manager

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(ckpt_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(batch_manager, "_explicit_path", ckpt_path)

    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"email": "kh@plant.io", "password": "password123", "full_name": "KH Admin"})
        h = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        ws_id = reg.json()["user"]["workspace_id"]
        client.post("/api/workspace/seed-demo", headers=h)

        # Insert an orphan equipment missing specs, an unverified edge missing evidence, and a spec conflict
        stmts = []
        stmts.extend(upsert_equipment_statements(plant_id="PLANT-01", eq_id="V-901", name="Orphan Valve", equipment_type="Valve", location="", specifications={}, workspace_id=ws_id))
        stmts.extend(upsert_relationship_statements(source_id="P-101", target_id="V-901", rel_type="CONNECTED_TO", evidence="", source_document="", confidence="uncertain", verified=False, workspace_id=ws_id))
        stmts.extend(upsert_specification_statements(spec_id="SPEC-P101-V1", equipment_id="P-101", spec_key="capacity_m3_hr", value="100", source_document="ds_v1.pdf", version=1, status="active", workspace_id=ws_id))
        stmts.extend(upsert_specification_statements(spec_id="SPEC-P101-V2", equipment_id="P-101", spec_key="capacity_m3_hr", value="120", source_document="ds_v2.pdf", version=2, status="pending_conflict", workspace_id=ws_id))
        singleton_client.execute_write_batch(stmts)

        kh = client.get("/api/knowledge-health", headers=h)
        assert kh.status_code == 200
        khj = kh.json()
        assert khj["counts"]["total_entities"] == 8
        assert khj["counts"]["equipment_without_specifications"] >= 1
        assert khj["counts"]["relationships_missing_evidence"] >= 1
        assert khj["counts"]["unverified_relationships"] >= 1
        assert khj["counts"]["unresolved_conflicts"] >= 1
        assert len(khj["integrity_metrics"]) == 6

        drill = client.get("/api/knowledge-health/metric/equipment_without_specifications", headers=h)
        assert drill.status_code == 200
        assert any(it["id"] == "V-901" for it in drill.json()["items"])

        confs = client.get("/api/conflicts", headers=h).json()
        target_conf = next(c for c in confs if c["equipment_id"] == "P-101" and c["property_name"] == "capacity_m3_hr")
        assert target_conf["conflict_status"] == "unresolved"

        # Agent queries for knowledge gaps & conflicts
        q_gap = client.post("/api/agent/query", headers=h, json={"question": "Show workspace knowledge gaps and missing evidence"})
        assert q_gap.status_code == 200 and "Total Equipment" in q_gap.json()["answer"]

        q_conf = client.post("/api/agent/query", headers=h, json={"question": "Show unresolved specification conflicts"})
        assert q_conf.status_code == 200 and "P-101" in q_conf.json()["answer"]

        # Human resolution updates Relate & clears unresolved conflict
        res = client.post(
            f"/api/conflicts/{target_conf['id']}/resolve",
            headers=h,
            json={"resolution": "accept_incoming", "note": "Verified rev 2 impeller curve"},
        )
        assert res.status_code == 200 and res.json()["conflict_status"] == "resolved_superseded" or res.json()["verification_status"] == "verified"
        confs_after = client.get("/api/conflicts", headers=h).json()
        assert all(c["conflict_status"] != "unresolved" for c in confs_after if c["id"] == target_conf["id"])


def test_upgrade_judge_mode_isolation_and_relate_recovery(tmp_path: Path, monkeypatch):
    """Phases 8 & 9: Isolated Judge Mode scenarios + Relate hard-termination persistence recovery."""
    import subprocess
    import signal

    db_path = tmp_path / "judge.rl"
    ckpt_path = tmp_path / "judge_ckpt.db"
    from app.database.relate_client import relate_client as singleton_client
    from app.services.batch_service import batch_manager

    monkeypatch.setattr(singleton_client, "db_path", db_path)
    monkeypatch.setattr(settings, "relate_db_path", str(db_path))
    monkeypatch.setattr(settings, "checkpoint_db_path", str(ckpt_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(batch_manager, "_explicit_path", ckpt_path)

    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"email": "judge@plant.io", "password": "password123", "full_name": "Hackathon Judge"})
        h = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # User workspace starts empty; setup Judge Mode stays completely isolated
        setup_res = client.post("/api/judge/setup", headers=h)
        assert setup_res.status_code == 200
        judge_ws = setup_res.json()["judge_workspace_id"]
        assert judge_ws != reg.json()["user"]["workspace_id"]
        assert client.get("/api/equipment", headers=h).json() == []

        scenarios = client.get("/api/judge/scenarios", headers=h).json()
        assert len(scenarios) == 5

        for sc in scenarios:
            run_res = client.post(f"/api/judge/run/{sc['id']}", headers=h)
            assert run_res.status_code == 200
            body = run_res.json()
            assert body["judge_workspace_id"] == judge_ws
            assert body["agent_result"]["answer"].strip()

        # Verify conflict + knowledge_health scenarios returned live backend findings
        c_run = client.post("/api/judge/run/document_conflict_analysis", headers=h).json()
        assert len(c_run["conflicts"]) >= 1
        k_run = client.post("/api/judge/run/knowledge_gap_detection", headers=h).json()
        assert k_run["knowledge_health"]["counts"]["total_entities"] >= 7

    # Relate hard-termination recovery test (commit, SIGKILL subprocess, verify persisted nodes on reopen)
    crash_db = tmp_path / "hard_term.rl"
    writer_code = f"""
import relate, os, signal
conn = relate.connect({repr(str(crash_db))})
conn.autocommit = False
conn.execute("CREATE (e:Equipment {{ws_key: 'W::P-999', id: 'P-999', workspace_id: 'W', name: 'Committed Pump'}})")
conn.commit()
conn.close()
os.kill(os.getpid(), signal.SIGKILL)
"""
    proc = subprocess.run([sys.executable, "-c", writer_code], capture_output=True)
    assert proc.returncode == -signal.SIGKILL or proc.returncode != 0

    reopen = RelateClient(crash_db)
    rows = reopen.execute_read("MATCH (e:Equipment {id: 'P-999'}) RETURN e.name AS name")
    assert rows == [{"name": "Committed Pump"}]


def test_spa_static_serving_and_fresh_store_init(tmp_path: Path, monkeypatch):
    """Single-container deployment: fresh empty Relate store init returns /api/health=200 & SPA routes cleanly."""
    fresh_db = tmp_path / "fresh_deploy.rl"
    from app.database.relate_client import relate_client as singleton_client

    monkeypatch.setattr(singleton_client, "db_path", fresh_db)
    monkeypatch.setattr(settings, "relate_db_path", str(fresh_db))

    # Same pre-boot init run in Dockerfile CMD
    if not singleton_client.store_exists():
        singleton_client.execute_write_batch([])

    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["status"] == "connected"
        assert h.json()["node_count"] == 0

        # Unknown /api path must return JSON 404, not SPA HTML
        missing_api = client.get("/api/does-not-exist")
        assert missing_api.status_code == 404

        docs = client.get("/docs")
        assert docs.status_code == 200

        # If frontend/dist is built, root & SPA fallback serve index.html
        if (PROJECT_ROOT / "frontend" / "dist" / "index.html").is_file():
            root_res = client.get("/")
            assert root_res.status_code == 200
            assert "text/html" in root_res.headers.get("content-type", "")
            spa_res = client.get("/graph-explorer")
            assert spa_res.status_code == 200
            assert "text/html" in spa_res.headers.get("content-type", "")
