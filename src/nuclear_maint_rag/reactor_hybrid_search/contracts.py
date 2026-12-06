"""Data contracts for heterogeneous BM25 + dense-projection RRF hybrid search."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True, frozen=True)
class SearchChunkInput:
    """Eligible workpack chunk entering hybrid retrieval after ACL and revision gates."""

    chunk_id: str
    equipment_code: str
    rad_zone: str
    phase: str
    title: str
    body: str
    lexical_scale: float = 1.0
    dense_scale: float = 1.0


@dataclass(slots=True, frozen=True)
class RankedChunkHit:
    """Single scored workpack chunk with channel ranks, RRF fusion, and softmax prob."""

    chunk_id: str
    equipment_code: str
    bm25_raw: float
    dense_raw: float
    bm25_rank: int
    dense_rank: int
    rrf_score: float
    ips_adjusted_rrf: float
    softmax_prob: float
    lexical_overlap_ratio: float


@dataclass(slots=True, frozen=True)
class HybridSearchOutput:
    """Ranked search results and numerical/cache diagnostics."""

    config_hash: str
    cache_hit: bool
    hits: tuple[RankedChunkHit, ...]
    entropy_ratio: float
    diagnostics: dict[str, float] = field(default_factory=dict)
