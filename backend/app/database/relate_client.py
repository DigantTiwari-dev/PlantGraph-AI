from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import relate

from app.config import settings

logger = logging.getLogger(__name__)

_DB_LOCK = threading.RLock()
ALLOWED_STORAGE_MODES = {"file", "directory", "memory"}


class RelateDatabaseError(Exception):
    """Raised when a Relate database operation fails or is unavailable."""


class ReadOnlyViolationError(Exception):
    """Raised when a non-read-only Cypher query is passed to a read-only executor."""


def serialize_relate_value(value: Any) -> Any:
    """Recursively convert Relate Node, Relationship, Path, and primitive objects into dicts."""
    if isinstance(value, relate.Node):
        return {
            "element_id": value.element_id,
            "id": value.id,
            "labels": list(value.labels),
            "properties": dict(value.properties),
        }
    if isinstance(value, relate.Relationship):
        return {
            "element_id": value.element_id,
            "id": value.id,
            "type": value.type,
            "start_node_element_id": value.start_node_element_id,
            "end_node_element_id": value.end_node_element_id,
            "properties": dict(value.properties),
        }
    if isinstance(value, relate.Path):
        return {
            "nodes": [serialize_relate_value(n) for n in value.nodes],
            "relationships": [serialize_relate_value(r) for r in value.relationships],
        }
    if isinstance(value, dict):
        return {k: serialize_relate_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serialize_relate_value(v) for v in value]
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return value.isoformat()
    return value


