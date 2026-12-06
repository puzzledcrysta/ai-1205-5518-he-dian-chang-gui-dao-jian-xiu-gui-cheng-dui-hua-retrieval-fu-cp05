"""Contracts for character-offset span grounding and OOD calibration gating."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class GroundedSpanCitation:
    """Verified character-offset citation pointing into raw workpack body."""

    chunk_id: str
    char_start: int
    char_end: int
    raw_excerpt: str
    matched_terms: tuple[str, ...]
    calibrated_support: float


@dataclass(slots=True, frozen=True)
class GroundingCandidateInput:
    """Candidate chunk passed from hybrid search into verification."""

    chunk_id: str
    raw_body: str
    rrf_score: float
    raw_softmax_prob: float
    lexical_overlap_ratio: float


@dataclass(slots=True, frozen=True)
class GroundingVerdict:
    """Final grounding and abstention gate decision."""

    abstained: bool
    decision_code: str  # GROUNDED | ABSTAIN_OOD | ABSTAIN_LOW_EVIDENCE | ABSTAIN_NO_CANDIDATES
    calibrated_top_prob: float
    entropy_ratio: float
    citations: tuple[GroundedSpanCitation, ...] = field(default_factory=tuple)
    diagnostics: dict[str, float] = field(default_factory=dict)
