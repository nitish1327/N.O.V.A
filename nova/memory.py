"""Lightweight SQLite memory store for conversation turns and user preferences."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import config


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MemoryStore:
    """Thread-safe SQLite store persisting recent chat history and preferences."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path or config.MEMORY_DB_PATH).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        source TEXT NOT NULL DEFAULT 'local',
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS preferences (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.commit()

    def add_message(self, role: str, content: str, source: str = "local") -> None:
        """Persist a single user or assistant turn."""
        cleaned = content.strip()
        if not cleaned:
            return
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO messages (role, content, source, created_at) VALUES (?, ?, ?, ?)",
                    (role, cleaned, source, _utc_now_iso()),
                )
                conn.commit()

    def get_recent_messages(self, limit: int | None = None) -> list[dict[str, str]]:
        """Return recent messages in chronological order suitable for LLM chat history."""
        max_rows = config.MEMORY_MAX_TURNS if limit is None else max(0, int(limit))
        if max_rows == 0:
            return []
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT role, content
                    FROM (
                        SELECT id, role, content
                        FROM messages
                        WHERE role IN ('user', 'assistant')
                        ORDER BY id DESC
                        LIMIT ?
                    )
                    ORDER BY id ASC
                    """,
                    (max_rows,),
                ).fetchall()
        return [{"role": str(row["role"]), "content": str(row["content"])} for row in rows]

    def get_history_count(self) -> int:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM messages").fetchone()
        return int(row["cnt"]) if row else 0

    def clear_messages(self) -> int:
        """Delete stored conversation turns while preserving user preferences."""
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute("DELETE FROM messages")
                conn.commit()
                return int(cursor.rowcount)

    def set_preference(self, key: str, value: Any) -> None:
        """Store or update a persistent user preference."""
        norm_key = key.strip().lower().replace(" ", "_")
        if not norm_key:
            raise ValueError("Preference key cannot be empty.")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO preferences (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (norm_key, str(value).strip(), _utc_now_iso()),
                )
                conn.commit()

    def get_preference(self, key: str, default: str | None = None) -> str | None:
        norm_key = key.strip().lower().replace(" ", "_")
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT value FROM preferences WHERE key = ?",
                    (norm_key,),
                ).fetchone()
        return str(row["value"]) if row else default

    def delete_preference(self, key: str) -> bool:
        norm_key = key.strip().lower().replace(" ", "_")
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute("DELETE FROM preferences WHERE key = ?", (norm_key,))
                conn.commit()
                return cursor.rowcount > 0

    def get_all_preferences(self) -> dict[str, str]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT key, value FROM preferences ORDER BY key ASC"
                ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def format_preferences_for_prompt(self) -> str:
        """Render stored preferences as concise plain text for the system prompt."""
        prefs = self.get_all_preferences()
        if not prefs:
            return ""
        pairs = "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in prefs.items())
        return f" Known user preferences: {pairs}."
