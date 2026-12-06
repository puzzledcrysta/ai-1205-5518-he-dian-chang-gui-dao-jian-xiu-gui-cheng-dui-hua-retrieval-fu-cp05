"""Workpack UTC half-open window evaluator and revision overlap detector."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from ..core.vault_sqlite import IntervalOverlapError, NuclearDomainError, parse_utc_instant
from .contracts import OverlapDiagnostic, WorkpackRevisionMeta

TERMINAL_INACTIVE_STATUSES = {"REVOKED", "SUPERSEDED", "CANCELLED", "WITHDRAWN"}


def build_revision_meta(
    chunk: dict[str, Any],
    overrides: dict[str, dict[str, Any]] | None = None,
) -> WorkpackRevisionMeta:
    """Merge live versioner overrides onto base chunk metadata."""
    cid = str(chunk["chunk_id"])
    family = str(chunk.get("workpack_family", cid))
    patch = {}
    if overrides:
        if cid in overrides:
            patch.update(overrides[cid])
        elif family in overrides:
            patch.update(overrides[family])

    status = str(patch.get("status", chunk.get("status", "ACTIVE"))).upper().strip()
    eff_from = str(patch.get("effective_from_utc", chunk["effective_from_utc"]))
    eff_until = str(patch.get("effective_until_utc", chunk["effective_until_utc"]))
    rev_num = int(patch.get("revision_num", chunk.get("revision_num", 1)))
    return WorkpackRevisionMeta(
        chunk_id=cid,
        workpack_family=family,
        revision_num=rev_num,
        status=status,
        effective_from_utc=eff_from,
        effective_until_utc=eff_until,
    )


def detect_active_overlaps(
    metas: Sequence[WorkpackRevisionMeta],
    strict_raise: bool = False,
) -> list[OverlapDiagnostic]:
    """Detect overlapping half-open [from, until) windows across active revisions."""
    by_family: dict[str, list[tuple[WorkpackRevisionMeta, datetime, datetime]]] = {}
    for meta in metas:
        if meta.status != "ACTIVE":
            continue
        start_dt = parse_utc_instant(meta.effective_from_utc)
        end_dt = parse_utc_instant(meta.effective_until_utc)
        if end_dt <= start_dt:
            raise NuclearDomainError(
                "INVALID_EFFECTIVE_WINDOW",
                f"chunk {meta.chunk_id} has empty/inverted window [{start_dt}, {end_dt})",
            )
        by_family.setdefault(meta.workpack_family, []).append((meta, start_dt, end_dt))

    diagnostics: list[OverlapDiagnostic] = []
    for family, entries in sorted(by_family.items()):
        # Distinct revision numbers in the same family cannot have overlapping active windows.
        by_rev: dict[int, tuple[datetime, datetime]] = {}
        for meta, s_dt, e_dt in entries:
            if meta.revision_num not in by_rev:
                by_rev[meta.revision_num] = (s_dt, e_dt)
            else:
                prev_s, prev_e = by_rev[meta.revision_num]
                by_rev[meta.revision_num] = (min(prev_s, s_dt), max(prev_e, e_dt))

        revs = sorted(by_rev.items())
        for idx in range(len(revs)):
            r1, (s1, e1) = revs[idx]
            for jdx in range(idx + 1, len(revs)):
                r2, (s2, e2) = revs[jdx]
                ov_start = max(s1, s2)
                ov_end = min(e1, e2)
                if ov_start < ov_end:
                    if strict_raise:
                        raise IntervalOverlapError(family, r1, r2)
                    diagnostics.append(
                        OverlapDiagnostic(
                            workpack_family=family,
                            rev_low=r1,
                            rev_high=r2,
                            overlap_start_utc=ov_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            overlap_end_utc=ov_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        )
                    )
    return diagnostics


def evaluate_revision_validity(
    metas: Sequence[WorkpackRevisionMeta],
    as_of_utc: str,
    strict_overlap: bool = False,
) -> tuple[list[str], dict[str, str], list[OverlapDiagnostic]]:
    """Filter active workpack revisions using half-open [start, end) UTC boundary."""
    query_dt = parse_utc_instant(as_of_utc)
    overlaps = detect_active_overlaps(metas, strict_raise=strict_overlap)

    superseded_by_overlap: dict[str, int] = {}
    for diag in overlaps:
        # Deterministic winner when non-strict overlap occurs: keep highest active revision.
        superseded_by_overlap[diag.workpack_family] = max(
            superseded_by_overlap.get(diag.workpack_family, diag.rev_high),
            diag.rev_high,
        )

    active: list[str] = []
    rejected: dict[str, str] = {}

    for meta in metas:
        if meta.status in TERMINAL_INACTIVE_STATUSES:
            rejected[meta.chunk_id] = f"STATUS_{meta.status}"
            continue
        if meta.status != "ACTIVE":
            rejected[meta.chunk_id] = f"STATUS_{meta.status}"
            continue

        start_dt = parse_utc_instant(meta.effective_from_utc)
        end_dt = parse_utc_instant(meta.effective_until_utc)
        if end_dt <= start_dt:
            rejected[meta.chunk_id] = "INVALID_WINDOW"
            continue
        # Half-open [effective_from_utc, effective_until_utc)
        if query_dt < start_dt:
            rejected[meta.chunk_id] = "NOT_YET_EFFECTIVE"
            continue
        if query_dt >= end_dt:
            rejected[meta.chunk_id] = "WINDOW_EXPIRED"
            continue

        max_allowed_rev = superseded_by_overlap.get(meta.workpack_family)
        if max_allowed_rev is not None and meta.revision_num < max_allowed_rev:
            rejected[meta.chunk_id] = f"OVERLAP_YIELDED_TO_R{max_allowed_rev}"
            continue

        active.append(meta.chunk_id)

    return active, rejected, overlaps
