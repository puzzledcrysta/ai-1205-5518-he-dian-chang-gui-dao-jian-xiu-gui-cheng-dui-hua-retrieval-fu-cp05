"""System arbitration of per-device answer scope and isolated safety notices.

A follow-up question may name a valve whose currently effective workpacks are all
revoked or blocked by the radiation-zone ACL. Refusing the whole order prevents a
bypass device from being substituted, but silently drops same-system safety
warnings. Conversely, attaching related-equipment procedures invites cross-device
misoperation. This arbiter makes the isolation decision explicit: procedure steps
are only retrieved for the target equipment; when the target is unavailable the
retrieval set is empty and only clearly-labelled safety notices from permitted
chunks in the same equipment system are surfaced.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from ..step_ground_verify import StepGroundVerifyService
from .contracts import AnswerScope, SafetyNotice, ScopeDecision

SYSTEM_PREFIX_PATTERN = re.compile(r"^([A-Z]+(?:-[A-Z]+)*)")

SAFETY_MARKERS: tuple[str, ...] = (
    "剂量率",
    "剂量",
    "mSv",
    "μSv",
    "辐射",
    "撤离",
    "ALARA",
    "许可",
    "受限",
    "红区",
    "通风",
    "氧含量",
    "挂牌",
    "上锁",
)

MAX_SAFETY_NOTICES = 4


def equipment_system_key(equipment_code: str, system_map: Mapping[str, str] | None = None) -> str:
    """Derive the equipment-system key (e.g. HP-TRB-01 -> HP-TRB) for relatedness."""
    normalized = str(equipment_code or "").strip().upper()
    if system_map:
        mapped = system_map.get(normalized)
        if mapped:
            return str(mapped).strip().upper()
    match = SYSTEM_PREFIX_PATTERN.match(normalized)
    if match:
        return match.group(1)
    return normalized


def _chunk_equipment(chunk: Mapping[str, Any]) -> str:
    return str(chunk.get("equipment_code", "")).strip().upper()


def _chunk_zone(chunk: Mapping[str, Any]) -> str:
    return str(chunk.get("rad_zone", "")).strip().upper()


def _locate_notice_excerpt(
    body: str,
) -> tuple[int, int, str, tuple[str, ...]] | None:
    """Locate a marker-rich clause inside a permitted chunk body."""
    if not body:
        return None
    start, end, excerpt, matched = StepGroundVerifyService.extract_raw_span(body, SAFETY_MARKERS)
    if not excerpt:
        return None
    lowered = excerpt.lower()
    if not any(marker.lower() in lowered for marker in SAFETY_MARKERS):
        return None
    return start, end, excerpt, tuple(matched)


def _collect_safety_notices(
    key_equipment: str,
    phase_eligible_chunks: Sequence[Mapping[str, Any]],
    system_map: Mapping[str, str] | None = None,
) -> list[SafetyNotice]:
    """Collect permitted same-system safety excerpts (never work steps).

    Isolation boundary: only chunks belonging to the target equipment's system
    are considered. Unrelated equipment in the same radiation zone is not
    surfaced, to avoid cross-device misoperation.
    """
    key_system = equipment_system_key(key_equipment, system_map)
    notices: list[SafetyNotice] = []
    for chunk in sorted(phase_eligible_chunks, key=lambda c: str(c.get("chunk_id", ""))):
        equipment = _chunk_equipment(chunk)
        if equipment == key_equipment:
            continue
        if equipment_system_key(equipment, system_map) != key_system:
            continue
        located = _locate_notice_excerpt(str(chunk.get("body", "")))
        if located is None:
            continue
        start, end, excerpt, matched = located
        notices.append(
            SafetyNotice(
                chunk_id=str(chunk.get("chunk_id", "")),
                equipment_code=equipment,
                rad_zone=_chunk_zone(chunk),
                relation="SAME_EQUIPMENT_SYSTEM",
                char_start=start,
                char_end=end,
                raw_excerpt=excerpt,
                matched_terms=matched,
            )
        )
        if len(notices) >= MAX_SAFETY_NOTICES:
            break
    return notices


def arbitrate_answer_scope(
    resolved_equipment: Sequence[str],
    plant_phase: str,
    phase_eligible_chunks: Sequence[Mapping[str, Any]],
    all_chunks: Sequence[Mapping[str, Any]],
    acl_blocked: Mapping[str, str] | None = None,
    rev_rejected: Mapping[str, str] | None = None,
    phase_excluded: Mapping[str, str] | None = None,
    system_map: Mapping[str, str] | None = None,
) -> ScopeDecision:
    """Decide the answer scope and the only chunk ids retrieval may score."""
    acl_blocked = acl_blocked or {}
    rev_rejected = rev_rejected or {}
    phase_excluded = phase_excluded or {}

    corpus_equipment = {_chunk_equipment(c) for c in all_chunks}
    resolved_canonical = [str(eq).strip().upper() for eq in resolved_equipment if str(eq).strip()]
    key_equipment = ""
    for eq in resolved_canonical:
        if eq in corpus_equipment:
            key_equipment = eq
            break
    if not key_equipment and resolved_canonical:
        key_equipment = resolved_canonical[0]

    eligible_ids = [str(c.get("chunk_id", "")) for c in phase_eligible_chunks]

    if not key_equipment:
        return ScopeDecision(
            answer_scope=AnswerScope.UNSCOPED,
            reason_code="NO_TARGET_EQUIPMENT",
            key_equipment="",
            retrieval_chunk_ids=tuple(eligible_ids),
            suppressed_related_chunk_ids=(),
            safety_notices=(),
            rationale="未解析到目标设备，按通用检索口径作答。",
        )

    target_chunks = [c for c in all_chunks if _chunk_equipment(c) == key_equipment]
    target_eligible = [c for c in phase_eligible_chunks if _chunk_equipment(c) == key_equipment]

    if target_eligible:
        target_ids = [str(c.get("chunk_id", "")) for c in target_eligible]
        related_ids = [cid for cid in eligible_ids if cid not in set(target_ids)]
        return ScopeDecision(
            answer_scope=AnswerScope.TARGET_DEVICE,
            reason_code="TARGET_EVIDENCE_AVAILABLE",
            key_equipment=key_equipment,
            retrieval_chunk_ids=tuple(target_ids),
            suppressed_related_chunk_ids=tuple(related_ids),
            safety_notices=(),
            rationale=(
                f"目标设备 {key_equipment} 存在现行有效作业包，检索仅限本设备；"
                f"已抑制 {len(related_ids)} 份关联设备切片以防跨设备误操作。"
            ),
        )

    target_ids = [str(c.get("chunk_id", "")) for c in target_chunks]
    target_blocked = [cid for cid in target_ids if cid in acl_blocked]
    target_phase_blocked = [cid for cid in target_ids if cid in phase_excluded]
    target_rejected = [cid for cid in target_ids if cid in rev_rejected]

    if target_blocked:
        reason_code = "TARGET_ACL_BLOCKED"
    elif target_phase_blocked:
        # An in-window workpack was excluded solely by plant phase: full power must not
        # fall back to cold-shutdown disassembly procedures.
        reason_code = "TARGET_PHASE_INCOMPATIBLE"
    elif target_rejected:
        reason_code = "TARGET_WORKPACK_REVOKED"
    elif target_chunks:
        reason_code = "TARGET_NO_ACTIVE_WORKPACK"
    else:
        reason_code = "TARGET_NO_WORKPACK"

    notices = _collect_safety_notices(key_equipment, phase_eligible_chunks, system_map)
    rationale = (
        f"目标设备 {key_equipment} 无可用现行作业包（{reason_code}），"
        f"作业步骤检索集合清空，禁止以角色权限内其他设备作业包凑数。"
    )
    if notices:
        rationale += f" 仅保留 {len(notices)} 条同系统安全提示（非作业步骤）。"
    elif target_blocked:
        rationale += " 辐射区受限文本不外泄，故不提供受限提示。"

    return ScopeDecision(
        answer_scope=AnswerScope.SYSTEM_SAFETY_ONLY,
        reason_code=reason_code,
        key_equipment=key_equipment,
        retrieval_chunk_ids=(),
        suppressed_related_chunk_ids=tuple(eligible_ids),
        safety_notices=tuple(notices),
        rationale=rationale,
    )
