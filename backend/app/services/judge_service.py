from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List

from app.agent.graph_agent import run_agent_query
from app.config import settings
from app.database.graph_store import (
    list_evidence_claims,
    supersede_specification_statement,
    upsert_document_statements,
    upsert_equipment_statements,
    upsert_evidence_statements,
    upsert_hazop_statements,
    upsert_relationship_statements,
    upsert_specification_statements,
)
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    JudgeRunResponse,
    JudgeScenarioInfo,
)
from app.services.knowledge_health import compute_knowledge_health, list_workspace_conflicts


def get_judge_workspace_id(user_id: str) -> str:
    digest = hashlib.sha1(user_id.encode("utf-8")).hexdigest()[:10]
    return f"WS-JUDGE-{digest}"


JUDGE_SCENARIOS: List[JudgeScenarioInfo] = [
    JudgeScenarioInfo(
        id="equipment_investigation",
        title="1. Equipment Investigation",
        category="Graph Traversal & Maintenance Join",
        question="Find all pumps connected to Tank T-101 and identify which pumps have maintenance issues.",
        description="Traces live Relate topology from T-101, joins MaintenanceRecord nodes, verifies source documents, and correctly excludes unconnected pumps (P-201 on TK-201).",
        what_it_proves=[
            "Multi-hop Relate graph traversal without external Neo4j server",
            "Read-only parameterized Cypher enforcement",
            "Exact distinction between connected (P-101, P-102) and unconnected (P-201) assets",
        ],
    ),
    JudgeScenarioInfo(
        id="failure_impact_analysis",
        title="2. Industrial Failure Impact Analysis",
        category="Impact Intelligence Engine",
        question="What happens if Pump P-101 fails?",
        description="Separates verified downstream/upstream Relate paths, maintenance/HAZOP safeguards (PSV-101), inferred potential impacts, and unverified connections.",
        what_it_proves=[
            "Cycle-safe multi-hop upstream & downstream impact traversal",
            "Strict separation of verified topology vs inferred potential failure impact",
            "Combined HAZOP safeguard & active maintenance ticket correlation",
        ],
    ),
    JudgeScenarioInfo(
        id="knowledge_gap_detection",
        title="3. Knowledge Gap & Integrity Detection",
        category="Knowledge Health Engine",
        question="Show workspace knowledge gaps, missing evidence, and orphaned or incomplete equipment.",
        description="Computes transparent numerator/denominator integrity metrics and flags equipment missing specs, orphaned nodes, and unverified links directly from Relate.",
        what_it_proves=[
            "Zero hardcoded trust scores — every metric has an exact formula",
            "Identifies missing specifications, missing evidence, and unverified connections",
            "Entity-level drill-down to remediate gaps safely",
        ],
    ),
    JudgeScenarioInfo(
        id="document_conflict_analysis",
        title="4. Document Conflict & Revision Analysis",
        category="Contradiction Detection",
        question="Show unresolved specification conflicts and compare datasheet versions for P-101.",
        description="Detects cross-version specification contradictions (e.g. P-101 capacity 100 m³/hr v1 vs 120 m³/hr v2) without auto-overwriting verified values.",
        what_it_proves=[
            "Never blindly treats latest document revision as authoritative",
            "Preserves versioned EngineeringSpecification history",
            "Auditable human conflict resolution (keep existing / accept incoming / supersede)",
        ],
    ),
    JudgeScenarioInfo(
        id="evidence_traceability",
        title="5. End-to-End Evidence Traceability",
        category="Provenance Engine",
        question="Show evidence traceability and provenance records for T-101 feeds P-101.",
        description="Traces multi-source (:Evidence) nodes attached to both equipment nodes and process relationships, including document version, page, extraction method, and reviewer.",
        what_it_proves=[
            "Relationships carry independent multi-source provenance (:Evidence) nodes",
            "Co-occurrence in a document never implies an unverified edge",
            "Full auditability: document ID, checksum, page number, verification status, reviewer",
        ],
    ),
]


