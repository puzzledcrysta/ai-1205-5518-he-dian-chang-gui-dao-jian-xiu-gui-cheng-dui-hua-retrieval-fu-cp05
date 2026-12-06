"""BM25 + dense projection retrieval, RRF rank fusion, and stable softmax."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from typing import Sequence

from .contracts import RankedChunkHit, SearchChunkInput

EMBED_DIM = 32


def tokenize_corpus_text(text: str) -> list[str]:
    """Segment mixed CJK, numeric tolerances, and nuclear tags deterministically."""
    norm = unicodedata.normalize("NFKC", text or "").strip()
    tokens: list[str] = []
    for seg in re.findall(r"[A-Za-z0-9]+(?:[-./][A-Za-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            for ch in seg:
                tokens.append(ch)
            for idx in range(len(seg) - 1):
                tokens.append(seg[idx: idx + 2])
        else:
            tokens.append(seg.upper())
    return tokens


def stable_softmax(logits: Sequence[float]) -> list[float]:
    """Compute numerically stable max-shifted softmax over arbitrary logits."""
    if not logits:
        return []
    cleaned = [float(val) for val in logits]
    if any(math.isnan(v) or math.isinf(v) for v in cleaned):
        raise ValueError("logits contain NaN or Inf prior to softmax")
    max_logit = max(cleaned)
    exps = [math.exp(v - max_logit) for v in cleaned]
    denom = sum(exps)
    if denom <= 0.0 or math.isinf(denom) or math.isnan(denom):
        uniform = 1.0 / len(cleaned)
        return [uniform for _ in cleaned]
    return [val / denom for val in exps]


def project_signed_dense_vector(tokens: Sequence[str], dim: int = EMBED_DIM) -> list[float]:
    """Deterministic signed feature-hash projection normalized to unit L2 norm."""
    vec = [0.0] * dim
    if not tokens:
        return vec
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        weight = 1.6 if "-" in tok else 1.0
        vec[bucket] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between pre-normalized dense vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


def compute_bm25_scores(
    query_tokens: Sequence[str],
    docs_tokens: Sequence[list[str]],
    doc_equipment: Sequence[str],
    target_equipment: Sequence[str],
    k1: float = 1.45,
    b: float = 0.72,
    code_boost: float = 2.4,
) -> list[float]:
    """Compute BM25 lexical scores with exact nuclear equipment tag boost."""
    num_docs = len(docs_tokens)
    if num_docs == 0:
        return []
    avg_dl = sum(len(t) for t in docs_tokens) / max(1, num_docs)
    avg_dl = max(avg_dl, 1.0)

    df: dict[str, int] = {}
    for d_toks in docs_tokens:
        for tok in set(d_toks):
            df[tok] = df.get(tok, 0) + 1

    unique_q = list(dict.fromkeys(query_tokens))
    target_eq_set = {eq.upper() for eq in target_equipment}

    scores: list[float] = []
    for idx, d_toks in enumerate(docs_tokens):
        dl = len(d_toks)
        tf_map: dict[str, int] = {}
        for tok in d_toks:
            tf_map[tok] = tf_map.get(tok, 0) + 1

        doc_score = 0.0
        for q_tok in unique_q:
            tf = tf_map.get(q_tok, 0)
            if tf <= 0:
                continue
            n_q = df.get(q_tok, 0)
            idf = math.log(1.0 + (num_docs - n_q + 0.5) / (n_q + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
            doc_score += idf * ((tf * (k1 + 1.0)) / max(denom, 1e-9))

        if doc_equipment[idx].upper() in target_eq_set:
            doc_score += code_boost
        scores.append(doc_score)
    return scores


def fuse_rrf_and_ips(
    chunks: Sequence[SearchChunkInput],
    query_tokens: Sequence[str],
    target_equipment: Sequence[str],
    rrf_k: int = 45,
    bm25_k1: float = 1.45,
    bm25_b: float = 0.72,
    code_boost: float = 2.4,
    ips_gamma: float = 0.35,
    bm25_multiplier: float = 1.0,
    dense_multiplier: float = 1.0,
) -> tuple[list[RankedChunkHit], float]:
    """Run heterogeneous BM25 + dense cosine search with scale-invariant RRF fusion."""
    if not chunks:
        return [], 1.0

    docs_tokens = [tokenize_corpus_text(f"{c.title} {c.body} {c.equipment_code}") for c in chunks]
    doc_eq = [c.equipment_code for c in chunks]

    raw_bm25 = compute_bm25_scores(
        query_tokens=query_tokens,
        docs_tokens=docs_tokens,
        doc_equipment=doc_eq,
        target_equipment=target_equipment,
        k1=bm25_k1,
        b=bm25_b,
        code_boost=code_boost,
    )
    scaled_bm25 = [s * bm25_multiplier * c.lexical_scale for s, c in zip(raw_bm25, chunks)]

    q_vec = project_signed_dense_vector(query_tokens)
    raw_dense = [cosine_similarity(q_vec, project_signed_dense_vector(dt)) for dt in docs_tokens]
    scaled_dense = [s * dense_multiplier * c.dense_scale for s, c in zip(raw_dense, chunks)]

    # Rank assignment invariant to positive monotonic score scaling.
    bm25_order = sorted(range(len(chunks)), key=lambda i: (-scaled_bm25[i], chunks[i].chunk_id))
    dense_order = sorted(range(len(chunks)), key=lambda i: (-scaled_dense[i], chunks[i].chunk_id))

    bm25_ranks = {idx: rank + 1 for rank, idx in enumerate(bm25_order)}
    dense_ranks = {idx: rank + 1 for rank, idx in enumerate(dense_order)}

    q_set = set(query_tokens)
    q_len = max(1, len(q_set))

    fused_rows: list[tuple[int, float, float, float]] = []
    for idx in range(len(chunks)):
        r_bm25 = bm25_ranks[idx]
        r_dense = dense_ranks[idx]
        rrf = (1.0 / (rrf_k + r_bm25)) + (1.0 / (rrf_k + r_dense))
        # IPS propensity weight boosts long-tail dense-supported items discounted at lower lexical ranks.
        propensity = (1.0 / max(1.0, float(r_bm25))) ** ips_gamma
        ips_rrf = rrf * (1.0 + (1.0 - propensity) * 0.15)
        overlap = len(q_set & set(docs_tokens[idx])) / q_len
        fused_rows.append((idx, rrf, ips_rrf, overlap))

    fused_rows.sort(key=lambda item: (-item[1], -item[3], chunks[item[0]].chunk_id))

    # Scale RRF into logit space before stable softmax so distribution is sharp yet bounded.
    logits = [row[1] * 80.0 for row in fused_rows]
    probs = stable_softmax(logits)

    hits: list[RankedChunkHit] = []
    for (idx, rrf, ips_rrf, overlap), prob in zip(fused_rows, probs):
        ch = chunks[idx]
        hits.append(
            RankedChunkHit(
                chunk_id=ch.chunk_id,
                equipment_code=ch.equipment_code,
                bm25_raw=round(scaled_bm25[idx], 6),
                dense_raw=round(scaled_dense[idx], 6),
                bm25_rank=bm25_ranks[idx],
                dense_rank=dense_ranks[idx],
                rrf_score=round(rrf, 8),
                ips_adjusted_rrf=round(ips_rrf, 8),
                softmax_prob=round(prob, 8),
                lexical_overlap_ratio=round(overlap, 6),
            )
        )

    if len(probs) <= 1:
        entropy_ratio = 0.0
    else:
        entropy = -sum(p * math.log(max(p, 1e-12)) for p in probs)
        entropy_ratio = entropy / math.log(len(probs))

    return hits, round(entropy_ratio, 6)
