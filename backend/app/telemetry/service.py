from __future__ import annotations

import csv
import importlib.util
import io
import json
import math
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.config import settings
from app.database.graph_store import list_equipment
from app.database.relate_client import RelateClient, relate_client
from app.schemas.models import (
    TelemetryAlertAckRequest,
    TelemetryConnectorCreate,
    TelemetryEventIngest,
    TelemetryMappingReviewRequest,
    TelemetryRuleCreate,
)


class TelemetryError(ValueError):
    """Raised when telemetry ingestion, mapping, or configuration fails validation."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_ts(raw: str) -> datetime:
    cleaned = (raw or "").strip()
    if not cleaned:
        raise TelemetryError("Telemetry timestamp is required.")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise TelemetryError(f"Invalid ISO-8601 timestamp '{raw}'.") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if dt > now + timedelta(minutes=5):
        raise TelemetryError(f"Timestamp '{raw}' is too far in the future.")
    return dt.astimezone(timezone.utc)


def normalize_unit(metric: str, value: float, unit: str) -> Tuple[float, str]:
    u = (unit or "").strip()
    ul = u.lower()
    if ul in ("kpa",):
        return round(value / 100.0, 4), "bar"
    if ul in ("psi", "psig"):
        return round(value * 0.0689476, 4), "bar"
    if ul in ("degf", "°f", "f") and "temp" in (metric or "").lower():
        return round((value - 32.0) * 5.0 / 9.0, 4), "degC"
    if ul in ("degc", "°c", "c"):
        return round(value, 4), "degC"
    if ul in ("m3/s",):
        return round(value * 3600.0, 4), "m3/h"
    return round(value, 4), u


class TelemetryService:
    """Persistent SQLite time-series + anomaly engine linked to verified Relate equipment tags."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._explicit_path = db_path
        self._lock = threading.RLock()

    @property
    def db_path(self) -> Path:
        return Path(self._explicit_path) if self._explicit_path else settings.checkpoint_file

    def _connect(self) -> sqlite3.Connection:
        p = self.db_path
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_connectors (
                connector_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                name TEXT NOT NULL,
                connector_type TEXT NOT NULL,
                endpoint_url TEXT,
                poll_interval_seconds INTEGER NOT NULL DEFAULT 60,
                config_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'configured',
                last_error TEXT,
                last_event_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_mappings (
                mapping_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                equipment_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                unit TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'verified',
                conflict_note TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_tmap_sensor
            ON telemetry_mappings(workspace_id, sensor_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_events (
                event_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                equipment_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                value REAL NOT NULL,
                unit TEXT NOT NULL,
                normalized_value REAL NOT NULL,
                normalized_unit TEXT NOT NULL,
                event_timestamp TEXT NOT NULL,
                ingested_at TEXT NOT NULL,
                is_out_of_order INTEGER NOT NULL DEFAULT 0,
                idempotency_key TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_tevent_idem
            ON telemetry_events(workspace_id, idempotency_key)
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tevent_eq_ts ON telemetry_events(workspace_id, equipment_id, event_timestamp DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_rules (
                rule_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                equipment_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                min_threshold REAL,
                max_threshold REAL,
                max_delta REAL,
                stale_after_seconds INTEGER NOT NULL DEFAULT 300,
                severity TEXT NOT NULL DEFAULT 'High',
                detection_type TEXT NOT NULL DEFAULT 'rule_based',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_alerts (
                alert_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                rule_id TEXT,
                equipment_id TEXT NOT NULL,
                sensor_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                value REAL,
                unit TEXT,
                threshold_info TEXT,
                severity TEXT NOT NULL,
                detection_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                message TEXT NOT NULL,
                source_id TEXT,
                event_timestamp TEXT NOT NULL,
                acknowledged_by TEXT,
                acknowledged_at TEXT,
                ack_note TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        return conn

    def _link_stream_in_relate(
        self,
        *,
        workspace_id: str,
        equipment_id: str,
        sensor_id: str,
        metric: str,
        unit: str,
        source_id: str,
        client: RelateClient,
    ) -> None:
        """Store only a lightweight metadata reference node in Relate (never raw time-series)."""
        if not client.store_exists():
            return
        stream_id = f"TEL-{equipment_id}-{sensor_id}"
        ws_key = f"{workspace_id}::{stream_id}"
        client.execute_write_batch(
            [
                (
                    """
                    MERGE (t:TelemetryStream {ws_key: $ws_key})
                    SET t.id = $id,
                        t.workspace_id = $workspace_id,
                        t.equipment_id = $equipment_id,
                        t.sensor_id = $sensor_id,
                        t.metric = $metric,
                        t.unit = $unit,
                        t.source_id = $source_id
                    """,
                    {
                        "ws_key": ws_key,
                        "id": stream_id,
                        "workspace_id": workspace_id,
                        "equipment_id": equipment_id,
                        "sensor_id": sensor_id,
                        "metric": metric,
                        "unit": unit,
                        "source_id": source_id,
                    },
                ),
                (
                    """
                    MATCH (e:Equipment {id: $equipment_id, workspace_id: $workspace_id}),
                          (t:TelemetryStream {ws_key: $ws_key})
                    MERGE (e)-[:HAS_TELEMETRY_STREAM]->(t)
                    """,
                    {"equipment_id": equipment_id, "workspace_id": workspace_id, "ws_key": ws_key},
                ),
            ]
        )

    def _ensure_builtin_connectors(self, conn: sqlite3.Connection, workspace_id: str) -> None:
        now = _now_iso()
        defaults = [
            (f"CON-HTTP-{workspace_id[-6:]}", "HTTP Push API (/api/telemetry/events)", "http_push", "/api/telemetry/events", "connected"),
            (f"CON-CSV-{workspace_id[-6:]}", "CSV Historical Importer", "csv_import", "/api/telemetry/import-csv", "ready"),
        ]
        for cid, name, ctype, url, st in defaults:
            conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_connectors (
                    connector_id, workspace_id, name, connector_type, endpoint_url,
                    poll_interval_seconds, config_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 60, '{}', ?, ?)
                """,
                (cid, workspace_id, name, ctype, url, st, now),
            )
        conn.commit()

    def create_connector(
        self,
        *,
        workspace_id: str,
        req: TelemetryConnectorCreate,
    ) -> Dict[str, Any]:
        cid = f"CON-{uuid.uuid4().hex[:8].upper()}"
        now = _now_iso()
        status_str = "configured"
        last_err: Optional[str] = None

        if req.connector_type == "mqtt" and importlib.util.find_spec("paho") is None:
            status_str = "dependency_unavailable"
            last_err = "Optional package 'paho-mqtt' is not installed in backend environment."
        elif req.connector_type == "opcua" and importlib.util.find_spec("asyncua") is None:
            status_str = "dependency_unavailable"
            last_err = "Optional package 'asyncua' is not installed in backend environment."
        elif req.connector_type in ("http_push", "csv_import"):
            status_str = "connected"

        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO telemetry_connectors (
                        connector_id, workspace_id, name, connector_type, endpoint_url,
                        poll_interval_seconds, config_json, status, last_error, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        workspace_id,
                        req.name.strip(),
                        req.connector_type,
                        req.endpoint_url,
                        req.poll_interval_seconds,
                        json.dumps(req.config or {}),
                        status_str,
                        last_err,
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM telemetry_connectors WHERE connector_id = ?",
                    (cid,),
                ).fetchone()
                return dict(row)

    def list_connectors(self, *, workspace_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                self._ensure_builtin_connectors(conn, workspace_id)
                rows = conn.execute(
                    "SELECT * FROM telemetry_connectors WHERE workspace_id = ? ORDER BY created_at ASC",
                    (workspace_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def poll_http_connector(
        self,
        *,
        workspace_id: str,
        connector_id: str,
        client: RelateClient = relate_client,
    ) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM telemetry_connectors WHERE connector_id = ? AND workspace_id = ?",
                    (connector_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise TelemetryError(f"Connector '{connector_id}' not found.")
                if row["connector_type"] != "http_poll" or not row["endpoint_url"]:
                    raise TelemetryError("Only 'http_poll' connectors with endpoint_url support polling.")
                url = str(row["endpoint_url"])

        try:
            resp = httpx.get(url, timeout=10.0)
            resp.raise_for_status()
            payload = resp.json()
            items = payload if isinstance(payload, list) else payload.get("events", [])
            ingested = 0
            errors: List[str] = []
            for item in items:
                try:
                    ev = TelemetryEventIngest(**item, source_id=connector_id)
                    res = self.ingest_event(workspace_id=workspace_id, event=ev, client=client)
                    if res.get("status") == "ingested":
                        ingested += 1
                except Exception as exc:
                    errors.append(str(exc))
            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE telemetry_connectors SET status = 'connected', last_error = NULL, last_event_at = ? WHERE connector_id = ?",
                        (_now_iso(), connector_id),
                    )
                    conn.commit()
            return {"connector_id": connector_id, "ingested": ingested, "errors": errors}
        except Exception as exc:
            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE telemetry_connectors SET status = 'error', last_error = ? WHERE connector_id = ?",
                        (str(exc), connector_id),
                    )
                    conn.commit()
            raise TelemetryError(f"HTTP poll failed: {exc}") from exc

    def create_rule(
        self,
        *,
        workspace_id: str,
        req: TelemetryRuleCreate,
        client: RelateClient = relate_client,
    ) -> Dict[str, Any]:
        eqs = {eq.id: eq for eq in list_equipment(client, workspace_id=workspace_id)}
        if req.equipment_id not in eqs:
            raise TelemetryError(f"Unknown equipment tag '{req.equipment_id}' in workspace.")
        rid = f"TRULE-{uuid.uuid4().hex[:8].upper()}"
        now = _now_iso()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO telemetry_rules (
                        rule_id, workspace_id, equipment_id, metric, min_threshold,
                        max_threshold, max_delta, stale_after_seconds, severity, detection_type, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        workspace_id,
                        req.equipment_id,
                        req.metric.strip().lower(),
                        req.min_threshold,
                        req.max_threshold,
                        req.max_delta,
                        req.stale_after_seconds,
                        req.severity,
                        req.detection_type,
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM telemetry_rules WHERE rule_id = ?", (rid,)).fetchone()
                return dict(row)

    def list_rules(self, *, workspace_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM telemetry_rules WHERE workspace_id = ? ORDER BY created_at DESC",
                    (workspace_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def list_mappings(self, *, workspace_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM telemetry_mappings WHERE workspace_id = ? ORDER BY updated_at DESC",
                    (workspace_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def review_mapping(
        self,
        *,
        workspace_id: str,
        req: TelemetryMappingReviewRequest,
        client: RelateClient = relate_client,
    ) -> Dict[str, Any]:
        eqs = {eq.id: eq for eq in list_equipment(client, workspace_id=workspace_id)}
        if req.action == "verify" and req.equipment_id not in eqs:
            raise TelemetryError(f"Unknown equipment tag '{req.equipment_id}' in Relate workspace.")
        new_status = "verified" if req.action == "verify" else "rejected"
        now = _now_iso()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE telemetry_mappings
                    SET equipment_id = ?, metric = ?, unit = ?, status = ?, conflict_note = NULL, updated_at = ?
                    WHERE workspace_id = ? AND sensor_id = ?
                    """,
                    (
                        req.equipment_id,
                        req.metric.strip().lower(),
                        req.unit.strip(),
                        new_status,
                        now,
                        workspace_id,
                        req.sensor_id.strip(),
                    ),
                )
                if cur.rowcount == 0:
                    mid = f"TMAP-{uuid.uuid4().hex[:8].upper()}"
                    conn.execute(
                        """
                        INSERT INTO telemetry_mappings (
                            mapping_id, workspace_id, sensor_id, equipment_id, metric, unit, status, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (mid, workspace_id, req.sensor_id.strip(), req.equipment_id, req.metric.strip().lower(), req.unit.strip(), new_status, now),
                    )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM telemetry_mappings WHERE workspace_id = ? AND sensor_id = ?",
                    (workspace_id, req.sensor_id.strip()),
                ).fetchone()
                return dict(row)

    def ingest_event(
        self,
        *,
        workspace_id: str,
        event: TelemetryEventIngest,
        client: RelateClient = relate_client,
    ) -> Dict[str, Any]:
        if math.isnan(event.value) or math.isinf(event.value):
            raise TelemetryError("Telemetry numeric value cannot be NaN or Inf.")
        dt = _parse_iso_ts(event.timestamp)
        ts_iso = dt.isoformat()
        metric = event.metric.strip().lower()
        eq_id = event.equipment_id.strip().upper()
        sensor_id = event.sensor_id.strip()
        source_id = event.source_id.strip()

        # Verify target equipment actually exists in Relate for this workspace
        eqs = {eq.id.upper(): eq for eq in list_equipment(client, workspace_id=workspace_id)}
        if eq_id not in eqs:
            raise TelemetryError(
                f"Unknown equipment tag '{eq_id}' in authorized Relate workspace. Link equipment first before streaming telemetry."
            )
        eq_id = eqs[eq_id].id

        norm_val, norm_unit = normalize_unit(metric, float(event.value), event.unit)
        idem = (event.idempotency_key or f"{source_id}:{sensor_id}:{ts_iso}").strip()
        now = _now_iso()

        with self._lock:
            with self._connect() as conn:
                self._ensure_builtin_connectors(conn, workspace_id)

                # Deduplication check
                existing_ev = conn.execute(
                    "SELECT event_id FROM telemetry_events WHERE workspace_id = ? AND idempotency_key = ?",
                    (workspace_id, idem),
                ).fetchone()
                if existing_ev:
                    return {
                        "status": "duplicate_ignored",
                        "event_id": existing_ev["event_id"],
                        "equipment_id": eq_id,
                        "alerts_triggered": [],
                    }

                # Check mapping consistency — never silently attach a sensor to conflicting equipment/metric!
                existing_map = conn.execute(
                    "SELECT * FROM telemetry_mappings WHERE workspace_id = ? AND sensor_id = ?",
                    (workspace_id, sensor_id),
                ).fetchone()
                if existing_map is None:
                    mid = f"TMAP-{uuid.uuid4().hex[:8].upper()}"
                    conn.execute(
                        """
                        INSERT INTO telemetry_mappings (
                            mapping_id, workspace_id, sensor_id, equipment_id, metric, unit, status, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'verified', ?)
                        """,
                        (mid, workspace_id, sensor_id, eq_id, metric, norm_unit, now),
                    )
                else:
                    if existing_map["status"] == "rejected":
                        raise TelemetryError(f"Sensor mapping for '{sensor_id}' has been rejected by an engineer.")
                    if existing_map["equipment_id"] != eq_id or existing_map["metric"] != metric:
                        note = (
                            f"Ambiguous sensor mapping for '{sensor_id}': expected {existing_map['equipment_id']}/{existing_map['metric']}, "
                            f"received {eq_id}/{metric}. Requires human review."
                        )
                        conn.execute(
                            "UPDATE telemetry_mappings SET status = 'ambiguous_pending', conflict_note = ?, updated_at = ? WHERE mapping_id = ?",
                            (note, now, existing_map["mapping_id"]),
                        )
                        conn.commit()
                        raise TelemetryError(note)

                # Out-of-order detection
                latest_row = conn.execute(
                    """
                    SELECT event_timestamp, normalized_value FROM telemetry_events
                    WHERE workspace_id = ? AND sensor_id = ?
                    ORDER BY event_timestamp DESC LIMIT 1
                    """,
                    (workspace_id, sensor_id),
                ).fetchone()
                is_ooo = 1 if (latest_row and ts_iso < latest_row["event_timestamp"]) else 0

                eid = f"TEV-{uuid.uuid4().hex[:10].upper()}"
                conn.execute(
                    """
                    INSERT INTO telemetry_events (
                        event_id, workspace_id, source_id, sensor_id, equipment_id, metric,
                        value, unit, normalized_value, normalized_unit, event_timestamp,
                        ingested_at, is_out_of_order, idempotency_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eid,
                        workspace_id,
                        source_id,
                        sensor_id,
                        eq_id,
                        metric,
                        float(event.value),
                        event.unit.strip(),
                        norm_val,
                        norm_unit,
                        ts_iso,
                        now,
                        is_ooo,
                        idem,
                    ),
                )
                conn.execute(
                    "UPDATE telemetry_connectors SET status = 'connected', last_event_at = ? WHERE workspace_id = ? AND (connector_id = ? OR connector_type = 'http_push')",
                    (now, workspace_id, source_id),
                )

                # Evaluate threshold & statistical anomaly rules
                alerts_triggered: List[Dict[str, Any]] = []
                rules = conn.execute(
                    """
                    SELECT * FROM telemetry_rules
                    WHERE workspace_id = ? AND equipment_id = ? AND metric = ?
                    """,
                    (workspace_id, eq_id, metric),
                ).fetchall()
                for rule in rules:
                    if rule["detection_type"] == "rule_based":
                        reasons: List[str] = []
                        if rule["max_threshold"] is not None and norm_val > float(rule["max_threshold"]):
                            reasons.append(f"value {norm_val} {norm_unit} exceeded max threshold {rule['max_threshold']}")
                        if rule["min_threshold"] is not None and norm_val < float(rule["min_threshold"]):
                            reasons.append(f"value {norm_val} {norm_unit} fell below min threshold {rule['min_threshold']}")
                        if rule["max_delta"] is not None and latest_row is not None:
                            delta = abs(norm_val - float(latest_row["normalized_value"]))
                            if delta > float(rule["max_delta"]):
                                reasons.append(f"sudden delta {round(delta, 3)} exceeded max_delta {rule['max_delta']}")
                        if reasons:
                            aid = f"TAL-{uuid.uuid4().hex[:8].upper()}"
                            msg = f"[{eq_id} · {metric}] Rule-based alert: {'; '.join(reasons)}."
                            tinfo = f"min={rule['min_threshold']}, max={rule['max_threshold']}, max_delta={rule['max_delta']}"
                            conn.execute(
                                """
                                INSERT INTO telemetry_alerts (
                                    alert_id, workspace_id, rule_id, equipment_id, sensor_id, metric,
                                    value, unit, threshold_info, severity, detection_type, status,
                                    message, source_id, event_timestamp, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'rule_based', 'open', ?, ?, ?, ?)
                                """,
                                (aid, workspace_id, rule["rule_id"], eq_id, sensor_id, metric, norm_val, norm_unit, tinfo, rule["severity"], msg, source_id, ts_iso, now),
                            )
                            alerts_triggered.append({"alert_id": aid, "severity": rule["severity"], "detection_type": "rule_based", "message": msg})
                    elif rule["detection_type"] == "statistical_zscore":
                        hist_rows = conn.execute(
                            """
                            SELECT normalized_value FROM telemetry_events
                            WHERE workspace_id = ? AND equipment_id = ? AND metric = ? AND event_id <> ?
                            ORDER BY event_timestamp DESC LIMIT 30
                            """,
                            (workspace_id, eq_id, metric, eid),
                        ).fetchall()
                        vals = [float(r["normalized_value"]) for r in hist_rows]
                        if len(vals) >= 5:
                            mean_v = sum(vals) / len(vals)
                            var_v = sum((x - mean_v) ** 2 for x in vals) / len(vals)
                            std_v = math.sqrt(var_v)
                            if std_v > 1e-6:
                                z = abs(norm_val - mean_v) / std_v
                                if z >= 3.0:
                                    aid = f"TAL-{uuid.uuid4().hex[:8].upper()}"
                                    msg = f"[{eq_id} · {metric}] Statistical anomaly (z={z:.2f}, rolling_mean={mean_v:.2f} {norm_unit})."
                                    conn.execute(
                                        """
                                        INSERT INTO telemetry_alerts (
                                            alert_id, workspace_id, rule_id, equipment_id, sensor_id, metric,
                                            value, unit, threshold_info, severity, detection_type, status,
                                            message, source_id, event_timestamp, created_at
                                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'statistical_zscore', 'open', ?, ?, ?, ?)
                                        """,
                                        (aid, workspace_id, rule["rule_id"], eq_id, sensor_id, metric, norm_val, norm_unit, "z_score >= 3.0", rule["severity"], msg, source_id, ts_iso, now),
                                    )
                                    alerts_triggered.append({"alert_id": aid, "severity": rule["severity"], "detection_type": "statistical_zscore", "message": msg})

                conn.commit()

        # Lightweight reference link in Relate (never stores raw time-series)
        try:
            self._link_stream_in_relate(
                workspace_id=workspace_id,
                equipment_id=eq_id,
                sensor_id=sensor_id,
                metric=metric,
                unit=norm_unit,
                source_id=source_id,
                client=client,
            )
        except Exception:
            pass

        return {
            "status": "ingested",
            "event_id": eid,
            "equipment_id": eq_id,
            "normalized_value": norm_val,
            "normalized_unit": norm_unit,
            "is_out_of_order": bool(is_ooo),
            "alerts_triggered": alerts_triggered,
        }

    def ingest_csv(
        self,
        *,
        workspace_id: str,
        csv_text: str,
        source_id: str = "csv-import",
        client: RelateClient = relate_client,
    ) -> Dict[str, Any]:
        reader = csv.DictReader(io.StringIO(csv_text))
        ingested = 0
        duplicates = 0
        errors: List[str] = []
        alerts: List[Dict[str, Any]] = []
        for idx, row in enumerate(reader, start=1):
            try:
                ev = TelemetryEventIngest(
                    source_id=source_id,
                    sensor_id=str(row.get("sensor_id") or f"{row.get('equipment_id')}-{row.get('metric')}").strip(),
                    equipment_id=str(row.get("equipment_id") or "").strip(),
                    metric=str(row.get("metric") or "").strip(),
                    value=float(row.get("value") or 0),
                    unit=str(row.get("unit") or "").strip(),
                    timestamp=str(row.get("timestamp") or "").strip(),
                )
                res = self.ingest_event(workspace_id=workspace_id, event=ev, client=client)
                if res["status"] == "ingested":
                    ingested += 1
                    alerts.extend(res.get("alerts_triggered") or [])
                else:
                    duplicates += 1
            except Exception as exc:
                errors.append(f"Row {idx}: {exc}")
        return {"ingested": ingested, "duplicates": duplicates, "errors": errors, "alerts_triggered": alerts}

    def evaluate_stale_feeds(
        self,
        *,
        workspace_id: str,
        default_stale_seconds: int = 300,
    ) -> List[Dict[str, Any]]:
        """Check registered sensors/rules for stale telemetry feeds without fabricating values."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        stale_list: List[Dict[str, Any]] = []
        with self._lock:
            with self._connect() as conn:
                mappings = conn.execute(
                    "SELECT * FROM telemetry_mappings WHERE workspace_id = ? AND status = 'verified'",
                    (workspace_id,),
                ).fetchall()
                rules_by_eq_metric: Dict[Tuple[str, str], int] = {}
                for r in conn.execute("SELECT equipment_id, metric, stale_after_seconds, severity, rule_id FROM telemetry_rules WHERE workspace_id = ?", (workspace_id,)).fetchall():
                    rules_by_eq_metric[(r["equipment_id"], r["metric"])] = int(r["stale_after_seconds"] or default_stale_seconds)

                for m in mappings:
                    latest = conn.execute(
                        """
                        SELECT event_timestamp, source_id FROM telemetry_events
                        WHERE workspace_id = ? AND sensor_id = ?
                        ORDER BY event_timestamp DESC LIMIT 1
                        """,
                        (workspace_id, m["sensor_id"]),
                    ).fetchone()
                    if latest is None:
                        continue
                    stale_sec = rules_by_eq_metric.get((m["equipment_id"], m["metric"]), default_stale_seconds)
                    ev_dt = _parse_iso_ts(latest["event_timestamp"])
                    age_sec = int((now_dt - ev_dt).total_seconds())
                    if age_sec > stale_sec:
                        stale_info = {
                            "equipment_id": m["equipment_id"],
                            "sensor_id": m["sensor_id"],
                            "metric": m["metric"],
                            "last_timestamp": latest["event_timestamp"],
                            "age_seconds": age_sec,
                            "stale_after_seconds": stale_sec,
                        }
                        stale_list.append(stale_info)
                        # Record open stale_feed alert if not already open for this sensor
                        existing_open = conn.execute(
                            """
                            SELECT alert_id FROM telemetry_alerts
                            WHERE workspace_id = ? AND sensor_id = ? AND status = 'open' AND threshold_info = 'stale_feed'
                            """,
                            (workspace_id, m["sensor_id"]),
                        ).fetchone()
                        if existing_open is None:
                            aid = f"TAL-{uuid.uuid4().hex[:8].upper()}"
                            msg = f"[{m['equipment_id']} · {m['metric']}] Stale feed detected: last reading at {latest['event_timestamp']} ({age_sec}s ago > {stale_sec}s threshold)."
                            conn.execute(
                                """
                                INSERT INTO telemetry_alerts (
                                    alert_id, workspace_id, rule_id, equipment_id, sensor_id, metric,
                                    value, unit, threshold_info, severity, detection_type, status,
                                    message, source_id, event_timestamp, created_at
                                ) VALUES (?, ?, NULL, ?, ?, ?, NULL, ?, 'stale_feed', 'Medium', 'rule_based', 'open', ?, ?, ?, ?)
                                """,
                                (aid, workspace_id, m["equipment_id"], m["sensor_id"], m["metric"], m["unit"], msg, latest["source_id"], latest["event_timestamp"], now),
                            )
                conn.commit()
        return stale_list

    def list_alerts(
        self,
        *,
        workspace_id: str,
        equipment_id: Optional[str] = None,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        self.evaluate_stale_feeds(workspace_id=workspace_id)
        clauses = ["workspace_id = ?"]
        params: List[Any] = [workspace_id]
        if equipment_id:
            clauses.append("equipment_id = ?")
            params.append(equipment_id.strip().upper())
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if severity:
            clauses.append("LOWER(severity) = LOWER(?)")
            params.append(severity.strip())
        where_sql = " AND ".join(clauses)
        params.append(limit)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM telemetry_alerts WHERE {where_sql} ORDER BY created_at DESC LIMIT ?",
                    params,
                ).fetchall()
                return [dict(r) for r in rows]

    def acknowledge_alert(
        self,
        *,
        workspace_id: str,
        alert_id: str,
        user_email: str,
        req: TelemetryAlertAckRequest,
    ) -> Optional[Dict[str, Any]]:
        now = _now_iso()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE telemetry_alerts
                    SET status = ?, acknowledged_by = ?, acknowledged_at = ?, ack_note = ?
                    WHERE alert_id = ? AND workspace_id = ?
                    """,
                    (req.status, user_email, now, req.note, alert_id, workspace_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return None
                row = conn.execute("SELECT * FROM telemetry_alerts WHERE alert_id = ?", (alert_id,)).fetchone()
                return dict(row)

    def query_equipment_telemetry(
        self,
        *,
        workspace_id: str,
        equipment_id: Optional[str] = None,
        metric: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        stale = self.evaluate_stale_feeds(workspace_id=workspace_id)
        stale_sensors = {s["sensor_id"] for s in stale}
        clauses = ["workspace_id = ?"]
        params: List[Any] = [workspace_id]
        if equipment_id:
            clauses.append("equipment_id = ?")
            params.append(equipment_id.strip().upper())
        if metric:
            clauses.append("metric = ?")
            params.append(metric.strip().lower())
        where_sql = " AND ".join(clauses)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM telemetry_events WHERE {where_sql} ORDER BY event_timestamp DESC LIMIT ?",
                    [*params, limit],
                ).fetchall()
                events = [dict(r) for r in rows]
                stats_rows = conn.execute(
                    f"""
                    SELECT equipment_id, metric, normalized_unit AS unit,
                           COUNT(*) AS count,
                           MIN(normalized_value) AS min_val,
                           MAX(normalized_value) AS max_val,
                           AVG(normalized_value) AS avg_val,
                           MAX(event_timestamp) AS latest_ts
                    FROM telemetry_events
                    WHERE {where_sql}
                    GROUP BY equipment_id, metric, normalized_unit
                    ORDER BY equipment_id, metric
                    """,
                    params,
                ).fetchall()
                summaries: List[Dict[str, Any]] = []
                for sr in stats_rows:
                    latest_ev = next(
                        (e for e in events if e["equipment_id"] == sr["equipment_id"] and e["metric"] == sr["metric"]),
                        None,
                    )
                    is_stale = bool(latest_ev and latest_ev["sensor_id"] in stale_sensors)
                    summaries.append(
                        {
                            "equipment_id": sr["equipment_id"],
                            "metric": sr["metric"],
                            "unit": sr["unit"],
                            "latest_value": latest_ev["normalized_value"] if latest_ev else None,
                            "latest_timestamp": sr["latest_ts"],
                            "source_id": latest_ev["source_id"] if latest_ev else None,
                            "sensor_id": latest_ev["sensor_id"] if latest_ev else None,
                            "feed_status": "stale" if is_stale else "live",
                            "sample_count": int(sr["count"]),
                            "historical_min": round(float(sr["min_val"]), 3),
                            "historical_max": round(float(sr["max_val"]), 3),
                            "historical_avg": round(float(sr["avg_val"]), 3),
                        }
                    )
        return {"summaries": summaries, "events": events, "stale_feeds": stale}


telemetry_service = TelemetryService()
