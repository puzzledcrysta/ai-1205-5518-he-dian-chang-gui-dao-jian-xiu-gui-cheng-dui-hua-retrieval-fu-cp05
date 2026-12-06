"""Unit tests for radzone_acl_pruner module."""

from __future__ import annotations

import unittest

from nuclear_maint_rag.nuke_doc_versioner import DocPolicySnapshot
from nuclear_maint_rag.radzone_acl_pruner import (
    AclPolicyRule,
    EngineerAccessContext,
    RadzoneAclPrunerService,
)


def _snapshot(rules: list[dict], cfg_hash: str) -> DocPolicySnapshot:
    return DocPolicySnapshot(
        version_id=1,
        policy_id="NP-TEST",
        config_hash=cfg_hash,
        committed_by="test",
        committed_at_utc="2026-08-10T00:00:00Z",
        note="test",
        acl_rules=tuple(rules),
    )


class TestRadzoneAclPruner(unittest.TestCase):
    def test_deny_overrides_allow_regardless_of_rule_order(self) -> None:
        """DENY must override ALLOW regardless of rule list ordering."""
        rules_allow_first = [
            {"rule_id": "R-ALLOW", "effect": "ALLOW", "role": "CONTRACTOR", "zone": "RCA-RED", "clearance_min": 1},
            {"rule_id": "R-DENY", "effect": "DENY", "role": "CONTRACTOR", "zone": "RCA-RED", "clearance_min": 0},
        ]
        rules_deny_first = list(reversed(rules_allow_first))

        pruner_a = RadzoneAclPrunerService(_snapshot(rules_allow_first, "hash-a"))
        pruner_b = RadzoneAclPrunerService(_snapshot(rules_deny_first, "hash-b"))

        ctx = EngineerAccessContext(role="CONTRACTOR", clearance_level=3)
        dec_a = pruner_a.check_zone("RCA-RED", ctx)
        dec_b = pruner_b.check_zone("RCA-RED", ctx)

        self.assertFalse(dec_a.allowed)
        self.assertFalse(dec_b.allowed)
        self.assertEqual(dec_a.reason_code, "ACL_DENY_OVERRIDES_ALLOW")
        self.assertEqual(dec_a.overridden_allow_rules, dec_b.overridden_allow_rules)
        self.assertEqual(dec_a.matched_deny_rules, ("R-DENY",))

    def test_extra_allow_rule_cannot_bypass_policy_deny(self) -> None:
        """Per-request extra ALLOW rule still loses to policy DENY."""
        rules = [
            {"rule_id": "POL-DENY-RED", "effect": "DENY", "role": "CONTRACTOR", "zone": "RCA-RED", "clearance_min": 0},
            {"rule_id": "POL-ALLOW-CONV", "effect": "ALLOW", "role": "CONTRACTOR", "zone": "CONV-TURB", "clearance_min": 1},
        ]
        pruner = RadzoneAclPrunerService(_snapshot(rules, "hash-1"))
        ctx = EngineerAccessContext(
            role="CONTRACTOR",
            clearance_level=2,
            extra_rules=(AclPolicyRule("TMP-ALLOW", "ALLOW", "CONTRACTOR", "RCA-RED", 1),),
        )
        chunks = [
            {"chunk_id": "C-RED", "rad_zone": "RCA-RED"},
            {"chunk_id": "C-CONV", "rad_zone": "CONV-TURB"},
        ]
        res = pruner.prune_corpus(chunks, ctx)
        self.assertEqual(res.permitted_chunk_ids, ("C-CONV",))
        self.assertIn("C-RED", res.blocked_chunks)
        self.assertTrue(any("TMP-ALLOW" in note for note in res.conflict_reports))

    def test_clearance_level_enforced_on_allow(self) -> None:
        rules = [{"rule_id": "R-L3", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "RCA-RED", "clearance_min": 3}]
        pruner = RadzoneAclPrunerService(_snapshot(rules, "hash-clr"))
        low_ctx = EngineerAccessContext(role="MAINT-MECH", clearance_level=2)
        high_ctx = EngineerAccessContext(role="MAINT-MECH", clearance_level=3)
        self.assertFalse(pruner.check_zone("RCA-RED", low_ctx).allowed)
        self.assertEqual(pruner.check_zone("RCA-RED", low_ctx).reason_code, "ACL_CLEARANCE_INSUFFICIENT")
        self.assertTrue(pruner.check_zone("RCA-RED", high_ctx).allowed)

    def test_default_deny_when_no_matching_rule(self) -> None:
        rules = [{"rule_id": "R-CONV", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "CONV-TURB", "clearance_min": 1}]
        pruner = RadzoneAclPrunerService(_snapshot(rules, "hash-def"))
        dec = pruner.check_zone("RADWASTE-B2", EngineerAccessContext(role="MAINT-MECH", clearance_level=3))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.reason_code, "ACL_DEFAULT_DENY")

    def test_cache_invalidation_on_config_hash_change(self) -> None:
        """Changing config_hash invalidates pre-retrieval ACL cache."""
        snap1 = _snapshot(
            [{"rule_id": "A1", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "CONV-TURB", "clearance_min": 1}],
            "hash-v1",
        )
        pruner = RadzoneAclPrunerService(snap1)
        ctx = EngineerAccessContext(role="MAINT-MECH", clearance_level=2)
        chunks = [{"chunk_id": "C1", "rad_zone": "CONV-TURB"}, {"chunk_id": "C2", "rad_zone": "RCA-AMBER"}]

        first = pruner.prune_corpus(chunks, ctx)
        second = pruner.prune_corpus(chunks, ctx)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(first.permitted_chunk_ids, ("C1",))

        snap2 = _snapshot(
            [
                {"rule_id": "A1", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "CONV-TURB", "clearance_min": 1},
                {"rule_id": "A2", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "RCA-AMBER", "clearance_min": 2},
            ],
            "hash-v2",
        )
        pruner.on_policy_change(snap2)
        self.assertEqual(pruner.invalidation_count, 1)

        third = pruner.prune_corpus(chunks, ctx)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.permitted_chunk_ids, ("C1", "C2"))

    def test_invalid_effect_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RadzoneAclPrunerService(_snapshot([{"rule_id": "BAD", "effect": "MAYBE", "role": "*", "zone": "*"}], "h"))


if __name__ == "__main__":
    unittest.main()
