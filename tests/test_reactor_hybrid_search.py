"""Unit tests for reactor_hybrid_search module."""

from __future__ import annotations

from decimal import Decimal, getcontext
import math
import unittest

from nuclear_maint_rag.nuke_doc_versioner import DocPolicySnapshot
from nuclear_maint_rag.reactor_hybrid_search import ReactorHybridSearchService, SearchChunkInput


def _snap(cfg_hash: str, rrf_k: int = 45) -> DocPolicySnapshot:
    return DocPolicySnapshot(
        version_id=1,
        policy_id="NP-SEARCH",
        config_hash=cfg_hash,
        committed_by="test",
        committed_at_utc="2026-08-10T00:00:00Z",
        note="search test",
        acl_rules=(),
        hyperparams={"rrf_k": rrf_k, "bm25_k1": 1.45, "bm25_b": 0.72, "code_exact_boost": 2.4},
    )


class TestReactorHybridSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.chunks = [
            SearchChunkInput("WP-CV-1", "CV-104B", "CONV-TURB", "COLD_SHUTDOWN", "主调节阀CV-104B阀杆密封检查", "确认阀杆密封填料间隙保持在±0.05mm以内。"),
            SearchChunkInput("WP-MFP-1", "MFP-02", "RCA-AMBER", "REFUEL_OUTAGE", "主给水泵MFP-02推力瓦核验", "MFP-02推力瓦轴向窜动量实测0.22±0.03mm。"),
            SearchChunkInput("WP-COND-1", "COND-A1", "CONV-TURB", "COLD_SHUTDOWN", "凝汽器COND-A1涡流探伤", "钛管壁厚减薄≥40%时机械胀堵。"),
        ]

    def test_extreme_logits_stable_softmax_against_decimal_oracle(self) -> None:
        """Stable softmax handles ±500 logits without NaN/Inf and matches Decimal reference."""
        logits = [-500.0, 495.0, 500.0, 0.0]
        probs = ReactorHybridSearchService.compute_stable_softmax(logits)
        self.assertEqual(len(probs), 4)
        self.assertFalse(any(math.isnan(p) or math.isinf(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

        getcontext().prec = 60
        shift = Decimal(max(logits))
        d_exps = [(Decimal(str(v)) - shift).exp() for v in logits]
        d_sum = sum(d_exps)
        d_probs = [float(e / d_sum) for e in d_exps]
        for got, ref in zip(probs, d_probs):
            self.assertLess(abs(got - ref), 1e-9)

    def test_rrf_invariance_to_linear_channel_score_scaling(self) -> None:
        """Multiplying BM25 or dense scores by 1000x leaves RRF ranking invariant."""
        svc = ReactorHybridSearchService(_snap("h-rrf"))
        base = svc.search("CV-104B 阀杆密封填料间隙", ["CV-104B"], self.chunks, top_k=3)
        scaled_bm25 = svc.search("CV-104B 阀杆密封填料间隙", ["CV-104B"], self.chunks, top_k=3, bm25_multiplier=1000.0)
        scaled_dense = svc.search("CV-104B 阀杆密封填料间隙", ["CV-104B"], self.chunks, top_k=3, dense_multiplier=500.0)

        self.assertEqual([h.chunk_id for h in base.hits], [h.chunk_id for h in scaled_bm25.hits])
        self.assertEqual([h.chunk_id for h in base.hits], [h.chunk_id for h in scaled_dense.hits])
        self.assertEqual([h.rrf_score for h in base.hits], [h.rrf_score for h in scaled_bm25.hits])
        self.assertEqual(base.hits[0].chunk_id, "WP-CV-1")

    def test_ips_propensity_rewards_long_tail_dense_match(self) -> None:
        """IPS adjustment produces strictly positive adjustment for lower lexical rank items."""
        svc = ReactorHybridSearchService(_snap("h-ips"))
        res = svc.search("主给水泵 轴向窜动", ["MFP-02"], self.chunks, top_k=3)
        self.assertEqual(res.hits[0].chunk_id, "WP-MFP-1")
        for hit in res.hits:
            self.assertGreaterEqual(hit.ips_adjusted_rrf, hit.rrf_score)

    def test_nan_or_inf_logits_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            ReactorHybridSearchService.compute_stable_softmax([1.0, float("inf")])
        with self.assertRaises(ValueError):
            ReactorHybridSearchService.compute_stable_softmax([float("nan"), 0.0])

    def test_cache_invalidation_on_rrf_policy_change(self) -> None:
        """Changing config_hash / rrf_k invalidates cached search scores."""
        svc = ReactorHybridSearchService(_snap("hash-s1", rrf_k=45))
        r1 = svc.search("CV-104B 密封", ["CV-104B"], self.chunks, top_k=2)
        r2 = svc.search("CV-104B 密封", ["CV-104B"], self.chunks, top_k=2)
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)

        svc.on_policy_change(_snap("hash-s2", rrf_k=10))
        self.assertEqual(svc.invalidation_count, 1)
        r3 = svc.search("CV-104B 密封", ["CV-104B"], self.chunks, top_k=2)
        self.assertFalse(r3.cache_hit)
        self.assertNotEqual(r3.hits[0].rrf_score, r1.hits[0].rrf_score)

    def test_empty_corpus_returns_empty_hits(self) -> None:
        svc = ReactorHybridSearchService(_snap("h-empty"))
        res = svc.search("CV-104B", ["CV-104B"], [], top_k=3)
        self.assertEqual(res.hits, ())


if __name__ == "__main__":
    unittest.main()