def setup_judge_workspace(
    *,
    user_id: str,
    client: RelateClient = relate_client,
) -> Dict[str, Any]:
    """Create and seed an isolated Judge Mode workspace separate from user workspaces."""
    from scripts.seed_dataset import seed_database

    judge_ws_id = get_judge_workspace_id(user_id)
    now = datetime.now(timezone.utc).isoformat()

    # Ensure isolated judge workspace & membership exist in Relate
    client.execute_write_batch(
        [
            (
                """
                MERGE (w:Workspace {id: $ws_id})
                SET w.name = 'Judge Mode Benchmark Sandbox',
                    w.workspace_type = 'judge_sandbox',
                    w.owner_user_id = $uid,
                    w.created_at = coalesce(w.created_at, $now)
                WITH w
                OPTIONAL MATCH (u:User {id: $uid})
                FOREACH (_ IN CASE WHEN u IS NOT NULL THEN [1] ELSE [] END |
                    MERGE (u)-[r:MEMBER_OF]->(w)
                    SET r.role = 'admin', r.joined_at = coalesce(r.joined_at, $now)
                )
                """,
                {"ws_id": judge_ws_id, "uid": user_id, "now": now},
            )
        ]
    )

    seed_res = seed_database(
        db_path=client.db_path,
        sample_dir=settings.sample_data_path,
        workspace_id=judge_ws_id,
        include_evidence=True,
    )

    # Enrich judge workspace with:
    # 1) Secondary corroborating source on T-101 -> FEEDS -> P-101
    # 2) HAZOP safeguard on P-101
    # 3) Version 1 (100 m³/hr) vs pending Version 2 (120 m³/hr) capacity conflict on P-101
    # 4) An incomplete/unverified auxiliary gap item (V-204) to prove Knowledge Health & Gap Detection
    stmts: List[Any] = []
    stmts.extend(
        upsert_document_statements(
            doc_id="DOC-JUDGE-P101-DS-V2",
            filename="pump_datasheet_P101_rev2.txt",
            document_type="datasheet",
            extracted_text="Revision 2 Datasheet for Pump P-101. Rated capacity updated to 120 m3/hr; Suction fed from T-101 via L-101.",
            source_path="judge_synthetic://pump_datasheet_P101_rev2.txt",
            mentioned_equipment_ids=["P-101", "T-101"],
            workspace_id=judge_ws_id,
            processing_status="ingested",
            document_version=2,
            document_checksum=hashlib.sha256(b"judge-p101-rev2").hexdigest(),
        )
    )
    stmts.extend(
        upsert_specification_statements(
            spec_id="SPEC-P-101-capacity_m3_hr-v1",
            equipment_id="P-101",
            spec_key="capacity_m3_hr",
            value="100 m3/hr",
            source_document="pump_datasheet_P101.txt",
            version=1,
            page=1,
            evidence="Baseline design flow rate: 100 m3/hr",
            status="active",
            workspace_id=judge_ws_id,
        )
    )
    stmts.extend(
        upsert_specification_statements(
            spec_id="SPEC-P-101-capacity_m3_hr-v2-conflict",
            equipment_id="P-101",
            spec_key="capacity_m3_hr",
            value="120 m3/hr",
            source_document="pump_datasheet_P101_rev2.txt",
            version=2,
            page=2,
            evidence="Rev 2 uprated impeller specification: capacity = 120 m3/hr",
            status="pending_conflict",
            workspace_id=judge_ws_id,
        )
    )
    stmts.extend(
        upsert_hazop_statements(
            hazop_id="HAZ-JUDGE-101",
            process_node="Node-1 Feed Pumping (T-101 -> P-101)",
            equipment_id="P-101",
            deviation="High Vibration / Blocked Discharge",
            hazard="Seal rupture and high discharge pressure",
            cause="Bearing wear or closed discharge valve V-101",
            consequence="Potential loss of primary containment",
            safeguard="Pressure Safety Valve PSV-101 and high-vibration trip interlock",
            recommendation="Inspect bearing housing vibration prior to continuous duty",
            severity="High",
            source_document="synthetic_pid_drawing.pdf",
            page=1,
            evidence="HAZOP Study Node-1 safeguard PSV-101 protects P-101 discharge header.",
            workspace_id=judge_ws_id,
        )
    )
    # Multi-source evidence corroborating T-101 -> FEEDS -> P-101 from a second source
    stmts.extend(
        upsert_evidence_statements(
            workspace_id=judge_ws_id,
            target_type="relationship",
            target_id="T-101->FEEDS->P-101->L-101",
            target_label="T-101 -> FEEDS -> P-101",
            source_document_id="DOC-JUDGE-P101-DS-V2",
            source_document="pump_datasheet_P101_rev2.txt",
            document_version=2,
            page_number=1,
            extracted_text="Suction nozzle N1 connected to Raw Water Tank T-101 via line L-101.",
            extraction_method="datasheet_parser",
            confidence_label="verified",
            verification_status="verified",
            reviewer_id=user_id,
            document_checksum=hashlib.sha256(b"judge-p101-rev2").hexdigest(),
        )
    )
    # Intentional gap node & unverified connection so Knowledge Gap Detection & Impact separation shine honestly
    stmts.extend(
        upsert_equipment_statements(
            plant_id="PLANT-01",
            eq_id="V-204",
            name="Auxiliary Bypass Valve (Gap Demo)",
            equipment_type="Valve",
            description="Valve V-204 without imported datasheet specifications.",
            status="Operational",
            location="",
            specifications={},
            source_document="pump_datasheet_P101_rev2.txt",
            workspace_id=judge_ws_id,
            confidence="medium",
            review_status="pending",
        )
    )
    stmts.extend(
        upsert_relationship_statements(
            source_id="P-101",
            target_id="V-204",
            rel_type="CONNECTED_TO",
            line_tag="L-204-UNVERIFIED",
            evidence="",
            source_document="",
            confidence="uncertain",
            verified=False,
            plant_id="PLANT-01",
            workspace_id=judge_ws_id,
            review_status="pending",
        )
    )

    client.execute_write_batch(stmts)
    return {
        "judge_workspace_id": judge_ws_id,
        "status": "ready",
        "scenarios": [s.model_dump() for s in JUDGE_SCENARIOS],
        "seed_totals": seed_res.get("graph_totals", {}),
    }


