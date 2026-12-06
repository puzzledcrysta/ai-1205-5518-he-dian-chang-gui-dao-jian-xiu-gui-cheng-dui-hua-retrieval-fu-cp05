"""Contracts for SQLite WAL versioned workpack and ACL policy snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True, frozen=True)
class DocPolicySnapshot:
    """Immutable snapshot of active radiation ACL and workpack policy state."""

    version_id: int
    policy_id: str
    config_hash: str
    committed_by: str
    committed_at_utc: str
    note: str
    acl_rules: tuple[dict[str, Any], ...]
    workpack_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    hyperparams: dict[str, Any] = field(default_factory=dict)
    equipment_aliases: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class VersionRecord:
    """Historical epoch metadata stored in the WAL revision ledger."""

    version_id: int
    policy_id: str
    config_hash: str
    committed_by: str
    committed_at_utc: str
    note: str
    is_active: bool


@dataclass(slots=True, frozen=True)
class PublishDelta:
    """Request payload for publishing a new ACL/workpack policy revision."""

    expected_version: int
    committed_by: str
    note: str
    acl_rules: list[dict[str, Any]] | None = None
    workpack_overrides: dict[str, dict[str, Any]] | None = None
    hyperparams: dict[str, Any] | None = None
    equipment_aliases: dict[str, str] | None = None
