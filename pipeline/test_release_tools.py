#!/usr/bin/env python3
"""Unit tests for release tooling (bump_version.py, format_release_notes.py, package_addon --strict-toc).

Run:
    python3 -m unittest -v pipeline/test_release_tools.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parent
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import bump_version  # noqa: E402
import format_release_notes  # noqa: E402
import package_addon  # noqa: E402


class TestBumpVersion(unittest.TestCase):
    def test_parse_and_compute_bumps(self) -> None:
        self.assertEqual(bump_version.compute_bumped_version("0.2.1", "patch"), "0.2.2")
        self.assertEqual(bump_version.compute_bumped_version("0.2.1", "minor"), "0.3.0")
        self.assertEqual(bump_version.compute_bumped_version("0.2.1", "major"), "1.0.0")
        self.assertEqual(bump_version.compute_bumped_version("v0.2.1", "patch"), "0.2.2")
        self.assertEqual(bump_version.compute_bumped_version("0.3.0-rc.1", "patch"), "0.3.0")

        with self.assertRaises(ValueError):
            bump_version.parse_semver("not-a-version")

    def test_read_and_write_toc_preserves_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            toc = Path(tmp) / "ForeverGuide.toc"
            original = (
                "## Interface: 16001\r\n"
                "## Title: ForeverGuide\r\n"
                "## Version: 0.2.1\r\n"
                "Core.lua\r\n"
            )
            toc.write_bytes(original.encode("utf-8"))
            self.assertEqual(bump_version.read_toc_version(toc), "0.2.1")

            prev = bump_version.write_toc_version(toc, "0.2.2")
            self.assertEqual(prev, "0.2.1")
            self.assertEqual(bump_version.read_toc_version(toc), "0.2.2")
            self.assertEqual(
                toc.read_bytes().decode("utf-8"),
                original.replace("0.2.1", "0.2.2"),
            )

    def test_write_github_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "gh_out"
            bump_version.write_github_outputs(out, {"new_version": "0.2.2", "tag": "v0.2.2"})
            self.assertEqual(out.read_text(encoding="utf-8"), "new_version=0.2.2\ntag=v0.2.2\n")


class TestStrictTocPackaging(unittest.TestCase):
    def test_strict_toc_fails_on_unregistered_guide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            addon_dir = Path(tmp) / "addon"
            guides_dir = addon_dir / "Guides"
            guides_dir.mkdir(parents=True)

            (addon_dir / "ForeverGuide.toc").write_text(
                "## Interface: 16001\n"
                "## Version: 0.2.2\n"
                "Core.lua\n"
                "Guides\\listed.lua\n",
                encoding="utf-8",
            )
            (addon_dir / "Core.lua").write_text("local x = 1\n", encoding="utf-8")
            (guides_dir / "listed.lua").write_text("local g = {}\n", encoding="utf-8")
            (guides_dir / "unlisted.lua").write_text("local g2 = {}\n", encoding="utf-8")

            out_zip = Path(tmp) / "out.zip"
            with self.assertRaises(RuntimeError) as ctx:
                package_addon.package_addon(
                    addon_dir=addon_dir,
                    out_path=out_zip,
                    check_lua=False,
                    strict_toc=True,
                )
            self.assertIn("Guides/unlisted.lua", str(ctx.exception))

            # Non-strict mode still succeeds
            built = package_addon.package_addon(
                addon_dir=addon_dir,
                out_path=out_zip,
                check_lua=False,
                strict_toc=False,
            )
            self.assertTrue(built.is_file())


class TestFormatReleaseNotes(unittest.TestCase):
    def test_assemble_snapshot_and_render_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            guides_dir = root / "guides"
            guides_dir.mkdir()
            sample_guide = {
                "schemaVersion": 1,
                "id": "alliance_test_01_10",
                "title": "Test Zone (1-10)",
                "faction": "Alliance",
                "minLevel": 1,
                "maxLevel": 10,
                "meta": {
                    "gameBuild": "1.60.1",
                    "interfaceVersion": 16001,
                    "questieDbCommit": "abc1234",
                    "compiledAt": "2027-01-01T00:00:00Z",
                },
                "steps": [
                    {
                        "id": "s001",
                        "title": "Hub: Test",
                        "waypoint": {"mapId": 1429, "x": 0.5, "y": 0.5},
                        "tasks": [
                            {
                                "type": "accept",
                                "questId": 7,
                                "label": "Accept [Test Quest]",
                            }
                        ],
                    }
                ],
            }
            (guides_dir / "alliance_test_01_10.json").write_text(
                json.dumps(sample_guide), encoding="utf-8"
            )

            snap_dir = root / "snap"
            format_release_notes.assemble_snapshot(
                guides_dir=guides_dir,
                out_dir=snap_dir,
                label="v0.2.2",
                git_ref="v0.2.2",
            )
            snap_meta = json.loads((snap_dir / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(snap_meta["label"], "v0.2.2")
            self.assertEqual(snap_meta["guide_count"], 1)
            self.assertTrue((snap_dir / "guides" / "alliance_test_01_10.json").is_file())

            report = {
                "before_meta": {"label": "v0.2.1", "db_commit": "abc1234"},
                "after_meta": {"label": "v0.2.2", "db_commit": "def5678"},
                "summary": {
                    "changed_guides": 1,
                    "unchanged_guides": 0,
                    "added_guides": 0,
                    "removed_guides": 0,
                    "new_invariant_errors": 0,
                    "resolved_invariant_errors": 1,
                },
                "guides": {
                    "alliance_test_01_10": {
                        "changed": True,
                        "metrics_before": {
                            "steps": 10,
                            "hub_steps": 4,
                            "merged_camp_steps": 1,
                            "quests_turned_in": 8,
                            "walk_yards": 5000.0,
                        },
                        "metrics_after": {
                            "steps": 9,
                            "hub_steps": 4,
                            "merged_camp_steps": 2,
                            "quests_turned_in": 8,
                            "walk_yards": 4750.0,
                        },
                        "metrics_delta": {
                            "steps": -1,
                            "hub_steps": 0,
                            "merged_camp_steps": 1,
                            "quests_turned_in": 0,
                            "walk_yards": -250.0,
                            "walk_yards_pct": -5.0,
                        },
                        "invariants_added": [],
                        "invariants_resolved": [{"code": "prereq_order_violation"}],
                        "invariants_after_count": 0,
                    }
                },
            }
            diff_json = root / "diff.json"
            diff_json.write_text(json.dumps(report), encoding="utf-8")
            diff_cli = root / "diff.txt"
            diff_cli.write_text("Before : v0.2.1\nAfter  : v0.2.2\n", encoding="utf-8")

            md = format_release_notes.render_document(
                mode="release",
                version="0.2.2",
                previous_tag="v0.2.1",
                diff_json_path=diff_json,
                diff_cli_path=diff_cli,
                zip_name="ForeverGuide-0.2.2.zip",
                html_name="ForeverGuide-diff-v0.2.1-to-v0.2.2.html",
            )
            self.assertIn("## ForeverGuide v0.2.2", md)
            self.assertIn("| `alliance_test_01_10` | 9 (-1) | 4 | 2 (+1) | 8 | 4,750 | -250 (-5.0%) | 0 (+0/-1) | CHANGED |", md)
            self.assertIn("ForeverGuide-0.2.2.zip", md)
            self.assertIn("ForeverGuide-diff-v0.2.1-to-v0.2.2.html", md)


if __name__ == "__main__":
    unittest.main()