def list_judge_scenarios() -> List[JudgeScenarioInfo]:
    return JUDGE_SCENARIOS


def run_judge_scenario(
    *,
    scenario_id: str,
    user_id: str,
    client: RelateClient = relate_client,
) -> JudgeRunResponse:
    scenario = next((s for s in JUDGE_SCENARIOS if s.id == scenario_id), None)
    if scenario is None:
        raise ValueError(f"Unknown judge scenario '{scenario_id}'.")

    judge_ws_id = get_judge_workspace_id(user_id)
    # Auto-initialize isolated judge workspace if missing
    existing_eq = client.execute_read(
        "MATCH (e:Equipment {workspace_id: $ws}) RETURN count(e) AS cnt",
        {"ws": judge_ws_id},
    ) if client.store_exists() else []
    if not existing_eq or int(existing_eq[0].get("cnt") or 0) == 0:
        setup_judge_workspace(user_id=user_id, client=client)

    agent_res = run_agent_query(
        scenario.question,
        client=client,
        workspace_id=judge_ws_id,
        user_id=user_id,
        user_role="admin",
        thread_id=f"judge-{scenario_id}",
    )

    kh = None
    confs = []
    ev_samples = []

    if scenario_id == "knowledge_gap_detection":
        kh = compute_knowledge_health(workspace_id=judge_ws_id, client=client)
    elif scenario_id == "document_conflict_analysis":
        confs = list_workspace_conflicts(workspace_id=judge_ws_id, client=client)
    elif scenario_id == "evidence_traceability":
        ev_samples = list_evidence_claims(workspace_id=judge_ws_id, client=client)[:20]

    return JudgeRunResponse(
        scenario=scenario,
        judge_workspace_id=judge_ws_id,
        agent_result=agent_res,
        knowledge_health=kh,
        conflicts=confs,
        evidence_samples=ev_samples,
    )
