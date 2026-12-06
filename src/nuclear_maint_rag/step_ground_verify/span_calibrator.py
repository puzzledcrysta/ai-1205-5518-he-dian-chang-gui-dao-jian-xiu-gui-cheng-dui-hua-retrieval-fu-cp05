"""Exact multibyte NFKC span mapper, temperature calibrator, and OOD abstainer."""

from __future__ import annotations

import math
import unicodedata
from typing import Sequence

from .contracts import GroundedSpanCitation, GroundingCandidateInput, GroundingVerdict


def build_nfkc_offset_table(raw_text: str) -> tuple[str, list[tuple[int, int]]]:
    """Build normalized lower-case string paired with exact raw [start, end) map.

    Characters that expand under NFKC (e.g. '℃' -> '°c', '㎡' -> 'm2') map every
    expanded normalized codepoint back to the original raw character bounds so
    slicing raw_text[start:end] remains exact across CJK, symbols, and emojis.
    """
    norm_chars: list[str] = []
    span_map: list[tuple[int, int]] = []
    for raw_idx, ch in enumerate(raw_text):
        expanded = unicodedata.normalize("NFKC", ch).lower()
        if not expanded:
            continue
        for sub_ch in expanded:
            if sub_ch.isspace():
                # Collapse consecutive whitespace while keeping exact raw bounds
                if norm_chars and norm_chars[-1] == " ":
                    prev_s, _ = span_map[-1]
                    span_map[-1] = (prev_s, raw_idx + 1)
                    continue
                norm_chars.append(" ")
                span_map.append((raw_idx, raw_idx + 1))
            else:
                norm_chars.append(sub_ch)
                span_map.append((raw_idx, raw_idx + 1))
    return "".join(norm_chars), span_map


def locate_clause_span(
    raw_body: str,
    query_terms: Sequence[str],
) -> tuple[int, int, str, tuple[str, ...]]:
    """Locate the richest clause inside raw_body and return exact raw char offsets."""
    if not raw_body:
        return 0, 0, "", ()

    norm_body, span_map = build_nfkc_offset_table(raw_body)
    if not norm_body:
        return 0, len(raw_body), raw_body, ()

    # Split clauses on Chinese/ASCII sentence delimiters while preserving norm indices.
    clauses: list[tuple[int, int]] = []
    clause_start = 0
    for idx, ch in enumerate(norm_body):
        if ch in {"。", "；", ";", "\n"}:
            if idx > clause_start:
                clauses.append((clause_start, idx + 1))
            clause_start = idx + 1
    if clause_start < len(norm_body):
        clauses.append((clause_start, len(norm_body)))
    if not clauses:
        clauses = [(0, len(norm_body))]

    cleaned_terms = [
        unicodedata.normalize("NFKC", t).lower().strip()
        for t in query_terms
        if t and len(t.strip()) >= 1
    ]

    best_score = -1
    best_range = clauses[0]
    best_matches: list[str] = []

    for c_start, c_end in clauses:
        segment = norm_body[c_start:c_end]
        matched = [t for t in dict.fromkeys(cleaned_terms) if t in segment]
        score = sum(2 if len(m) >= 2 else 1 for m in matched)
        if score > best_score:
            best_score = score
            best_range = (c_start, c_end)
            best_matches = matched

    n_start, n_end = best_range
    # Trim leading whitespace in normalized window before projecting to raw bounds.
    while n_start < n_end and norm_body[n_start] == " ":
        n_start += 1
    while n_end > n_start and norm_body[n_end - 1] == " ":
        n_end -= 1
    if n_start >= n_end:
        return 0, len(raw_body), raw_body, tuple(best_matches)

    raw_start = span_map[n_start][0]
    raw_end = span_map[n_end - 1][1]
    return raw_start, raw_end, raw_body[raw_start:raw_end], tuple(best_matches)


def temperature_scale_probs(logits: Sequence[float], temperature: float) -> list[float]:
    """Apply temperature scaling T > 0 to logits using max-shifted softmax."""
    if not logits:
        return []
    temp = max(float(temperature), 1e-4)
    scaled = [float(x) / temp for x in logits]
    m = max(scaled)
    exps = [math.exp(v - m) for v in scaled]
    denom = sum(exps)
    return [v / denom for v in exps]


