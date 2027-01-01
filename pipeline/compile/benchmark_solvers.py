#!/usr/bin/env python3
"""Benchmark greedy vs SOP routing solvers on real zones in build/forever.sqlite."""

from __future__ import annotations

import io
import contextlib
import sys
import time
from pathlib import Path
from typing import Any

COMPILE_DIR = Path(__file__).resolve().parent
if str(COMPILE_DIR) not in sys.path:
    sys.path.insert(0, str(COMPILE_DIR))

import compiler  # noqa: E402
from emitter import emit_lua  # noqa: E402
from graph import DEFAULT_MAP_WORLD_SIZE, MAP_WORLD_SIZES, yard_distance  # noqa: E402

ZONES = [
    ("Elwynn (1-12)", 1429, "Alliance", "Human", 1, 12),
    ("Zephras (1-12)", 2521, "Alliance", "Skyborne", 1, 12),
    ("Tirisfal (1-12)", 1420, "Horde", "Undead", 1, 12),
    ("Westfall (10-20)", 1436, "Alliance", None, 10, 20),
    ("Duskwood (18-30)", 1431, "Alliance", None, 18, 30),
]


def measure_guide(guide: dict[str, Any], map_id: int) -> dict[str, Any]:
    world_size = MAP_WORLD_SIZES.get(map_id, DEFAULT_MAP_WORLD_SIZE)
    prev_pos: tuple[float, float] | None = None
    total_yards = 0.0
    hub_steps = 0
    camp_steps = 0
    merged_camps = 0
    death_skips = 0
    turnins = 0

    for step in guide["steps"]:
        title = step.get("title", "")
        wp = step.get("waypoint")
        if title == "Death-Skip to Graveyard":
            # Teleport to Spirit Healer: reset position without charging walking yards
            death_skips += 1
            if wp:
                prev_pos = (wp["x"], wp["y"])
            continue

        if wp:
            cur_pos = (wp["x"], wp["y"])
            if prev_pos is not None:
                total_yards += yard_distance(prev_pos, cur_pos, world_size)
            prev_pos = cur_pos

        tasks = step.get("tasks", [])
        if title.startswith("Hub:") or title == "Quest Hub":
            hub_steps += 1
        else:
            camp_steps += 1
            if "(+" in title and "merged)" in title:
                merged_camps += 1
        for t in tasks:
            if t.get("type") == "turnin":
                turnins += 1

    return {
        "steps": len(guide["steps"]),
        "hub_steps": hub_steps,
        "camp_steps": camp_steps,
        "merged_camps": merged_camps,
        "death_skips": death_skips,
        "turnins": turnins,
        "yards": total_yards,
    }


def main() -> None:
    db_path = compiler.DEFAULT_DB
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        sys.exit(1)

    header = (
        f"{'Zone':<18} | {'Mode':<8} | {'Steps':>5} | {'Hubs':>4} | {'DSkip':>5} | "
        f"{'Quests':>6} | {'Walk (yds)':>10} | {'Delta':>8} | {'Time':>7}"
    )
    print(header)
    print("-" * len(header))

    for label, map_id, faction, race, min_lvl, max_lvl in ZONES:
        configs = [
            ("greedy", "greedy", False),
            ("sop", "sop", False),
            ("sop+ds", "sop", True),
        ]
        results: dict[str, tuple[dict[str, Any], float]] = {}
        for mode, solver, allow_ds in configs:
            t0 = time.perf_counter()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                guide = compiler.compile_zone_guide(
                    db_path=db_path,
                    map_id=map_id,
                    faction=faction,
                    race=race,
                    min_level=min_lvl,
                    max_level=max_lvl,
                    guide_id=f"bench_{map_id}_{mode.replace('+', '_')}",
                    title=label,
                    solver=solver,
                    allow_death_skips=allow_ds,
                )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            emit_lua(guide)
            results[mode] = (measure_guide(guide, map_id), elapsed_ms)

        g_yards = results["greedy"][0]["yards"]
        for i, (mode, _, _) in enumerate(configs):
            m, ms = results[mode]
            if mode == "greedy":
                delta_s = "--"
            else:
                pct = ((m["yards"] - g_yards) / g_yards * 100.0) if g_yards > 0 else 0.0
                delta_s = f"{pct:+.1f}%"
            zone_col = label if i == 0 else ""
            print(
                f"{zone_col:<18} | {mode:<8} | {m['steps']:>5} | {m['hub_steps']:>4} | "
                f"{m['death_skips']:>5} | {m['turnins']:>6} | {m['yards']:>10.0f} | {delta_s:>8} | {ms:>5.0f}ms"
            )
        print("-" * len(header))


if __name__ == "__main__":
    main()
