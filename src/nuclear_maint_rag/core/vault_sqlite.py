"""SQLite WAL primitives, optimistic-lock error types, and UTC time helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class NuclearDomainError(Exception):
    """Base exception for nuclear maintenance RAG pipeline failures."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"[{code}] {detail}")


class StaleRevisionError(NuclearDomainError):
    """Raised when a versioned write fails optimistic lock verification."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        super().__init__(
            "STALE_REVISION_CONFLICT",
            f"expected version {expected_version}, current persisted version is {actual_version}",
        )
        self.expected_version = expected_version
        self.actual_version = actual_version


class IntervalOverlapError(NuclearDomainError):
    """Raised when active workpack revision windows overlap."""

    def __init__(self, family: str, rev_a: int, rev_b: int) -> None:
        super().__init__(
            "WORKPACK_WINDOW_OVERLAP",
            f"workpack family {family} has overlapping active revisions r{rev_a} and r{rev_b}",
        )
        self.family = family
        self.rev_a = rev_a
        self.rev_b = rev_b


def open_wal_db(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite database configured in WAL journal mode with row dicts."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def canonical_sha256(payload: Any) -> str:
    """Compute deterministic SHA-256 digest over canonical JSON encoding."""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def atomic_write_json(target: str | Path, payload: Any) -> str:
    """Persist JSON via temporary sibling file and atomic os.replace."""
    dest = Path(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(serialized)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, dest)
    return canonical_sha256(payload)


def parse_utc_instant(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp with explicit timezone offset into UTC datetime."""
    cleaned = raw_ts.strip()
    if cleaned.endswith("Z") or cleaned.endswith("z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        raise NuclearDomainError("MISSING_TIMEZONE", f"timestamp '{raw_ts}' lacks UTC/offset suffix")
    return dt.astimezone(timezone.utc)


def load_json_payload(path: str | Path) -> Any:
    """Read UTF-8 JSON file with explicit error context."""
    target = Path(path)
    if not target.is_file():
        raise NuclearDomainError("CONFIG_NOT_FOUND", f"missing JSON file: {target}")
    with open(target, "r", encoding="utf-8") as handle:
        return json.load(handle)
