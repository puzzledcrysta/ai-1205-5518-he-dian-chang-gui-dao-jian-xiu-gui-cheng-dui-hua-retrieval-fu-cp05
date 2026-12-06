"""Hybrid BM25 + dense-projection RRF retrieval subpackage."""

from .contracts import HybridSearchOutput, RankedChunkHit, SearchChunkInput
from .service import ReactorHybridSearchService

__all__ = [
    "HybridSearchOutput",
    "RankedChunkHit",
    "ReactorHybridSearchService",
    "SearchChunkInput",
]