class RelateClient:
    """Thread-safe wrapper around the embedded Relate graph database.

    Supports three storage modes compatible with relate-db 1.6.0:
    - 'file': single-file .rl bundle (production default)
    - 'directory': WAL-backed directory store supporting concurrent readers
    - 'memory': ephemeral :memory: store for isolated tests
    """

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        storage_mode: Optional[str] = None,
    ) -> None:
        if storage_mode is not None:
            raw_mode = storage_mode.strip().lower()
        elif str(db_path) == ":memory:":
            raw_mode = "memory"
        elif db_path is not None:
            p = Path(db_path)
            raw_mode = "file" if p.suffix.lower() == ".rl" else "directory"
        else:
            raw_mode = (settings.relate_storage_mode or "file").strip().lower()
        if raw_mode not in ALLOWED_STORAGE_MODES:
            raise ValueError(
                f"Unsupported Relate storage_mode '{raw_mode}'. Allowed: {sorted(ALLOWED_STORAGE_MODES)}."
            )
        self.storage_mode = raw_mode
        if raw_mode == "memory":
            self.db_path = Path(":memory:")
            self._memory_conn: Optional[relate.Connection] = None
        else:
            self.db_path = Path(db_path) if db_path else settings.db_file
            self._memory_conn = None

    @property
    def is_memory(self) -> bool:
        return self.storage_mode == "memory"

    def store_exists(self) -> bool:
        if self.is_memory:
            return True
        if self.storage_mode == "directory":
            return self.db_path.is_dir() and (self.db_path / "manifest.json").exists()
        return self.db_path.is_file()

    def close_memory(self) -> None:
        with _DB_LOCK:
            if self._memory_conn is not None and not self._memory_conn.closed:
                self._memory_conn.close()
            self._memory_conn = None

    @contextmanager
    def connection(self, *, read_only: bool = False, autocommit: bool = True) -> Iterator[relate.Connection]:
        """Open a Relate connection under a process lock and close it on exit."""
        if self.is_memory:
            with _DB_LOCK:
                if self._memory_conn is None or self._memory_conn.closed:
                    self._memory_conn = relate.connect(":memory:")
                conn = self._memory_conn
                prev_autocommit = conn.autocommit
                try:
                    conn.autocommit = autocommit
                    yield conn
                    if not autocommit:
                        conn.commit()
                except relate.Error as exc:
                    if not autocommit:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                    raise RelateDatabaseError(str(exc)) from exc
                finally:
                    try:
                        conn.autocommit = prev_autocommit
                    except Exception:
                        pass
            return

        if not read_only:
            if self.storage_mode == "directory":
                self.db_path.mkdir(parents=True, exist_ok=True)
            else:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.store_exists():
            raise RelateDatabaseError(
                f"Relate database store not found at '{self.db_path}' (mode={self.storage_mode}). Run seed_dataset.py first."
            )

        with _DB_LOCK:
            conn: Optional[relate.Connection] = None
            try:
                conn = relate.connect(str(self.db_path), read_only=read_only)
                if not read_only:
                    conn.autocommit = autocommit
                yield conn
                if not read_only and not autocommit:
                    conn.commit()
            except relate.Error as exc:
                if conn is not None and not read_only and not autocommit:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                logger.exception("Relate database error on %s", self.db_path)
                raise RelateDatabaseError(str(exc)) from exc
            except Exception as exc:
                if conn is not None and not read_only and not autocommit:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                if isinstance(exc, (RelateDatabaseError, ReadOnlyViolationError)):
                    raise
                logger.exception("Unexpected error during Relate session on %s", self.db_path)
                raise RelateDatabaseError(str(exc)) from exc
            finally:
                if conn is not None and not conn.closed:
                    try:
                        conn.close()
                    except Exception:
                        logger.warning("Failed to close Relate connection cleanly", exc_info=True)

    def execute_read(
        self,
        query: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Validate and execute a strictly read-only Cypher query against Relate."""
        rows, _ = self.execute_read_with_graph(query, params)
        return rows

    def execute_read_with_graph(
        self,
        query: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Validate (via conn.classify) and execute a read-only Cypher query, returning rows and graph entities."""
        with self.connection(read_only=not self.is_memory) as conn:
            try:
                classification = conn.classify(query, params)
            except relate.Error as exc:
                raise ReadOnlyViolationError(f"Invalid Cypher query: {exc}") from exc

            if classification.query_type != "r":
                raise ReadOnlyViolationError(
                    f"Blocked non-read-only Cypher query (query_type='{classification.query_type}')."
                )

            cursor = conn.execute(query, params)
            raw_rows = cursor.fetchall()
            result_graph = cursor.graph()
            summary = cursor.consume()

            rows = [{col: serialize_relate_value(row[col]) for col in cursor.columns} for row in raw_rows]
            graph_payload = {
                "nodes": [serialize_relate_value(n) for n in result_graph.nodes],
                "relationships": [serialize_relate_value(r) for r in result_graph.relationships],
                "elapsed_ms": summary.elapsed_ms,
                "query_type": summary.query_type,
            }
            return rows, graph_payload

    def execute_write_batch(
        self,
        statements: List[Tuple[str, Optional[Dict[str, Any]]]],
    ) -> Dict[str, Any]:
        """Execute multiple parameterized write statements inside one committed transaction."""
        totals = {
            "nodes_created": 0,
            "nodes_deleted": 0,
            "relationships_created": 0,
            "relationships_deleted": 0,
            "properties_set": 0,
            "labels_added": 0,
        }
        with self.connection(read_only=False, autocommit=False) as conn:
            for query, params in statements:
                cur = conn.execute(query, params)
                stats = cur.stats
                for key in totals:
                    totals[key] += int(stats.get(key, 0))
            bookmark = conn.commit()
        return {"stats": totals, "bookmark": bookmark}

    def validate_storage_on_startup(self) -> Dict[str, Any]:
        """Validate storage configuration without overwriting existing data."""
        if not self.store_exists():
            return {
                "status": "uninitialized",
                "storage_mode": self.storage_mode,
                "database": str(self.db_path),
                "node_count": 0,
                "relationship_count": 0,
            }
        health = self.health_check()
        health["storage_mode"] = self.storage_mode
        return health

    def health_check(self) -> Dict[str, Any]:
        """Verify Relate database connectivity and return node/relationship counts."""
        rows = self.execute_read("MATCH (n) RETURN count(n) AS node_count")
        rel_rows = self.execute_read("MATCH ()-[r]->() RETURN count(r) AS rel_count")
        return {
            "status": "connected",
            "storage_mode": self.storage_mode,
            "database": str(self.db_path),
            "node_count": rows[0]["node_count"] if rows else 0,
            "relationship_count": rel_rows[0]["rel_count"] if rel_rows else 0,
        }


relate_client = RelateClient()
