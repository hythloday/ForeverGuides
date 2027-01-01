#!/usr/bin/env python3
"""Compile all guides declared in guides.json from build/forever.sqlite.

Usage:
    python3 pipeline/build_guides.py [--manifest guides.json] [--db build/forever.sqlite] [--only ID ...]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPILER_PY = REPO_ROOT / "pipeline" / "compile" / "compiler.py"
DUNGEON_COMPILER_PY = REPO_ROOT / "pipeline" / "compile" / "dungeon_compiler.py"


def build_command(entry: dict[str, Any], db_path: Path) -> list[str]:
    kind = entry.get("kind", "zone")
    if kind == "dungeon":
        cmd = [
            sys.executable,
            str(DUNGEON_COMPILER_PY),
            "--db",
            str(db_path),
            "--dungeon",
            str(entry["dungeon"]),
            "--faction",
            str(entry["faction"]),
        ]
        if entry.get("race"):
            cmd += ["--race", str(entry["race"])]
        if entry.get("class"):
            cmd += ["--class", str(entry["class"])]
        if entry.get("id"):
            cmd += ["--id", str(entry["id"])]
        if entry.get("title"):
            cmd += ["--title", str(entry["title"])]
        return cmd

    if kind == "zone":
        cmd = [
            sys.executable,
            str(COMPILER_PY),
            "--db",
            str(db_path),
            "--faction",
            str(entry["faction"]),
            "--id",
            str(entry["id"]),
        ]
        if entry.get("map_ids"):
            cmd += ["--map-ids", ",".join(str(m) for m in entry["map_ids"])]
        elif entry.get("map_id") is not None:
            cmd += ["--map-id", str(entry["map_id"])]
        else:
            raise ValueError(f"Guide {entry.get('id')!r} must specify map_id or map_ids")

        if entry.get("title"):
            cmd += ["--title", str(entry["title"])]
        if entry.get("race"):
            cmd += ["--race", str(entry["race"])]
        if entry.get("class"):
            cmd += ["--class", str(entry["class"])]
        if entry.get("min_level") is not None:
            cmd += ["--min-level", str(entry["min_level"])]
        if entry.get("max_level") is not None:
            cmd += ["--max-level", str(entry["max_level"])]
        if entry.get("next_guide"):
            cmd += ["--next-guide", str(entry["next_guide"])]
        if entry.get("solver"):
            cmd += ["--solver", str(entry["solver"])]
        for key, flag in (
            ("any_start_zone", "--any-start-zone"),
            ("no_dungeon_pickups", "--no-dungeon-pickups"),
            ("no_cross_zone_pickups", "--no-cross-zone-pickups"),
            ("no_foreign_zone_objectives", "--no-foreign-zone-objectives"),
            ("allow_ah", "--allow-ah"),
            ("include_grey", "--include-grey"),
            ("allow_death_skips", "--allow-death-skips"),
        ):
            if entry.get(key):
                cmd.append(flag)
        return cmd

    raise ValueError(f"Unknown guide kind: {kind!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile all guides declared in guides.json.")
    parser.add_argument("--manifest", type=Path, default=REPO_ROOT / "guides.json")
    parser.add_argument("--db", type=Path, default=REPO_ROOT / "build" / "forever.sqlite")
    parser.add_argument("--only", nargs="*", help="Optional guide IDs from the manifest to compile.")
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    entries = manifest.get("guides", [])
    if args.only:
        wanted = set(args.only)
        entries = [e for e in entries if e.get("id") in wanted]
        if not entries:
            raise SystemExit(f"No guides in {args.manifest} matched --only {sorted(wanted)}")

    for i, entry in enumerate(entries, 1):
        gid = entry.get("id") or entry.get("dungeon")
        print(f"[{i}/{len(entries)}] Compiling {gid}...", flush=True)
        cmd = build_command(entry, args.db)
        subprocess.run(cmd, cwd=REPO_ROOT, check=True)


if __name__ == "__main__":
    main()
