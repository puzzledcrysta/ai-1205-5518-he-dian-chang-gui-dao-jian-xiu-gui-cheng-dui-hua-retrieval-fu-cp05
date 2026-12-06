"""Contracts for traceable nuclear maintenance RAG response reports and audit logs."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class CitationEntry:
    """Serialized span-verified workpack citation in an audit report."""

    chunk_id: str
    char_start: int
    char_end: int
    raw_excerpt: str
    calibrated_support: float


@dataclass(slots=True, frozen=True)
class MaintRagReport:
    """End-to-end traceable maintenance RAG response report."""

    report_id: str
    dialogue_id: str
    role: str
    as_of_utc: str
    version_id: int
    config_hash: str
    rewritten_query: str
    resolved_equipment: tuple[str, ...]
    plant_phase: str
    intent_category: str
    acl_permitted_count: int
    acl_blocked: dict[str, str]
    acl_conflict_notes: tuple[str, ...]
    rev_active_count: int
    rev_rejected: dict[str, str]
    verdict_code: str
    abstained: bool
    calibrated_confidence: float
    answer_summary: str
    citations: tuple[CitationEntry, ...] = field(default_factory=tuple)
    cache_flags: dict[str, bool] = field(default_factory=dict)
