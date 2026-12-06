"""Service facade for character-span grounding and calibrated OOD abstention."""

from __future__ import annotations

from typing import Sequence

from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from .contracts import GroundingCandidateInput, GroundingVerdict
from .span_calibrator import (
    compute_expected_calibration_error,
    locate_clause_span,
    temperature_scale_probs,
    verify_and_calibrate,
)


class StepGroundVerifyService:
    """Verifies exact raw span citations and blocks uncalibrated OOD answers."""

    def __init__(self, snapshot: DocPolicySnapshot) -> None:
        self._apply_hyperparams(snapshot)

    def on_policy_change(self, snapshot: DocPolicySnapshot) -> None:
        """Refresh calibration & abstention thresholds from active policy epoch."""
        self._apply_hyperparams(snapshot)

    def _apply_hyperparams(self, snapshot: DocPolicySnapshot) -> None:
        hp = snapshot.hyperparams
        self._temperature = float(hp.get("temperature", 1.35))
        self._min_support_prob = float(hp.get("ood_min_support_prob", 0.22))
        self._min_lexical_overlap = float(hp.get("ood_min_lexical_overlap", 0.14))
        self._max_entropy_ratio = float(hp.get("ood_max_entropy_ratio", 0.96))

    def verify(
        self,
        candidates: Sequence[GroundingCandidateInput],
        query_terms: Sequence[str],
        entropy_ratio: float,
    ) -> GroundingVerdict:
        """Ground ranked chunks and enforce OOD / low-support abstention."""
        return verify_and_calibrate(
            candidates=candidates,
            query_terms=query_terms,
            entropy_ratio=entropy_ratio,
            temperature=self._temperature,
            min_support_prob=self._min_support_prob,
            min_lexical_overlap=self._min_lexical_overlap,
            max_entropy_ratio=self._max_entropy_ratio,
        )

    @staticmethod
    def extract_raw_span(raw_body: str, query_terms: Sequence[str]) -> tuple[int, int, str, tuple[str, ...]]:
        """Direct character-offset grounding helper for single-text verification."""
        return locate_clause_span(raw_body, query_terms)

    @staticmethod
    def calibrate_probs(logits: Sequence[float], temperature: float) -> list[float]:
        """Compute temperature-scaled probabilities."""
        return temperature_scale_probs(logits, temperature)

    @staticmethod
    def expected_calibration_error(confidences: Sequence[float], correctness: Sequence[int]) -> float:
        """Compute ECE over prediction bins."""
        return compute_expected_calibration_error(confidences, correctness)
