"""Data contracts for nuclear turbine-island multi-turn query resolution."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class DialogueTurn:
    """Single conversational utterance from engineer or assistant."""

    speaker: str
    text: str


@dataclass(slots=True, frozen=True)
class QueryResolutionRequest:
    """Input bundle for resolving multi-turn maintenance inquiries."""

    dialogue_id: str
    turns: tuple[DialogueTurn, ...]
    explicit_equipment_hint: str | None = None


@dataclass(slots=True, frozen=True)
class ResolvedMaintQuery:
    """Normalized standalone maintenance query with resolved equipment coreference."""

    dialogue_id: str
    raw_last_turn: str
    rewritten_query: str
    resolved_equipment: tuple[str, ...]
    coref_links: dict[str, str]
    plant_phase: str
    intent_category: str
    search_terms: tuple[str, ...]
    resolution_notes: tuple[str, ...] = field(default_factory=tuple)
