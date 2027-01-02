#!/usr/bin/env python3
"""Unit tests for pipeline/guide_eval (normalize, metrics, invariants, semantic diff, reports).

Run:
    python3 -m unittest -v pipeline/guide_eval/test_guide_eval.py
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

PIPELINE_DIR = Path(__file__).resolve().parents[1]
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import diff_guides  # noqa: E402

from guide_eval.metrics import (  # noqa: E402
    QuestDBContext,
    check_guide_invariants,
    compute_guide_metrics,
)
from guide_eval.normalize import diff_ir_shapes, extract_ir_shape, normalize_guide  # noqa: E402
from guide_eval.report_cli import format_check_cli, format_compare_cli  # noqa: E402
from guide_eval.report_html import render_compare_html  # noqa: E402
from guide_eval.semantic_diff import compare_guide_sets, diff_guide  # noqa: E402


def _make_sample_guide(
    *,
    guide_id: str = "alliance_elwynn_test",
    compiled_at: str = "2027-01-01T10:00:00Z",
    next_guide: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    schema_version: int = 1,
) -> dict[str, Any]:
    if steps is None:
        steps = [
            {
                "id": "s001",
                "title": "Hub: Marshal McBride",
                "waypoint": {"mapId": 1429, "x": 0.489, "y": 0.416},
                "tasks": [
                    {
                        "type": "accept",
                        "questId": 7,
                        "label": "Accept [Kobold Camp Cleanup]",
                        "npcId": 197,
                        "npcName": "Marshal McBride",
                        "onlyIf": {"maxLevel": 12},
                        "waypoint": {"mapId": 1429, "x": 0.489, "y": 0.416},
                    },
                    {
                        "type": "accept",
                        "questId": 33,
                        "label": "Accept [Wolves Across the Border]",
                        "npcId": 196,
                        "npcName": "Eagan Peltskinner",
                        "onlyIf": {"maxLevel": 7},
                        "waypoint": {"mapId": 1429, "x": 0.489, "y": 0.402},
                    },
                ],
            },
            {
                "id": "s002",
                "title": "Kobold Camp Cleanup",
                "waypoint": {"mapId": 1429, "x": 0.492, "y": 0.363},
                "tasks": [
                    {
                        "type": "complete",
                        "questId": 7,
                        "label": "Kill Kobold Vermin",
                        "onlyIf": {"maxLevel": 12},
                        "waypoint": {"mapId": 1429, "x": 0.492, "y": 0.363},
                    }
                ],
            },
            {
                "id": "s003",
                "title": "Wolves Across the Border",
                "waypoint": {"mapId": 1429, "x": 0.480, "y": 0.398},
                "tasks": [
                    {
                        "type": "complete",
                        "questId": 33,
                        "label": "Collect Tough Wolf Meat",
                        "onlyIf": {"maxLevel": 7},
                        "waypoint": {"mapId": 1429, "x": 0.480, "y": 0.398},
                    }
                ],
            },
            {
                "id": "s004",
                "title": "Hub: Marshal McBride",
                "waypoint": {"mapId": 1429, "x": 0.489, "y": 0.416},
                "tasks": [
                    {
                        "type": "turnin",
                        "questId": 7,
                        "label": "Turn in [Kobold Camp Cleanup]",
                        "npcId": 197,
                        "npcName": "Marshal McBride",
                        "onlyIf": {"maxLevel": 12},
                    },
                    {
                        "type": "turnin",
                        "questId": 33,
                        "label": "Turn in [Wolves Across the Border]",
                        "npcId": 196,
                        "npcName": "Eagan Peltskinner",
                        "onlyIf": {"maxLevel": 7},
                    },
                ],
            },
        ]
    return {
        "schemaVersion": schema_version,
        "id": guide_id,
        "title": "Elwynn Test",
        "faction": "Alliance",
        "races": ["Human"],
        "classes": None,
        "minLevel": 1,
        "maxLevel": 12,
        "nextGuide": next_guide,
        "meta": {
            "gameBuild": "1.60.1",
            "interfaceVersion": 16001,
            "questieDbCommit": "abc1234",
            "compiledAt": compiled_at,
        },
        "steps": steps,
    }


def _make_db_ctx() -> QuestDBContext:
    ctx = QuestDBContext(db_commit="test-db")
    ctx.quest_names = {
        7: "Kobold Camp Cleanup",
        15: "Investigate Echo Ridge",
        33: "Wolves Across the Border",
        99: "Bonus Quest",
    }
    ctx.quest_xp = {7: 170, 15: 390, 33: 170, 99: 450}
    ctx.prereq_single[15] = [7]
    return ctx


class TestGuideEval(unittest.TestCase):
    def test_compiled_at_and_step_id_renumbering_produce_no_diff(self) -> None:
        g1 = _make_sample_guide(compiled_at="2027-01-01T10:00:00Z")
        g2 = _make_sample_guide(compiled_at="2027-01-02T18:30:00Z")
        # Renumber step IDs without changing content
        for idx, s in enumerate(g2["steps"], start=10):
            s["id"] = f"s{idx:03d}"

        res = diff_guide(normalize_guide(g1), normalize_guide(g2), db=_make_db_ctx())
        self.assertFalse(res["changed"])
        self.assertEqual(res["step_alignment_summary"]["equal"], 4)
        self.assertEqual(res["step_alignment_summary"]["modified"], 0)
        self.assertEqual(res["task_field_changes"], [])

    def test_camp_merge_and_new_ir_fields_detected_generically(self) -> None:
        db = _make_db_ctx()
        before_raw = _make_sample_guide()
        after_raw = copy.deepcopy(before_raw)

        # Merge s002 (Kobolds) and s003 (Wolves) into one merged camp step
        merged_step = {
            "id": "s002",
            "title": "Kobold Camp Cleanup (+1 merged)",
            "waypoint": {"mapId": 1429, "x": 0.486, "y": 0.380},
            "tasks": [
                {
                    **before_raw["steps"][1]["tasks"][0],
                    # Newly invented IR fields (not hardcoded anywhere in guide_eval)
                    "timeLimitSec": 900,
                    "stayAlive": True,
                },
                {
                    **before_raw["steps"][2]["tasks"][0],
                    "onlyIf": {"maxLevel": 8},
                },
            ],
        }
        after_raw["steps"] = [
            after_raw["steps"][0],
            merged_step,
            {**after_raw["steps"][3], "id": "s003"},
        ]
        # Add a brand new unknown task type to ensure defensive handling
        after_raw["steps"][2]["tasks"].append(
            {"type": "escort", "questId": 99, "label": "Escort Deputy Willem"}
        )

        # IR surface diff catches new fields and new task type
        ir_diff = diff_ir_shapes(
            extract_ir_shape({"g": before_raw}),
            extract_ir_shape({"g": after_raw}),
        )
        self.assertIn("stayAlive", ir_diff["task_keys"]["added"])
        self.assertIn("timeLimitSec", ir_diff["task_keys"]["added"])
        self.assertIn("escort", ir_diff["task_types"]["added"])

        bn = {"g": normalize_guide(before_raw)}
        an = {"g": normalize_guide(after_raw)}
        bm = {"g": compute_guide_metrics(bn["g"], db=db)}
        am = {"g": compute_guide_metrics(an["g"], db=db)}
        bi = check_guide_invariants(bn, db=db)
        ai = check_guide_invariants(an, db=db)

        report = compare_guide_sets(bn, an, bm, am, bi, ai, db=db)
        gdiff = report["guides"]["g"]["diff"]

        self.assertTrue(gdiff["changed"])
        self.assertEqual(len(gdiff["camp_merges"]), 1)
        self.assertEqual(gdiff["camp_merges"][0]["quest_ids"], [7, 33])
        self.assertEqual([q["quest_id"] for q in gdiff["added_quests"]], [99])

        # Verify new IR fields and onlyIf sub-key change surfaced in task_field_changes
        by_qid = {tc["quest_id"]: tc["fields"] for tc in gdiff["task_field_changes"]}
        self.assertIn("timeLimitSec", by_qid[7])
        self.assertEqual(by_qid[7]["timeLimitSec"]["after"], 900)
        self.assertIn("stayAlive", by_qid[7])
        self.assertIn("onlyIf", by_qid[33])
        self.assertEqual(by_qid[33]["onlyIf"]["changes"]["maxLevel"]["after"], 8)

        # Verify CLI & HTML render cleanly and include the new IR fields
        cli_text = format_compare_cli(report, detail=True)
        self.assertIn("IR Format Changes:", cli_text)
        self.assertIn("timeLimitSec", cli_text)
        self.assertIn("CAMP MERGE", cli_text.upper())

        html_out = render_compare_html(report, bn, an)
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn("timeLimitSec", html_out)
        self.assertIn("route-svg", html_out)

    def test_schema_version_bump_still_diffs_cleanly(self) -> None:
        g1 = _make_sample_guide(schema_version=1)
        g2 = _make_sample_guide(schema_version=2)
        bn = {"g": normalize_guide(g1)}
        an = {"g": normalize_guide(g2)}
        report = compare_guide_sets(
            bn,
            an,
            {"g": compute_guide_metrics(bn["g"])},
            {"g": compute_guide_metrics(an["g"])},
            {"g": []},
            {"g": []},
        )
        self.assertEqual(report["ir_shape_diff"]["schema_versions"], {"before": [1], "after": [2]})
        self.assertEqual(report["guides"]["g"]["diff"]["schema_version_before"], 1)
        self.assertEqual(report["guides"]["g"]["diff"]["schema_version_after"], 2)

    def test_death_skip_resets_walk_yards(self) -> None:
        g = _make_sample_guide()
        # Insert a death-skip teleport between far camp and hub
        g["steps"][1]["waypoint"] = {"mapId": 1429, "x": 0.90, "y": 0.90}
        g["steps"][2] = {
            "id": "s003",
            "title": "Death-Skip to Graveyard",
            "waypoint": {"mapId": 1429, "x": 0.489, "y": 0.416},
            "tasks": [{"type": "goto", "label": "Die and resurrect at Spirit Healer"}],
        }
        m_with_ds = compute_guide_metrics(normalize_guide(g))
        self.assertEqual(m_with_ds["death_skips"], 1)

        g_walk = copy.deepcopy(g)
        del g_walk["steps"][2]
        m_walk = compute_guide_metrics(normalize_guide(g_walk))
        self.assertLess(m_with_ds["walk_yards"], m_walk["walk_yards"])

    def test_invariants_detect_lifecycle_and_prereq_errors_and_respect_chains(self) -> None:
        db = _make_db_ctx()

        # 1. Valid 2-part chain: accept Q7 in p1, turnin Q7 and accept Q15 (prereq=7) in p2
        p1 = _make_sample_guide(
            guide_id="chain_p1_zone_a",
            next_guide="chain_p2_zone_b",
            steps=[
                {
                    "id": "s001",
                    "title": "Hub A",
                    "waypoint": {"mapId": 1429, "x": 0.4, "y": 0.4},
                    "tasks": [{"type": "accept", "questId": 7, "label": "Accept [Kobold Camp Cleanup]"}],
                }
            ],
        )
        p2 = _make_sample_guide(
            guide_id="chain_p2_zone_b",
            steps=[
                {
                    "id": "s001",
                    "title": "Hub B",
                    "waypoint": {"mapId": 1436, "x": 0.5, "y": 0.5},
                    "tasks": [
                        {"type": "turnin", "questId": 7, "label": "Turn in [Kobold Camp Cleanup]"},
                        {"type": "accept", "questId": 15, "label": "Accept [Investigate Echo Ridge]"},
                        {"type": "turnin", "questId": 15, "label": "Turn in [Investigate Echo Ridge]"},
                    ],
                }
            ],
        )
        chain_inv = check_guide_invariants(
            {"chain_p1_zone_a": normalize_guide(p1), "chain_p2_zone_b": normalize_guide(p2)},
            db=db,
        )
        self.assertEqual(chain_inv["chain_p1_zone_a"], [])
        self.assertEqual(chain_inv["chain_p2_zone_b"], [])

        # 2. Broken guide: Q15 accepted before prereq Q7 turned in, and Q33 turned in before accept
        broken = _make_sample_guide(
            guide_id="broken_guide",
            steps=[
                {
                    "id": "s001",
                    "title": "Hub",
                    "tasks": [
                        {"type": "accept", "questId": 7, "label": "Accept 7"},
                        {"type": "accept", "questId": 15, "label": "Accept 15 (too early)"},
                        {"type": "turnin", "questId": 33, "label": "Turnin 33 (before accept)"},
                    ],
                },
                {
                    "id": "s002",
                    "title": "Hub 2",
                    "tasks": [
                        {"type": "turnin", "questId": 7, "label": "Turnin 7"},
                        {"type": "accept", "questId": 33, "label": "Accept 33 (too late)"},
                    ],
                },
            ],
        )
        broken_inv = check_guide_invariants({"broken_guide": normalize_guide(broken)}, db=db)["broken_guide"]
        codes = {v["code"] for v in broken_inv}
        self.assertIn("prereq_order_violation", codes)
        self.assertIn("turnin_before_accept", codes)

        text, errs = format_check_cli({"broken_guide": broken_inv}, {"broken_guide": compute_guide_metrics(normalize_guide(broken))}, target_label="test")
        self.assertGreaterEqual(errs, 2)
        self.assertIn("FAIL", text)

    def test_compile_snapshot_resolves_relative_paths_for_other_worktree(self) -> None:
        """Relative --db / --manifest / snapshot paths must be resolved before cwd=repo_dir."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            caller_dir = tmp_path / "main_repo"
            worktree_dir = tmp_path / "detached_wt"
            (caller_dir / "build").mkdir(parents=True)
            (worktree_dir / "pipeline").mkdir(parents=True)

            db_file = caller_dir / "build" / "forever.sqlite"
            db_file.write_bytes(b"")
            manifest_file = caller_dir / "custom_guides.json"
            manifest_file.write_text('{"guides": []}\n', encoding="utf-8")
            (worktree_dir / "pipeline" / "build_guides.py").write_text("", encoding="utf-8")

            recorded: list[tuple[list[str], Path]] = []

            def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
                recorded.append((list(cmd), Path(kwargs["cwd"])))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            old_cwd = Path.cwd()
            try:
                os.chdir(caller_dir)
                self.assertEqual(diff_guides._resolve_db_path(Path("build/forever.sqlite")), db_file)

                with (
                    mock.patch.object(diff_guides, "_build_guides_supports_extended_flags", return_value=True),
                    mock.patch.object(diff_guides, "_validate_with_repo_schema", return_value={}),
                    mock.patch.object(diff_guides, "_git_info", return_value={"git_commit": "abc1234", "git_branch": "HEAD", "git_dirty": False}),
                    mock.patch.object(diff_guides.QuestDBContext, "from_sqlite", return_value=QuestDBContext(db_commit="test-db")),
                    mock.patch.object(diff_guides.subprocess, "run", side_effect=fake_run),
                ):
                    meta = diff_guides.compile_snapshot(
                        Path("build/snapshots/_test"),
                        repo_dir=worktree_dir,
                        db_path=Path("build/forever.sqlite"),
                        manifest_path=Path("custom_guides.json"),
                        label="ref:v0.2.1",
                        git_ref="v0.2.1",
                        jobs=2,
                        quiet=True,
                    )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(len(recorded), 1)
            cmd, cwd = recorded[0]
            self.assertEqual(cwd, worktree_dir)
            db_arg = Path(cmd[cmd.index("--db") + 1])
            manifest_arg = Path(cmd[cmd.index("--manifest") + 1])
            out_json_arg = Path(cmd[cmd.index("--out-json-dir") + 1])
            metrics_arg = Path(cmd[cmd.index("--metrics-dir") + 1])

            self.assertTrue(db_arg.is_absolute())
            self.assertEqual(db_arg, db_file)
            self.assertTrue(manifest_arg.is_absolute())
            self.assertEqual(manifest_arg, manifest_file)
            self.assertTrue(out_json_arg.is_absolute())
            self.assertEqual(out_json_arg, caller_dir / "build" / "snapshots" / "_test" / "guides")
            self.assertTrue(metrics_arg.is_absolute())
            self.assertEqual(metrics_arg, caller_dir / "build" / "snapshots" / "_test" / "metrics")
            self.assertEqual(Path(meta["db_path"]), db_file)

    def test_compile_legacy_repo_resolves_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            caller_dir = tmp_path / "main_repo"
            worktree_dir = tmp_path / "legacy_wt"
            (caller_dir / "build").mkdir(parents=True)
            (worktree_dir / "pipeline").mkdir(parents=True)

            db_file = caller_dir / "build" / "forever.sqlite"
            db_file.write_bytes(b"")
            manifest_file = caller_dir / "guides.json"
            manifest_file.write_text(json.dumps({"guides": [{"id": "g1"}]}), encoding="utf-8")
            (worktree_dir / "pipeline" / "build_guides.py").write_text("", encoding="utf-8")

            recorded: list[tuple[list[str], Path]] = []

            def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
                recorded.append((list(cmd), Path(kwargs["cwd"])))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            old_cwd = Path.cwd()
            try:
                os.chdir(caller_dir)
                with mock.patch.object(diff_guides.subprocess, "run", side_effect=fake_run):
                    diff_guides._compile_legacy_repo(
                        worktree_dir,
                        Path("build/forever.sqlite"),
                        Path("build/out_guides"),
                        only=None,
                        jobs=1,
                        manifest_path=Path("guides.json"),
                    )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(len(recorded), 1)
            cmd, cwd = recorded[0]
            self.assertEqual(cwd, worktree_dir)
            self.assertEqual(Path(cmd[cmd.index("--db") + 1]), db_file)
            self.assertEqual(Path(cmd[cmd.index("--manifest") + 1]), manifest_file)

    def test_task_walk_and_intra_step_yards_expose_hidden_merge_travel(self) -> None:
        """task_walk_yards and max_intra_step_yards catch real travel hidden inside fake merged steps."""
        # Fake merged step combining two camps 0.40 apart in Westfall (~1400 yds), with centroid at midpoint (0.50, 0.50)
        fake_merged = _make_sample_guide(
            steps=[
                {
                    "id": "s001",
                    "title": "Hub: Start",
                    "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                    "tasks": [
                        {
                            "type": "accept", "questId": 7, "label": "Accept [A]",
                            "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                        },
                        {
                            "type": "accept", "questId": 33, "label": "Accept [B]",
                            "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                        },
                    ],
                },
                {
                    "id": "s002",
                    "title": "Fake Mega-Merge (+1 merged)",
                    "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                    "tasks": [
                        {
                            "type": "complete", "questId": 7, "label": "Kill North",
                            "waypoint": {"mapId": 1436, "x": 0.30, "y": 0.50},
                        },
                        {
                            "type": "complete", "questId": 33, "label": "Kill South",
                            "waypoint": {"mapId": 1436, "x": 0.70, "y": 0.50},
                        },
                        # Conditional profession task far away must not distort core task_walk_yards
                        {
                            "type": "complete", "questId": 99, "label": "Optional Prof",
                            "optional": True,
                            "waypoint": {"mapId": 1436, "x": 0.99, "y": 0.99},
                        },
                    ],
                },
                {
                    "id": "s003",
                    "title": "Death-Skip to Graveyard",
                    "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50, "radius": 40},
                    "tasks": [
                        {
                            "type": "goto", "label": "Die & res",
                            "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50, "radius": 40},
                        }
                    ],
                },
                {
                    "id": "s004",
                    "title": "Hub: End",
                    "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                    "tasks": [
                        {
                            "type": "turnin", "questId": 7, "label": "Turn in [A]",
                            "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                        },
                        {
                            "type": "turnin", "questId": 33, "label": "Turn in [B]",
                            "waypoint": {"mapId": 1436, "x": 0.50, "y": 0.50},
                        },
                    ],
                },
            ]
        )

        m = compute_guide_metrics(normalize_guide(fake_merged))
        # Step-centroid walk thinks s001(0.5,0.5) -> s002(0.5,0.5) -> death_skip -> s004(0.5,0.5) is 0 yards!
        self.assertEqual(m["walk_yards"], 0.0)
        # Task-walk exposes the true 0.20 (700 yds) + 0.40 (1400 yds) = ~2100 yds walked (death-skip resets before s004)!
        self.assertAlmostEqual(m["task_walk_yards"], 2100.0, delta=5.0)
        self.assertAlmostEqual(m["intra_step_yards"], 1400.0, delta=5.0)
        self.assertAlmostEqual(m["max_intra_step_yards"], 1400.0, delta=5.0)

        # Verify semantic_diff, CLI, and HTML include the new metrics cleanly
        bn = {"g": normalize_guide(fake_merged)}
        bm = {"g": m}
        report = compare_guide_sets(bn, bn, bm, bm, {"g": []}, {"g": []})
        self.assertIn("task_walk_yards", report["guides"]["g"]["metrics_delta"])
        self.assertIn("max_intra_step_yards", report["guides"]["g"]["metrics_delta"])
        cli = format_compare_cli(report, show_unchanged=True)
        self.assertIn("Task (yds)", cli)
        self.assertIn("MaxIntra", cli)
        html_out = render_compare_html(report, bn, bn)
        self.assertIn("Total Task Walk", html_out)
        self.assertIn("Max Intra", html_out)


if __name__ == "__main__":
    unittest.main()
