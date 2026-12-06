"""Public service facade for nuclear maintenance multi-turn query resolution."""

from __future__ import annotations

from typing import Iterable

from ..core.vault_sqlite import canonical_sha256
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from .contracts import DialogueTurn, QueryResolutionRequest, ResolvedMaintQuery
from .coref_engine import DEFAULT_EQUIPMENT_ALIASES, resolve_dialogue_turns


class IslandQueryService:
    """Resolves turbine/valve multi-turn queries using equipment alias tables."""

    def __init__(
        self,
        alias_map: dict[str, str] | None = None,
        initial_snapshot: DocPolicySnapshot | None = None,
    ) -> None:
        self._alias_map: dict[str, str] = dict(DEFAULT_EQUIPMENT_ALIASES)
        if alias_map:
            self._alias_map.update(alias_map)
        self._active_config_hash: str = initial_snapshot.config_hash if initial_snapshot else ""
        self.invalidation_count: int = 0

    def update_aliases(self, new_aliases: dict[str, str]) -> None:
        """Replace custom aliases while preserving built-in defaults."""
        self._alias_map = dict(DEFAULT_EQUIPMENT_ALIASES)
        self._alias_map.update(new_aliases)

    def on_policy_change(self, snapshot: DocPolicySnapshot) -> None:
        """Hot-reload equipment aliases when a versioned policy epoch is published."""
        if snapshot.config_hash != self._active_config_hash:
            self._active_config_hash = snapshot.config_hash
            if snapshot.equipment_aliases:
                self.update_aliases(dict(snapshot.equipment_aliases))
            self.invalidation_count += 1

    @property
    def alias_fingerprint(self) -> str:
        """Deterministic fingerprint of the alias table actually in force."""
        return canonical_sha256(sorted(self._alias_map.items()))

    @property
    def alias_count(self) -> int:
        """Number of aliases currently resolvable."""
        return len(self._alias_map)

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
