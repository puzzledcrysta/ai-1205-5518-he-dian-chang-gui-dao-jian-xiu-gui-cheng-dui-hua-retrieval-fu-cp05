"""Public service facade for nuclear maintenance multi-turn query resolution."""

from __future__ import annotations

from typing import Iterable

from .contracts import DialogueTurn, QueryResolutionRequest, ResolvedMaintQuery
from .coref_engine import DEFAULT_EQUIPMENT_ALIASES, resolve_dialogue_turns


class IslandQueryService:
    """Resolves turbine/valve multi-turn queries using equipment alias tables."""

    def __init__(self, alias_map: dict[str, str] | None = None) -> None:
        self._alias_map: dict[str, str] = dict(DEFAULT_EQUIPMENT_ALIASES)
        if alias_map:
            self._alias_map.update(alias_map)

    def update_aliases(self, new_aliases: dict[str, str]) -> None:
        """Replace custom aliases while preserving built-in defaults."""
        self._alias_map = dict(DEFAULT_EQUIPMENT_ALIASES)
        self._alias_map.update(new_aliases)

    def resolve(self, request: QueryResolutionRequest) -> ResolvedMaintQuery:
        """Resolve a QueryResolutionRequest into a standalone query descriptor."""
        return resolve_dialogue_turns(
            dialogue_id=request.dialogue_id,
            turns=request.turns,
            alias_map=self._alias_map,
            explicit_hint=request.explicit_equipment_hint,
        )

    def resolve_raw(
        self,
        dialogue_id: str,
        raw_turns: Iterable[dict[str, str] | str],
        explicit_hint: str | None = None,
    ) -> ResolvedMaintQuery:
        """Convenience wrapper accepting dict or plain string turn payloads."""
        parsed: list[DialogueTurn] = []
        for idx, item in enumerate(raw_turns):
            if isinstance(item, str):
                parsed.append(DialogueTurn(speaker="engineer", text=item))
            else:
                parsed.append(
                    DialogueTurn(
                        speaker=str(item.get("speaker", f"turn-{idx}")),
                        text=str(item.get("text", "")),
                    )
                )
        return self.resolve(
            QueryResolutionRequest(
                dialogue_id=dialogue_id,
                turns=tuple(parsed),
                explicit_equipment_hint=explicit_hint,
            )
        )
