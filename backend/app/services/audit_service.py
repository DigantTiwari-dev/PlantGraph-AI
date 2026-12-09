from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import settings
from app.schemas.models import AuditLogItem


def compute_scope_hash(
    workspace_id: str,
    category: str,
    scope: str,
    target_ids: List[str],
) -> str:
    canonical = json.dumps(
        {
            "workspace_id": workspace_id,
            "category": category,
            "scope": scope,
            "target_ids": sorted(target_ids),
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


class AuditAndActionStore:
    """SQLite-backed store for confirmation-gated action tokens and audit logs."""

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
            CREATE TABLE IF NOT EXISTS staged_actions (
                action_token TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                action_type TEXT NOT NULL,
                category TEXT NOT NULL,
                scope TEXT NOT NULL,
                target_ids_json TEXT NOT NULL,
                scope_hash TEXT NOT NULL,
                snapshot_affected_count INTEGER NOT NULL,
                impact_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                user_email TEXT NOT NULL DEFAULT '',
                action_type TEXT NOT NULL,
                category TEXT NOT NULL,
                scope TEXT NOT NULL,
                target_ids_json TEXT NOT NULL,
                affected_count INTEGER NOT NULL DEFAULT 0,
                verified_remaining INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        return conn

    def save_staged_action(
        self,
        *,
        workspace_id: str,
        user_id: str,
        action_type: str,
        category: str,
        scope: str,
        target_ids: List[str],
        snapshot_affected_count: int,
        impact_dict: Dict[str, Any],
        ttl_minutes: int = 30,
    ) -> str:
        token = f"act-{uuid.uuid4().hex[:14]}"
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=ttl_minutes)
        scope_hash = compute_scope_hash(workspace_id, category, scope, target_ids)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO staged_actions (
                        action_token, workspace_id, user_id, action_type, category, scope,
                        target_ids_json, scope_hash, snapshot_affected_count, impact_json,
                        status, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        token,
                        workspace_id,
                        user_id,
                        action_type,
                        category,
                        scope,
                        json.dumps(sorted(target_ids)),
                        scope_hash,
                        int(snapshot_affected_count),
                        json.dumps(impact_dict),
                        now.isoformat(),
                        expires.isoformat(),
                    ),
                )
                conn.commit()
        return token

    def get_staged_action(
        self,
        *,
        action_token: str,
        workspace_id: str,
        user_id: str,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT * FROM staged_actions
                    WHERE action_token = ? AND workspace_id = ? AND user_id = ?
                    """,
                    (action_token, workspace_id, user_id),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "action_token": row["action_token"],
                    "workspace_id": row["workspace_id"],
                    "user_id": row["user_id"],
                    "action_type": row["action_type"],
                    "category": row["category"],
                    "scope": row["scope"],
                    "target_ids": json.loads(row["target_ids_json"]),
                    "scope_hash": row["scope_hash"],
                    "snapshot_affected_count": int(row["snapshot_affected_count"]),
                    "impact": json.loads(row["impact_json"]),
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "expires_at": row["expires_at"],
                }

    def mark_staged_action(self, action_token: str, status: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE staged_actions SET status = ? WHERE action_token = ?",
                    (status, action_token),
                )
                conn.commit()

    def log_audit_event(
        self,
        *,
        workspace_id: str,
        user_id: str,
        user_email: str = "",
        action_type: str,
        category: str,
        scope: str,
        target_ids: List[str],
        affected_count: int,
        verified_remaining: int,
        status: str,
        details: str = "",
    ) -> str:
        audit_id = f"AUD-{uuid.uuid4().hex[:10].upper()}"
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO audit_logs (
                        id, workspace_id, user_id, user_email, action_type, category,
                        scope, target_ids_json, affected_count, verified_remaining,
                        status, details, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        audit_id,
                        workspace_id,
                        user_id,
                        user_email,
                        action_type,
                        category,
                        scope,
                        json.dumps(list(target_ids)),
                        int(affected_count),
                        int(verified_remaining),
                        status,
                        details,
                        now,
                    ),
                )
                conn.commit()
        return audit_id

    def list_audit_logs(
        self,
        *,
        workspace_id: str,
        limit: int = 100,
    ) -> List[AuditLogItem]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, workspace_id, user_id, user_email, action_type, category,
                           scope, target_ids_json, affected_count, verified_remaining,
                           status, details, created_at
                    FROM audit_logs
                    WHERE workspace_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (workspace_id, max(1, min(int(limit), 500))),
                ).fetchall()
                return [
                    AuditLogItem(
                        id=r["id"],
                        workspace_id=r["workspace_id"],
                        user_id=r["user_id"],
                        user_email=r["user_email"],
                        action_type=r["action_type"],
                        category=r["category"],
                        scope=r["scope"],
                        target_ids=json.loads(r["target_ids_json"]),
                        affected_count=int(r["affected_count"]),
                        verified_remaining=int(r["verified_remaining"]),
                        status=r["status"],
                        details=r["details"],
                        created_at=r["created_at"],
                    )
                    for r in rows
                ]


audit_store = AuditAndActionStore()
