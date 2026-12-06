"""Top-level orchestration facade for nuclear_maint_rag."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from .core.vault_sqlite import load_json_payload
from .answer_scope_arbiter import AnswerScope, apply_phase_guard, arbitrate_answer_scope, is_phase_compatible
from .island_query_resolver import IslandQueryService
from .maint_rag_audit import MaintRagAuditService, MaintRagReport
from .nuke_doc_versioner import DocPolicySnapshot, NukeDocVersionService, PublishDelta
from .radzone_acl_pruner import AclPolicyRule, EngineerAccessContext, RadzoneAclPrunerService
from .reactor_hybrid_search import HybridSearchOutput, ReactorHybridSearchService, SearchChunkInput
from .step_ground_verify import GroundingCandidateInput, GroundingVerdict, StepGroundVerifyService
from .workpack_rev_filter import WorkpackRevFilterService


class NuclearRagPipeline:
    """End-to-end pipeline connecting query resolution, ACL, revisions, search, grounding, and audit."""

    def __init__(
        self,
        db_path: str | Path,
        policy_path: str | Path,
        workpacks_path: str | Path,
        snapshot_path: str | Path | None = None,
    ) -> None:
        self._policy = load_json_payload(policy_path)
        self._workpacks: list[dict[str, Any]] = list(load_json_payload(workpacks_path))
        self.versioner = NukeDocVersionService(
            db_path=db_path,
            initial_policy=self._policy,
            snapshot_path=snapshot_path,
        )
        snap = self.versioner.current_snapshot()

        # Equipment aliases seeded from the on-disk policy, then overlaid with the
        # persisted epoch so hot-published aliases survive a pipeline restart.
        initial_aliases = dict(self._policy.get("equipment_aliases") or {})
        if snap.equipment_aliases:
            initial_aliases.update(snap.equipment_aliases)
        self.query_resolver = IslandQueryService(
            alias_map=initial_aliases,
            initial_snapshot=snap,
        )
        self.acl_pruner = RadzoneAclPrunerService(snap)
        self.rev_filter = WorkpackRevFilterService(snap)
        self.hybrid_search = ReactorHybridSearchService(snap)
        self.grounder = StepGroundVerifyService(snap)
        self.auditor = MaintRagAuditService(db_path=db_path)

        self.versioner.register_invalidation_hook(self.query_resolver.on_policy_change)
        self.versioner.register_invalidation_hook(self.acl_pruner.on_policy_change)
        self.versioner.register_invalidation_hook(self.rev_filter.on_policy_change)
        self.versioner.register_invalidation_hook(self.hybrid_search.on_policy_change)
        self.versioner.register_invalidation_hook(self.grounder.on_policy_change)

    def answer_dialogue(
        self,
        dialogue_id: str,
        turns: Sequence[dict[str, str] | str],
        role: str,
        clearance_level: int,
        as_of_utc: str,
        extra_acl_rules: Sequence[dict[str, Any]] = (),
        top_k: int = 4,
    ) -> tuple[MaintRagReport, int]:
        """Execute full pre-pruned conversational RAG pipeline and persist audit record."""
        snapshot = self.versioner.current_snapshot()
        resolved = self.query_resolver.resolve_raw(dialogue_id=dialogue_id, raw_turns=turns)

        parsed_extra = tuple(
            AclPolicyRule(
                rule_id=str(r.get("rule_id", f"EXTRA-{i}")),
                effect=str(r.get("effect", "DENY")).upper(),
                role=str(r.get("role", role)).upper(),
                zone=str(r.get("zone", "*")).upper(),
                clearance_min=int(r.get("clearance_min", 1)),
            )
            for i, r in enumerate(extra_acl_rules)
        )
        ctx = EngineerAccessContext(
            role=role,
            clearance_level=clearance_level,
            extra_rules=parsed_extra,
        )

        # Stage 2: Pre-retrieval radiation-zone ACL pruning
        acl_res = self.acl_pruner.prune_corpus(
            self._workpacks,
            context=ctx,
            config_hash=snapshot.config_hash,
        )
        permitted_set = set(acl_res.permitted_chunk_ids)
        permitted_chunks = [c for c in self._workpacks if c["chunk_id"] in permitted_set]

        # Stage 3: Workpack UTC half-open effective window & revocation filter
        rev_res = self.rev_filter.filter_active(
            permitted_chunks,
            as_of_utc=as_of_utc,
            config_hash=snapshot.config_hash,
        )
        active_set = set(rev_res.active_chunk_ids)
        active_permitted_chunks = [c for c in permitted_chunks if c["chunk_id"] in active_set]

        # Stage 3b: Plant-phase compatibility guard (full power != cold-shutdown disassembly)
        phase_eligible_chunks, phase_excluded = apply_phase_guard(
            active_permitted_chunks, resolved.plant_phase
        )

        # Stage 3c: System-arbitrated per-device answer scope & isolated safety notices
        scope = arbitrate_answer_scope(
            resolved_equipment=resolved.resolved_equipment,
            plant_phase=resolved.plant_phase,
            phase_eligible_chunks=phase_eligible_chunks,
            all_chunks=self._workpacks,
            acl_blocked=acl_res.blocked_chunks,
            rev_rejected=rev_res.rejected_chunks,
            phase_excluded=phase_excluded,
            system_map=self._policy.get("equipment_systems"),
        )
        scoped_set = set(scope.retrieval_chunk_ids)
        eligible_chunks = [
            c for c in phase_eligible_chunks if str(c.get("chunk_id", "")) in scoped_set
        ]

        # Stage 4: Heterogeneous BM25 + dense cosine RRF retrieval + stable softmax
        search_inputs = [
            SearchChunkInput(
                chunk_id=str(c["chunk_id"]),
                equipment_code=str(c.get("equipment_code", "")),
                rad_zone=str(c.get("rad_zone", "")),
                phase=str(c.get("phase", "")),
                title=str(c.get("title", "")),
                body=str(c.get("body", "")),
            )
            for c in eligible_chunks
        ]
        if search_inputs:
            search_res = self.hybrid_search.search(
                query_text=resolved.rewritten_query,
                target_equipment=resolved.resolved_equipment,
                chunks=search_inputs,
                top_k=top_k,
                config_hash=snapshot.config_hash,
            )
        else:
            search_res = HybridSearchOutput(
                config_hash=snapshot.config_hash,
                cache_hit=False,
                hits=(),
                entropy_ratio=1.0,
                diagnostics={"candidate_pool": 0.0},
            )

        # Stage 5: Multibyte CJK+symbol char-offset grounding & OOD calibration gate
        chunk_by_id = {str(c["chunk_id"]): c for c in eligible_chunks}
        ground_inputs = [
            GroundingCandidateInput(
                chunk_id=hit.chunk_id,
                raw_body=str(chunk_by_id[hit.chunk_id]["body"]),
                rrf_score=hit.rrf_score,
                raw_softmax_prob=hit.softmax_prob,
                lexical_overlap_ratio=hit.lexical_overlap_ratio,
            )
            for hit in search_res.hits
            if hit.chunk_id in chunk_by_id
        ]
        if scope.answer_scope == AnswerScope.SYSTEM_SAFETY_ONLY:
            # Target unavailable: no work steps may be cited from other equipment.
            verdict = GroundingVerdict(
                abstained=True,
                decision_code="ABSTAIN_TARGET_WORKPACK_UNAVAILABLE",
                calibrated_top_prob=0.0,
                entropy_ratio=search_res.entropy_ratio,
                citations=(),
                diagnostics={"scope_safety_notices": float(len(scope.safety_notices))},
            )
        else:
            verdict = self.grounder.verify(
                candidates=ground_inputs,
                query_terms=resolved.search_terms,
                entropy_ratio=search_res.entropy_ratio,
            )

        # Stage 7: Synthesis and persistent audit logging
        return self.auditor.record_execution(
            role=role,
            as_of_utc=as_of_utc,
            snapshot=snapshot,
            resolved=resolved,
            acl_res=acl_res,
            rev_res=rev_res,
            search_res=search_res,
            verdict=verdict,
            scope=scope,
            phase_excluded=phase_excluded,
            alias_fingerprint=self.query_resolver.alias_fingerprint,
            alias_count=self.query_resolver.alias_count,
        )

    def publish_policy(self, delta: PublishDelta) -> DocPolicySnapshot:
        """Commit new versioned ACL/workpack policy and propagate cache invalidations."""
        return self.versioner.publish_update(delta)

    def rollback_policy(self, expected_version: int, target_version: int, actor: str) -> DocPolicySnapshot:
        """Roll back to an earlier policy epoch under optimistic lock."""
        return self.versioner.rollback(expected_version=expected_version, target_version=target_version, actor=actor)

    def close(self) -> None:
        """Close SQLite connections held by versioner and auditor."""
        self.versioner.close()
        self.auditor.close()


def default_project_root() -> Path:
    """Resolve repository root relative to package location."""
    return Path(__file__).resolve().parents[2]


def build_pipeline(
    db_path: str | Path,
    policy_path: str | Path | None = None,
    workpacks_path: str | Path | None = None,
    snapshot_path: str | Path | None = None,
) -> NuclearRagPipeline:
    """Construct NuclearRagPipeline with default config/sample_data paths when omitted."""
    root = default_project_root()
    pol = Path(policy_path) if policy_path else root / "configs" / "nuclear_rag_policy.json"
    wps = Path(workpacks_path) if workpacks_path else root / "sample_data" / "maint_workpacks.json"
    return NuclearRagPipeline(
        db_path=db_path,
        policy_path=pol,
        workpacks_path=wps,
        snapshot_path=snapshot_path,
    )


__all__ = ["NuclearRagPipeline", "build_pipeline", "default_project_root"]
