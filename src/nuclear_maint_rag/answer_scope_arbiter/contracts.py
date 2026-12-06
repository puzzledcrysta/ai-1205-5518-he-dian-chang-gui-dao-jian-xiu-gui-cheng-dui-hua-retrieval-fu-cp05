"""Contracts for per-device answer-scope arbitration and isolated safety notices."""

from __future__ import annotations

from dataclasses import dataclass, field


class AnswerScope:
    """Answer scope verdicts decided by the system before citation synthesis."""

    TARGET_DEVICE = "TARGET_DEVICE"
    SYSTEM_SAFETY_ONLY = "SYSTEM_SAFETY_ONLY"
    ABSTAIN = "ABSTAIN"
    UNSCOPED = "UNSCOPED"


@dataclass(slots=True, frozen=True)
class SafetyNotice:
    """Same-equipment-system safety excerpt that is never a work step."""

    chunk_id: str
    equipment_code: str
    rad_zone: str
    relation: str  # SAME_EQUIPMENT_SYSTEM
    char_start: int
    char_end: int
    raw_excerpt: str
    matched_terms: tuple[str, ...]


@dataclass(slots=True, frozen=True)
class ScopeDecision:
    """System-arbitrated answer scope, retrieval allow-list, and safety notices."""

    answer_scope: str
    reason_code: str
    key_equipment: str
    retrieval_chunk_ids: tuple[str, ...]
    suppressed_related_chunk_ids: tuple[str, ...]
    safety_notices: tuple[SafetyNotice, ...] = field(default_factory=tuple)
    rationale: str = ""
