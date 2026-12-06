"""Public service for hybrid BM25 + dense RRF search with versioned caching."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.vault_sqlite import canonical_sha256
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from .contracts import HybridSearchOutput, SearchChunkInput
from .dual_retriever import fuse_rrf_and_ips, stable_softmax, tokenize_corpus_text


class ReactorHybridSearchService:
    """Executes RRF hybrid search and invalidates cache on config_hash changes."""

    def __init__(self, initial_snapshot: DocPolicySnapshot) -> None:
        self._active_hash: str = initial_snapshot.config_hash
        self._hyper: dict[str, Any] = dict(initial_snapshot.hyperparams)
        self._cache: dict[tuple[str, str, str, int], HybridSearchOutput] = {}
        self.invalidation_count: int = 0

    def on_policy_change(self, snapshot: DocPolicySnapshot) -> None:
        """Invalidate ranker cache when upstream versioned policy changes."""
        if snapshot.config_hash != self._active_hash:
            self._active_hash = snapshot.config_hash
            self._hyper = dict(snapshot.hyperparams)
            self._cache.clear()
            self.invalidation_count += 1

    @staticmethod
    def compute_stable_softmax(logits: Sequence[float]) -> list[float]:
        """Expose  numerically stable softmax for direct calibration callers."""
        return stable_softmax(logits)

    def search(
        self,
        query_text: str,
        target_equipment: Sequence[str],
        chunks: Sequence[SearchChunkInput],
        top_k: int = 5,
        config_hash: str | None = None,
        bm25_multiplier: float = 1.0,
        dense_multiplier: float = 1.0,
    ) -> HybridSearchOutput:
        """Retrieve and fuse top-k chunks with RRF and stable softmax."""
        effective_hash = config_hash or self._active_hash
        if effective_hash != self._active_hash:
            self._cache.clear()
            self._active_hash = effective_hash

        query_sig = canonical_sha256([query_text, sorted(target_equipment), bm25_multiplier, dense_multiplier])
        corpus_sig = canonical_sha256([c.chunk_id for c in chunks])
        cache_key = (effective_hash, query_sig, corpus_sig, top_k)

        cached = self._cache.get(cache_key)
        if cached is not None:
            return HybridSearchOutput(
                config_hash=cached.config_hash,
                cache_hit=True,
                hits=cached.hits,
                entropy_ratio=cached.entropy_ratio,
                diagnostics=cached.diagnostics,
            )

        q_tokens = tokenize_corpus_text(query_text)
        hits, entropy_ratio = fuse_rrf_and_ips(
            chunks=chunks,
            query_tokens=q_tokens,
            target_equipment=target_equipment,
            rrf_k=int(self._hyper.get("rrf_k", 45)),
            bm25_k1=float(self._hyper.get("bm25_k1", 1.45)),
            bm25_b=float(self._hyper.get("bm25_b", 0.72)),
            code_boost=float(self._hyper.get("code_exact_boost", 2.4)),
            ips_gamma=float(self._hyper.get("ips_propensity_gamma", 0.35)),
            bm25_multiplier=bm25_multiplier,
            dense_multiplier=dense_multiplier,
        )
        top_hits = tuple(hits[: max(1, top_k)]) if hits else ()
        output = HybridSearchOutput(
            config_hash=effective_hash,
            cache_hit=False,
            hits=top_hits,
            entropy_ratio=entropy_ratio,
            diagnostics={
                "candidate_pool": float(len(chunks)),
                "rrf_k": float(self._hyper.get("rrf_k", 45)),
                "top_rrf": top_hits[0].rrf_score if top_hits else 0.0,
            },
        )
        self._cache[cache_key] = output
        return output
