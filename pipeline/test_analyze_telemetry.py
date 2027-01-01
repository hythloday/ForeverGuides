#!/usr/bin/env python3
"""Unit tests for pipeline/analyze_telemetry.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_telemetry as at


def _make_v2_db(sessions: list[dict], *, schema_version: int = 2) -> dict:
    return {
        "schemaVersion": schema_version,
        "enabled": True,
        "mapMeta": {
            1426: {"mapId": 1426, "name": "Dun Morogh", "worldW": 4925.0, "worldH": 3283.3, "cont": 0}
        },
        "questMeta": {},
        "sessions": sessions,
    }


class TestAnalyzeTelemetry(unittest.TestCase):
    def test_skips_legacy_schema_by_default(self) -> None:
        v1 = _make_v2_db(
            [{"guideId": "g1", "steps": [{"kind": "camp", "workSec": 500.0, "taskCounts": {"complete": 1}}]}],
            schema_version=1,
        )
        v2 = _make_v2_db(
            [{"guideId": "g1", "steps": [{"kind": "camp", "workSec": 120.0, "taskCounts": {"complete": 1}}]}],
            schema_version=2,
        )

        res = at.analyze_telemetry([v1, v2])
        self.assertEqual(res["accepted_dbs"], 1)
        self.assertEqual(res["skipped_legacy_dbs"], 1)
        self.assertEqual(res["sessions"], 1)
        self.assertEqual(res["work"]["camp_single_work_sec"]["median"], 120.0)

        res_all = at.analyze_telemetry([v1, v2], min_schema_version=0)
        self.assertEqual(res_all["accepted_dbs"], 2)
        self.assertEqual(res_all["skipped_legacy_dbs"], 0)
        self.assertEqual(res_all["sessions"], 2)

    def test_cliff_drop_threshold_filters_normal_jumps(self) -> None:
        # Point 1->2->3: normal running jump (1.2s, ~8.4 yds horizontal) -> ignored
        # Point 4->5->6: real cliff drop (2.3s, ~18 yds horizontal) -> captured
        pts = [
            "0.0,5000,5000,0.0,0.0,7.0,0",
            "0.5,5005,5000,3.5,0.0,7.0,65",   # FLAG_FALLING | FLAG_STATE_FLIP
            "1.7,5020,5000,11.9,0.0,7.0,64",  # landed after 1.2s (normal jump)
            "5.0,5100,5000,50.0,0.0,7.0,0",
            "5.5,5105,5000,53.5,0.0,7.0,65",  # cliff jump start
            "7.8,5130,5000,71.5,0.0,7.0,64",  # landed after 2.3s (genuine cliff drop)
        ]
        db = _make_v2_db([{"tracks": [{"m": 1426, "pts": pts}]}])
        res = at.analyze_telemetry([db])
        drops = res["terrain"]["cliff_drops"]
        self.assertEqual(len(drops), 1)
        self.assertAlmostEqual(drops[0]["durSec"], 2.3, places=2)

    def test_detoured_map_excluded_and_moving_speed_reported(self) -> None:
        steps = [
            {
                "stepId": "s1",
                "title": "Clean leg",
                "kind": "hub",
                "wp": {"mapId": 1426},
                "travelEuclidYds": 500.0,
                "travelPathYds": 600.0,
                "travelSec": 100.0,
                "travelCombatSec": 0.0,
                "avgMoveSpeed": 7.0,
                "detouredMap": False,
                "workSec": 12.0,
                "taskCounts": {"accept": 1},
            },
            {
                "stepId": "s2",
                "title": "Ironforge detour",
                "kind": "hub",
                "wp": {"mapId": 1426},
                "travelEuclidYds": 500.0,
                "travelPathYds": 2000.0,
                "travelSec": 350.0,
                "travelCombatSec": 0.0,
                "avgMoveSpeed": 6.9,
                "detouredMap": True,
                "workSec": 15.0,
                "taskCounts": {"accept": 2},
            },
        ]
        db = _make_v2_db([{"guideId": "g1", "steps": steps}])
        res = at.analyze_telemetry([db])
        self.assertEqual(res["travel"]["tortuosity_all"]["n"], 1)
        self.assertAlmostEqual(res["travel"]["tortuosity_all"]["median"], 1.2, places=2)
        self.assertEqual(res["travel"]["moving_unmounted_yds_per_sec"]["median"], 7.0)
        self.assertEqual(res["travel"]["effective_unmounted_yds_per_sec"]["median"], 5.0)

    def test_hub_ols_requires_min_samples_and_ignores_mixed_steps(self) -> None:
        few_hubs = [
            {"kind": "hub", "workSec": 12.0, "taskCounts": {"accept": 1}},
            {"kind": "hub", "workSec": 16.0, "taskCounts": {"accept": 3}},
            {"kind": "mixed", "workSec": 400.0, "taskCounts": {"accept": 1, "complete": 1}},
        ]
        res_few = at.analyze_telemetry([_make_v2_db([{"steps": few_hubs}])])
        self.assertIsNone(res_few["work"]["hub_ols_fit"])
        self.assertEqual(res_few["work"]["hub_work_sec"]["n"], 2)
        self.assertIsNone(res_few["work"]["camp_single_work_sec"])

        enough_hubs = [
            {"kind": "hub", "workSec": 12.0, "taskCounts": {"accept": 1}},
            {"kind": "hub", "workSec": 14.0, "taskCounts": {"accept": 2}},
            {"kind": "hub", "workSec": 16.0, "taskCounts": {"accept": 3}},
            {"kind": "hub", "workSec": 18.0, "taskCounts": {"accept": 4}},
        ]
        res_enough = at.analyze_telemetry([_make_v2_db([{"steps": enough_hubs}])])
        fit = res_enough["work"]["hub_ols_fit"]
        self.assertIsNotNone(fit)
        self.assertEqual(fit["n"], 4)
        self.assertAlmostEqual(fit["HUB_VISIT_OVERHEAD_SEC"], 10.0, places=2)
        self.assertAlmostEqual(fit["WORK_TIME_NPC"], 2.0, places=2)

    def test_merged_camp_uses_distinct_camp_quests(self) -> None:
        steps = [
            {"kind": "camp", "workSec": 100.0, "taskCounts": {"complete": 2, "distinctCampQuests": 1}},
            {"kind": "merged_camp", "workSec": 150.0, "taskCounts": {"complete": 4, "distinctCampQuests": 2}},
        ]
        res = at.analyze_telemetry([_make_v2_db([{"steps": steps}])])
        self.assertEqual(res["work"]["camp_merged_per_quest_sec"]["median"], 75.0)
        self.assertEqual(res["work"]["estimated_CAMP_OVERLAP_WORK_MULT"], 0.5)


if __name__ == "__main__":
    unittest.main()
