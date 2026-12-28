"""Local records and the append-only log, kept in one SQLite file."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT '',
    long_range INTEGER NOT NULL DEFAULT 0,
    signed_off INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    can_hand_off INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS signoffs (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    handoff_id INTEGER REFERENCES handoffs(id),
    status TEXT NOT NULL DEFAULT 'waiting',
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS attention (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    outcome TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (
    day TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY,
    month TEXT NOT NULL,
    model TEXT NOT NULL,
    nano_usd INTEGER NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    status TEXT NOT NULL DEFAULT 'reserved',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS spend_month ON spend(month);
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS log_no_update BEFORE UPDATE ON log
BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS log_no_delete BEFORE DELETE ON log
BEGIN SELECT RAISE(ABORT, 'the log is append-only'); END;
"""

LOG_KINDS = {"conversation", "brief", "approval", "action", "model", "voice"}


class NotFound(LookupError):
    pass


class Store:
    def __init__(self, directory: Path, clock: Callable[[], datetime] | None = None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        self.path = self.directory / "sebastian.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def now(self) -> str:
        return self.clock().astimezone(timezone.utc).isoformat(timespec="seconds")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._db.in_transaction:
                yield self._db
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def rows(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, args)]

    def row(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def get(self, table: str, item_id: int) -> dict:
        found = self.row(f"SELECT * FROM {table} WHERE id = ?", item_id)
        if found is None:
            raise NotFound(f"{table} {item_id}")
        return found

    # Log

    def log(self, category: str, /, **detail) -> None:
        if category not in LOG_KINDS:
            raise ValueError(f"unknown log kind {category}")
        with self.transaction() as db:
            db.execute(
                "INSERT INTO log (at, kind, detail) VALUES (?, ?, ?)",
                (self.now(), category, json.dumps(detail, ensure_ascii=False, sort_keys=True)),
            )

    def log_entries(self, kind: str | None = None, limit: int = 100) -> list[dict]:
        if kind:
            entries = self.rows("SELECT * FROM log WHERE kind = ? ORDER BY id DESC LIMIT ?", kind, limit)
        else:
            entries = self.rows("SELECT * FROM log ORDER BY id DESC LIMIT ?", limit)
        for entry in entries:
            entry["detail"] = json.loads(entry["detail"])
        return entries

    def _insert(self, table: str, action: str, **values) -> dict:
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self.transaction() as db:
            cur = db.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values()))
            item = self.get(table, cur.lastrowid)
            self.log("action", action=action, id=item["id"], **values)
        return item

    def _update(self, table: str, item_id: int, action: str, **values) -> dict:
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self.transaction() as db:
            self.get(table, item_id)
            db.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", (*values.values(), item_id))
            self.log("action", action=action, id=item_id, **values)
            return self.get(table, item_id)

    # Memory

    def remember(self, text: str) -> dict:
        return self._insert("memories", "remember", text=text, created_at=self.now())

    def memories(self, limit: int = 200) -> list[dict]:
        return self.rows("SELECT * FROM memories ORDER BY id DESC LIMIT ?", limit)

    def forget(self, item_id: int) -> dict:
        with self.transaction() as db:
            item = self.get("memories", item_id)
            db.execute("DELETE FROM memories WHERE id = ?", (item_id,))
            self.log("action", action="forget", id=item_id)
        return item

    # Goals and plans

    def add_goal(self, title: str, plan: str = "", long_range: bool = False) -> dict:
        now = self.now()
        return self._insert(
            "goals", "add_goal", title=title, plan=plan, long_range=int(long_range),
            created_at=now, updated_at=now,
        )

    def goals(self) -> list[dict]:
        return self.rows("SELECT * FROM goals ORDER BY id")

    def sign_off_plan(self, goal_id: int) -> dict:
        return self._update("goals", goal_id, "sign_off_plan", signed_off=1, updated_at=self.now())

    def _write_plan(self, goal_id: int, plan: str) -> dict:
        """Only the approval gate should call this."""
        return self._update("goals", goal_id, "change_plan", plan=plan, updated_at=self.now())

    # Tasks

    def add_task(self, title: str, can_hand_off: bool = False) -> dict:
        return self._insert(
            "tasks", "add_task", title=title, can_hand_off=int(can_hand_off), created_at=self.now()
        )

    def tasks(self) -> list[dict]:
        return self.rows("SELECT * FROM tasks WHERE status = 'open' ORDER BY id")

    def complete_task(self, task_id: int) -> dict:
        return self._update("tasks", task_id, "complete_task", status="done", done_at=self.now())

    def hand_off_task(self, task_id: int) -> dict:
        with self.transaction():
            task = self.get("tasks", task_id)
            if task["status"] != "open":
                raise ValueError("That task is no longer open.")
            self._update("tasks", task_id, "hand_off_task", status="handed_off", done_at=self.now())
            return self.add_handoff(task["title"])

    # Handoffs and sign-off

    def add_handoff(self, title: str) -> dict:
        return self._insert("handoffs", "add_handoff", title=title, created_at=self.now())

    def handoffs(self) -> list[dict]:
        return self.rows("SELECT * FROM handoffs WHERE status = 'open' ORDER BY id")

    def finish_handoff(self, handoff_id: int, result: str = "") -> dict:
        with self.transaction():
            handoff = self.get("handoffs", handoff_id)
            if handoff["status"] != "open":
                raise ValueError("That handoff is already finished.")
            self._update(
                "handoffs", handoff_id, "finish_handoff",
                status="finished", result=result, finished_at=self.now(),
            )
            return self._insert(
                "signoffs", "await_signoff", title=handoff["title"], detail=result,
                handoff_id=handoff_id, created_at=self.now(),
            )

    def signoffs(self) -> list[dict]:
        return self.rows("SELECT * FROM signoffs WHERE status = 'waiting' ORDER BY id")

    def decide_signoff(self, signoff_id: int, accepted: bool) -> dict:
        with self.transaction():
            item = self.get("signoffs", signoff_id)
            if item["status"] != "waiting":
                raise ValueError("That work has already been dealt with.")
            status = "signed_off" if accepted else "returned"
            item = self._update("signoffs", signoff_id, status, status=status, decided_at=self.now())
            if not accepted and item["handoff_id"]:
                self._update("handoffs", item["handoff_id"], "reopen_handoff", status="open", finished_at=None)
            return item

    # Attention

    def add_attention(self, title: str) -> dict:
        return self._insert("attention", "add_attention", title=title, created_at=self.now())

    def attention(self) -> list[dict]:
        return self.rows("SELECT * FROM attention WHERE status = 'open' ORDER BY id")

    def clear_attention(self, item_id: int) -> dict:
        return self._update("attention", item_id, "clear_attention", status="cleared")

    # Conversation

    def add_message(self, role: str, text: str) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO messages (role, text, created_at) VALUES (?, ?, ?)",
                (role, text, self.now()),
            )
            self.log("conversation", role=role, text=text)

    def messages(self, limit: int = 50) -> list[dict]:
        return list(reversed(self.rows("SELECT * FROM messages ORDER BY id DESC LIMIT ?", limit)))
