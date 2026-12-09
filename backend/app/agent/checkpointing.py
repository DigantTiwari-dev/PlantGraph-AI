from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)

from app.config import settings


def make_scoped_thread_id(workspace_id: str, user_id: str, thread_id: str) -> str:
    return f"{workspace_id}:{user_id}:{thread_id}"


class PersistentSQLiteSaver(BaseCheckpointSaver):
    """Persistent SQLite-backed LangGraph checkpointer scoped by workspace & user."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        super().__init__()
        self.db_path = Path(db_path) if db_path else settings.checkpoint_file
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS checkpoints (
                        thread_id TEXT NOT NULL,
                        checkpoint_ns TEXT NOT NULL DEFAULT '',
                        checkpoint_id TEXT NOT NULL,
                        parent_checkpoint_id TEXT,
                        checkpoint_type TEXT NOT NULL,
                        checkpoint_blob BLOB NOT NULL,
                        metadata_type TEXT NOT NULL,
                        metadata_blob BLOB NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS checkpoint_writes (
                        thread_id TEXT NOT NULL,
                        checkpoint_ns TEXT NOT NULL DEFAULT '',
                        checkpoint_id TEXT NOT NULL,
                        task_id TEXT NOT NULL,
                        idx INTEGER NOT NULL,
                        channel TEXT NOT NULL,
                        value_type TEXT NOT NULL,
                        value_blob BLOB NOT NULL,
                        task_path TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS thread_metadata (
                        scoped_thread_id TEXT PRIMARY KEY,
                        public_thread_id TEXT NOT NULL,
                        workspace_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0,
                        archived_at TEXT
                    )
                    """
                )
                cols = {r[1] for r in conn.execute("PRAGMA table_info(thread_metadata)").fetchall()}
                if "archived" not in cols:
                    conn.execute("ALTER TABLE thread_metadata ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
                if "archived_at" not in cols:
                    conn.execute("ALTER TABLE thread_metadata ADD COLUMN archived_at TEXT")
                conn.commit()

    def record_thread_metadata(
        self,
        *,
        workspace_id: str,
        user_id: str,
        thread_id: str,
        title: str,
    ) -> str:
        scoped_id = make_scoped_thread_id(workspace_id, user_id, thread_id)
        now = datetime.now(timezone.utc).isoformat()
        clean_title = (title or "Engineering Session").strip()[:120]
        with self._lock:
            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT workspace_id, user_id FROM thread_metadata WHERE scoped_thread_id = ?",
                    (scoped_id,),
                ).fetchone()
                if existing and (existing["workspace_id"] != workspace_id or existing["user_id"] != user_id):
                    raise PermissionError("Unauthorized access to conversation thread.")
                if existing:
                    conn.execute(
                        "UPDATE thread_metadata SET updated_at = ? WHERE scoped_thread_id = ?",
                        (now, scoped_id),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO thread_metadata
                        (scoped_thread_id, public_thread_id, workspace_id, user_id, title, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (scoped_id, thread_id, workspace_id, user_id, clean_title, now, now),
                    )
                conn.commit()
        return scoped_id

    def list_user_threads(
        self,
        *,
        workspace_id: str,
        user_id: str,
        include_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                arch_clause = "" if include_archived else "AND COALESCE(archived, 0) = 0"
                rows = conn.execute(
                    f"""
                    SELECT public_thread_id, title, created_at, updated_at,
                           COALESCE(archived, 0) AS archived, archived_at
                    FROM thread_metadata
                    WHERE workspace_id = ? AND user_id = ? {arch_clause}
                    ORDER BY updated_at DESC
                    """,
                    (workspace_id, user_id),
                ).fetchall()
                results = []
                for r in rows:
                    scoped_id = make_scoped_thread_id(workspace_id, user_id, r["public_thread_id"])
                    cp_cnt = conn.execute(
                        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?",
                        (scoped_id,),
                    ).fetchone()[0]
                    results.append(
                        {
                            "thread_id": r["public_thread_id"],
                            "title": r["title"],
                            "created_at": r["created_at"],
                            "updated_at": r["updated_at"],
                            "archived": bool(r["archived"]),
                            "archived_at": r["archived_at"],
                            "checkpoint_count": int(cp_cnt),
                        }
                    )
                return results

    def set_user_thread_archived(
        self,
        *,
        workspace_id: str,
        user_id: str,
        thread_id: str,
        archived: bool,
    ) -> bool:
        scoped_id = make_scoped_thread_id(workspace_id, user_id, thread_id)
        now = datetime.now(timezone.utc).isoformat() if archived else None
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE thread_metadata
                    SET archived = ?, archived_at = ?
                    WHERE scoped_thread_id = ? AND workspace_id = ? AND user_id = ?
                    """,
                    (1 if archived else 0, now, scoped_id, workspace_id, user_id),
                )
                conn.commit()
                return cur.rowcount > 0

    def get_user_thread_messages(
        self,
        *,
        workspace_id: str,
        user_id: str,
        thread_id: str,
    ) -> Optional[List[Dict[str, Any]]]:
        scoped_id = make_scoped_thread_id(workspace_id, user_id, thread_id)
        with self._lock:
            with self._connect() as conn:
                meta = conn.execute(
                    "SELECT workspace_id, user_id FROM thread_metadata WHERE scoped_thread_id = ?",
                    (scoped_id,),
                ).fetchone()
                if meta is None:
                    return None
                if meta["workspace_id"] != workspace_id or meta["user_id"] != user_id:
                    return None

        tup = self.get_tuple({"configurable": {"thread_id": scoped_id, "checkpoint_ns": ""}})
        if tup is None:
            return []
        channel_values = tup.checkpoint.get("channel_values", {})
        return list(channel_values.get("messages") or [])

    def delete_user_thread(self, *, workspace_id: str, user_id: str, thread_id: str) -> bool:
        scoped_id = make_scoped_thread_id(workspace_id, user_id, thread_id)
        with self._lock:
            with self._connect() as conn:
                meta = conn.execute(
                    "SELECT workspace_id, user_id FROM thread_metadata WHERE scoped_thread_id = ?",
                    (scoped_id,),
                ).fetchone()
                if meta is None or meta["workspace_id"] != workspace_id or meta["user_id"] != user_id:
                    return False
                conn.execute("DELETE FROM thread_metadata WHERE scoped_thread_id = ?", (scoped_id,))
                conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (scoped_id,))
                conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = ?", (scoped_id,))
                conn.commit()
                return True

    def get_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        cfg = config.get("configurable", {})
        thread_id = cfg.get("thread_id")
        if not thread_id:
            return None
        checkpoint_ns = cfg.get("checkpoint_ns", "")
        checkpoint_id = get_checkpoint_id(config)

        with self._lock:
            with self._connect() as conn:
                if checkpoint_id:
                    row = conn.execute(
                        """
                        SELECT * FROM checkpoints
                        WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                        """,
                        (thread_id, checkpoint_ns, checkpoint_id),
                    ).fetchone()
                else:
                    row = conn.execute(
                        """
                        SELECT * FROM checkpoints
                        WHERE thread_id = ? AND checkpoint_ns = ?
                        ORDER BY created_at DESC, rowid DESC LIMIT 1
                        """,
                        (thread_id, checkpoint_ns),
                    ).fetchone()

                if row is None:
                    return None

                cp_id = row["checkpoint_id"]
                writes_rows = conn.execute(
                    """
                    SELECT task_id, channel, value_type, value_blob
                    FROM checkpoint_writes
                    WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                    ORDER BY idx ASC
                    """,
                    (thread_id, checkpoint_ns, cp_id),
                ).fetchall()

        checkpoint: Checkpoint = self.serde.loads_typed((row["checkpoint_type"], row["checkpoint_blob"]))
        metadata: CheckpointMetadata = self.serde.loads_typed((row["metadata_type"], row["metadata_blob"]))
        pending_writes = [
            (
                w["task_id"],
                w["channel"],
                self.serde.loads_typed((w["value_type"], w["value_blob"])),
            )
            for w in writes_rows
        ]
        parent_cfg: Optional[RunnableConfig] = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": row["parent_checkpoint_id"],
                }
            }
            if row["parent_checkpoint_id"]
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": cp_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        cfg = config["configurable"]
        thread_id = cfg["thread_id"]
        checkpoint_ns = cfg.get("checkpoint_ns", "")
        parent_checkpoint_id = cfg.get("checkpoint_id")
        cp_id = checkpoint["id"]

        cp_type, cp_blob = self.serde.dumps_typed(checkpoint)
        md_type, md_blob = self.serde.dumps_typed(metadata)
        now = datetime.now(timezone.utc).isoformat()

        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO checkpoints
                    (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                     checkpoint_type, checkpoint_blob, metadata_type, metadata_blob, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        thread_id,
                        checkpoint_ns,
                        cp_id,
                        parent_checkpoint_id,
                        cp_type,
                        cp_blob,
                        md_type,
                        md_blob,
                        now,
                    ),
                )
                conn.commit()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": cp_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[Tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        cfg = config["configurable"]
        thread_id = cfg["thread_id"]
        checkpoint_ns = cfg.get("checkpoint_ns", "")
        checkpoint_id = cfg["checkpoint_id"]

        with self._lock:
            with self._connect() as conn:
                for idx, (channel, value) in enumerate(writes):
                    v_type, v_blob = self.serde.dumps_typed(value)
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO checkpoint_writes
                        (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                         channel, value_type, value_blob, task_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            thread_id,
                            checkpoint_ns,
                            checkpoint_id,
                            task_id,
                            idx,
                            channel,
                            v_type,
                            v_blob,
                            task_path,
                        ),
                    )
                conn.commit()

    def list(
        self,
        config: Optional[RunnableConfig],
        *,
        filter: Optional[Dict[str, Any]] = None,
        before: Optional[RunnableConfig] = None,
        limit: Optional[int] = None,
    ) -> Iterator[CheckpointTuple]:
        cfg = (config or {}).get("configurable", {})
        thread_id = cfg.get("thread_id")
        checkpoint_ns = cfg.get("checkpoint_ns")
        before_id = get_checkpoint_id(before) if before else None

        clauses: List[str] = []
        params: List[Any] = []
        if thread_id:
            clauses.append("thread_id = ?")
            params.append(thread_id)
        if checkpoint_ns is not None:
            clauses.append("checkpoint_ns = ?")
            params.append(checkpoint_ns)
        if before_id:
            clauses.append("checkpoint_id < ?")
            params.append(before_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_sql = f"LIMIT {int(limit)}" if limit is not None else ""

        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT * FROM checkpoints
                    {where_sql}
                    ORDER BY created_at DESC, rowid DESC
                    {limit_sql}
                    """,
                    params,
                ).fetchall()

        for row in rows:
            metadata = self.serde.loads_typed((row["metadata_type"], row["metadata_blob"]))
            if filter and any(metadata.get(k) != v for k, v in filter.items()):
                continue
            checkpoint = self.serde.loads_typed((row["checkpoint_type"], row["checkpoint_blob"]))
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": row["thread_id"],
                        "checkpoint_ns": row["checkpoint_ns"],
                        "checkpoint_id": row["checkpoint_id"],
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
            )

    def delete_thread(self, thread_id: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
                conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = ?", (thread_id,))
                conn.execute("DELETE FROM thread_metadata WHERE scoped_thread_id = ?", (thread_id,))
                conn.commit()


_checkpointer_lock = threading.Lock()
_checkpointer_cache: Dict[str, PersistentSQLiteSaver] = {}


def get_checkpointer(db_path: Optional[Path] = None) -> PersistentSQLiteSaver:
    target = str((Path(db_path) if db_path else settings.checkpoint_file).resolve())
    with _checkpointer_lock:
        if target not in _checkpointer_cache:
            _checkpointer_cache[target] = PersistentSQLiteSaver(Path(target))
        return _checkpointer_cache[target]
