"""Durable state persistence backends for ProactiveEngine."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from typing import Protocol

from .models import Event, Message, TimerState


class StateStore(Protocol):
    """Protocol for storing and loading session states, events, and messages."""

    def load_session(
        self, session_id: str
    ) -> tuple[TimerState | None, list[Event], list[Message]]:
        ...

    def save_state(self, state: TimerState) -> None:
        ...

    def append_event(self, event: Event, max_events: int) -> None:
        ...

    def append_message(self, session_id: str, message: Message, max_messages: int) -> None:
        ...

    def list_sessions(self) -> list[str]:
        ...


class InMemoryStore:
    """Fast default in-memory store (non-persistent across restarts)."""

    def __init__(self) -> None:
        self._states: dict[str, TimerState] = {}
        self._events: dict[str, deque[Event]] = {}
        self._messages: dict[str, deque[Message]] = {}

    def load_session(
        self, session_id: str
    ) -> tuple[TimerState | None, list[Event], list[Message]]:
        return (
            self._states.get(session_id),
            list(self._events.get(session_id, ())),
            list(self._messages.get(session_id, ())),
        )

    def save_state(self, state: TimerState) -> None:
        self._states[state.session_id] = state

    def append_event(self, event: Event, max_events: int) -> None:
        buf = self._events.get(event.session_id)
        if buf is None:
            buf = deque(maxlen=max_events)
            self._events[event.session_id] = buf
        buf.append(event)

    def append_message(
        self, session_id: str, message: Message, max_messages: int
    ) -> None:
        buf = self._messages.get(session_id)
        if buf is None:
            buf = deque(maxlen=max_messages)
            self._messages[session_id] = buf
        buf.append(message)

    def list_sessions(self) -> list[str]:
        return list(self._states.keys())


class SQLiteStore:
    """Zero-dependency SQLite persistence for 24/7 restarts and durability."""

    def __init__(self, db_path: str | Path = "proactive_agent.db") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS session_states (
                session_id TEXT PRIMARY KEY,
                last_activity_at TEXT NOT NULL,
                last_proactive_at TEXT,
                consecutive_proactive_count INTEGER NOT NULL,
                total_proactive_today INTEGER NOT NULL,
                today_date TEXT NOT NULL,
                last_decision_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                payload TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, seq);
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);
            """
        )
        self._conn.commit()

    def load_session(
        self, session_id: str
    ) -> tuple[TimerState | None, list[Event], list[Message]]:
        row = self._conn.execute(
            "SELECT * FROM session_states WHERE session_id = ?", (session_id,)
        ).fetchone()
        state = None
        if row is not None:
            state = TimerState(
                session_id=row["session_id"],
                last_activity_at=datetime.fromisoformat(row["last_activity_at"]),
                last_proactive_at=(
                    datetime.fromisoformat(row["last_proactive_at"])
                    if row["last_proactive_at"]
                    else None
                ),
                consecutive_proactive_count=row["consecutive_proactive_count"],
                total_proactive_today=row["total_proactive_today"],
                today_date=row["today_date"],
                last_decision_reason=row["last_decision_reason"],
            )

        ev_rows = self._conn.execute(
            "SELECT * FROM events WHERE session_id = ? ORDER BY seq ASC", (session_id,)
        ).fetchall()
        events = [
            Event(
                id=r["id"],
                kind=r["kind"],
                session_id=r["session_id"],
                source=r["source"],
                payload=json.loads(r["payload"]),
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in ev_rows
        ]

        msg_rows = self._conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
        messages = [
            Message(
                role=r["role"],
                content=r["content"],
                metadata=json.loads(r["metadata"]),
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in msg_rows
        ]
        return state, events, messages

    def save_state(self, state: TimerState) -> None:
        self._conn.execute(
            """
            INSERT INTO session_states (
                session_id, last_activity_at, last_proactive_at,
                consecutive_proactive_count, total_proactive_today,
                today_date, last_decision_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                last_activity_at = excluded.last_activity_at,
                last_proactive_at = excluded.last_proactive_at,
                consecutive_proactive_count = excluded.consecutive_proactive_count,
                total_proactive_today = excluded.total_proactive_today,
                today_date = excluded.today_date,
                last_decision_reason = excluded.last_decision_reason
            """,
            (
                state.session_id,
                state.last_activity_at.isoformat(),
                state.last_proactive_at.isoformat() if state.last_proactive_at else None,
                state.consecutive_proactive_count,
                state.total_proactive_today,
                state.today_date,
                state.last_decision_reason,
            ),
        )
        self._conn.commit()

    def append_event(self, event: Event, max_events: int) -> None:
        self._conn.execute(
            """
            INSERT INTO events (id, session_id, kind, source, payload, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.session_id,
                event.kind,
                event.source,
                json.dumps(event.payload),
                event.timestamp.isoformat(),
            ),
        )
        # Prune older events beyond max_events for this session
        self._conn.execute(
            """
            DELETE FROM events
            WHERE session_id = ?
              AND seq NOT IN (
                SELECT seq FROM events WHERE session_id = ? ORDER BY seq DESC LIMIT ?
              )
            """,
            (event.session_id, event.session_id, max_events),
        )
        self._conn.commit()

    def append_message(
        self, session_id: str, message: Message, max_messages: int
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO messages (session_id, role, content, metadata, timestamp)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                session_id,
                message.role,
                message.content,
                json.dumps(message.metadata),
                message.timestamp.isoformat(),
            ),
        )
        self._conn.execute(
            """
            DELETE FROM messages
            WHERE session_id = ?
              AND seq NOT IN (
                SELECT seq FROM messages WHERE session_id = ? ORDER BY seq DESC LIMIT ?
              )
            """,
            (session_id, session_id, max_messages),
        )
        self._conn.commit()

    def list_sessions(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT session_id FROM session_states ORDER BY last_activity_at DESC"
        ).fetchall()
        return [r["session_id"] for r in rows]

    def close(self) -> None:
        self._conn.close()
