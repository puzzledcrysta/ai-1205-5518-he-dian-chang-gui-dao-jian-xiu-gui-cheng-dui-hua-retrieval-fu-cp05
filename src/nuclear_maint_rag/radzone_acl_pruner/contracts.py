"""Data contracts for pre-retrieval radiation-zone ACL pruning."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class AclPolicyRule:
    """Single radiation-zone access rule."""

    rule_id: str
    effect: str  # ALLOW | DENY
    role: str
    zone: str
    clearance_min: int = 1


@dataclass(slots=True, frozen=True)
class EngineerAccessContext:
    """Caller identity and radiation clearance attributes."""

    role: str
    clearance_level: int
    extra_rules: tuple[AclPolicyRule, ...] = field(default_factory=tuple)


@dataclass(slots=True, frozen=True)
class ZoneDecision:
    """ACL verdict for a single radiation control zone."""

    zone: str
    allowed: bool
    reason_code: str
    matched_deny_rules: tuple[str, ...]
    matched_allow_rules: tuple[str, ...]
    overridden_allow_rules: tuple[str, ...]


@dataclass(slots=True, frozen=True)
class PrunedCorpusResult:
    """Pre-retrieval ACL filtering output prior to workpack revision/ranking."""

    config_hash: str
    cache_hit: bool
    permitted_chunk_ids: tuple[str, ...]
    blocked_chunks: dict[str, str]
    zone_decisions: dict[str, ZoneDecision]
    conflict_reports: tuple[str, ...]
