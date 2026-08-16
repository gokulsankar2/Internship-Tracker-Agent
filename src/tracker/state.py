"""Local SQLite state: dedup + checkpointing.

This is the source of truth for "have we already handled this email /
this application" — the Sheet is the human-facing view and shouldn't be
read back and re-parsed for dedup logic (fragile if the user edits rows).

Two dedup layers live here:
  1. `processed_messages` — every Gmail message ID ever processed (any
     outcome), so an overlapping re-scan never re-sends the same email to
     the LLM.
  2. `applications` — normalized company|role keys, checked before writing
     a new Sheet row, to catch duplicate confirmation emails for the same
     application (e.g. company site + a LinkedIn relay).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

DEDUP_WINDOW_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT,
    processed_at TEXT NOT NULL,
    classification TEXT NOT NULL,  -- 'confirmed' | 'rejected' | 'error'
    internal_date INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    date_applied TEXT,
    location TEXT,
    source_ats TEXT,
    gmail_message_id TEXT NOT NULL,
    gmail_thread_id TEXT,
    sheet_row_number INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_applications_dedup_key ON applications(dedup_key);

CREATE TABLE IF NOT EXISTS checkpoint (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_internal_date INTEGER,
    last_run_at TEXT
);
"""


class StateStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "StateStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- processed_messages (mechanical dedup) --------------------------

    def is_message_processed(self, message_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM processed_messages WHERE message_id = ?", (message_id,)
        ).fetchone()
        return row is not None

    def mark_message_processed(
        self,
        message_id: str,
        thread_id: str,
        classification: Literal["confirmed", "rejected", "error"],
        internal_date_ms: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO processed_messages
                (message_id, thread_id, processed_at, classification, internal_date)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                classification = excluded.classification,
                processed_at = excluded.processed_at
            """,
            (
                message_id,
                thread_id,
                datetime.now(timezone.utc).isoformat(),
                classification,
                internal_date_ms,
            ),
        )
        self._conn.commit()

    # -- applications (semantic dedup) -----------------------------------

    @staticmethod
    def make_dedup_key(company: str, role: str) -> str:
        def normalize(s: str) -> str:
            return re.sub(r"\s+", " ", s.strip().lower())

        return f"{normalize(company)}|{normalize(role)}"

    def find_recent_duplicate(
        self, dedup_key: str, window_days: int = DEDUP_WINDOW_DAYS
    ) -> Optional[sqlite3.Row]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        return self._conn.execute(
            """
            SELECT * FROM applications
            WHERE dedup_key = ? AND created_at >= ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (dedup_key, cutoff),
        ).fetchone()

    def record_application(
        self,
        dedup_key: str,
        company: str,
        role: str,
        date_applied: str,
        location: str,
        source_ats: str,
        gmail_message_id: str,
        gmail_thread_id: str,
        sheet_row_number: Optional[int] = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO applications
                (dedup_key, company, role, date_applied, location, source_ats,
                 gmail_message_id, gmail_thread_id, sheet_row_number, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedup_key,
                company,
                role,
                date_applied,
                location,
                source_ats,
                gmail_message_id,
                gmail_thread_id,
                sheet_row_number,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()

    def application_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS c FROM applications").fetchone()
        return row["c"]

    # -- checkpoint --------------------------------------------------------

    def get_checkpoint(self) -> Optional[int]:
        """Return the Gmail internalDate (epoch ms) of the newest processed
        message, or None if no checkpoint has been set yet (first run)."""
        row = self._conn.execute(
            "SELECT last_internal_date FROM checkpoint WHERE id = 1"
        ).fetchone()
        return row["last_internal_date"] if row else None

    def get_last_run_at(self) -> Optional[str]:
        row = self._conn.execute(
            "SELECT last_run_at FROM checkpoint WHERE id = 1"
        ).fetchone()
        return row["last_run_at"] if row else None

    def set_checkpoint(self, internal_date_ms: int) -> None:
        self._conn.execute(
            """
            INSERT INTO checkpoint (id, last_internal_date, last_run_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                last_internal_date = MAX(checkpoint.last_internal_date, excluded.last_internal_date),
                last_run_at = excluded.last_run_at
            """,
            (internal_date_ms, datetime.now(timezone.utc).isoformat()),
        )
        self._conn.commit()

    def touch_last_run(self) -> None:
        """Record that a run happened even if no messages were processed
        (so `status` reflects reality without moving the checkpoint)."""
        self._conn.execute(
            """
            INSERT INTO checkpoint (id, last_internal_date, last_run_at)
            VALUES (1, NULL, ?)
            ON CONFLICT(id) DO UPDATE SET last_run_at = excluded.last_run_at
            """,
            (datetime.now(timezone.utc).isoformat(),),
        )
        self._conn.commit()


def epoch_ms_to_gmail_after_date(epoch_ms: int) -> str:
    """Convert a Gmail internalDate (epoch ms) to the YYYY/MM/DD format
    Gmail's `after:` search operator expects. Subtracts one day as a safety
    margin since `after:` is date-granular, not time-granular — otherwise
    messages later the same day as the checkpoint could be missed."""
    dt = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc) - timedelta(days=1)
    return dt.strftime("%Y/%m/%d")
