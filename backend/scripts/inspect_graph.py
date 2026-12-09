"""Inspect the persistent Relate graph database and verify traversal & persistence."""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.database.relate_client import RelateClient


def inspect_database(db_path: Path | None = None) -> None:
    target = db_path or settings.db_file
    client = RelateClient(target)

    print("=== PlantGraph AI — Relate Graph Inspection ===")
    print(f"Database file: {target} (exists={target.exists()})")

    # 1. Node & relationship counts
    health = client.health_check()
    print(f"Total nodes: {health['node_count']}")
    print(f"Total relationships: {health['relationship_count']}")

    label_rows = client.execute_read(
        "MATCH (n) RETURN labels(n) AS labels, count(n) AS count ORDER BY count DESC"
    )
    print("\nNode counts by label set:")
    for row in label_rows:
        print(f"  - {row['labels']}: {row['count']}")

    rel_rows = client.execute_read(
        "MATCH ()-[r]->() RETURN type(r) AS rel_type, count(r) AS count ORDER BY count DESC"
    )
    print("\nRelationship counts by type:")
    for row in rel_rows:
        print(f"  - {row['rel_type']}: {row['count']}")

    # 2. List equipment
    eq_rows = client.execute_read(
        """
        MATCH (e:Equipment)
        RETURN coalesce(e.workspace_id, 'default') AS ws, e.id AS id, e.name AS name,
               e.equipment_type AS type, e.location AS location, e.status AS status
        ORDER BY ws, e.id
        """
    )
    print(f"\nEquipment ({len(eq_rows)}):")
    for row in eq_rows:
        print(f"  - [{row['ws']}] {row['id']} | {row['type']} | {row['name']} | {row['location']} | {row['status']}")

    # 3. List maintenance records
    mr_rows = client.execute_read(
        """
        MATCH (m:MaintenanceRecord)
        RETURN coalesce(m.workspace_id, 'default') AS ws, m.id AS id, m.equipment_id AS eq,
               m.severity AS severity, m.status AS status, m.reported_date AS date, m.issue AS issue
        ORDER BY ws, m.id
        """
    )
    print(f"\nMaintenance Records ({len(mr_rows)}):")
    for row in mr_rows:
        print(
            f"  - [{row['ws']}] {row['id']} | {row['eq']} | {row['severity']} | {row['status']} | "
            f"{row['date']} | {row['issue']}"
        )

    # 4. Sample traversal: Pumps connected to T-101 + maintenance status
    demo_rows = client.execute_read(
        """
        MATCH (t:Equipment {id: $tank_id})-[r:FEEDS|DISCHARGES_TO|CONNECTED_TO*1..3]-(p:Pump)
        OPTIONAL MATCH (p)-[:HAS_MAINTENANCE_RECORD]->(m:MaintenanceRecord)
        RETURN t.id AS tank_id, p.id AS pump_id, p.name AS pump_name,
               [rel IN r | type(rel)] AS path_rels,
               m.id AS record_id, m.severity AS severity, m.status AS status, m.issue AS issue
        ORDER BY p.id
        """,
        {"tank_id": "T-101"},
    )
    print("\nDemo Traversal — Pumps connected to Tank T-101 and their maintenance status:")
    for row in demo_rows:
        print(
            f"  - {row['tank_id']} -> {row['pump_id']} ({row['pump_name']}) via {row['path_rels']} | "
            f"Record {row['record_id']}: [{row['status']} / {row['severity']}] {row['issue']}"
        )

    # 5. Reconnect check to confirm persistence across sessions
    reconnect_client = RelateClient(target)
    recheck = reconnect_client.execute_read(
        "MATCH (t:Tank {id: 'T-101'})-[:FEEDS]->(p:Pump)-[:DISCHARGES_TO]->(f:Filter) "
        "RETURN t.id AS tank, p.id AS pump, f.id AS filter ORDER BY p.id"
    )
    print(f"\nPersistence Reconnect Verification (T-101 -> Pump -> Filter): {len(recheck)} paths")
    for row in recheck:
        print(f"  - {row['tank']} -> {row['pump']} -> {row['filter']}")


if __name__ == "__main__":
    inspect_database()
