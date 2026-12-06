"""Radiation-zone ACL precedence lattice (deny-overrides-allow) and conflict audit."""

from __future__ import annotations

from typing import Sequence

from .contracts import AclPolicyRule, EngineerAccessContext, ZoneDecision

KNOWN_RAD_ZONES: tuple[str, ...] = (
    "RCA-RED",
    "RCA-AMBER",
    "RCA-YELLOW",
    "CONV-TURB",
    "RADWASTE-B2",
)


def parse_acl_rules(raw_rules: Sequence[dict]) -> tuple[AclPolicyRule, ...]:
    """Convert raw policy dictionaries into validated AclPolicyRule objects."""
    parsed: list[AclPolicyRule] = []
    for idx, item in enumerate(raw_rules):
        effect = str(item.get("effect", "DENY")).upper().strip()
        if effect not in {"ALLOW", "DENY"}:
            raise ValueError(f"invalid ACL effect '{effect}' at rule index {idx}")
        parsed.append(
            AclPolicyRule(
                rule_id=str(item.get("rule_id", f"RULE-{idx:03d}")),
                effect=effect,
                role=str(item.get("role", "*")).upper().strip(),
                zone=str(item.get("zone", "*")).upper().strip(),
                clearance_min=int(item.get("clearance_min", 1)),
            )
        )
    return tuple(parsed)


def _rule_matches(rule: AclPolicyRule, role: str, zone: str) -> bool:
    role_ok = rule.role == "*" or rule.role == role.upper().strip()
    zone_ok = rule.zone == "*" or rule.zone == zone.upper().strip()
    return role_ok and zone_ok


def evaluate_zone_access(
    zone: str,
    context: EngineerAccessContext,
    rules: Sequence[AclPolicyRule],
) -> ZoneDecision:
    """Evaluate zone access with explicit deny-overrides-allow precedence.

    Regardless of the input order of rules:
    1. Any matching DENY rule immediately denies access.
    2. Otherwise, an ALLOW rule matching role & zone grants access iff clearance_level >= clearance_min.
    3. Otherwise, default-deny applies.
    """
    norm_zone = zone.upper().strip()
    norm_role = context.role.upper().strip()
    combined = list(rules) + list(context.extra_rules)

    deny_ids: list[str] = []
    allow_ids: list[str] = []
    insufficient_clearance_ids: list[str] = []

    for rule in combined:
        if not _rule_matches(rule, norm_role, norm_zone):
            continue
        if rule.effect == "DENY":
            deny_ids.append(rule.rule_id)
        else:
            if context.clearance_level >= rule.clearance_min:
                allow_ids.append(rule.rule_id)
            else:
                insufficient_clearance_ids.append(rule.rule_id)

    deny_sorted = tuple(sorted(set(deny_ids)))
    allow_sorted = tuple(sorted(set(allow_ids)))
    low_clear_sorted = tuple(sorted(set(insufficient_clearance_ids)))

    if deny_sorted:
        return ZoneDecision(
            zone=norm_zone,
            allowed=False,
            reason_code="ACL_DENY_OVERRIDES_ALLOW" if allow_sorted else "ACL_EXPLICIT_DENY",
            matched_deny_rules=deny_sorted,
            matched_allow_rules=allow_sorted,
            overridden_allow_rules=allow_sorted,
        )

    if allow_sorted:
        return ZoneDecision(
            zone=norm_zone,
            allowed=True,
            reason_code="ACL_PERMITTED",
            matched_deny_rules=(),
            matched_allow_rules=allow_sorted,
            overridden_allow_rules=(),
        )

    if low_clear_sorted:
        return ZoneDecision(
            zone=norm_zone,
            allowed=False,
            reason_code="ACL_CLEARANCE_INSUFFICIENT",
            matched_deny_rules=(),
            matched_allow_rules=(),
            overridden_allow_rules=low_clear_sorted,
        )

    return ZoneDecision(
        zone=norm_zone,
        allowed=False,
        reason_code="ACL_DEFAULT_DENY",
        matched_deny_rules=(),
        matched_allow_rules=(),
        overridden_allow_rules=(),
    )
