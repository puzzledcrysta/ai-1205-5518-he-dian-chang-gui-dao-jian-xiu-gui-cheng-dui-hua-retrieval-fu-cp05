"""Unit tests for step_ground_verify module."""

from __future__ import annotations

import unittest

from nuclear_maint_rag.nuke_doc_versioner import DocPolicySnapshot
from nuclear_maint_rag.step_ground_verify import GroundingCandidateInput, StepGroundVerifyService


def _snap(temp: float = 1.35) -> DocPolicySnapshot:
    return DocPolicySnapshot(
        version_id=1,
        policy_id="NP-GRD",
        config_hash="hash-grd",
        committed_by="test",
        committed_at_utc="2026-08-10T00:00:00Z",
        note="ground test",
        acl_rules=(),
        hyperparams={
            "temperature": temp,
            "ood_min_support_prob": 0.22,
            "ood_min_lexical_overlap": 0.14,
            "ood_max_entropy_ratio": 0.96,
        },
    )


class TestStepGroundVerify(unittest.TestCase):
    def test_multibyte_cjk_and_nfkc_symbol_offset_fidelity(self) -> None:
        """Raw [start, end) slice matches exact clause despite ℃/①/fullwidth NFKC expansion."""
        raw = "①\u3000确认冷却水温度≤４５℃；②　MFP-02推力瓦轴向窜动量实测应控制在０.２２±0.03mm，剂量率<50μSv/h。"
        start, end, excerpt, matched = StepGroundVerifyService.extract_raw_span(
            raw, ["MFP-02", "窜动", "0.22", "μSv"]
        )
        self.assertEqual(raw[start:end], excerpt)
        self.assertIn("０.２２±0.03mm", excerpt)
        self.assertIn("②", excerpt)
        self.assertNotIn("①", excerpt)
        self.assertTrue(len(matched) >= 2)

    def test_emoji_and_mixed_symbols_slice_exact(self) -> None:
        """Multi-codepoint symbols and warning emojis do not shift subsequent char offsets."""
        raw = "⚠️注意边界；【红区】表面剂量率超过2.0mSv/h时立即撤离现场。"
        start, end, excerpt, _ = StepGroundVerifyService.extract_raw_span(
            raw, ["剂量率", "2.0msv", "撤离"]
        )
        self.assertEqual(raw[start:end], excerpt)
        self.assertTrue(excerpt.startswith("【红区】"))
        self.assertTrue(excerpt.endswith("撤离现场。"))

    def test_temperature_scaling_lowers_expected_calibration_error(self) -> None:
        """Temperature scaling reduces ECE on overconfident logits."""
        logits_batch = [
            [4.5, 0.2],
            [4.0, 0.5],
            [3.8, 0.4],
            [4.2, 0.1],
            [3.6, 0.8],
        ]
        # Empirical accuracy is 60% (3/5), whereas uncalibrated T=1.0 gives ~97% confidence
        labels = [1, 0, 1, 0, 1]
        uncal_confs = [StepGroundVerifyService.calibrate_probs(l, 1.0)[0] for l in logits_batch]
        cal_confs = [StepGroundVerifyService.calibrate_probs(l, 4.5)[0] for l in logits_batch]

        ece_uncal = StepGroundVerifyService.expected_calibration_error(uncal_confs, labels)
        ece_cal = StepGroundVerifyService.expected_calibration_error(cal_confs, labels)
        self.assertLess(ece_cal, ece_uncal)

    def test_ood_query_triggers_explicit_abstention(self) -> None:
        """Unrelated OOD query yields ABSTAIN_OOD with zero fabricated citations."""
        svc = StepGroundVerifyService(_snap())
        candidates = [
            GroundingCandidateInput("WP-1", "① 阀杆密封填料间隙±0.05mm。", 0.038, 0.52, 0.02),
            GroundingCandidateInput("WP-2", "② 推力瓦轴向窜动0.22mm。", 0.035, 0.48, 0.01),
        ]
        verdict = svc.verify(candidates, ["食堂", "午餐", "班车"], entropy_ratio=0.98)
        self.assertTrue(verdict.abstained)
        self.assertEqual(verdict.decision_code, "ABSTAIN_OOD")
        self.assertEqual(verdict.citations, ())

    def test_high_support_query_produces_verified_citations(self) -> None:
        svc = StepGroundVerifyService(_snap())
        candidates = [
            GroundingCandidateInput("WP-CV", "① 确认隔离；② 阀杆密封填料间隙保持在±0.05mm以内。", 0.044, 0.72, 0.65),
            GroundingCandidateInput("WP-MFP", "① 冷却水温度≤45℃。", 0.021, 0.28, 0.05),
        ]
        verdict = svc.verify(candidates, ["阀杆", "密封", "间隙"], entropy_ratio=0.55)
        self.assertFalse(verdict.abstained)
        self.assertEqual(verdict.decision_code, "GROUNDED")
        self.assertEqual(len(verdict.citations), 1)
        self.assertEqual(verdict.citations[0].chunk_id, "WP-CV")

    def test_empty_candidates_abstain(self) -> None:
        svc = StepGroundVerifyService(_snap())
        verdict = svc.verify([], ["CV-104B"], entropy_ratio=1.0)
        self.assertTrue(verdict.abstained)
        self.assertEqual(verdict.decision_code, "ABSTAIN_NO_CANDIDATES")


if __name__ == "__main__":
    unittest.main()
