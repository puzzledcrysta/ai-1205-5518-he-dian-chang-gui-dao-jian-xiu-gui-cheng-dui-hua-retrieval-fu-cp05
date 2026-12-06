"""Plant-phase compatibility guard for workpack retrieval.

Full-power operation must never surface cold-shutdown disassembly workpacks.
Shutdown phases (refuel outage / cold shutdown / hot standby) share outage
workpacks, while POWER_OPS is only compatible with POWER_OPS workpacks.
"""

from __future__ import annotations

from typing import Any, Sequence

POWER_OPS = "POWER_OPS"
SHUTDOWN_PHASES = frozenset({"REFUEL_OUTAGE", "COLD_SHUTDOWN", "HOT_STANDBY"})


def normalize_phase(raw: str | None) -> str:
    """Normalize a phase label to an upper-case canonical token."""
    return str(raw or "").strip().upper()


def is_phase_compatible(query_phase: str | None, chunk_phase: str | None) -> bool:
    """Return True iff a workpack phase may answer a query phase."""
    q = normalize_phase(query_phase)
    c = normalize_phase(chunk_phase)
    if not c:
        # Unknown chunk phase is treated as compatible (legacy corpus compatibility).
        return True
    if q == POWER_OPS or c == POWER_OPS:
        # Full-power procedures are only valid at full power, and vice versa.
        return q == c
    if q in SHUTDOWN_PHASES and c in SHUTDOWN_PHASES:
        return True
    return q == c


def apply_phase_guard(
    chunks: Sequence[dict[str, Any]],
    query_phase: str | None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Split chunks into phase-eligible list and chunk-id -> exclusion reason map."""
    eligible: list[dict[str, Any]] = []
    excluded: dict[str, str] = {}
    norm_query = normalize_phase(query_phase)
    for chunk in chunks:
        chunk_phase = normalize_phase(chunk.get("phase"))
        if is_phase_compatible(norm_query, chunk_phase):
            eligible.append(chunk)
        else:
            excluded[str(chunk["chunk_id"])] = (
                f"PHASE_GUARD:{norm_query or 'UNKNOWN'}!=PHASE:{chunk_phase or 'UNKNOWN'}"
            )
    return eligible, excluded