def compute_expected_calibration_error(
    confidences: Sequence[float],
    correctness: Sequence[int],
    num_bins: int = 5,
) -> float:
    """Compute ECE across confidence bins to verify temperature scaling calibration."""
    if not confidences or len(confidences) != len(correctness):
        return 0.0
    total = len(confidences)
    ece = 0.0
    for b_idx in range(num_bins):
        low = b_idx / num_bins
        high = (b_idx + 1) / num_bins
        bucket = [
            (c, y)
            for c, y in zip(confidences, correctness)
            if (low <= c < high) or (b_idx == num_bins - 1 and c == 1.0)
        ]
        if not bucket:
            continue
        avg_conf = sum(c for c, _ in bucket) / len(bucket)
        avg_acc = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(avg_acc - avg_conf)
    return round(ece, 6)


def verify_and_calibrate(
    candidates: Sequence[GroundingCandidateInput],
    query_terms: Sequence[str],
    entropy_ratio: float,
    temperature: float = 1.35,
    min_support_prob: float = 0.22,
    min_lexical_overlap: float = 0.14,
    max_entropy_ratio: float = 0.96,
) -> GroundingVerdict:
    """Ground citations in raw spans and enforce calibrated OOD abstention."""
    if not candidates:
        return GroundingVerdict(
            abstained=True,
            decision_code="ABSTAIN_NO_CANDIDATES",
            calibrated_top_prob=0.0,
            entropy_ratio=entropy_ratio,
            citations=(),
            diagnostics={"candidate_count": 0.0},
        )

    # Convert RRF scores into margin logits and apply temperature scaling.
    logits = [c.rrf_score * 80.0 + c.lexical_overlap_ratio * 3.5 for c in candidates]
    cal_probs = temperature_scale_probs(logits, temperature=temperature)
    top_prob = cal_probs[0]
    top_overlap = candidates[0].lexical_overlap_ratio

    # Check lexical & calibration support for OOD / low-support rejection.
    if top_overlap < min_lexical_overlap:
        return GroundingVerdict(
            abstained=True,
            decision_code="ABSTAIN_OOD",
            calibrated_top_prob=round(top_prob, 6),
            entropy_ratio=round(entropy_ratio, 6),
            citations=(),
            diagnostics={
                "top_overlap": round(top_overlap, 6),
                "min_lexical_overlap": min_lexical_overlap,
                "top_prob": round(top_prob, 6),
            },
        )

    if top_prob < min_support_prob or (len(candidates) >= 3 and entropy_ratio > max_entropy_ratio and top_overlap < 0.30):
        return GroundingVerdict(
            abstained=True,
            decision_code="ABSTAIN_LOW_EVIDENCE",
            calibrated_top_prob=round(top_prob, 6),
            entropy_ratio=round(entropy_ratio, 6),
            citations=(),
            diagnostics={
                "top_overlap": round(top_overlap, 6),
                "top_prob": round(top_prob, 6),
                "entropy_ratio": round(entropy_ratio, 6),
            },
        )

    citations: list[GroundedSpanCitation] = []
    for cand, cal_p in zip(candidates[:3], cal_probs[:3]):
        if cand.lexical_overlap_ratio < min_lexical_overlap * 0.5:
            continue
        start, end, excerpt, matched = locate_clause_span(cand.raw_body, query_terms)
        if start < end and excerpt:
            citations.append(
                GroundedSpanCitation(
                    chunk_id=cand.chunk_id,
                    char_start=start,
                    char_end=end,
                    raw_excerpt=excerpt,
                    matched_terms=matched,
                    calibrated_support=round(cal_p, 6),
                )
            )

    if not citations:
        return GroundingVerdict(
            abstained=True,
            decision_code="ABSTAIN_LOW_EVIDENCE",
            calibrated_top_prob=round(top_prob, 6),
            entropy_ratio=round(entropy_ratio, 6),
            citations=(),
            diagnostics={"grounded_citations": 0.0},
        )

    return GroundingVerdict(
        abstained=False,
        decision_code="GROUNDED",
        calibrated_top_prob=round(top_prob, 6),
        entropy_ratio=round(entropy_ratio, 6),
        citations=tuple(citations),
        diagnostics={
            "top_overlap": round(top_overlap, 6),
            "top_prob": round(top_prob, 6),
            "grounded_citations": float(len(citations)),
        },
    )
