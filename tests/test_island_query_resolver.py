"""Unit tests for island_query_resolver module."""

from __future__ import annotations

import unittest

from nuclear_maint_rag.island_query_resolver import (
    DialogueTurn,
    IslandQueryService,
    QueryResolutionRequest,
)


class TestIslandQueryResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = IslandQueryService()

    def test_pronoun_resolves_valve_from_prior_turn(self) -> None:
        req = QueryResolutionRequest(
            dialogue_id="Q-1",
            turns=(
                DialogueTurn("engineer", "冷停堆检修时主调节阀CV-104B需解体检查。"),
                DialogueTurn("engineer", "该阀阀杆密封间隙公差是多少？"),
            ),
        )
        res = self.svc.resolve(req)
        self.assertIn("CV-104B", res.resolved_equipment)
        self.assertEqual(res.coref_links.get("该阀"), "CV-104B")
        self.assertEqual(res.intent_category, "TOLERANCE_CHECK")
        self.assertEqual(res.plant_phase, "COLD_SHUTDOWN")

    def test_alias_and_spacing_canonicalization(self) -> None:
        res = self.svc.resolve_raw(
            "Q-2",
            ["换料大修需要查主给水泵拆检方案", "它的大轴窜动限值和剂量要求是什么？"],
        )
        self.assertIn("MFP-02", res.resolved_equipment)
        self.assertEqual(res.plant_phase, "REFUEL_OUTAGE")

    def test_type_filtered_pronoun_picks_matching_valve_over_pump(self) -> None:
        res = self.svc.resolve_raw(
            "Q-3",
            [
                "先核查一回路疏水阀RCV-209的辐射许可。",
                "然后再看主给水泵MFP-02状态。",
                "请问该阀单人单次停留时间上限是多少？",
            ],
        )
        self.assertEqual(res.coref_links.get("该阀"), "RCV-209")
        self.assertEqual(res.intent_category, "DOSE_LIMIT")

    def test_calibration_intent_and_tokens(self) -> None:
        res = self.svc.resolve_raw(
            "Q-4",
            ["CV 104b 回装后LVDT行程标定回差要求是多少？"],
        )
        self.assertIn("CV-104B", res.resolved_equipment)
        self.assertEqual(res.intent_category, "CALIBRATION")
        self.assertIn("CV-104B", res.search_terms)

    def test_explicit_hint_fallback_when_no_tag_in_text(self) -> None:
        res = self.svc.resolve_raw(
            "Q-5",
            ["请列出回装前检查步骤"],
            explicit_hint="cond a1",
        )
        self.assertEqual(res.resolved_equipment, ("COND-A1",))

    def test_empty_turns_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.resolve(QueryResolutionRequest(dialogue_id="Q-ERR", turns=()))


if __name__ == "__main__":
    unittest.main()
