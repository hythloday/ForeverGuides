#!/usr/bin/env python3
"""Shared XP and level-progression simulator for ForeverGuide compilation and evaluation.

Models both:
  - Mob-kill XP earned during combat `camp` and `item_accept` nodes, using the Classic WoW
    unrested solo mob XP formula with green/grey level-delta decay and merged-camp NPC overlap
    discounting.
  - Quest turn-in XP with a small exploration/incidental-travel multiplier.

Centralized here so `graph.py`, `solver.py`, `lower.py`, `compiler.py`, and
`guide_eval/metrics.py` all use identical progression math.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

# Classic / Forever 1..60 XP-to-next-level curve
XP_TO_LEVEL: dict[int, int] = {
    1: 400, 2: 900, 3: 1400, 4: 2100, 5: 2800, 6: 3600, 7: 4500, 8: 5400,
    9: 6500, 10: 7600, 11: 8800, 12: 10100, 13: 11400, 14: 12900, 15: 14400,
    16: 16000, 17: 17700, 18: 19400, 19: 21300, 20: 23200, 21: 25200,
    22: 27300, 23: 29400, 24: 31700, 25: 34000, 26: 36400, 27: 38900,
    28: 41400, 29: 44300, 30: 47400, 31: 50800, 32: 54500, 33: 58600,
    34: 62800, 35: 67100, 36: 71600, 37: 76100, 38: 80800, 39: 85700,
    40: 90700, 41: 95800, 42: 101000, 43: 106300, 44: 111800, 45: 117500,
    46: 123200, 47: 129100, 48: 135100, 49: 141200, 50: 147500, 51: 153900,
    52: 160400, 53: 167100, 54: 173900, 55: 180800, 56: 187900, 57: 195000,
    58: 202300, 59: 209800,
}

# Small turn-in multiplier for subzone discovery & incidental travel kills
TURNIN_XP_MULT = 1.08

# Marginal mob-kill XP multiplier when a merged camp shares target NPCs with an earlier
# camp in the same logical stop (avoids double-counting kills that satisfy multiple quests)
MERGED_CAMP_XP_MULT = 0.50

# Expected mob kills per required NPC-dropped quest item (~70% average drop rate)
ITEM_DROP_KILL_MULT = 1.4

# Default kills when a combat quest's objective text has no explicit count (e.g. named boss + guards)
SINGLE_KILL_BOSS_EST = 3.0

# Default kills for an item-drop quest starter when drop rate is unknown
DEFAULT_ITEM_ACCEPT_KILLS = 3.0

# Sanity cap on estimated kills per camp node
MAX_CAMP_KILLS_PER_NODE = 50.0

_COUNT_RE = re.compile(r"\b(\d+)\b")


def zero_diff(player_level: int) -> int:
    """Classic WoW zero-difference (ZD) threshold where lower-level mobs turn grey."""
    if player_level <= 7:
        return 5
    if player_level <= 9:
        return 6
    if player_level <= 11:
        return 7
    if player_level <= 15:
        return 8
    if player_level <= 19:
        return 9
    if player_level <= 29:
        return 11
    if player_level <= 39:
        return 12
    if player_level <= 44:
        return 13
    if player_level <= 49:
        return 14
    if player_level <= 54:
        return 15
    if player_level <= 59:
        return 16
    return 17


def mob_kill_xp(player_level: int, mob_level: int) -> int:
    """Classic WoW unrested solo mob XP with green/grey level-delta decay."""
    if player_level < 1 or mob_level < 1:
        return 0
    base = 45 + 5 * player_level
    if mob_level > player_level:
        return int(base * (1.0 + 0.05 * min(4, mob_level - player_level)))
    if mob_level == player_level:
        return base
    diff = player_level - mob_level
    zd = zero_diff(player_level)
    if diff >= zd:
        return 0
    return int(base * (1.0 - diff / zd))


def estimate_mob_level(quest_level: int) -> int:
    """Estimate typical target mob level for a quest (usually 1 below quest_level)."""
    return max(1, quest_level - 1) if quest_level > 0 else 1


def parse_objective_counts(text: str | None) -> list[int]:
    """Extract plausible kill/collect counts (1..60) from quest objective prose."""
    if not text:
        return []
    out: list[int] = []
    for m in _COUNT_RE.findall(text):
        val = int(m)
        if 1 <= val <= 60:
            out.append(val)
    return out


def estimate_camp_kills(
    objectives: Sequence[Any],
    objectives_text: str | None = None,
    is_pure_talk: bool = False,
    total_quest_combat_objs: int | None = None,
) -> float:
    """Estimate expected mob kills for a camp node's objectives.

    Only counts combat objectives (non-talk objectives with target NPCs).
    Uses explicit counts parsed from `objectives_text` when available, scaling
    NPC-dropped item objectives by `ITEM_DROP_KILL_MULT`.
    """
    if is_pure_talk or not objectives:
        return 0.0

    combat_objs = [
        o for o in objectives
        if getattr(o, "target_npcs", None) and not getattr(o, "is_pure_talk", False)
    ]
    if not combat_objs:
        return 0.0

    nums = parse_objective_counts(objectives_text)
    if nums:
        # If the quest was split into multiple camp nodes, scale proportionally when
        # all quest counts appear in a single prose string.
        if total_quest_combat_objs and total_quest_combat_objs > len(combat_objs):
            # Average count per combat objective across the quest, applied to this slice
            avg_cnt = sum(nums[:total_quest_combat_objs]) / min(len(nums), total_quest_combat_objs)
            total = sum(
                avg_cnt * (ITEM_DROP_KILL_MULT if getattr(o, "obj_type", "") == "item" else 1.0)
                for o in combat_objs
            )
        else:
            total = 0.0
            for idx, o in enumerate(combat_objs):
                cnt = nums[idx] if idx < len(nums) else nums[-1]
                mult = ITEM_DROP_KILL_MULT if getattr(o, "obj_type", "") == "item" else 1.0
                total += cnt * mult
        return min(total, MAX_CAMP_KILLS_PER_NODE)

    return min(SINGLE_KILL_BOSS_EST * len(combat_objs), MAX_CAMP_KILLS_PER_NODE)


def estimate_item_accept_kills(drop_rate: float | None, has_starter_npcs: bool) -> float:
    """Estimate expected mob kills to obtain a drop-started quest item."""
    if not has_starter_npcs:
        return 0.0
    if drop_rate is not None and drop_rate > 0:
        # QuestieDB drop rates are stored either as 0..100 (percent) or 0..1 (fraction)
        prob = drop_rate / 100.0 if drop_rate > 1.0 else drop_rate
        if prob > 0:
            return min(10.0, max(1.0, 1.0 / prob))
    return DEFAULT_ITEM_ACCEPT_KILLS


def node_xp_gain(
    sim_level: int,
    turnin_xp: int = 0,
    camp_kills: float = 0.0,
    camp_mob_level: int = 0,
    shares_merged_npcs: bool = False,
) -> int:
    """Total simulated XP gained from executing a single tour/guide node."""
    gained = 0
    if camp_kills > 0.0 and camp_mob_level > 0:
        kills = camp_kills * MERGED_CAMP_XP_MULT if shares_merged_npcs else camp_kills
        gained += int(kills * mob_kill_xp(sim_level, camp_mob_level))
    if turnin_xp > 0:
        gained += int(turnin_xp * TURNIN_XP_MULT)
    return gained


def apply_xp_gain(sim_level: int, sim_xp: int, gained_xp: int) -> tuple[int, int]:
    """Add `gained_xp` to `(sim_level, sim_xp)` and advance levels via `XP_TO_LEVEL`."""
    if gained_xp <= 0:
        return sim_level, sim_xp
    sim_xp += gained_xp
    while sim_level in XP_TO_LEVEL and sim_xp >= XP_TO_LEVEL[sim_level]:
        sim_xp -= XP_TO_LEVEL[sim_level]
        sim_level += 1
    return sim_level, sim_xp
