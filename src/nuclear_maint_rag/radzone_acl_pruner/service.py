"""Service layer for pre-retrieval radiation-zone ACL pruning with versioned cache."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.vault_sqlite import canonical_sha256
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from .contracts import AclPolicyRule, EngineerAccessContext, PrunedCorpusResult, ZoneDecision
from .zone_lattice import evaluate_zone_access, parse_acl_rules


class RadzoneAclPrunerService:
    """Prunes workpack chunks by radiation zone ACL before retrieval scoring."""

    def __init__(self, initial_snapshot: DocPolicySnapshot) -> None:
        self._active_hash: str = initial_snapshot.config_hash
        self._rules: tuple[AclPolicyRule, ...] = parse_acl_rules(initial_snapshot.acl_rules)
        self._cache: dict[tuple[str, str, int, tuple[str, ...], str], PrunedCorpusResult] = {}
        self.invalidation_count: int = 0

    def on_policy_change(self, snapshot: DocPolicySnapshot) -> None:
        """Invalidate pre-retrieval ACL cache when versioner config_hash changes."""
        if snapshot.config_hash != self._active_hash:
            self._active_hash = snapshot.config_hash
            self._rules = parse_acl_rules(snapshot.acl_rules)
            self._cache.clear()
            self.invalidation_count += 1

    @property
    def active_config_hash(self) -> str:
        """Current policy config hash governing ACL checks."""
        return self._active_hash

    def check_zone(self, zone: str, context: EngineerAccessContext) -> ZoneDecision:
        """Evaluate a single zone decision without corpus scanning."""
        return evaluate_zone_access(zone, context, self._rules)

    def prune_corpus(
        self,
        workpack_chunks: Sequence[dict[str, Any]],
        context: EngineerAccessContext,
        config_hash: str | None = None,
    ) -> PrunedCorpusResult:
        """Filter chunks to only ACL-permitted radiation zones using versioned cache."""
        effective_hash = config_hash or self._active_hash
        if effective_hash != self._active_hash:
            self._cache.clear()
            self._active_hash = effective_hash

        extra_sig = tuple(
            sorted(f"{r.rule_id}:{r.effect}:{r.role}:{r.zone}:{r.clearance_min}" for r in context.extra_rules)
        )
        corpus_sig = canonical_sha256(
            [(str(c.get("chunk_id", "")), str(c.get("rad_zone", ""))) for c in workpack_chunks]
        )
        cache_key = (
            effective_hash,
            context.role.upper().strip(),
            context.clearance_level,
            extra_sig,
            corpus_sig,
        )
        cached = self._cache.get(cache_key)
        if cached is not None:
            return PrunedCorpusResult(
                config_hash=cached.config_hash,
                cache_hit=True,
                permitted_chunk_ids=cached.permitted_chunk_ids,
                blocked_chunks=cached.blocked_chunks,
                zone_decisions=cached.zone_decisions,
                conflict_reports=cached.conflict_reports,
            )

        zone_cache: dict[str, ZoneDecision] = {}
        permitted: list[str] = []
        blocked: dict[str, str] = {}
        conflicts: list[str] = []

        for chunk in workpack_chunks:
            cid = str(chunk["chunk_id"])
            zone = str(chunk.get("rad_zone", "RCA-RED")).upper().strip()
            decision = zone_cache.get(zone)
            if decision is None:
                decision = evaluate_zone_access(zone, context, self._rules)
                zone_cache[zone] = decision
                if decision.overridden_allow_rules and decision.matched_deny_rules:
                    conflicts.append(
                        f"zone={zone} role={context.role}: DENY({','.join(decision.matched_deny_rules)}) "
                        f"overrode ALLOW({','.join(decision.overridden_allow_rules)})"
                    )
            if decision.allowed:
                permitted.append(cid)
            else:
                blocked[cid] = f"{decision.reason_code}:{zone}"

        result = PrunedCorpusResult(
            config_hash=effective_hash,
            cache_hit=False,
            permitted_chunk_ids=tuple(permitted),
            blocked_chunks=blocked,
            zone_decisions=zone_cache,
            conflict_reports=tuple(sorted(conflicts)),
        )
        self._cache[cache_key] = result
        return result
