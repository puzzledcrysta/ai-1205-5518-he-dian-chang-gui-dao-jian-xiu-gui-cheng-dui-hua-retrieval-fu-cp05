"""Service facade for workpack revision lifecycle filtering and cache invalidation."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.vault_sqlite import canonical_sha256, parse_utc_instant
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from .contracts import FilteredRevisionBatch
from .lifecycle_window import build_revision_meta, evaluate_revision_validity


class WorkpackRevFilterService:
    """Filters ACL-permitted workpack chunks against active revision windows."""

    def __init__(self, initial_snapshot: DocPolicySnapshot) -> None:
        self._active_hash: str = initial_snapshot.config_hash
        self._overrides: dict[str, dict[str, Any]] = dict(initial_snapshot.workpack_overrides)
        self._cache: dict[tuple[str, str, str, bool], FilteredRevisionBatch] = {}
        self.invalidation_count: int = 0

    def on_policy_change(self, snapshot: DocPolicySnapshot) -> None:
        """Invalidate cached revision evaluations when policy snapshot changes."""
        if snapshot.config_hash != self._active_hash:
            self._active_hash = snapshot.config_hash
            self._overrides = dict(snapshot.workpack_overrides)
            self._cache.clear()
            self.invalidation_count += 1

    @property
    def active_config_hash(self) -> str:
        """Active policy config hash."""
        return self._active_hash

    def filter_active(
        self,
        chunks: Sequence[dict[str, Any]],
        as_of_utc: str,
        strict_overlap: bool = False,
        config_hash: str | None = None,
    ) -> FilteredRevisionBatch:
        """Return only chunks whose revision is ACTIVE and covers as_of_utc."""
        effective_hash = config_hash or self._active_hash
        if effective_hash != self._active_hash:
            self._cache.clear()
            self._active_hash = effective_hash

        norm_utc = parse_utc_instant(as_of_utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        chunk_sig = canonical_sha256(
            [
                (
                    str(c.get("chunk_id", "")),
                    str(c.get("status", "")),
                    int(c.get("revision_num", 1)),
                    str(c.get("effective_from_utc", "")),
                    str(c.get("effective_until_utc", "")),
                )
                for c in chunks
            ]
        )
        cache_key = (effective_hash, norm_utc, chunk_sig, strict_overlap)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return FilteredRevisionBatch(
                config_hash=cached.config_hash,
                as_of_utc=cached.as_of_utc,
                cache_hit=True,
                active_chunk_ids=cached.active_chunk_ids,
                rejected_chunks=cached.rejected_chunks,
                overlap_conflicts=cached.overlap_conflicts,
            )

        metas = [build_revision_meta(chunk, self._overrides) for chunk in chunks]
        active, rejected, overlaps = evaluate_revision_validity(
            metas, as_of_utc=norm_utc, strict_overlap=strict_overlap
        )
        batch = FilteredRevisionBatch(
            config_hash=effective_hash,
            as_of_utc=norm_utc,
            cache_hit=False,
            active_chunk_ids=tuple(active),
            rejected_chunks=rejected,
            overlap_conflicts=tuple(overlaps),
        )
        self._cache[cache_key] = batch
        return batch
