"""Contracts for workpack revision lifecycle and UTC effective window filtering."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class WorkpackRevisionMeta:
    """Revision metadata for a single maintenance workpack chunk."""

    chunk_id: str
    workpack_family: str
    revision_num: int
    status: str  # ACTIVE | SUPERSEDED | REVOKED
    effective_from_utc: str
    effective_until_utc: str


@dataclass(slots=True, frozen=True)
class OverlapDiagnostic:
    """Overlap conflict detected between two active workpack revisions."""

    workpack_family: str
    rev_low: int
    rev_high: int
    overlap_start_utc: str
    overlap_end_utc: str


@dataclass(slots=True, frozen=True)
class FilteredRevisionBatch:
    """Result of evaluating workpack revision validity at a UTC query instant."""

    config_hash: str
    as_of_utc: str
    cache_hit: bool
    active_chunk_ids: tuple[str, ...]
    rejected_chunks: dict[str, str]
    overlap_conflicts: tuple[OverlapDiagnostic, ...] = field(default_factory=tuple)
