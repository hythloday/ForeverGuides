#!/usr/bin/env python3
"""Compile a WoW: Forever levelling guide from build/forever.sqlite into JSON IR + Lua.

Usage:
    python3 pipeline/compile/compiler.py \
        --map-id 1429 --faction Alliance --race Human \
        --min-level 1 --max-level 12 \
        --id alliance_elwynn_01_12 --title "Elwynn Forest (1-12)"
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from effort import (
    combine_effort_labels,
    make_item_accept_effort_label,
    make_objective_effort_label,
)
from emitter import emit_lua, validate_guide, verify_lua_syntax
from graph import build_multi_zone_graph, build_quest_graph, is_multi_point_object_camp, split_quest_objectives
from hubs import hub_matches_point
from lower import (
    add_quests_active,
    annotate_ux_notes,
    conditional_chain_qids,
    is_optional_item_accept,
    lower_multi_zone_tour,
    lower_tour_to_guide,
    optional_item_chain_qids,
)
from solver import solve_zone_sop
from timed_quests import resolve_quest_timing

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = REPO_ROOT / "build" / "forever.sqlite"

# Classic / Forever 1..60 XP-to-next-level curve (1-indexed by level)
XP_TO_LEVEL = {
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

RACE_BIT_TO_NAME = {
    1: "Human",
    2: "Orc",
    4: "Dwarf",
    8: "NightElf",
    16: "Undead",
    32: "Tauren",
    64: "Gnome",
    128: "Troll",
    1 << 32: "Skyborne",
    1 << 33: "Skyborne",
}
ALLIANCE_MASK = (1 | 4 | 8 | 64) | (1 << 32)
HORDE_MASK = (2 | 16 | 32 | 128) | (1 << 33)

CLASS_BIT_TO_NAME = {
    1: "Warrior",
    2: "Paladin",
    4: "Hunter",
    8: "Rogue",
    16: "Priest",
    64: "Shaman",
    128: "Mage",
    256: "Warlock",
    1024: "Druid",
}
ALL_CLASSES_MASK = sum(CLASS_BIT_TO_NAME.keys())

SKILL_ID_TO_NAME = {
    129: "First Aid",
    164: "Blacksmithing",
    165: "Leatherworking",
    171: "Alchemy",
    182: "Herbalism",
    185: "Cooking",
    186: "Mining",
    197: "Tailoring",
    202: "Engineering",
    333: "Enchanting",
    356: "Fishing",
    393: "Skinning",
    755: "Jewelcrafting",
    762: "Riding",
    773: "Inscription",
    794: "Archaeology",
}

HUB_MERGE_DIST = 0.035      # normalized map units (~100 yds in Elwynn)
CAMP_MERGE_DIST = 0.055     # spatial overlap threshold for merging objective camps


@dataclass
class ObjectiveInfo:
    quest_id: int
    obj_order: int
    obj_type: str
    entity_id: int
    label: str
    arrow_label: str = ""
    map_id: int | None = None
    target_npcs: set[int] = field(default_factory=set)
    target_objects: set[int] = field(default_factory=set)
    spawns: list[tuple[float, float]] = field(default_factory=list)
    centroid: tuple[float, float] | None = None
    spots: list[tuple[float, float]] = field(default_factory=list)
    is_pure_talk: bool = False


@dataclass
class HelperQuestInfo:
    """Repeatable / 0-XP child helper subquest linked via quests.parent_quest."""

    id: int
    name: str
    parent_quest_id: int
    parent_stage: str  # "turnin" (unlocks auto-complete turn-in) or "complete" (unlocks combat/camp)
    finisher_type: str  # "npc" or "object"
    finisher_id: int
    finisher_name: str | None
    finisher_pos: tuple[float, float]
    finisher_map_id: int
    repeatable: bool = True
    vendor_items: list[dict[str, Any]] = field(default_factory=list)
    loot_items: list[dict[str, Any]] = field(default_factory=list)
    ah_items: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class QuestInfo:
    id: int
    name: str
    required_level: int
    quest_level: int
    required_races: int
    required_classes: int
    faction: str
    xp: int
    required_skill_id: int | None = None
    required_skill_value: int | None = None
    required_specialization: int | None = None
    starter_type: str | None = None
    starter_id: int | None = None
    starter_name: str | None = None
    starter_pos: tuple[float, float] | None = None
    starter_map_id: int | None = None
    starter_npcs: set[int] = field(default_factory=set)
    starter_spawns: list[tuple[float, float]] = field(default_factory=list)
    starter_spots: list[tuple[float, float]] = field(default_factory=list)
    starter_drop_rate: float | None = None
    starter_arrow_label: str = ""
    finisher_type: str | None = None
    finisher_id: int | None = None
    finisher_name: str | None = None
    finisher_pos: tuple[float, float] | None = None
    finisher_map_id: int | None = None
    prereq_single: list[int] = field(default_factory=list)
    prereq_group: list[int] = field(default_factory=list)
    external_prereq_single: list[int] = field(default_factory=list)
    external_prereq_group: list[int] = field(default_factory=list)
    exclusive_to: list[int] = field(default_factory=list)
    breadcrumb_for: int | None = None
    chain_xp: float = 0.0
    chain_total_xp: int = 0
    chain_len: int = 1
    chain_max_level: int = 0
    objectives: list[ObjectiveInfo] = field(default_factory=list)
    target_npcs: set[int] = field(default_factory=set)
    target_objects: set[int] = field(default_factory=set)
    camp_spawns: list[tuple[float, float]] = field(default_factory=list)
    camp_centroid: tuple[float, float] | None = None
    camp_spots: list[tuple[float, float]] = field(default_factory=list)
    vendor_items: list[dict[str, Any]] = field(default_factory=list)
    ah_items: list[dict[str, Any]] = field(default_factory=list)
    helper_quests: list[HelperQuestInfo] = field(default_factory=list)
    is_auto_complete: bool = False  # delivery / talk-only quest (no kills/loots/triggers)
    quest_flags: int = 0
    time_limit_sec: int | None = None
    stay_alive: bool = False


def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def quest_green_range(player_level: int) -> int:
    """Classic WoW GetQuestGreenRange(playerLevel)."""
    if player_level <= 9:
        return 5
    return min(10, 5 + player_level // 10)


def max_non_grey_level(quest_level: int) -> int:
    """Highest player level (1..60) at which quest_level is still green (not grey)."""
    if quest_level <= 0:
        return 60
    best = quest_level
    for lvl in range(quest_level, 61):
        if lvl - quest_level <= quest_green_range(lvl):
            best = lvl
        else:
            break
    return best


def primary_cluster(points: list[tuple[float, float]], cluster_r: float = 0.06) -> tuple[tuple[float, float] | None, list[tuple[float, float]]]:
    """Find densest spawn cluster centroid + up to 3 representative hotspot coords."""
    if not points:
        return None, []
    # Deduplicate rounded points
    uniq = list({(round(x, 4), round(y, 4)) for x, y in points if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0})
    if not uniq:
        return None, []
    if len(uniq) == 1:
        return uniq[0], []

    # Pick medoid with most neighbors within cluster_r
    best_pt = uniq[0]
    best_neighbors: list[tuple[float, float]] = [uniq[0]]
    for p in uniq:
        nbrs = [q for q in uniq if dist(p, q) <= cluster_r]
        if len(nbrs) > len(best_neighbors):
            best_pt = p
            best_neighbors = nbrs

    cx = round(sum(p[0] for p in best_neighbors) / len(best_neighbors), 4)
    cy = round(sum(p[1] for p in best_neighbors) / len(best_neighbors), 4)

    # Pick up to 3 well-separated hotspots within the primary cluster (starting with densest centroid)
    spots: list[tuple[float, float]] = [(cx, cy)]
    remaining = sorted(best_neighbors, key=lambda p: (dist(p, (cx, cy)), p[0], p[1]))
    for p in remaining:
        if len(spots) >= 3:
            break
        if all(dist(p, s) >= 0.03 for s in spots):
            spots.append(p)
    return (cx, cy), (spots if len(spots) > 1 else [])


def decode_classes(mask: int | None) -> list[str] | None:
    if not mask or mask == 0 or (mask & ALL_CLASSES_MASK) == ALL_CLASSES_MASK:
        return None
    out = [name for bit, name in CLASS_BIT_TO_NAME.items() if mask & bit]
    return out if out and len(out) < len(CLASS_BIT_TO_NAME) else None


def decode_races(mask: int | None, faction: str) -> list[str] | None:
    if not mask or mask == 0:
        return None
    faction_mask = ALLIANCE_MASK if faction == "Alliance" else HORDE_MASK
    if (mask & faction_mask) == faction_mask:
        return None
    names = sorted({name for bit, name in RACE_BIT_TO_NAME.items() if (mask & bit) and (bit & faction_mask)})
    return names or None


def race_matches(mask: int | None, faction: str, race: str | None) -> bool:
    if not mask or mask == 0 or not race:
        return True
    faction_mask = ALLIANCE_MASK if faction == "Alliance" else HORDE_MASK
    race_bits = [bit for bit, name in RACE_BIT_TO_NAME.items() if name == race and (bit & faction_mask)]
    return any(mask & bit for bit in race_bits)


def class_matches(mask: int | None, player_class: str | None) -> bool:
    if not mask or mask == 0 or not player_class:
        return True
    class_bits = [bit for bit, name in CLASS_BIT_TO_NAME.items() if name.lower() == player_class.lower()]
    return any(mask & bit for bit in class_bits)


_KILL_VERB_RE = re.compile(
    r"\b(?:kill|slay|defeat|destroy|subdue|beat|duel|fight|spar|defend|ambush)\b",
    re.IGNORECASE,
)
_TALK_ALLOW_RE = re.compile(
    r"\b(?:speak|talk|listen|hear|report|meet|learn|answer|wait|watch|claim)\b",
    re.IGNORECASE,
)
_NON_TALK_ACTION_RE = re.compile(
    r"\b(?:kill|slay|defeat|destroy|subdue|beat|duel|fight|spar|defend|ambush|"
    r"confront|face|punish|free|rescue|escape|save|accompany|lead|escort|"
    r"heal|resurrect|capture|convince|scare|wake|tame|recruit|inspect|place|"
    r"eavesdrop|fulfill)\b|\bgo\s+with\b",
    re.IGNORECASE,
)


def is_pure_talk_objective(
    obj_type: str,
    friendly_npc: bool,
    target_npcs: set[int],
    obj_text_json: str | None,
) -> bool:
    """True when an objective is strictly a non-combat conversation with a friendly NPC.

    Deliberately conservative: requires explicit conversation wording and rejects any
    combat, brawl, escort, rescue, or spell-cast action verbs so town fights (e.g.
    Tapoke "Slim" Jahn in Menethil Harbor, Dashel Stonefist / Bartleby / The Attack!
    in Stormwind, Calvin Montague in Deathknell) remain full combat camps.
    """
    if obj_type not in ("creature", "killcredit") or not friendly_npc:
        return False
    if not target_npcs or len(target_npcs) > 3:
        return False
    if not obj_text_json:
        return False
    if _NON_TALK_ACTION_RE.search(obj_text_json):
        return False
    return bool(_TALK_ALLOW_RE.search(obj_text_json))


def is_friendly_vendor(friendly: str | None, faction: str) -> bool:
    if not friendly:
        return False
    code = "A" if faction == "Alliance" else "H"
    return code in friendly


def is_non_hostile_npc(
    friendly: str | None,
    npc_flags: int | None,
    faction: str,
    npc_name: str | None = None,
    obj_text_json: str | None = None,
) -> bool:
    """True if this NPC is friendly to `faction` and should be talked to rather than killed."""
    if not friendly:
        return False
    code = "A" if faction == "Alliance" else "H"
    is_own_faction_only = friendly == code
    is_neutral_service = friendly == "AH" and bool(npc_flags)
    is_explicit_speak = False
    if friendly == "AH" and npc_name and obj_text_json:
        is_explicit_speak = bool(
            re.search(
                rf"\b(?:speak|talk)\s+(?:with|to)\s+{re.escape(npc_name)}\b",
                obj_text_json,
                re.IGNORECASE,
            )
        )
    if not (is_own_faction_only or is_neutral_service or is_explicit_speak):
        return False
    if obj_text_json and _KILL_VERB_RE.search(obj_text_json):
        return False
    return True


def infer_item_count(item_name: str | None, obj_text_json: str | None) -> int:
    if not item_name or not obj_text_json:
        return 1
    try:
        texts = json.loads(obj_text_json)
    except Exception:
        return 1
    joined = " ".join(t for t in texts if isinstance(t, str)) if isinstance(texts, list) else str(texts)
    base = re.escape(item_name.rstrip("s"))
    m = re.search(rf"\b(\d{{1,2}})\s+{base}", joined, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 40:
            return val
    return 1


def load_zone_quests(
    conn: sqlite3.Connection,
    map_id: int,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    allow_ah: bool = False,
    player_class: str | None = None,
) -> dict[int, QuestInfo]:
    cur = conn.cursor()

    # Load NPC and object names + spawns on this map
    npc_names: dict[int, str | None] = {}
    npc_friendly: dict[int, str | None] = {}
    npc_flags_map: dict[int, int] = {}
    for nid, nname, friendly, nflags in cur.execute("SELECT id, name, friendly_to_faction, COALESCE(npc_flags, 0) FROM npcs"):
        npc_names[nid] = nname
        npc_friendly[nid] = friendly
        npc_flags_map[nid] = int(nflags or 0)
    obj_names = dict(cur.execute("SELECT id, name FROM objects").fetchall())
    item_names = dict(cur.execute("SELECT id, name FROM items").fetchall())

    npc_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for nid, x, y in cur.execute("SELECT npc_id, x, y FROM npc_spawns WHERE ui_map_id = ?", (map_id,)):
        npc_spawns[nid].append((x, y))

    obj_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for oid, x, y in cur.execute("SELECT object_id, x, y FROM object_spawns WHERE ui_map_id = ?", (map_id,)):
        obj_spawns[oid].append((x, y))

    item_npc_drops: dict[int, list[int]] = defaultdict(list)
    item_obj_drops: dict[int, list[int]] = defaultdict(list)
    item_drop_rates: dict[tuple[int, int], float] = {}
    for iid, stype, sid, rate in cur.execute("SELECT item_id, source_type, source_id, drop_rate FROM item_drops"):
        if stype == "npc":
            item_npc_drops[iid].append(sid)
            if rate is not None:
                item_drop_rates[(iid, sid)] = float(rate)
        elif stype == "object":
            item_obj_drops[iid].append(sid)

    item_vendors: dict[int, list[int]] = defaultdict(list)
    for iid, vid in cur.execute("SELECT item_id, npc_id FROM item_vendors"):
        item_vendors[iid].append(vid)

    # Check whether quests table has optional columns (backwards-compatible with older fixtures)
    quest_cols = {row[1] for row in cur.execute("PRAGMA table_info(quests)")}
    skill_select = (
        "q.required_skill_id, q.required_skill_value, q.required_specialization"
        if "required_skill_id" in quest_cols
        else "NULL, NULL, NULL"
    )
    timing_select = (
        "COALESCE(q.quest_flags, 0), "
        + ("q.limit_time" if "limit_time" in quest_cols else "NULL")
        if "quest_flags" in quest_cols
        else "0, NULL"
    )

    # Pull candidate quests on this ui_map_id, plus non-dungeon zone quests tagged to
    # another ui_map_id whose starter and finisher both spawn on this map (and aren't
    # already completable on their own ui_map_id).
    rows = cur.execute(
        f"""
        SELECT q.id, q.name, COALESCE(q.required_level, 1), COALESCE(q.quest_level, 1),
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0),
               q.faction, COALESCE(q.xp, 0), COALESCE(q.special_flags, 0),
               q.objectives_text_json, q.trigger_end_json, q.breadcrumb_for_quest_id,
               q.ui_map_id, {skill_select}, {timing_select}
        FROM quests q
        LEFT JOIN dungeon_area_aliases da ON da.alias_area_id = q.zone_or_sort
        WHERE (
            q.ui_map_id = ?
            OR (
                q.ui_map_id IS NOT NULL
                AND da.dungeon_area_id IS NULL
                AND EXISTS (
                    SELECT 1 FROM quest_starters qs
                    LEFT JOIN npc_spawns ns ON qs.starter_type = 'npc' AND ns.npc_id = qs.entity_id AND ns.ui_map_id = ?
                    LEFT JOIN object_spawns os ON qs.starter_type = 'object' AND os.object_id = qs.entity_id AND os.ui_map_id = ?
                    WHERE qs.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
                )
                AND EXISTS (
                    SELECT 1 FROM quest_finishers qf
                    LEFT JOIN npc_spawns ns ON qf.finisher_type = 'npc' AND ns.npc_id = qf.entity_id AND ns.ui_map_id = ?
                    LEFT JOIN object_spawns os ON qf.finisher_type = 'object' AND os.object_id = qf.entity_id AND os.ui_map_id = ?
                    WHERE qf.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
                )
                AND NOT (
                    EXISTS (
                        SELECT 1 FROM quest_starters qs
                        LEFT JOIN npc_spawns ns ON qs.starter_type = 'npc' AND ns.npc_id = qs.entity_id AND ns.ui_map_id = q.ui_map_id
                        LEFT JOIN object_spawns os ON qs.starter_type = 'object' AND os.object_id = qs.entity_id AND os.ui_map_id = q.ui_map_id
                        WHERE qs.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
                    )
                    AND EXISTS (
                        SELECT 1 FROM quest_finishers qf
                        LEFT JOIN npc_spawns ns ON qf.finisher_type = 'npc' AND ns.npc_id = qf.entity_id AND ns.ui_map_id = q.ui_map_id
                        LEFT JOIN object_spawns os ON qf.finisher_type = 'object' AND os.object_id = qf.entity_id AND os.ui_map_id = q.ui_map_id
                        WHERE qf.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
                    )
                )
            )
        )
          AND q.faction IN (?, 'Both')
          AND COALESCE(q.required_level, 1) <= ?
          AND COALESCE(q.quest_level, 1) >= ?
          AND COALESCE(q.quest_level, 1) <= ?
          AND (COALESCE(q.special_flags, 0) & 1) = 0
        """,
        (map_id, map_id, map_id, map_id, map_id, faction, max_level, min_level, max_level + 2),
    ).fetchall()

    # Keep quests with XP > 0, plus any 0-XP breadcrumb/chain quest that unlocks an XP quest
    raw_by_id: dict[int, tuple] = {}
    for r in rows:
        qid, _, _, _, req_races, req_classes = r[0], r[1], r[2], r[3], r[4], r[5]
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue
        raw_by_id[qid] = r

    # Preload prereqs for candidate set
    prereq_single: dict[int, list[int]] = defaultdict(list)
    prereq_group: dict[int, list[int]] = defaultdict(list)
    exclusive_to: dict[int, list[int]] = defaultdict(list)
    referenced_as_prereq: set[int] = set()
    for qid, ptype, tid in cur.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
        if qid in raw_by_id:
            if ptype == "single":
                prereq_single[qid].append(tid)
                referenced_as_prereq.add(tid)
            elif ptype == "group":
                prereq_group[qid].append(tid)
                referenced_as_prereq.add(tid)
            elif ptype == "exclusive":
                exclusive_to[qid].append(tid)

    # Filter out 0-XP vanity/holiday quests unless they are prereqs
    kept_ids = {qid for qid, r in raw_by_id.items() if r[7] > 0 or qid in referenced_as_prereq}

    starters: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, stype, eid in cur.execute("SELECT quest_id, starter_type, entity_id FROM quest_starters"):
        if qid in kept_ids:
            starters[qid].append((stype, eid))

    finishers: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, ftype, eid in cur.execute("SELECT quest_id, finisher_type, entity_id FROM quest_finishers"):
        if qid in kept_ids:
            finishers[qid].append((ftype, eid))

    raw_objs: dict[int, list[tuple]] = defaultdict(list)
    for row in cur.execute(
        "SELECT quest_id, obj_order, obj_type, entity_id, text, extra_json FROM quest_objectives ORDER BY quest_id, obj_order"
    ):
        if row[0] in kept_ids:
            raw_objs[row[0]].append(row)

    quests: dict[int, QuestInfo] = {}
    for qid in kept_ids:
        (
            _, name, req_lvl, q_lvl, req_races, req_classes, q_faction, xp, _,
            obj_text_json, trig_json, breadcrumb_for, q_ui_map_id,
            req_skill_id, req_skill_val, req_spec,
            q_flags, db_limit_time,
        ) = raw_by_id[qid]
        time_limit_sec, stay_alive = resolve_quest_timing(
            qid, q_flags, obj_text_json, db_limit_time=db_limit_time
        )
        qi = QuestInfo(
            id=qid,
            name=name or f"Quest {qid}",
            required_level=req_lvl,
            quest_level=q_lvl,
            required_races=req_races,
            required_classes=req_classes,
            faction=q_faction,
            xp=xp,
            required_skill_id=req_skill_id,
            required_skill_value=req_skill_val,
            required_specialization=req_spec,
            prereq_single=[p for p in prereq_single[qid] if p in kept_ids],
            prereq_group=[p for p in prereq_group[qid] if p in kept_ids],
            exclusive_to=[p for p in exclusive_to[qid] if p in kept_ids],
            breadcrumb_for=breadcrumb_for,
            quest_flags=q_flags or 0,
            time_limit_sec=time_limit_sec,
            stay_alive=stay_alive,
        )

        # Resolve starter on this map (prefer NPC/object, then item-drop starter)
        for stype, eid in starters[qid]:
            if stype == "npc" and npc_spawns.get(eid):
                c, _ = primary_cluster(npc_spawns[eid])
                qi.starter_type, qi.starter_id, qi.starter_name, qi.starter_pos = stype, eid, npc_names.get(eid), c
                qi.starter_map_id = map_id
                break
            if stype == "object" and obj_spawns.get(eid):
                c, _ = primary_cluster(obj_spawns[eid])
                qi.starter_type, qi.starter_id, qi.starter_name, qi.starter_pos = stype, eid, obj_names.get(eid), c
                qi.starter_map_id = map_id
                break
            if stype == "item":
                pts: list[tuple[float, float]] = []
                tnpcs: set[int] = set()
                tobjs: set[int] = set()
                rates: list[float] = []
                for nid in item_npc_drops.get(eid, []):
                    if npc_spawns.get(nid):
                        tnpcs.add(nid)
                        pts.extend(npc_spawns[nid])
                        if (eid, nid) in item_drop_rates:
                            rates.append(item_drop_rates[(eid, nid)])
                for oid in item_obj_drops.get(eid, []):
                    if obj_spawns.get(oid):
                        tobjs.add(oid)
                        pts.extend(obj_spawns[oid])
                c, spots = primary_cluster(pts)
                if c:
                    qi.starter_type = "item"
                    qi.starter_id = eid
                    qi.starter_name = item_names.get(eid) or qi.name
                    qi.starter_pos = c
                    qi.starter_map_id = map_id
                    qi.starter_npcs = tnpcs
                    qi.starter_spawns = pts
                    qi.starter_spots = spots
                    qi.starter_drop_rate = max(rates) if rates else None
                    qi.starter_arrow_label = make_item_accept_effort_label(
                        qi.starter_name,
                        [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                        [obj_names.get(oid, "") for oid in sorted(tobjs)],
                    )
                    break

        # Resolve finisher on this map
        for ftype, eid in finishers[qid]:
            if ftype == "npc" and npc_spawns.get(eid):
                c, _ = primary_cluster(npc_spawns[eid])
                qi.finisher_type, qi.finisher_id, qi.finisher_name, qi.finisher_pos = ftype, eid, npc_names.get(eid), c
                qi.finisher_map_id = map_id
                break
            if ftype == "object" and obj_spawns.get(eid):
                c, _ = primary_cluster(obj_spawns[eid])
                qi.finisher_type, qi.finisher_id, qi.finisher_name, qi.finisher_pos = ftype, eid, obj_names.get(eid), c
                qi.finisher_map_id = map_id
                break

        # Skip quests whose starter and finisher aren't on this map (cross-zone hand-ins handled later)
        if not qi.starter_pos or not qi.finisher_pos:
            continue

        # Resolve objectives
        for _, obj_order, otype, eid, otext, extra_json in raw_objs[qid]:
            pts: list[tuple[float, float]] = []
            tnpcs: set[int] = set()
            tobjs: set[int] = set()
            label = otext or ""
            friendly_npc = False

            if otype == "creature":
                tnpcs.add(eid)
                pts.extend(npc_spawns.get(eid, []))
                friendly_npc = is_non_hostile_npc(
                    npc_friendly.get(eid), npc_flags_map.get(eid), faction, npc_names.get(eid), obj_text_json
                )
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, f'NPC {eid}')}"
            elif otype == "object":
                tobjs.add(eid)
                pts.extend(obj_spawns.get(eid, []))
                if not label:
                    label = f"Interact with {obj_names.get(eid, f'Object {eid}')}"
            elif otype == "item":
                friendly_vendor_ids = {
                    vid for vid in item_vendors.get(eid, [])
                    if is_friendly_vendor(npc_friendly.get(vid), faction)
                }
                drop_nids_on_map = [
                    nid for nid in item_npc_drops.get(eid, [])
                    if nid not in friendly_vendor_ids and npc_spawns.get(nid)
                ]
                hostile_drop_nids = [
                    nid for nid in drop_nids_on_map
                    if not is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                ]
                chosen_drop_nids = hostile_drop_nids if hostile_drop_nids else drop_nids_on_map
                for nid in chosen_drop_nids:
                    tnpcs.add(nid)
                    pts.extend(npc_spawns[nid])
                for oid in item_obj_drops.get(eid, []):
                    if obj_spawns.get(oid):
                        tobjs.add(oid)
                        pts.extend(obj_spawns[oid])
                if tnpcs and not tobjs and not hostile_drop_nids:
                    friendly_npc = True
                iname = item_names.get(eid, f"Item {eid}")
                if not label:
                    label = f"Collect {iname}"
                # Zero drops on this map -> check friendly vendors on this map, else crafted/AH
                if not pts:
                    best_vendor = None
                    for vid in item_vendors.get(eid, []):
                        if npc_spawns.get(vid) and is_friendly_vendor(npc_friendly.get(vid), faction):
                            vc, _ = primary_cluster(npc_spawns[vid])
                            if vc:
                                d_to_fin = dist(vc, qi.finisher_pos) if qi.finisher_pos else 0.0
                                if best_vendor is None or d_to_fin < best_vendor[0]:
                                    best_vendor = (d_to_fin, vid, npc_names.get(vid) or f"Vendor {vid}", vc)
                    cnt = infer_item_count(iname, obj_text_json)
                    if best_vendor:
                        _, vid, vname, vc = best_vendor
                        qi.vendor_items.append({
                            "itemId": eid,
                            "itemName": iname,
                            "count": cnt,
                            "vendorNpcId": vid,
                            "vendorName": vname,
                            "pos": vc,
                            "mapId": map_id,
                        })
                        continue
                    elif not item_npc_drops.get(eid) and not item_obj_drops.get(eid):
                        qi.ah_items.append({
                            "itemId": eid,
                            "itemName": iname,
                            "count": cnt,
                        })
                        continue
            elif otype == "killcredit" and extra_json:
                for nid in json.loads(extra_json):
                    if isinstance(nid, int) and npc_spawns.get(nid):
                        tnpcs.add(nid)
                        pts.extend(npc_spawns[nid])
                if tnpcs and all(
                    is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                    for nid in tnpcs
                ):
                    friendly_npc = True
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, qi.name)}"
            else:
                continue

            centroid, spots = primary_cluster(pts)
            eff_item_name = item_names.get(eid) if otype == "item" else None
            arrow_lbl = make_objective_effort_label(
                otype,
                label,
                [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                [obj_names.get(oid, "") for oid in sorted(tobjs)],
                item_name=eff_item_name,
                friendly_npc=friendly_npc,
            )
            oi = ObjectiveInfo(
                quest_id=qid,
                obj_order=obj_order,
                obj_type=otype,
                entity_id=eid,
                label=label,
                arrow_label=arrow_lbl,
                map_id=map_id,
                target_npcs=tnpcs,
                target_objects=tobjs,
                spawns=pts,
                centroid=centroid,
                spots=spots,
                is_pure_talk=is_pure_talk_objective(otype, friendly_npc, tnpcs, obj_text_json),
            )
            qi.objectives.append(oi)
            qi.target_npcs.update(tnpcs)
            qi.target_objects.update(tobjs)
            qi.camp_spawns.extend(pts)

        # Exploration / triggerEnd quests (e.g. The Fargodeep Mine)
        if not qi.objectives and trig_json:
            trig = json.loads(trig_json)
            trig_text = trig[0] if isinstance(trig, list) and trig and isinstance(trig[0], str) else f"Explore for [{qi.name}]"
            trig_pts: list[tuple[float, float]] = []
            if isinstance(trig, list) and len(trig) >= 2 and isinstance(trig[1], dict):
                for pts_list in trig[1].values():
                    if isinstance(pts_list, list):
                        for pt in pts_list:
                            if isinstance(pt, list) and len(pt) >= 2:
                                trig_pts.append((round(float(pt[0]) / 100.0, 4), round(float(pt[1]) / 100.0, 4)))
            c, spots = primary_cluster(trig_pts)
            if c:
                qi.objectives.append(ObjectiveInfo(
                    quest_id=qid, obj_order=1, obj_type="trigger", entity_id=0,
                    label=trig_text, map_id=map_id, spawns=trig_pts, centroid=c, spots=spots,
                ))
                qi.camp_spawns.extend(trig_pts)

        # Skip crafted/AH-only quests unless --allow-ah is enabled
        if qi.ah_items and not allow_ah:
            continue

        # For cross-zone-tagged quests, require every objective to resolve on this map
        if q_ui_map_id != map_id:
            if any(o.centroid is None for o in qi.objectives):
                continue
            if raw_objs[qid] and not qi.objectives and not qi.vendor_items and not qi.ah_items:
                continue

        if qi.camp_spawns:
            qi.camp_centroid, qi.camp_spots = primary_cluster(qi.camp_spawns)
        elif qi.objectives:
            # Has objectives that didn't resolve to spawns on this map, vendor, or AH -> uncompletable here
            continue
        elif not qi.vendor_items:
            # Pure delivery/talk quest, or AH-only quest (covered by shopping list when allow_ah=True)
            qi.is_auto_complete = True

        quests[qid] = qi

    # Partition prerequisites into in-zone DAG edges vs. external (out-of-zone) guards
    for qi in quests.values():
        in_single = [p for p in prereq_single[qi.id] if p in quests]
        ext_single = [p for p in prereq_single[qi.id] if p not in quests]
        in_group = [p for p in prereq_group[qi.id] if p in quests]
        ext_group = [p for p in prereq_group[qi.id] if p not in quests]
        qi.prereq_single = in_single
        qi.prereq_group = in_group
        qi.external_prereq_single = ext_single if not in_single else []
        qi.external_prereq_group = ext_group
        qi.exclusive_to = [p for p in qi.exclusive_to if p in quests]

    _recompute_chain_metrics(quests)
    load_parent_quest_helpers(
        conn, quests, [map_id], faction, race, player_class, allow_ah=allow_ah
    )
    return quests


def load_parent_quest_helpers(
    conn: sqlite3.Connection,
    quests: dict[int, QuestInfo],
    map_ids: list[int],
    faction: str,
    race: str | None,
    player_class: str | None = None,
    *,
    allow_ah: bool = False,
) -> None:
    """Attach repeatable / 0-XP child helper subquests (`quests.parent_quest`) to loaded parent quests.

    Handles Classic/Forever mechanics where a quest requires an instant-turnin helper subquest
    (e.g. Distracting Jarven q=308 -> buy Thunder Ale for Bitter Rivals q=310; The Dormant Shade
    q=410 -> loot Candle of Beckoning for Proving Allegiance q=409; Digging Through the Dirt
    q=254 -> click Eliza's Grave Dirt for Bride of the Embalmer q=253).
    """
    if not quests or not map_ids:
        return
    cur = conn.cursor()
    quest_cols = {row[1] for row in cur.execute("PRAGMA table_info(quests)")}
    if "parent_quest" not in quest_cols:
        return

    parent_ids = sorted(quests.keys())
    ph_parents = ",".join("?" for _ in parent_ids)
    has_src_item = "source_item_id" in quest_cols
    parent_src_item: dict[int, int] = {}
    if has_src_item:
        for pid, src_iid in cur.execute(
            f"SELECT id, source_item_id FROM quests WHERE id IN ({ph_parents}) AND source_item_id IS NOT NULL",
            parent_ids,
        ):
            parent_src_item[int(pid)] = int(src_iid)

    rows = cur.execute(
        f"""
        SELECT q.id, q.name, q.parent_quest,
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0),
               q.faction, COALESCE(q.xp, 0), COALESCE(q.special_flags, 0),
               q.objectives_text_json
        FROM quests q
        WHERE q.parent_quest IN ({ph_parents})
          AND q.faction IN (?, 'Both')
          AND ((COALESCE(q.special_flags, 0) & 1) != 0 OR COALESCE(q.xp, 0) = 0)
        """,
        (*parent_ids, faction),
    ).fetchall()
    if not rows:
        return

    cand_rows: dict[int, tuple] = {}
    for r in rows:
        hqid = int(r[0])
        if hqid in quests:
            continue
        req_races, req_classes = int(r[3] or 0), int(r[4] or 0)
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue
        cand_rows[hqid] = r
    if not cand_rows:
        return

    cand_ids = sorted(cand_rows.keys())
    ph_cands = ",".join("?" for _ in cand_ids)
    ph_maps = ",".join("?" for _ in map_ids)

    h_starters: dict[int, set[tuple[str, int]]] = defaultdict(set)
    for hqid, stype, eid in cur.execute(
        f"SELECT quest_id, starter_type, entity_id FROM quest_starters WHERE quest_id IN ({ph_cands})",
        cand_ids,
    ):
        if stype in ("npc", "object"):
            h_starters[int(hqid)].add((str(stype), int(eid)))

    h_finishers: dict[int, set[tuple[str, int]]] = defaultdict(set)
    for hqid, ftype, eid in cur.execute(
        f"SELECT quest_id, finisher_type, entity_id FROM quest_finishers WHERE quest_id IN ({ph_cands})",
        cand_ids,
    ):
        if ftype in ("npc", "object"):
            h_finishers[int(hqid)].add((str(ftype), int(eid)))

    h_objs: dict[int, list[tuple[int, str, int, str | None]]] = defaultdict(list)
    for hqid, oord, otype, eid, otext in cur.execute(
        f"SELECT quest_id, obj_order, obj_type, entity_id, text FROM quest_objectives "
        f"WHERE quest_id IN ({ph_cands}) ORDER BY quest_id, obj_order",
        cand_ids,
    ):
        h_objs[int(hqid)].append((int(oord), str(otype), int(eid), otext))

    npc_names: dict[int, str | None] = {}
    npc_friendly: dict[int, str | None] = {}
    npc_flags_map: dict[int, int] = {}
    for nid, nname, friendly, nflags in cur.execute(
        "SELECT id, name, friendly_to_faction, COALESCE(npc_flags, 0) FROM npcs"
    ):
        npc_names[int(nid)] = nname
        npc_friendly[int(nid)] = friendly
        npc_flags_map[int(nid)] = int(nflags or 0)
    obj_names = {int(oid): oname for oid, oname in cur.execute("SELECT id, name FROM objects")}
    item_names = {int(iid): iname for iid, iname in cur.execute("SELECT id, name FROM items")}

    npc_spawns_by_map: dict[int, dict[int, list[tuple[float, float]]]] = {m: defaultdict(list) for m in map_ids}
    for nid, m, x, y in cur.execute(
        f"SELECT npc_id, ui_map_id, x, y FROM npc_spawns WHERE ui_map_id IN ({ph_maps})",
        map_ids,
    ):
        npc_spawns_by_map[int(m)][int(nid)].append((float(x), float(y)))

    obj_spawns_by_map: dict[int, dict[int, list[tuple[float, float]]]] = {m: defaultdict(list) for m in map_ids}
    for oid, m, x, y in cur.execute(
        f"SELECT object_id, ui_map_id, x, y FROM object_spawns WHERE ui_map_id IN ({ph_maps})",
        map_ids,
    ):
        obj_spawns_by_map[int(m)][int(oid)].append((float(x), float(y)))

    item_npc_drops: dict[int, list[int]] = defaultdict(list)
    item_obj_drops: dict[int, list[int]] = defaultdict(list)
    for iid, stype, sid in cur.execute("SELECT item_id, source_type, source_id FROM item_drops"):
        if stype == "npc":
            item_npc_drops[int(iid)].append(int(sid))
        elif stype == "object":
            item_obj_drops[int(iid)].append(int(sid))

    item_vendors: dict[int, list[int]] = defaultdict(list)
    for iid, vid in cur.execute("SELECT item_id, npc_id FROM item_vendors"):
        item_vendors[int(iid)].append(int(vid))

    resolved_by_parent: dict[int, list[HelperQuestInfo]] = defaultdict(list)

    for hqid in cand_ids:
        r = cand_rows[hqid]
        hname = str(r[1])
        pid = int(r[2])
        special_flags = int(r[7] or 0)
        obj_text_json = r[8]
        parent_qi = quests.get(pid)
        if not parent_qi:
            continue

        # Only instant-turnin / interaction helpers (starter == finisher)
        shared = sorted(h_starters.get(hqid, set()) & h_finishers.get(hqid, set()))
        if not shared:
            continue

        pref_maps: list[int] = []
        for pm in (parent_qi.finisher_map_id, parent_qi.starter_map_id, *map_ids):
            if pm is not None and pm in npc_spawns_by_map and pm not in pref_maps:
                pref_maps.append(pm)

        fin_choice: tuple[str, int, str | None, tuple[float, float], int] | None = None
        for m in pref_maps:
            for etype, eid in shared:
                pts = (
                    npc_spawns_by_map[m].get(eid, [])
                    if etype == "npc"
                    else obj_spawns_by_map[m].get(eid, [])
                )
                if pts:
                    c, _ = primary_cluster(pts)
                    if c:
                        ename = npc_names.get(eid) if etype == "npc" else obj_names.get(eid)
                        fin_choice = (etype, eid, ename, c, m)
                        break
            if fin_choice:
                break
        if not fin_choice:
            continue

        ftype, fid, fname, fpos, fmap = fin_choice
        parent_stage = "turnin" if parent_qi.is_auto_complete else "complete"
        h_info = HelperQuestInfo(
            id=hqid,
            name=hname,
            parent_quest_id=pid,
            parent_stage=parent_stage,
            finisher_type=ftype,
            finisher_id=fid,
            finisher_name=fname,
            finisher_pos=fpos,
            finisher_map_id=fmap,
            repeatable=bool(special_flags & 1),
        )

        # Resolve item objectives on the helper quest
        unresolved = False
        src_iid = parent_src_item.get(pid)
        item_map_order = [fmap] + [m for m in pref_maps if m != fmap]
        for _, otype, eid, otext in h_objs.get(hqid, ()):
            if otype != "item":
                # Skip holiday emote/creature helpers (not item-based triggers)
                unresolved = True
                break
            if src_iid is not None and eid == src_iid:
                # Item already provided on accept of the parent quest
                continue

            iname = item_names.get(eid) or f"Item {eid}"
            cnt = infer_item_count(iname, obj_text_json)
            friendly_vendor_ids = {
                vid for vid in item_vendors.get(eid, [])
                if is_friendly_vendor(npc_friendly.get(vid), faction)
            }

            # Check non-vendor drops on allowed maps
            drop_pts: list[tuple[float, float]] = []
            drop_map: int | None = None
            tnpcs: set[int] = set()
            tobjs: set[int] = set()
            for m in item_map_order:
                ns = npc_spawns_by_map[m]
                os_map = obj_spawns_by_map[m]
                drop_nids = [
                    nid for nid in item_npc_drops.get(eid, [])
                    if nid not in friendly_vendor_ids and ns.get(nid)
                ]
                hostile_nids = [
                    nid for nid in drop_nids
                    if not is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                ]
                chosen_nids = hostile_nids if hostile_nids else drop_nids
                m_pts: list[tuple[float, float]] = []
                m_npcs: set[int] = set()
                m_objs: set[int] = set()
                for nid in chosen_nids:
                    m_npcs.add(nid)
                    m_pts.extend(ns[nid])
                for oid in item_obj_drops.get(eid, []):
                    if os_map.get(oid):
                        m_objs.add(oid)
                        m_pts.extend(os_map[oid])
                if m_pts:
                    drop_pts = m_pts
                    drop_map = m
                    tnpcs = m_npcs
                    tobjs = m_objs
                    break

            if not drop_pts:
                # Zero drops on allowed maps -> check friendly vendors on allowed maps, else AH
                best_vendor: tuple[float, int, int, str, tuple[float, float]] | None = None
                for m in item_map_order:
                    ns = npc_spawns_by_map[m]
                    for vid in item_vendors.get(eid, []):
                        if ns.get(vid) and is_friendly_vendor(npc_friendly.get(vid), faction):
                            vc, _ = primary_cluster(ns[vid])
                            if vc:
                                d_to_fin = dist(vc, fpos) if m == fmap else 10.0 + dist(vc, fpos)
                                if best_vendor is None or d_to_fin < best_vendor[0]:
                                    best_vendor = (d_to_fin, m, vid, npc_names.get(vid) or f"Vendor {vid}", vc)
                if best_vendor:
                    _, vm, vid, vname, vc = best_vendor
                    h_info.vendor_items.append({
                        "itemId": eid,
                        "itemName": iname,
                        "count": cnt,
                        "vendorNpcId": vid,
                        "vendorName": vname,
                        "pos": vc,
                        "mapId": vm,
                        "helperQuestId": hqid,
                        "parentQuestId": pid,
                        "parentStage": parent_stage,
                    })
                    continue
                elif not item_npc_drops.get(eid) and not item_obj_drops.get(eid):
                    if not allow_ah:
                        unresolved = True
                        break
                    h_info.ah_items.append({
                        "itemId": eid,
                        "itemName": iname,
                        "count": cnt,
                        "helperQuestId": hqid,
                        "parentQuestId": pid,
                        "parentStage": parent_stage,
                    })
                    continue
                else:
                    unresolved = True
                    break

            centroid, spots = primary_cluster(drop_pts)
            if not centroid or drop_map is None:
                unresolved = True
                break
            is_obj_only = bool(tobjs) and not tnpcs
            single_oid = next(iter(tobjs)) if is_obj_only and len(tobjs) == 1 else None
            single_oname = obj_names.get(single_oid) if single_oid is not None else None
            if single_oname:
                li_label = f"Loot {cnt}x [{iname}] from {single_oname}"
                li_arrow = f"Loot {single_oname}"
            else:
                li_label = otext or f"Collect {cnt}x [{iname}]"
                li_arrow = make_objective_effort_label(
                    "item",
                    li_label,
                    [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                    [obj_names.get(oid, "") for oid in sorted(tobjs)],
                    item_name=iname,
                )
            h_info.loot_items.append({
                "itemId": eid,
                "itemName": iname,
                "count": cnt,
                "helperQuestId": hqid,
                "parentQuestId": pid,
                "parentStage": parent_stage,
                "pos": centroid,
                "spots": spots,
                "mapId": drop_map,
                "objectId": single_oid,
                "npcIds": sorted(tnpcs)[:6] if tnpcs else None,
                "targetNpcs": set(tnpcs),
                "targetObjects": set(tobjs),
                "spawns": drop_pts,
                "label": li_label,
                "arrowLabel": li_arrow,
                "isObjectOnly": is_obj_only,
            })

        if unresolved:
            continue
        resolved_by_parent[pid].append(h_info)

    # Filter decoy/redundant empty-objective helpers when a parent already has item-bearing helper(s)
    # (e.g. drops Guarded Thunderbrew Barrel q=403 alongside Distracting Jarven q=308 on q=310,
    # and drops Candles of Beckoning q=431 alongside The Dormant Shade q=410 on q=409).
    for pid, helpers in resolved_by_parent.items():
        has_item_helper = any(h.vendor_items or h.loot_items or h.ah_items for h in helpers)
        kept = (
            [h for h in helpers if h.vendor_items or h.loot_items or h.ah_items]
            if has_item_helper
            else helpers
        )
        quests[pid].helper_quests = sorted(kept, key=lambda h: h.id)


def _recompute_chain_metrics(quests: dict[int, QuestInfo]) -> None:
    """Precompute discounted downstream chain XP, totals, and max level across `quests`."""
    unlocks: dict[int, list[int]] = defaultdict(list)
    for qi in quests.values():
        for p in set(qi.prereq_single + qi.prereq_group):
            if p in quests:
                unlocks[p].append(qi.id)

    def calc_chain_xp(qid: int, seen: set[int]) -> float:
        q = quests[qid]
        total = float(max(q.xp, 100))
        for nxt in unlocks.get(qid, ()):
            if nxt not in seen:
                seen.add(nxt)
                total += 0.65 * calc_chain_xp(nxt, seen)
        return total

    def calc_chain_totals(qid: int, seen: set[int]) -> tuple[int, int]:
        q = quests[qid]
        total_xp = max(q.xp, 0)
        count = 1
        for nxt in unlocks.get(qid, ()):
            if nxt not in seen:
                seen.add(nxt)
                sub_xp, sub_cnt = calc_chain_totals(nxt, seen)
                total_xp += sub_xp
                count += sub_cnt
        return total_xp, count

    def calc_chain_max_level(qid: int, seen: set[int]) -> int:
        q = quests[qid]
        best = q.quest_level
        for nxt in unlocks.get(qid, ()):
            if nxt not in seen:
                seen.add(nxt)
                best = max(best, calc_chain_max_level(nxt, seen))
        return best

    for qid, qi in quests.items():
        qi.chain_xp = calc_chain_xp(qid, {qid})
        qi.chain_total_xp, qi.chain_len = calc_chain_totals(qid, {qid})
        qi.chain_max_level = calc_chain_max_level(qid, {qid})


def load_cross_map_quests(
    conn: sqlite3.Connection,
    map_ids: list[int],
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    existing_qids: set[int],
    allow_ah: bool = False,
    player_class: str | None = None,
) -> dict[int, QuestInfo]:
    """Load cross-zone quests whose starter and finisher lie on different maps within `map_ids`.

    Enables multi-zone SOP compilation to route multi-hop cross-zone chains (e.g. The Legend
    of Stalvan across Duskwood, Westfall, Elwynn Forest, and Stormwind City) end-to-end with
    per-event map_id coordinates.
    """
    map_set = set(map_ids)
    if len(map_set) < 2:
        return {}

    cur = conn.cursor()
    npc_names: dict[int, str | None] = {}
    npc_friendly: dict[int, str | None] = {}
    npc_flags_map: dict[int, int] = {}
    for nid, nname, friendly, nflags in cur.execute("SELECT id, name, friendly_to_faction, COALESCE(npc_flags, 0) FROM npcs"):
        npc_names[nid] = nname
        npc_friendly[nid] = friendly
        npc_flags_map[nid] = int(nflags or 0)
    obj_names = dict(cur.execute("SELECT id, name FROM objects").fetchall())
    item_names = dict(cur.execute("SELECT id, name FROM items").fetchall())

    placeholders = ",".join("?" for _ in map_ids)
    npc_spawns_by_map: dict[int, dict[int, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for nid, mid, x, y in cur.execute(
        f"SELECT npc_id, ui_map_id, x, y FROM npc_spawns WHERE ui_map_id IN ({placeholders})",
        tuple(map_ids),
    ):
        npc_spawns_by_map[mid][nid].append((x, y))

    obj_spawns_by_map: dict[int, dict[int, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for oid, mid, x, y in cur.execute(
        f"SELECT object_id, ui_map_id, x, y FROM object_spawns WHERE ui_map_id IN ({placeholders})",
        tuple(map_ids),
    ):
        obj_spawns_by_map[mid][oid].append((x, y))

    item_npc_drops: dict[int, list[int]] = defaultdict(list)
    item_obj_drops: dict[int, list[int]] = defaultdict(list)
    item_drop_rates: dict[tuple[int, int], float] = {}
    for iid, stype, sid, rate in cur.execute("SELECT item_id, source_type, source_id, drop_rate FROM item_drops"):
        if stype == "npc":
            item_npc_drops[iid].append(sid)
            if rate is not None:
                item_drop_rates[(iid, sid)] = float(rate)
        elif stype == "object":
            item_obj_drops[iid].append(sid)

    item_vendors: dict[int, list[int]] = defaultdict(list)
    for iid, vid in cur.execute("SELECT item_id, npc_id FROM item_vendors"):
        item_vendors[iid].append(vid)

    quest_cols = {row[1] for row in cur.execute("PRAGMA table_info(quests)")}
    skill_select = (
        "q.required_skill_id, q.required_skill_value, q.required_specialization"
        if "required_skill_id" in quest_cols
        else "NULL, NULL, NULL"
    )
    timing_select = (
        "COALESCE(q.quest_flags, 0), "
        + ("q.limit_time" if "limit_time" in quest_cols else "NULL")
        if "quest_flags" in quest_cols
        else "0, NULL"
    )

    rows = cur.execute(
        f"""
        SELECT q.id, q.name, COALESCE(q.required_level, 1), COALESCE(q.quest_level, 1),
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0),
               q.faction, COALESCE(q.xp, 0), COALESCE(q.special_flags, 0),
               q.objectives_text_json, q.trigger_end_json, q.breadcrumb_for_quest_id,
               q.ui_map_id, {skill_select}, {timing_select}
        FROM quests q
        LEFT JOIN dungeon_area_aliases da ON da.alias_area_id = q.zone_or_sort
        WHERE q.ui_map_id IN ({placeholders})
          AND da.dungeon_area_id IS NULL
          AND q.faction IN (?, 'Both')
          AND COALESCE(q.required_level, 1) <= ?
          AND COALESCE(q.quest_level, 1) >= ?
          AND COALESCE(q.quest_level, 1) <= ?
          AND (COALESCE(q.special_flags, 0) & 1) = 0
        """,
        (*map_ids, faction, max_level, min_level, max_level + 2),
    ).fetchall()

    raw_by_id: dict[int, tuple] = {}
    for r in rows:
        qid, _, _, _, req_races, req_classes = r[0], r[1], r[2], r[3], r[4], r[5]
        if qid in existing_qids:
            continue
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue
        raw_by_id[qid] = r

    if not raw_by_id:
        return {}

    prereq_single: dict[int, list[int]] = defaultdict(list)
    prereq_group: dict[int, list[int]] = defaultdict(list)
    exclusive_to: dict[int, list[int]] = defaultdict(list)
    referenced_as_prereq: set[int] = set()
    all_known = existing_qids | set(raw_by_id.keys())
    for qid, ptype, tid in cur.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
        if qid in all_known and ptype in ("single", "group"):
            referenced_as_prereq.add(tid)
        if qid in raw_by_id:
            if ptype == "single":
                prereq_single[qid].append(tid)
            elif ptype == "group":
                prereq_group[qid].append(tid)
            elif ptype == "exclusive":
                exclusive_to[qid].append(tid)

    kept_ids = {qid for qid, r in raw_by_id.items() if r[7] > 0 or qid in referenced_as_prereq}
    if not kept_ids:
        return {}

    starters: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, stype, eid in cur.execute("SELECT quest_id, starter_type, entity_id FROM quest_starters"):
        if qid in kept_ids:
            starters[qid].append((stype, eid))

    finishers: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, ftype, eid in cur.execute("SELECT quest_id, finisher_type, entity_id FROM quest_finishers"):
        if qid in kept_ids:
            finishers[qid].append((ftype, eid))

    raw_objs: dict[int, list[tuple]] = defaultdict(list)
    for row in cur.execute(
        "SELECT quest_id, obj_order, obj_type, entity_id, text, extra_json FROM quest_objectives ORDER BY quest_id, obj_order"
    ):
        if row[0] in kept_ids:
            raw_objs[row[0]].append(row)

    def preferred_maps(primary: int | None, secondary: int | None = None) -> list[int]:
        order: list[int] = []
        for m in (primary, secondary):
            if m in map_set and m not in order:
                order.append(m)
        for m in map_ids:
            if m not in order:
                order.append(m)
        return order

    quests: dict[int, QuestInfo] = {}
    for qid in kept_ids:
        (
            _, name, req_lvl, q_lvl, req_races, req_classes, q_faction, xp, _,
            obj_text_json, trig_json, breadcrumb_for, q_ui_map_id,
            req_skill_id, req_skill_val, req_spec,
            q_flags, db_limit_time,
        ) = raw_by_id[qid]
        time_limit_sec, stay_alive = resolve_quest_timing(
            qid, q_flags, obj_text_json, db_limit_time=db_limit_time
        )
        qi = QuestInfo(
            id=qid,
            name=name or f"Quest {qid}",
            required_level=req_lvl,
            quest_level=q_lvl,
            required_races=req_races,
            required_classes=req_classes,
            faction=q_faction,
            xp=xp,
            required_skill_id=req_skill_id,
            required_skill_value=req_skill_val,
            required_specialization=req_spec,
            breadcrumb_for=breadcrumb_for,
            quest_flags=q_flags or 0,
            time_limit_sec=time_limit_sec,
            stay_alive=stay_alive,
        )

        # Resolve starter on any map in map_ids (prefer q_ui_map_id)
        for m in preferred_maps(q_ui_map_id):
            ns = npc_spawns_by_map[m]
            os_ = obj_spawns_by_map[m]
            found = False
            for stype, eid in starters[qid]:
                if stype == "npc" and ns.get(eid):
                    c, _ = primary_cluster(ns[eid])
                    if c:
                        qi.starter_type, qi.starter_id, qi.starter_name, qi.starter_pos = stype, eid, npc_names.get(eid), c
                        qi.starter_map_id = m
                        found = True
                        break
                elif stype == "object" and os_.get(eid):
                    c, _ = primary_cluster(os_[eid])
                    if c:
                        qi.starter_type, qi.starter_id, qi.starter_name, qi.starter_pos = stype, eid, obj_names.get(eid), c
                        qi.starter_map_id = m
                        found = True
                        break
                elif stype == "item":
                    pts: list[tuple[float, float]] = []
                    tnpcs: set[int] = set()
                    tobjs: set[int] = set()
                    rates: list[float] = []
                    for nid in item_npc_drops.get(eid, []):
                        if ns.get(nid):
                            tnpcs.add(nid)
                            pts.extend(ns[nid])
                            if (eid, nid) in item_drop_rates:
                                rates.append(item_drop_rates[(eid, nid)])
                    for oid in item_obj_drops.get(eid, []):
                        if os_.get(oid):
                            tobjs.add(oid)
                            pts.extend(os_[oid])
                    c, spots = primary_cluster(pts)
                    if c:
                        qi.starter_type = "item"
                        qi.starter_id = eid
                        qi.starter_name = item_names.get(eid) or qi.name
                        qi.starter_pos = c
                        qi.starter_map_id = m
                        qi.starter_npcs = tnpcs
                        qi.starter_spawns = pts
                        qi.starter_spots = spots
                        qi.starter_drop_rate = max(rates) if rates else None
                        qi.starter_arrow_label = make_item_accept_effort_label(
                            qi.starter_name,
                            [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                            [obj_names.get(oid, "") for oid in sorted(tobjs)],
                        )
                        found = True
                        break
            if found:
                break

        # Resolve finisher on any map in map_ids (prefer q_ui_map_id)
        for m in preferred_maps(q_ui_map_id):
            ns = npc_spawns_by_map[m]
            os_ = obj_spawns_by_map[m]
            found = False
            for ftype, eid in finishers[qid]:
                if ftype == "npc" and ns.get(eid):
                    c, _ = primary_cluster(ns[eid])
                    if c:
                        qi.finisher_type, qi.finisher_id, qi.finisher_name, qi.finisher_pos = ftype, eid, npc_names.get(eid), c
                        qi.finisher_map_id = m
                        found = True
                        break
                elif ftype == "object" and os_.get(eid):
                    c, _ = primary_cluster(os_[eid])
                    if c:
                        qi.finisher_type, qi.finisher_id, qi.finisher_name, qi.finisher_pos = ftype, eid, obj_names.get(eid), c
                        qi.finisher_map_id = m
                        found = True
                        break
            if found:
                break

        if not qi.starter_pos or not qi.finisher_pos or qi.starter_map_id is None or qi.finisher_map_id is None:
            continue
        if qi.starter_map_id == qi.finisher_map_id:
            continue

        # Resolve objectives across maps in map_ids (prefer starter_map -> finisher_map -> q_ui_map_id -> others)
        obj_map_order = preferred_maps(qi.starter_map_id, qi.finisher_map_id)
        unresolved_obj = False
        for _, obj_order, otype, eid, otext, extra_json in raw_objs[qid]:
            resolved_m: int | None = None
            pts = []
            tnpcs = set()
            tobjs = set()
            label = otext or ""

            for m in obj_map_order:
                ns = npc_spawns_by_map[m]
                os_ = obj_spawns_by_map[m]
                m_pts: list[tuple[float, float]] = []
                m_npcs: set[int] = set()
                m_objs: set[int] = set()
                if otype == "creature":
                    if ns.get(eid):
                        m_npcs.add(eid)
                        m_pts.extend(ns[eid])
                elif otype == "object":
                    if os_.get(eid):
                        m_objs.add(eid)
                        m_pts.extend(os_[eid])
                elif otype == "item":
                    friendly_vendor_ids = {
                        vid for vid in item_vendors.get(eid, [])
                        if is_friendly_vendor(npc_friendly.get(vid), faction)
                    }
                    drop_nids_on_map = [
                        nid for nid in item_npc_drops.get(eid, [])
                        if nid not in friendly_vendor_ids and ns.get(nid)
                    ]
                    hostile_drop_nids = [
                        nid for nid in drop_nids_on_map
                        if not is_non_hostile_npc(
                            npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                        )
                    ]
                    chosen_drop_nids = hostile_drop_nids if hostile_drop_nids else drop_nids_on_map
                    for nid in chosen_drop_nids:
                        m_npcs.add(nid)
                        m_pts.extend(ns[nid])
                    for oid in item_obj_drops.get(eid, []):
                        if os_.get(oid):
                            m_objs.add(oid)
                            m_pts.extend(os_[oid])
                elif otype == "killcredit" and extra_json:
                    for nid in json.loads(extra_json):
                        if isinstance(nid, int) and ns.get(nid):
                            m_npcs.add(nid)
                            m_pts.extend(ns[nid])
                if m_pts:
                    resolved_m = m
                    pts = m_pts
                    tnpcs = m_npcs
                    tobjs = m_objs
                    break

            friendly_npc = False
            if otype == "creature":
                friendly_npc = is_non_hostile_npc(
                    npc_friendly.get(eid), npc_flags_map.get(eid), faction, npc_names.get(eid), obj_text_json
                )
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, f'NPC {eid}')}"
            elif otype == "object" and not label:
                label = f"Interact with {obj_names.get(eid, f'Object {eid}')}"
            elif otype == "item":
                iname = item_names.get(eid, f"Item {eid}")
                if not label:
                    label = f"Collect {iname}"
                if tnpcs and not tobjs and all(
                    is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                    for nid in tnpcs
                ):
                    friendly_npc = True
                if not pts:
                    best_vendor = None
                    for m in obj_map_order:
                        ns = npc_spawns_by_map[m]
                        for vid in item_vendors.get(eid, []):
                            if ns.get(vid) and is_friendly_vendor(npc_friendly.get(vid), faction):
                                vc, _ = primary_cluster(ns[vid])
                                if vc:
                                    best_vendor = (m, vid, npc_names.get(vid) or f"Vendor {vid}", vc)
                                    break
                        if best_vendor:
                            break
                    cnt = infer_item_count(iname, obj_text_json)
                    if best_vendor:
                        vm, vid, vname, vc = best_vendor
                        qi.vendor_items.append({
                            "itemId": eid,
                            "itemName": iname,
                            "count": cnt,
                            "vendorNpcId": vid,
                            "vendorName": vname,
                            "pos": vc,
                            "mapId": vm,
                        })
                        continue
                    elif not item_npc_drops.get(eid) and not item_obj_drops.get(eid):
                        qi.ah_items.append({
                            "itemId": eid,
                            "itemName": iname,
                            "count": cnt,
                        })
                        continue
            elif otype == "killcredit":
                if tnpcs and all(
                    is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                    for nid in tnpcs
                ):
                    friendly_npc = True
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, qi.name)}"
            elif otype not in ("creature", "object", "item", "killcredit"):
                continue

            if not pts or resolved_m is None:
                unresolved_obj = True
                break

            centroid, spots = primary_cluster(pts)
            if not centroid:
                unresolved_obj = True
                break
            eff_item_name = item_names.get(eid) if otype == "item" else None
            arrow_lbl = make_objective_effort_label(
                otype,
                label,
                [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                [obj_names.get(oid, "") for oid in sorted(tobjs)],
                item_name=eff_item_name,
                friendly_npc=friendly_npc,
            )
            oi = ObjectiveInfo(
                quest_id=qid,
                obj_order=obj_order,
                obj_type=otype,
                entity_id=eid,
                label=label,
                arrow_label=arrow_lbl,
                map_id=resolved_m,
                target_npcs=tnpcs,
                target_objects=tobjs,
                spawns=pts,
                centroid=centroid,
                spots=spots,
                is_pure_talk=is_pure_talk_objective(otype, friendly_npc, tnpcs, obj_text_json),
            )
            qi.objectives.append(oi)
            qi.target_npcs.update(tnpcs)
            qi.target_objects.update(tobjs)
            qi.camp_spawns.extend(pts)

        if unresolved_obj:
            continue
        if qi.ah_items and not allow_ah:
            continue

        if qi.camp_spawns:
            qi.camp_centroid, qi.camp_spots = primary_cluster(qi.camp_spawns)
        elif qi.objectives:
            continue
        elif not qi.vendor_items:
            qi.is_auto_complete = True

        # Store raw prereqs; multi-zone linker will partition them against the full combined pool
        qi.external_prereq_single = list(prereq_single[qid])
        qi.external_prereq_group = list(prereq_group[qid])
        qi.exclusive_to = list(exclusive_to[qid])
        quests[qid] = qi

    load_parent_quest_helpers(
        conn, quests, map_ids, faction, race, player_class, allow_ah=allow_ah
    )
    return quests


def make_only_if(
    qi: QuestInfo,
    faction: str,
    include_prereqs: bool = False,
    skip_grey: bool = True,
) -> dict[str, Any] | None:
    cond: dict[str, Any] = {}
    cls = decode_classes(qi.required_classes)
    if cls:
        cond["classes"] = cls
    races = decode_races(qi.required_races, faction)
    if races:
        cond["races"] = races
    if qi.required_skill_id:
        cond["skills"] = [{
            "id": qi.required_skill_id,
            "name": SKILL_ID_TO_NAME.get(qi.required_skill_id, f"Skill {qi.required_skill_id}"),
            "minRank": qi.required_skill_value or 1,
        }]
    if skip_grey and qi.chain_max_level > 0:
        max_lvl = max_non_grey_level(qi.chain_max_level)
        if max_lvl < 60:
            cond["maxLevel"] = max_lvl
    if include_prereqs:
        req_done: list[int] = list(qi.prereq_group)
        for p in qi.external_prereq_group:
            if p not in req_done:
                req_done.append(p)
        if len(qi.prereq_single) == 1 and qi.prereq_single[0] not in req_done:
            req_done.append(qi.prereq_single[0])
        elif (
            not qi.prereq_single
            and len(qi.external_prereq_single) == 1
            and qi.external_prereq_single[0] not in req_done
        ):
            req_done.append(qi.external_prereq_single[0])
        if req_done:
            cond["questsCompleted"] = sorted(req_done)
    return cond or None


def prereqs_met(qi: QuestInfo, completed: set[int]) -> bool:
    if qi.prereq_group and not all(p in completed for p in qi.prereq_group):
        return False
    if qi.prereq_single and not any(p in completed for p in qi.prereq_single):
        return False
    if qi.exclusive_to and any(p in completed for p in qi.exclusive_to):
        return False
    return True


def _selected_objectives(q: QuestInfo, obj_indices: tuple[int, ...] | None) -> list[ObjectiveInfo]:
    if obj_indices is None:
        return q.objectives
    wanted = set(obj_indices)
    return [o for o in q.objectives if o.obj_order in wanted]


def camp_target_npcs(q: QuestInfo, is_item_accept: bool, obj_indices: tuple[int, ...] | None = None) -> set[int]:
    if is_item_accept:
        return q.starter_npcs
    if obj_indices is None:
        return q.target_npcs
    out: set[int] = set()
    for o in _selected_objectives(q, obj_indices):
        out.update(o.target_npcs)
    return out


def camp_target_objects(q: QuestInfo, is_item_accept: bool, obj_indices: tuple[int, ...] | None = None) -> set[int]:
    if is_item_accept:
        return set()
    if obj_indices is None:
        return q.target_objects
    out: set[int] = set()
    for o in _selected_objectives(q, obj_indices):
        out.update(o.target_objects)
    return out


def camp_pos(q: QuestInfo, is_item_accept: bool, obj_indices: tuple[int, ...] | None = None) -> tuple[float, float] | None:
    if is_item_accept:
        return q.starter_pos
    if obj_indices is None:
        return q.camp_centroid
    sel = [o for o in _selected_objectives(q, obj_indices) if o.centroid is not None]
    if not sel:
        return q.camp_centroid
    if len(sel) == 1:
        return sel[0].centroid
    return (
        round(sum(o.centroid[0] for o in sel) / len(sel), 4),
        round(sum(o.centroid[1] for o in sel) / len(sel), 4),
    )


def camp_spawns_of(q: QuestInfo, is_item_accept: bool, obj_indices: tuple[int, ...] | None = None) -> list[tuple[float, float]]:
    if is_item_accept:
        return q.starter_spawns
    if obj_indices is None:
        return q.camp_spawns
    pts: list[tuple[float, float]] = []
    for o in _selected_objectives(q, obj_indices):
        pts.extend(o.spawns)
    return pts


def camp_spots_of(q: QuestInfo, is_item_accept: bool, obj_indices: tuple[int, ...] | None = None) -> list[tuple[float, float]]:
    if is_item_accept:
        return q.starter_spots
    if obj_indices is None:
        return q.camp_spots
    sel = _selected_objectives(q, obj_indices)
    if len(sel) == 1:
        return sel[0].spots
    _, spots = primary_cluster(camp_spawns_of(q, False, obj_indices))
    return spots


def camp_items_overlap(
    a: tuple[QuestInfo, bool, tuple[int, ...] | None],
    b: tuple[QuestInfo, bool, tuple[int, ...] | None],
) -> bool:
    """True if two camp items (complete or item-accept) share target NPCs/objects or overlap spatially."""
    qa, ia, oa = a
    qb, ib, ob = b
    if camp_target_npcs(qa, ia, oa) & camp_target_npcs(qb, ib, ob):
        return True
    if (not ia and not ib) and (camp_target_objects(qa, ia, oa) & camp_target_objects(qb, ib, ob)):
        return True
    objs_a = [] if ia else _selected_objectives(qa, oa)
    objs_b = [] if ib else _selected_objectives(qb, ob)
    if is_multi_point_object_camp(objs_a) or is_multi_point_object_camp(objs_b):
        return False
    pa, pb = camp_pos(qa, ia, oa), camp_pos(qb, ib, ob)
    if pa and pb and dist(pa, pb) <= CAMP_MERGE_DIST:
        return True
    return False


def overlap_waypoint(
    group: list[tuple[QuestInfo, bool, tuple[int, ...] | None]],
    map_id: int,
) -> dict[str, Any] | None:
    """Compute overlap centroid for merged camp tasks (shared-mob spawns preferred)."""
    if len(group) == 1:
        q, is_ia, obj_indices = group[0]
        c = camp_pos(q, is_ia, obj_indices)
        if not c:
            return None
        wp: dict[str, Any] = {"mapId": map_id, "x": c[0], "y": c[1]}
        spots = camp_spots_of(q, is_ia, obj_indices)
        if spots:
            wp["spots"] = [[s[0], s[1]] for s in spots]
        return wp

    # Deduplicate each member's spawns for fast overlap scoring
    member_spawns: list[list[tuple[float, float]]] = []
    all_pts: list[tuple[float, float]] = []
    for q, is_ia, obj_indices in group:
        pts = camp_spawns_of(q, is_ia, obj_indices)
        all_pts.extend(pts)
        uniq = list({(round(p[0], 3), round(p[1], 3)) for p in pts})
        if uniq:
            member_spawns.append(uniq)
    if not all_pts:
        return None

    overlap_r = CAMP_MERGE_DIST * 1.4
    uniq_all = list({(round(p[0], 3), round(p[1], 3)) for p in all_pts})
    best_cov = 0
    best_pts: list[tuple[float, float]] = []
    for p in uniq_all:
        cov = sum(1 for m_pts in member_spawns if any(dist(p, q_pt) <= overlap_r for q_pt in m_pts))
        if cov > best_cov:
            best_cov = cov
            best_pts = [p]
        elif cov == best_cov:
            best_pts.append(p)

    c, spots = primary_cluster(best_pts if best_cov >= 2 else all_pts)
    if not c:
        return None
    wp = {"mapId": map_id, "x": c[0], "y": c[1]}
    if spots:
        wp["spots"] = [[s[0], s[1]] for s in spots]
    return wp


CLASS_TRAINER_SUBNAMES = {f"{cls} Trainer": cls for cls in CLASS_BIT_TO_NAME.values()}
CAPITAL_UI_MAPS = {1453, 1454, 1455, 1456, 1457, 1458}

UI_MAP_NAMES: dict[int, str] = {
    1411: "Durotar",
    1412: "Mulgore",
    1413: "The Barrens",
    1416: "Alterac Mountains",
    1417: "Arathi Highlands",
    1418: "Badlands",
    1419: "Blasted Lands",
    1420: "Tirisfal Glades",
    1421: "Silverpine Forest",
    1422: "Western Plaguelands",
    1423: "Eastern Plaguelands",
    1424: "Hillsbrad Foothills",
    1425: "The Hinterlands",
    1426: "Dun Morogh",
    1427: "Searing Gorge",
    1428: "Burning Steppes",
    1429: "Elwynn Forest",
    1430: "Deadwind Pass",
    1431: "Duskwood",
    1432: "Loch Modan",
    1433: "Redridge Mountains",
    1434: "Stranglethorn Vale",
    1435: "Swamp of Sorrows",
    1436: "Westfall",
    1437: "Wetlands",
    1438: "Teldrassil",
    1439: "Darkshore",
    1440: "Ashenvale",
    1441: "Thousand Needles",
    1442: "Stonetalon Mountains",
    1443: "Desolace",
    1444: "Feralas",
    1445: "Dustwallow Marsh",
    1446: "Tanaris",
    1447: "Azshara",
    1448: "Felwood",
    1449: "Un'Goro Crater",
    1450: "Moonglade",
    1451: "Silithus",
    1452: "Winterspring",
    1453: "Stormwind City",
    1454: "Orgrimmar",
    1455: "Ironforge",
    1456: "Thunder Bluff",
    1457: "Darnassus",
    1458: "Undercity",
    2521: "Zephras Isle",
}
TRAINER_HUB_DIST = 0.055


def load_class_trainers(
    conn: sqlite3.Connection,
    map_id: int,
    faction: str,
    player_class: str | None = None,
) -> list[dict[str, Any]]:
    """Load friendly class trainers spawning on map_id."""
    cur = conn.cursor()
    spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for nid, x, y in cur.execute("SELECT npc_id, x, y FROM npc_spawns WHERE ui_map_id = ?", (map_id,)):
        spawns[nid].append((x, y))

    trainers: list[dict[str, Any]] = []
    for nid, nname, sub_name, friendly in cur.execute(
        "SELECT id, name, sub_name, friendly_to_faction FROM npcs WHERE (npc_flags & 16) != 0 AND sub_name IS NOT NULL"
    ):
        cls = CLASS_TRAINER_SUBNAMES.get(sub_name)
        if not cls or not spawns.get(nid) or not is_friendly_vendor(friendly, faction):
            continue
        if player_class and cls.lower() != player_class.lower():
            continue
        c, _ = primary_cluster(spawns[nid])
        if c:
            trainers.append({
                "class": cls,
                "npcId": nid,
                "npcName": nname or sub_name,
                "pos": c,
            })
    return trainers


def load_dungeon_pickups(
    conn: sqlite3.Connection,
    map_id: int,
    faction: str,
    race: str | None,
    max_level: int,
    player_class: str | None = None,
) -> list[dict[str, Any]]:
    """Find dungeon quests whose starter NPC/object stands on this outdoor map."""
    cur = conn.cursor()
    npc_names = dict(cur.execute("SELECT id, name FROM npcs").fetchall())
    npc_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for nid, x, y in cur.execute("SELECT npc_id, x, y FROM npc_spawns WHERE ui_map_id = ?", (map_id,)):
        npc_spawns[nid].append((x, y))

    rows = cur.execute(
        """
        SELECT q.id, q.name, COALESCE(q.required_level, 1), COALESCE(q.quest_level, 1),
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0),
               d.name AS dungeon_name, qs.starter_type, qs.entity_id
        FROM quests q
        JOIN dungeon_area_aliases da ON da.alias_area_id = q.zone_or_sort
        JOIN dungeons d ON d.area_id = da.dungeon_area_id
        JOIN quest_starters qs ON qs.quest_id = q.id AND qs.starter_type = 'npc'
        WHERE q.faction IN (?, 'Both')
          AND (q.xp IS NULL OR q.xp > 0)
          AND (COALESCE(q.special_flags, 0) & 1) = 0
          AND COALESCE(q.required_level, 1) <= ?
        """,
        (faction, max_level + 6),
    ).fetchall()

    prereq_single: dict[int, list[int]] = defaultdict(list)
    prereq_group: dict[int, list[int]] = defaultdict(list)
    for qid, ptype, tid in cur.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
        if ptype == "single":
            prereq_single[qid].append(tid)
        elif ptype == "group":
            prereq_group[qid].append(tid)

    pickups: list[dict[str, Any]] = []
    seen_qids: set[int] = set()
    for qid, qname, req_lvl, q_lvl, req_races, req_classes, dname, _, npc_id in rows:
        if qid in seen_qids or not npc_spawns.get(npc_id):
            continue
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue
        c, _ = primary_cluster(npc_spawns[npc_id])
        if not c:
            continue
        seen_qids.add(qid)
        cond: dict[str, Any] = {}
        cls = decode_classes(req_classes)
        if cls:
            cond["classes"] = cls
        races = decode_races(req_races, faction)
        if races:
            cond["races"] = races
        req_done = list(prereq_group[qid])
        if len(prereq_single[qid]) == 1 and prereq_single[qid][0] not in req_done:
            req_done.append(prereq_single[qid][0])
        if req_done:
            cond["questsCompleted"] = sorted(req_done)

        pickups.append({
            "questId": qid,
            "name": qname,
            "questLevel": q_lvl,
            "dungeonName": dname,
            "npcId": npc_id,
            "npcName": npc_names.get(npc_id),
            "pos": c,
            "onlyIf": cond or None,
        })
    return pickups


def load_cross_zone_pickups(
    conn: sqlite3.Connection,
    map_id: int,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    in_zone_quest_ids: set[int],
    player_class: str | None = None,
) -> list[dict[str, Any]]:
    """Find non-dungeon, zero-objective quests tagged to this zone that start here and turn in elsewhere.

    Covers cross-zone chain starters (e.g. Cozy Sleeping Bag "... and that note you found" in Westfall
    -> The Barrens, "The Defias Brotherhood" -> Redridge) and delivery/breadcrumb follow-ups whose
    prerequisites are completed in this zone.
    """
    cur = conn.cursor()
    npc_names = dict(cur.execute("SELECT id, name FROM npcs").fetchall())
    obj_names = dict(cur.execute("SELECT id, name FROM objects").fetchall())

    npc_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for nid, x, y in cur.execute("SELECT npc_id, x, y FROM npc_spawns WHERE ui_map_id = ?", (map_id,)):
        npc_spawns[nid].append((x, y))

    obj_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for oid, x, y in cur.execute("SELECT object_id, x, y FROM object_spawns WHERE ui_map_id = ?", (map_id,)):
        obj_spawns[oid].append((x, y))

    qcols = {r[1] for r in cur.execute("PRAGMA table_info(quests)").fetchall()}
    skill_filter = (
        "AND q.required_skill_id IS NULL AND q.required_specialization IS NULL"
        if "required_skill_id" in qcols and "required_specialization" in qcols
        else ""
    )

    rows = cur.execute(
        f"""
        SELECT q.id, q.name, COALESCE(q.required_level, 1), COALESCE(q.quest_level, 1),
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0)
        FROM quests q
        LEFT JOIN dungeon_area_aliases da ON da.alias_area_id = q.zone_or_sort
        WHERE (
            q.ui_map_id = ?
            OR (
                q.ui_map_id IS NOT NULL
                AND NOT EXISTS (
                    SELECT 1 FROM quest_starters qs
                    LEFT JOIN npc_spawns ns ON qs.starter_type = 'npc' AND ns.npc_id = qs.entity_id AND ns.ui_map_id = q.ui_map_id
                    LEFT JOIN object_spawns os ON qs.starter_type = 'object' AND os.object_id = qs.entity_id AND os.ui_map_id = q.ui_map_id
                    WHERE qs.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
                )
            )
        )
          AND da.dungeon_area_id IS NULL
          AND q.faction IN (?, 'Both')
          AND COALESCE(q.xp, 0) > 0
          AND (COALESCE(q.special_flags, 0) & 1) = 0
          AND COALESCE(q.required_level, 1) <= ?
          AND COALESCE(q.quest_level, 1) >= ?
          AND COALESCE(q.quest_level, 1) <= ?
          {skill_filter}
          AND NOT EXISTS (SELECT 1 FROM quest_objectives qo WHERE qo.quest_id = q.id)
          AND EXISTS (
              SELECT 1 FROM quest_starters qs
              LEFT JOIN npc_spawns ns ON qs.starter_type = 'npc' AND ns.npc_id = qs.entity_id AND ns.ui_map_id = ?
              LEFT JOIN object_spawns os ON qs.starter_type = 'object' AND os.object_id = qs.entity_id AND os.ui_map_id = ?
              WHERE qs.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
          )
          AND EXISTS (
              SELECT 1 FROM quest_finishers qf
              LEFT JOIN npc_spawns ns ON qf.finisher_type = 'npc' AND ns.npc_id = qf.entity_id AND ns.ui_map_id IS NOT NULL
              LEFT JOIN object_spawns os ON qf.finisher_type = 'object' AND os.object_id = qf.entity_id AND os.ui_map_id IS NOT NULL
              WHERE qf.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
          )
          AND NOT EXISTS (
              SELECT 1 FROM quest_finishers qf
              LEFT JOIN npc_spawns ns ON qf.finisher_type = 'npc' AND ns.npc_id = qf.entity_id AND ns.ui_map_id = ?
              LEFT JOIN object_spawns os ON qf.finisher_type = 'object' AND os.object_id = qf.entity_id AND os.ui_map_id = ?
              WHERE qf.quest_id = q.id AND (ns.npc_id IS NOT NULL OR os.object_id IS NOT NULL)
          )
        ORDER BY COALESCE(q.quest_level, 1), q.id
        """,
        (map_id, faction, max_level, min_level, max_level + 2, map_id, map_id, map_id, map_id),
    ).fetchall()

    candidate_ids = {r[0] for r in rows if r[0] not in in_zone_quest_ids}
    if not candidate_ids:
        return []

    prereq_single: dict[int, list[int]] = defaultdict(list)
    prereq_group: dict[int, list[int]] = defaultdict(list)
    for qid, ptype, tid in cur.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
        if qid not in candidate_ids:
            continue
        if ptype == "single":
            prereq_single[qid].append(tid)
        elif ptype == "group":
            prereq_group[qid].append(tid)

    starters: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, stype, eid in cur.execute("SELECT quest_id, starter_type, entity_id FROM quest_starters"):
        if qid in candidate_ids:
            starters[qid].append((stype, eid))

    finisher_maps: dict[int, list[int]] = defaultdict(list)
    for qid, fmid in cur.execute(
        """
        SELECT qf.quest_id, COALESCE(ns.ui_map_id, os.ui_map_id)
        FROM quest_finishers qf
        LEFT JOIN npc_spawns ns ON qf.finisher_type = 'npc' AND ns.npc_id = qf.entity_id
        LEFT JOIN object_spawns os ON qf.finisher_type = 'object' AND os.object_id = qf.entity_id
        WHERE COALESCE(ns.ui_map_id, os.ui_map_id) IS NOT NULL
        """
    ):
        if qid in candidate_ids and fmid != map_id and fmid not in finisher_maps[qid]:
            finisher_maps[qid].append(fmid)

    pickups: list[dict[str, Any]] = []
    for qid, qname, req_lvl, q_lvl, req_races, req_classes in rows:
        if qid not in candidate_ids:
            continue
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue

        # Require all group prereqs and at least one single prereq (if any) to be in this zone
        pg = prereq_group[qid]
        ps = prereq_single[qid]
        if pg and not all(p in in_zone_quest_ids for p in pg):
            continue
        if ps and not any(p in in_zone_quest_ids for p in ps):
            continue

        starter_type: str | None = None
        starter_id: int | None = None
        starter_name: str | None = None
        starter_pos: tuple[float, float] | None = None
        for stype, eid in starters[qid]:
            if stype == "npc" and npc_spawns.get(eid):
                c, _ = primary_cluster(npc_spawns[eid])
                if c:
                    starter_type, starter_id, starter_name, starter_pos = "npc", eid, npc_names.get(eid), c
                    break
            elif stype == "object" and obj_spawns.get(eid):
                c, _ = primary_cluster(obj_spawns[eid])
                if c:
                    starter_type, starter_id, starter_name, starter_pos = "object", eid, obj_names.get(eid), c
                    break
        if not starter_pos or not starter_type or starter_id is None:
            continue

        cond: dict[str, Any] = {}
        cls = decode_classes(req_classes)
        if cls:
            cond["classes"] = cls
        races = decode_races(req_races, faction)
        if races:
            cond["races"] = races

        req_done = list(pg)
        in_zone_ps = [p for p in ps if p in in_zone_quest_ids]
        if len(in_zone_ps) == 1 and in_zone_ps[0] not in req_done:
            req_done.append(in_zone_ps[0])
        if req_done:
            cond["questsCompleted"] = sorted(req_done)

        dest_map_id = finisher_maps[qid][0] if finisher_maps[qid] else None
        pickups.append({
            "questId": qid,
            "name": qname,
            "requiredLevel": req_lvl,
            "questLevel": q_lvl,
            "starterType": starter_type,
            "starterId": starter_id,
            "starterName": starter_name,
            "pos": starter_pos,
            "destMapId": dest_map_id,
            "destZoneName": UI_MAP_NAMES.get(dest_map_id) if dest_map_id else None,
            "prereqGroup": pg,
            "prereqSingle": in_zone_ps,
            "onlyIf": cond or None,
        })
    return pickups


def load_foreign_zone_objectives(
    conn: sqlite3.Connection,
    map_id: int,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    in_zone_quest_ids: set[int],
    max_spawn_maps: int = 3,
    player_class: str | None = None,
) -> list[dict[str, Any]]:
    """Find non-dungeon quests tagged to another zone whose objectives resolve on this map.

    Covers quests accepted and turned in elsewhere (e.g. "Humble Beginnings" from Stormwind
    City -> Simple Compass in Westfall, "Devils in Westfall" from Stonetalon -> Westfall,
    "The Missing Diplomat" from Stormwind -> Duskwood) so players who already have them in
    their quest log get prompted automatically via `onlyIf = { questsActive = { qid } }`.

    Objectives that also spawn on the quest's own `ui_map_id` (e.g. Redridge Goulash,
    Thelsamar Blood Sausages) or generic world-drop items spanning > `max_spawn_maps` zones
    are excluded.
    """
    cur = conn.cursor()
    npc_names: dict[int, str | None] = {}
    npc_friendly: dict[int, str | None] = {}
    npc_flags_map: dict[int, int] = {}
    for nid, nname, friendly, nflags in cur.execute("SELECT id, name, friendly_to_faction, COALESCE(npc_flags, 0) FROM npcs"):
        npc_names[nid] = nname
        npc_friendly[nid] = friendly
        npc_flags_map[nid] = int(nflags or 0)
    obj_names = dict(cur.execute("SELECT id, name FROM objects").fetchall())
    item_names = dict(cur.execute("SELECT id, name FROM items").fetchall())

    npc_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for nid, x, y in cur.execute("SELECT npc_id, x, y FROM npc_spawns WHERE ui_map_id = ?", (map_id,)):
        npc_spawns[nid].append((x, y))

    obj_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for oid, x, y in cur.execute("SELECT object_id, x, y FROM object_spawns WHERE ui_map_id = ?", (map_id,)):
        obj_spawns[oid].append((x, y))

    if not npc_spawns and not obj_spawns:
        return []

    npc_all_maps: dict[int, set[int]] = defaultdict(set)
    for nid, mid in cur.execute("SELECT DISTINCT npc_id, ui_map_id FROM npc_spawns WHERE ui_map_id IS NOT NULL"):
        npc_all_maps[nid].add(mid)

    obj_all_maps: dict[int, set[int]] = defaultdict(set)
    for oid, mid in cur.execute("SELECT DISTINCT object_id, ui_map_id FROM object_spawns WHERE ui_map_id IS NOT NULL"):
        obj_all_maps[oid].add(mid)

    item_npc_drops: dict[int, list[int]] = defaultdict(list)
    item_obj_drops: dict[int, list[int]] = defaultdict(list)
    for iid, stype, sid in cur.execute("SELECT item_id, source_type, source_id FROM item_drops"):
        if stype == "npc":
            item_npc_drops[iid].append(sid)
        elif stype == "object":
            item_obj_drops[iid].append(sid)

    item_vendors: dict[int, list[int]] = defaultdict(list)
    for iid, vid in cur.execute("SELECT item_id, npc_id FROM item_vendors"):
        item_vendors[iid].append(vid)

    rows = cur.execute(
        """
        SELECT q.id, q.name, COALESCE(q.required_level, 1), COALESCE(q.quest_level, 1),
               COALESCE(q.required_races, 0), COALESCE(q.required_classes, 0),
               q.ui_map_id, q.objectives_text_json
        FROM quests q
        LEFT JOIN dungeon_area_aliases da ON da.alias_area_id = q.zone_or_sort
        WHERE q.ui_map_id IS NOT NULL
          AND q.ui_map_id != ?
          AND da.dungeon_area_id IS NULL
          AND q.faction IN (?, 'Both')
          AND COALESCE(q.xp, 0) > 0
          AND (COALESCE(q.special_flags, 0) & 1) = 0
          AND COALESCE(q.required_level, 1) <= ?
          AND COALESCE(q.quest_level, 1) >= ?
          AND COALESCE(q.quest_level, 1) <= ?
        ORDER BY COALESCE(q.quest_level, 1), q.id
        """,
        (map_id, faction, max_level, min_level, max_level + 2),
    ).fetchall()

    candidate_by_id: dict[int, tuple] = {}
    for r in rows:
        qid, _, _, _, req_races, req_classes, _, _ = r
        if qid in in_zone_quest_ids:
            continue
        if not race_matches(req_races, faction, race) or not class_matches(req_classes, player_class):
            continue
        candidate_by_id[qid] = r

    if not candidate_by_id:
        return []

    raw_objs: dict[int, list[tuple]] = defaultdict(list)
    for row in cur.execute(
        "SELECT quest_id, obj_order, obj_type, entity_id, text, extra_json FROM quest_objectives ORDER BY quest_id, obj_order"
    ):
        if row[0] in candidate_by_id:
            raw_objs[row[0]].append(row)

    results: list[dict[str, Any]] = []
    for qid, qname, req_lvl, q_lvl, req_races, req_classes, q_ui_map_id, obj_text_json in rows:
        if qid not in candidate_by_id:
            continue
        objs = raw_objs.get(qid)
        if not objs:
            continue

        total_objs = len(objs)
        cond: dict[str, Any] = {"questsActive": [qid]}
        cls = decode_classes(req_classes)
        if cls:
            cond["classes"] = cls
        races = decode_races(req_races, faction)
        if races:
            cond["races"] = races

        for _, obj_order, otype, eid, otext, extra_json in objs:
            pts: list[tuple[float, float]] = []
            tnpcs: set[int] = set()
            tobjs: set[int] = set()
            all_maps: set[int] = set()
            label = otext or ""
            friendly_npc = False

            if otype == "creature":
                all_maps.update(npc_all_maps.get(eid, ()))
                if npc_spawns.get(eid):
                    tnpcs.add(eid)
                    pts.extend(npc_spawns[eid])
                friendly_npc = is_non_hostile_npc(
                    npc_friendly.get(eid), npc_flags_map.get(eid), faction, npc_names.get(eid), obj_text_json
                )
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, f'NPC {eid}')}"
            elif otype == "object":
                all_maps.update(obj_all_maps.get(eid, ()))
                if obj_spawns.get(eid):
                    tobjs.add(eid)
                    pts.extend(obj_spawns[eid])
                if not label:
                    label = f"Interact with {obj_names.get(eid, f'Object {eid}')}"
            elif otype == "item":
                friendly_vendor_ids = {
                    vid for vid in item_vendors.get(eid, [])
                    if is_friendly_vendor(npc_friendly.get(vid), faction)
                }
                for nid in item_npc_drops.get(eid, []):
                    if nid in friendly_vendor_ids:
                        continue
                    all_maps.update(npc_all_maps.get(nid, ()))
                    if npc_spawns.get(nid):
                        tnpcs.add(nid)
                        pts.extend(npc_spawns[nid])
                for oid in item_obj_drops.get(eid, []):
                    all_maps.update(obj_all_maps.get(oid, ()))
                    if obj_spawns.get(oid):
                        tobjs.add(oid)
                        pts.extend(obj_spawns[oid])
                if tnpcs and not tobjs and all(
                    is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                    for nid in tnpcs
                ):
                    friendly_npc = True
                iname = item_names.get(eid, f"Item {eid}")
                if not label:
                    label = f"Collect {iname}"
            elif otype == "killcredit" and extra_json:
                for nid in json.loads(extra_json):
                    if isinstance(nid, int):
                        all_maps.update(npc_all_maps.get(nid, ()))
                        if npc_spawns.get(nid):
                            tnpcs.add(nid)
                            pts.extend(npc_spawns[nid])
                if tnpcs and all(
                    is_non_hostile_npc(
                        npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                    )
                    for nid in tnpcs
                ):
                    friendly_npc = True
                if not label:
                    verb = "Talk to" if friendly_npc else "Kill"
                    label = f"{verb} {npc_names.get(eid, qname or f'Quest {qid}')}"
            else:
                continue

            if not pts or map_id not in all_maps:
                continue
            if q_ui_map_id in all_maps:
                continue
            if len(all_maps) > max_spawn_maps:
                continue

            centroid, spots = primary_cluster(pts)
            if not centroid:
                continue

            eff_item_name = item_names.get(eid) if otype == "item" else None
            arrow_lbl = make_objective_effort_label(
                otype,
                label,
                [npc_names.get(nid, "") for nid in sorted(tnpcs)],
                [obj_names.get(oid, "") for oid in sorted(tobjs)],
                item_name=eff_item_name,
                friendly_npc=friendly_npc,
            )

            results.append({
                "questId": qid,
                "name": qname or f"Quest {qid}",
                "questLevel": q_lvl,
                "objIndex": obj_order if total_objs > 1 else None,
                "label": label,
                "arrowLabel": arrow_lbl,
                "pos": centroid,
                "spots": spots,
                "targetNpcs": sorted(tnpcs)[:6],
                "targetObjects": sorted(tobjs)[:6],
                "onlyIf": dict(cond),
            })

    return results


SPIRIT_HEALER_NPC_ID = 6491


def load_graveyards(conn: sqlite3.Connection, map_id: int) -> list[tuple[float, float]]:
    """Load deduplicated Spirit Healer (graveyard) coordinates on map_id."""
    cur = conn.cursor()
    pts = [
        (round(float(x), 4), round(float(y), 4))
        for x, y in cur.execute(
            "SELECT x, y FROM npc_spawns WHERE npc_id = ? AND ui_map_id = ? ORDER BY x, y",
            (SPIRIT_HEALER_NPC_ID, map_id),
        )
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0
    ]
    dedup: list[tuple[float, float]] = []
    for p in pts:
        if all(dist(p, existing) > 0.02 for existing in dedup):
            dedup.append(p)
    return dedup


def partition_profession_quests(
    quests: dict[int, QuestInfo],
) -> tuple[dict[int, QuestInfo], dict[int, QuestInfo]]:
    """Separate profession-gated quests (and their dependent follow-ups) from main quests.

    Main quests are routed optimally without profession quests distorting the tour;
    profession quests are attached post-routing with `onlyIf.skills`.
    """
    prof_ids: set[int] = {
        qid for qid, q in quests.items()
        if q.required_skill_id is not None or q.required_specialization is not None
    }
    if not prof_ids:
        return quests, {}

    # Transitively include follow-ups whose prerequisites can only be met via profession quests
    changed = True
    while changed:
        changed = False
        for qid, q in quests.items():
            if qid in prof_ids:
                continue
            dep_single = bool(q.prereq_single) and all(p in prof_ids for p in q.prereq_single)
            dep_group = any(p in prof_ids for p in q.prereq_group)
            if dep_single or dep_group:
                prof_ids.add(qid)
                # Inherit skill requirement from prereq if not explicitly set
                if q.required_skill_id is None:
                    for p in q.prereq_group + q.prereq_single:
                        if p in prof_ids and quests[p].required_skill_id is not None:
                            q.required_skill_id = quests[p].required_skill_id
                            q.required_skill_value = quests[p].required_skill_value
                            break
                changed = True

    main_quests = {qid: q for qid, q in quests.items() if qid not in prof_ids}
    prof_quests = {qid: q for qid, q in quests.items() if qid in prof_ids}

    for q in main_quests.values():
        q.prereq_single = [p for p in q.prereq_single if p in main_quests]
        q.prereq_group = [p for p in q.prereq_group if p in main_quests]
        q.exclusive_to = [p for p in q.exclusive_to if p in main_quests]

    return main_quests, prof_quests


def partition_class_quests(
    quests: dict[int, QuestInfo],
) -> tuple[dict[int, QuestInfo], dict[int, QuestInfo]]:
    """Separate class-gated quests (and their dependent follow-ups) from main quests.

    In class-agnostic guides, main quests are routed optimally without class-specific
    quests distorting the shared tour; class quests are attached post-routing onto nearby
    steps with `onlyIf.classes`.
    """
    class_ids: set[int] = {
        qid for qid, q in quests.items()
        if decode_classes(q.required_classes) is not None
    }
    if not class_ids:
        return quests, {}

    changed = True
    while changed:
        changed = False
        for qid, q in quests.items():
            if qid in class_ids:
                continue
            dep_single = bool(q.prereq_single) and all(p in class_ids for p in q.prereq_single)
            dep_group = any(p in class_ids for p in q.prereq_group)
            if dep_single or dep_group:
                class_ids.add(qid)
                if decode_classes(q.required_classes) is None:
                    for p in q.prereq_group + q.prereq_single:
                        if p in class_ids and decode_classes(quests[p].required_classes) is not None:
                            q.required_classes = quests[p].required_classes
                            break
                changed = True

    main_quests = {qid: q for qid, q in quests.items() if qid not in class_ids}
    if not main_quests:
        return quests, {}
    class_quests = {qid: q for qid, q in quests.items() if qid in class_ids}

    for q in main_quests.values():
        q.prereq_single = [p for p in q.prereq_single if p in main_quests]
        q.prereq_group = [p for p in q.prereq_group if p in main_quests]
        q.exclusive_to = [p for p in q.exclusive_to if p in main_quests]

    return main_quests, class_quests


def _best_attach_step_idx(
    steps: list[dict[str, Any]],
    pos: tuple[float, float] | None,
    map_id: int,
    min_idx: int,
    prefer_npc_id: int | None = None,
) -> int:
    """Pick the best existing step index >= min_idx to attach a profession quest task."""
    valid_indices: list[int] = []
    for i in range(max(0, min_idx), len(steps)):
        st = steps[i]
        wp = st.get("waypoint")
        if not wp or wp.get("mapId") != map_id:
            continue
        # Avoid attaching to synthetic death-skip or zone-transit steps
        st_title = st.get("title") or ""
        if (
            st_title.startswith("Death Skip")
            or st_title.startswith("Death-Skip")
            or st_title.startswith("Travel to ")
        ):
            continue
        valid_indices.append(i)

    if not valid_indices:
        return max(0, min(min_idx, len(steps) - 1))

    if prefer_npc_id is not None:
        for i in valid_indices:
            for t in steps[i].get("tasks", []):
                if t.get("npcId") == prefer_npc_id:
                    return i

    if pos is None:
        return valid_indices[0]

    return min(
        valid_indices,
        key=lambda i: (
            dist((steps[i]["waypoint"]["x"], steps[i]["waypoint"]["y"]), pos),
            i,
        ),
    )


def attach_profession_quests_across_parts(
    parts: list[tuple[int, dict[str, Any]]],
    prof_quests: dict[int, QuestInfo],
    faction: str,
    skip_grey: bool = True,
    allow_ah: bool = False,
) -> int:
    """Attach profession/class-gated quests onto nearby existing steps across one or more guide parts.

    Each stage (accept, vendor, complete, turnin) is placed ONLY onto a part whose map_id matches
    that stage's actual spawn map_id, in valid causal `(part_idx, step_idx)` order. Quests whose
    stages cannot all resolve to matching-map parts are skipped rather than stamped onto the wrong map.
    Does not alter the optimal step sequence or waypoints computed for main quests.
    """
    if not prof_quests or not parts:
        return 0
    if not any(g.get("steps") for _, g in parts):
        return 0

    # Map already-routed quests to their turnin (part_idx, step_idx)
    turnin_loc: dict[int, tuple[int, int]] = {}
    for p_idx, (_, g) in enumerate(parts):
        for s_idx, st in enumerate(g.get("steps", [])):
            for t in st.get("tasks", []):
                if t.get("type") == "turnin" and t.get("questId"):
                    turnin_loc[int(t["questId"])] = (p_idx, s_idx)

    # Topological order of profession quests (prereqs first, then quest level, id)
    ordered: list[QuestInfo] = []
    placed: set[int] = set()
    remaining = sorted(prof_quests.values(), key=lambda q: (q.quest_level, q.id))
    for _ in range(len(remaining) + 1):
        progressed = False
        next_rem: list[QuestInfo] = []
        for q in remaining:
            deps = [p for p in (q.prereq_single + q.prereq_group) if p in prof_quests]
            if all(p in placed for p in deps):
                ordered.append(q)
                placed.add(q.id)
                progressed = True
            else:
                next_rem.append(q)
        remaining = next_rem
        if not remaining or not progressed:
            break
    ordered.extend(remaining)

    def find_attach_loc(
        target_map: int,
        pos: tuple[float, float] | None,
        min_loc: tuple[int, int],
        prefer_npc_id: int | None = None,
    ) -> tuple[int, int] | None:
        for p_idx in range(min_loc[0], len(parts)):
            p_mid, p_guide = parts[p_idx]
            p_steps = p_guide.get("steps") or []
            if p_mid != target_map or not p_steps:
                continue
            start_step = min_loc[1] if p_idx == min_loc[0] else 0
            st_idx = _best_attach_step_idx(
                p_steps,
                pos,
                target_map,
                start_step,
                prefer_npc_id=prefer_npc_id,
            )
            return (p_idx, st_idx)
        return None

    attached_count = 0
    opt_chain_qids = conditional_chain_qids(prof_quests)
    ah_by_part: dict[int, list[dict[str, Any]]] = defaultdict(list)
    seen_ah: set[tuple[int, int]] = set()

    for q in ordered:
        # Earliest (part_idx, step_idx) respecting prerequisite turn-ins
        min_loc = (0, 0)
        for p in q.prereq_group:
            if p in turnin_loc and turnin_loc[p] > min_loc:
                min_loc = turnin_loc[p]
        if q.prereq_single:
            single_locs = [turnin_loc[p] for p in q.prereq_single if p in turnin_loc]
            if single_locs:
                earliest_single = min(single_locs)
                if earliest_single > min_loc:
                    min_loc = earliest_single

        # Plan all stages before mutating any guide so unplaceable cross-map quests are skipped cleanly
        s_map = q.starter_map_id if q.starter_map_id is not None else parts[0][0]
        f_map = q.finisher_map_id if q.finisher_map_id is not None else s_map

        acc_loc = find_attach_loc(
            s_map,
            q.starter_pos,
            min_loc,
            prefer_npc_id=q.starter_id if q.starter_type == "npc" else None,
        )
        if acc_loc is None:
            continue
        cur_loc = acc_loc

        vendor_plan: list[tuple[dict[str, Any], int, tuple[int, int]]] = []
        stage_failed = False
        for vi in q.vendor_items:
            v_map = vi.get("mapId") if vi.get("mapId") is not None else s_map
            v_loc = find_attach_loc(
                v_map,
                vi["pos"],
                cur_loc,
                prefer_npc_id=vi["vendorNpcId"],
            )
            if v_loc is None:
                stage_failed = True
                break
            vendor_plan.append((vi, v_map, v_loc))
            if v_loc > cur_loc:
                cur_loc = v_loc
        if stage_failed:
            continue

        # Plan complete stage(s) — split across maps if objectives reside on different maps
        comp_plan: list[tuple[list[ObjectiveInfo] | None, int, tuple[int, int]]] = []
        if not q.is_auto_complete and q.objectives:
            obj_maps = [o.map_id if o.map_id is not None else s_map for o in q.objectives]
            unique_obj_maps = set(obj_maps)
            if len(unique_obj_maps) == 1 and q.camp_centroid:
                o_map = next(iter(unique_obj_maps))
                pref_npc = next(iter(q.target_npcs)) if len(q.target_npcs) == 1 else None
                c_loc = find_attach_loc(o_map, q.camp_centroid, cur_loc, prefer_npc_id=pref_npc)
                if c_loc is None:
                    continue
                comp_plan.append((None, o_map, c_loc))
                if c_loc > cur_loc:
                    cur_loc = c_loc
            else:
                # Group consecutive objectives sharing the same map_id
                grouped: list[tuple[int, list[ObjectiveInfo]]] = []
                for o, om in zip(q.objectives, obj_maps):
                    if grouped and grouped[-1][0] == om:
                        grouped[-1][1].append(o)
                    else:
                        grouped.append((om, [o]))
                for om, grp_objs in grouped:
                    pts = [o.centroid for o in grp_objs if o.centroid]
                    c_pos = (
                        (round(sum(p[0] for p in pts) / len(pts), 4), round(sum(p[1] for p in pts) / len(pts), 4))
                        if pts
                        else None
                    )
                    grp_npcs: set[int] = set()
                    for o in grp_objs:
                        grp_npcs.update(o.target_npcs)
                    pref_npc = next(iter(grp_npcs)) if len(grp_npcs) == 1 else None
                    c_loc = find_attach_loc(om, c_pos, cur_loc, prefer_npc_id=pref_npc)
                    if c_loc is None:
                        stage_failed = True
                        break
                    comp_plan.append((grp_objs, om, c_loc))
                    if c_loc > cur_loc:
                        cur_loc = c_loc
                if stage_failed:
                    continue

        turn_loc = find_attach_loc(
            f_map,
            q.finisher_pos,
            cur_loc,
            prefer_npc_id=q.finisher_id if q.finisher_type == "npc" else None,
        )
        if turn_loc is None:
            continue

        # All stages resolved on matching maps — now emit tasks
        oi_accept = make_only_if(q, faction, include_prereqs=True, skip_grey=skip_grey)
        oi_base = make_only_if(q, faction, skip_grey=skip_grey)
        if q.id in opt_chain_qids:
            oi_base = add_quests_active(oi_base, q.id)

        if allow_ah:
            for ai in q.ah_items:
                key = (q.id, ai["itemId"])
                if key in seen_ah:
                    continue
                seen_ah.add(key)
                t_ah: dict[str, Any] = {
                    "type": "item",
                    "itemId": ai["itemId"],
                    "count": ai["count"],
                    "label": f"Buy {ai['count']}x [{ai['itemName']}] from AH/craft (for [{q.name}])",
                    "optional": True,
                }
                oi_ah = make_only_if(q, faction, skip_grey=skip_grey)
                if oi_ah:
                    t_ah["onlyIf"] = oi_ah
                ah_by_part[acc_loc[0]].append(t_ah)

        # 1. Accept task
        t_acc: dict[str, Any] = {
            "type": "accept",
            "questId": q.id,
            "label": (
                f"Loot & use [{q.starter_name}] ({q.name})"
                if q.starter_type == "item"
                else f"Accept [{q.name}]"
            ),
        }
        if q.starter_type == "npc" and q.starter_id:
            t_acc["npcId"] = q.starter_id
            if q.starter_name:
                t_acc["npcName"] = q.starter_name
        elif q.starter_type == "object" and q.starter_id:
            t_acc["objectId"] = q.starter_id
            if q.starter_name:
                t_acc["arrowLabel"] = f"Interact with {q.starter_name}"
        elif q.starter_type == "item" and q.starter_id:
            t_acc["itemId"] = q.starter_id
            if q.starter_arrow_label and q.starter_arrow_label != t_acc["label"]:
                t_acc["arrowLabel"] = q.starter_arrow_label
            if q.starter_npcs:
                t_acc["npcIds"] = sorted(q.starter_npcs)[:12]
            if is_optional_item_accept(q):
                t_acc["optional"] = True
                if q.quest_level > 0:
                    t_acc["questLevel"] = q.quest_level
                t_acc["chainXp"] = max(q.chain_total_xp, q.xp, 0)
                t_acc["chainTimeSec"] = max(90, q.chain_len * 60)
        if q.starter_pos:
            twp: dict[str, Any] = {"mapId": s_map, "x": q.starter_pos[0], "y": q.starter_pos[1]}
            if q.starter_type == "item" and q.starter_spots:
                twp["spots"] = [[s[0], s[1]] for s in q.starter_spots]
            t_acc["waypoint"] = twp
        if oi_accept:
            t_acc["onlyIf"] = dict(oi_accept)
        parts[acc_loc[0]][1]["steps"][acc_loc[1]]["tasks"].append(t_acc)

        # 2. Vendor items
        for vi, v_map, v_loc in vendor_plan:
            oi_v = add_quests_active(oi_base, q.id) if v_loc[0] != acc_loc[0] else oi_base
            vt: dict[str, Any] = {
                "type": "item",
                "itemId": vi["itemId"],
                "count": vi["count"],
                "vendorNpcId": vi["vendorNpcId"],
                "vendorName": vi["vendorName"],
                "label": f"Buy {vi['count']}x [{vi['itemName']}] from {vi['vendorName']} (for [{q.name}])",
                "waypoint": {"mapId": v_map, "x": vi["pos"][0], "y": vi["pos"][1]},
            }
            if oi_v:
                vt["onlyIf"] = dict(oi_v)
            parts[v_loc[0]][1]["steps"][v_loc[1]]["tasks"].append(vt)

        # 3. Complete task(s)
        for grp_objs, o_map, c_loc in comp_plan:
            oi_c = add_quests_active(oi_base, q.id) if c_loc[0] != acc_loc[0] else oi_base
            if grp_objs is None:
                t_comp: dict[str, Any] = {
                    "type": "complete",
                    "questId": q.id,
                    "label": q.objectives[0].label if len(q.objectives) == 1 else f"Complete [{q.name}]",
                }
                if len(q.objectives) == 1:
                    albl = q.objectives[0].arrow_label
                    if albl and albl != t_comp["label"]:
                        t_comp["arrowLabel"] = albl
                elif len(q.objectives) > 1:
                    obj_labels = [o.label for o in q.objectives if o.label]
                    if obj_labels:
                        t_comp["objectives"] = obj_labels
                    obj_arrow_labels = [o.arrow_label or o.label for o in q.objectives]
                    if obj_arrow_labels and obj_arrow_labels != obj_labels:
                        t_comp["objectiveArrowLabels"] = obj_arrow_labels
                    comb_arrow = combine_effort_labels(obj_arrow_labels)
                    if comb_arrow and comb_arrow != t_comp["label"]:
                        t_comp["arrowLabel"] = comb_arrow
                    obj_wps: list[dict[str, Any]] = []
                    for o in q.objectives:
                        if o.centroid:
                            owp: dict[str, Any] = {"mapId": o_map, "x": o.centroid[0], "y": o.centroid[1]}
                            if o.spots:
                                owp["spots"] = [[s[0], s[1]] for s in o.spots]
                            obj_wps.append(owp)
                    if len(obj_wps) == len(q.objectives):
                        t_comp["objectiveWaypoints"] = obj_wps
                if q.camp_centroid:
                    twp = {"mapId": o_map, "x": q.camp_centroid[0], "y": q.camp_centroid[1]}
                    if q.camp_spots:
                        twp["spots"] = [[s[0], s[1]] for s in q.camp_spots]
                    t_comp["waypoint"] = twp
                if q.target_npcs:
                    t_comp["npcIds"] = sorted(q.target_npcs)[:6]
                if oi_c:
                    t_comp["onlyIf"] = dict(oi_c)
                parts[c_loc[0]][1]["steps"][c_loc[1]]["tasks"].append(t_comp)
            else:
                for o in grp_objs:
                    t_obj: dict[str, Any] = {
                        "type": "complete",
                        "questId": q.id,
                        "objIndex": o.obj_order,
                        "label": o.label or f"Complete [{q.name}]",
                    }
                    if o.arrow_label and o.arrow_label != t_obj["label"]:
                        t_obj["arrowLabel"] = o.arrow_label
                    if o.centroid:
                        twp = {"mapId": o_map, "x": o.centroid[0], "y": o.centroid[1]}
                        if o.spots:
                            twp["spots"] = [[s[0], s[1]] for s in o.spots]
                        t_obj["waypoint"] = twp
                    if o.target_npcs:
                        t_obj["npcIds"] = sorted(o.target_npcs)[:6]
                    if oi_c:
                        t_obj["onlyIf"] = dict(oi_c)
                    parts[c_loc[0]][1]["steps"][c_loc[1]]["tasks"].append(t_obj)

        # 4. Turnin task
        oi_t = add_quests_active(oi_base, q.id) if turn_loc[0] != acc_loc[0] else oi_base
        t_turn: dict[str, Any] = {
            "type": "turnin",
            "questId": q.id,
            "label": f"Turn in [{q.name}]",
        }
        if q.finisher_type == "npc" and q.finisher_id:
            t_turn["npcId"] = q.finisher_id
            if q.finisher_name:
                t_turn["npcName"] = q.finisher_name
        elif q.finisher_type == "object" and q.finisher_id:
            t_turn["objectId"] = q.finisher_id
            if q.finisher_name:
                t_turn["arrowLabel"] = f"Interact with {q.finisher_name}"
        if q.finisher_pos:
            t_turn["waypoint"] = {"mapId": f_map, "x": q.finisher_pos[0], "y": q.finisher_pos[1]}
        if oi_t:
            t_turn["onlyIf"] = dict(oi_t)
        parts[turn_loc[0]][1]["steps"][turn_loc[1]]["tasks"].append(t_turn)

        turnin_loc[q.id] = turn_loc
        attached_count += 1

    # Insert optional AH shopping list tasks at start of each affected part
    for p_idx, prof_ah_tasks in ah_by_part.items():
        if not prof_ah_tasks:
            continue
        p_steps = parts[p_idx][1]["steps"]
        if p_steps and p_steps[0].get("title") == "AH / Crafting Shopping List":
            p_steps[0]["tasks"].extend(prof_ah_tasks)
        else:
            p_steps.insert(0, {
                "id": "s000",
                "title": "AH / Crafting Shopping List",
                "note": "Optional: grab these crafted/AH items before heading into the zone.",
                "tasks": prof_ah_tasks,
            })
            for i, st in enumerate(p_steps, start=1):
                st["id"] = f"s{i:03d}"

    return attached_count


def attach_profession_quests(
    guide: dict[str, Any],
    prof_quests: dict[int, QuestInfo],
    map_id: int,
    faction: str,
    skip_grey: bool = True,
    allow_ah: bool = False,
) -> int:
    """Attach profession-gated quests onto nearby existing steps with `onlyIf.skills`.

    Does not alter the optimal step sequence or waypoints computed for main quests.
    Returns the number of profession quests attached.
    """
    return attach_profession_quests_across_parts(
        [(map_id, guide)],
        prof_quests,
        faction,
        skip_grey=skip_grey,
        allow_ah=allow_ah,
    )


def attach_class_quests(
    guide: dict[str, Any],
    class_quests: dict[int, QuestInfo],
    map_id: int,
    faction: str,
    skip_grey: bool = True,
    allow_ah: bool = False,
) -> int:
    """Attach class-gated quests onto nearby existing steps with `onlyIf.classes`.

    Does not alter the optimal step sequence or waypoints computed for main quests.
    Returns the number of class quests attached.
    """
    return attach_profession_quests(
        guide, class_quests, map_id, faction, skip_grey=skip_grey, allow_ah=allow_ah
    )


def _is_unconditional_step(step: dict[str, Any]) -> bool:
    """True if the step has at least one task not gated on another quest being active/completed."""
    for t in step.get("tasks", []):
        oi = t.get("onlyIf") or {}
        if not oi.get("questsActive") and not oi.get("questsCompleted"):
            return True
    return False


def _is_hub_step(step: dict[str, Any]) -> bool:
    """True if the step is a hub-style step (accept/turnin/item/train), not a pure mob-grinding camp."""
    for t in step.get("tasks", []):
        if t.get("type") in ("accept", "turnin", "item", "train"):
            return True
    return False


def attach_cross_zone_pickups(
    guide: dict[str, Any],
    pickups: list[dict[str, Any]],
    map_id: int,
    skip_grey: bool = True,
    hub_merge_dist: float = HUB_MERGE_DIST,
) -> int:
    """Attach optional cross-zone pickup quests to matching hubs or insert minimal-detour standalone steps.

    - If a hub step >= min_idx matches the starter NPC/object or lies within `hub_merge_dist`, the
      pickup is appended to that hub step as an optional `accept` task.
    - Otherwise (e.g. a standalone world object like Burned-Out Remains for the Cozy Sleeping Bag
      quest), a dedicated optional pickup step is inserted at the minimal-detour point along the route.
    """
    if not pickups or not guide.get("steps"):
        return 0

    steps = guide["steps"]
    inserted_any = False
    attached_count = 0

    for p in pickups:
        # Recompute turnin step indices each iteration in case a standalone step was inserted
        turnin_step_idx: dict[int, int] = {}
        for idx, st in enumerate(steps):
            for t in st.get("tasks", []):
                if t.get("type") == "turnin" and t.get("questId"):
                    turnin_step_idx[int(t["questId"])] = idx

        min_idx = 0
        for prereq_id in p.get("prereqGroup") or []:
            if prereq_id in turnin_step_idx:
                min_idx = max(min_idx, turnin_step_idx[prereq_id])
        ps = [turnin_step_idx[pid] for pid in (p.get("prereqSingle") or []) if pid in turnin_step_idx]
        if ps:
            min_idx = max(min_idx, min(ps))

        pos: tuple[float, float] = p["pos"]
        dest_zone = p.get("destZoneName")
        label = f"Accept [{p['name']}] ({dest_zone})" if dest_zone else f"Accept [{p['name']}]"

        task: dict[str, Any] = {
            "type": "accept",
            "questId": p["questId"],
            "label": label,
            "waypoint": {"mapId": map_id, "x": pos[0], "y": pos[1]},
            "optional": True,
        }
        if p["starterType"] == "npc":
            task["npcId"] = p["starterId"]
            if p.get("starterName"):
                task["npcName"] = p["starterName"]
        elif p["starterType"] == "object":
            task["objectId"] = p["starterId"]
            if p.get("starterName"):
                task["arrowLabel"] = f"Interact with {p['starterName']}"

        cond = dict(p["onlyIf"]) if p.get("onlyIf") else {}
        if skip_grey and p["questLevel"] > 0:
            max_lvl = max_non_grey_level(p["questLevel"])
            if max_lvl < 60:
                cond["maxLevel"] = max_lvl
        if cond:
            task["onlyIf"] = cond

        # 1. Try to attach to an existing hub step >= min_idx matching the same NPC/object
        target_idx: int | None = None
        for i in range(max(0, min_idx), len(steps)):
            st = steps[i]
            if (st.get("title") or "").startswith("Death Skip"):
                continue
            for t in st.get("tasks", []):
                if p["starterType"] == "npc" and t.get("npcId") == p["starterId"]:
                    target_idx = i
                    break
                if p["starterType"] == "object" and t.get("objectId") == p["starterId"]:
                    target_idx = i
                    break
            if target_idx is not None:
                break

        # 2. Otherwise, attach to the nearest unconditional hub step >= min_idx matching hub_merge_dist / hub overrides
        if target_idx is None:
            best_d = float("inf")
            pt_npc_id = p["starterId"] if p["starterType"] == "npc" else None
            for i in range(max(0, min_idx), len(steps)):
                st = steps[i]
                wp = st.get("waypoint")
                if not wp or wp.get("mapId") != map_id:
                    continue
                if (st.get("title") or "").startswith("Death Skip"):
                    continue
                if not _is_hub_step(st) or not _is_unconditional_step(st):
                    continue
                hub_pt = (wp["x"], wp["y"])
                if not hub_matches_point(map_id, hub_pt, pos, hub_merge_dist, pt_npc_id=pt_npc_id):
                    continue
                d = dist(hub_pt, pos)
                if d < best_d:
                    best_d = d
                    target_idx = i

        if target_idx is not None:
            steps[target_idx]["tasks"].append(task)
            attached_count += 1
            continue

        # 3. Standalone pickup: insert at the minimal-detour position along unconditional steps >= min_idx
        wp_steps: list[tuple[int, tuple[float, float]]] = []
        for i in range(max(0, min_idx), len(steps)):
            st = steps[i]
            wp = st.get("waypoint")
            if not wp or wp.get("mapId") != map_id:
                continue
            if (st.get("title") or "").startswith("Death Skip"):
                continue
            if not _is_unconditional_step(st):
                continue
            wp_steps.append((i, (wp["x"], wp["y"])))

        if len(wp_steps) >= 2:
            best_ins = wp_steps[0][0] + 1
            best_detour = float("inf")
            for k in range(len(wp_steps) - 1):
                idx_a, pos_a = wp_steps[k]
                idx_b, pos_b = wp_steps[k + 1]
                detour = dist(pos_a, pos) + dist(pos, pos_b) - dist(pos_a, pos_b)
                if detour < best_detour:
                    best_detour = detour
                    best_ins = idx_a + 1
            # Also consider appending after the last waypoint step
            last_idx, last_pos = wp_steps[-1]
            if dist(last_pos, pos) < best_detour:
                best_ins = last_idx + 1
        elif wp_steps:
            best_ins = wp_steps[0][0] + 1
        else:
            best_ins = len(steps)

        step_title = f"Pickup: {p['starterName']}" if p.get("starterName") else f"Pickup: {p['name']}"
        steps.insert(
            best_ins,
            {
                "id": "s000",
                "title": step_title,
                "waypoint": {"mapId": map_id, "x": pos[0], "y": pos[1]},
                "tasks": [task],
            },
        )
        inserted_any = True
        attached_count += 1

    if inserted_any:
        for i, st in enumerate(steps, start=1):
            st["id"] = f"s{i:03d}"

    return attached_count


def attach_foreign_zone_objectives(
    guide: dict[str, Any],
    foreign_objs: list[dict[str, Any]],
    map_id: int,
    camp_merge_dist: float = CAMP_MERGE_DIST,
) -> int:
    """Attach conditional `complete` tasks for foreign-zone quests whose objectives are on this map.

    Each task is gated by `onlyIf = { questsActive = { questId } }` so it is invisible to players
    who don't have the quest in their log, and activates automatically when they do.

    - If an existing unconditional camp step shares target NPCs or lies within `camp_merge_dist`,
      the task is appended to that camp step.
    - Otherwise, a standalone step is inserted at the minimal-detour point along the route's
      unconditional waypoint steps.
    """
    if not foreign_objs or not guide.get("steps"):
        return 0

    steps = guide["steps"]
    inserted_any = False
    attached_count = 0

    for item in foreign_objs:
        pos: tuple[float, float] = item["pos"]
        twp: dict[str, Any] = {"mapId": map_id, "x": pos[0], "y": pos[1]}
        if item.get("spots"):
            twp["spots"] = [[s[0], s[1]] for s in item["spots"]]

        task: dict[str, Any] = {
            "type": "complete",
            "questId": item["questId"],
            "label": item["label"],
            "onlyIf": dict(item["onlyIf"]),
            "waypoint": twp,
        }
        if item.get("objIndex") is not None:
            task["objIndex"] = item["objIndex"]
        if item.get("arrowLabel") and item["arrowLabel"] != item["label"]:
            task["arrowLabel"] = item["arrowLabel"]
        if item.get("targetNpcs"):
            task["npcIds"] = list(item["targetNpcs"])

        target_npcs = set(item.get("targetNpcs") or ())

        # 1. Try to merge into the nearest unconditional camp step sharing target NPCs or within camp_merge_dist
        target_idx: int | None = None
        best_d = float("inf")
        for i, st in enumerate(steps):
            wp = st.get("waypoint")
            if not wp or wp.get("mapId") != map_id:
                continue
            if (st.get("title") or "").startswith("Death Skip"):
                continue
            if not any(t.get("type") == "complete" for t in st.get("tasks", [])) or not _is_unconditional_step(st):
                continue
            d = dist((wp["x"], wp["y"]), pos)
            shares_npc = False
            if target_npcs:
                for t in st.get("tasks", []):
                    if t.get("type") == "complete" and target_npcs.intersection(t.get("npcIds") or ()):
                        shares_npc = True
                        break
            if (shares_npc or d <= camp_merge_dist) and d < best_d:
                best_d = d
                target_idx = i

        if target_idx is not None:
            steps[target_idx]["tasks"].append(task)
            attached_count += 1
            continue

        # 2. Standalone conditional step at minimal-detour position along unconditional waypoint steps
        wp_steps: list[tuple[int, tuple[float, float]]] = []
        for i, st in enumerate(steps):
            wp = st.get("waypoint")
            if not wp or wp.get("mapId") != map_id:
                continue
            if (st.get("title") or "").startswith("Death Skip"):
                continue
            if not _is_unconditional_step(st):
                continue
            wp_steps.append((i, (wp["x"], wp["y"])))

        if len(wp_steps) >= 2:
            best_ins = wp_steps[0][0] + 1
            best_detour = float("inf")
            for k in range(len(wp_steps) - 1):
                idx_a, pos_a = wp_steps[k]
                idx_b, pos_b = wp_steps[k + 1]
                detour = dist(pos_a, pos) + dist(pos, pos_b) - dist(pos_a, pos_b)
                if detour < best_detour:
                    best_detour = detour
                    best_ins = idx_a + 1
            last_idx, last_pos = wp_steps[-1]
            if dist(last_pos, pos) < best_detour:
                best_ins = last_idx + 1
        elif wp_steps:
            best_ins = wp_steps[0][0] + 1
        else:
            best_ins = len(steps)

        steps.insert(
            best_ins,
            {
                "id": "s000",
                "title": item["name"],
                "waypoint": dict(twp),
                "tasks": [task],
            },
        )
        inserted_any = True
        attached_count += 1

    if inserted_any:
        for i, st in enumerate(steps, start=1):
            st["id"] = f"s{i:03d}"

    return attached_count


def compile_zone_guide(
    db_path: Path,
    map_id: int,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    guide_id: str,
    title: str,
    next_guide: str | None = None,
    accumulate_dungeons: bool = True,
    include_cross_zone_pickups: bool = True,
    include_foreign_zone_objectives: bool = True,
    allow_ah: bool = False,
    skip_grey: bool = True,
    solver: str = "sop",
    allow_death_skips: bool = False,
    player_class: str | None = None,
    metrics_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    meta_rows = dict(conn.execute("SELECT key, value FROM ingest_meta").fetchall())
    quests = load_zone_quests(
        conn, map_id, faction, race, min_level, max_level, allow_ah=allow_ah, player_class=player_class
    )
    dungeon_pickups = (
        load_dungeon_pickups(conn, map_id, faction, race, max_level, player_class=player_class)
        if accumulate_dungeons
        else []
    )
    cross_zone_pickups = (
        load_cross_zone_pickups(
            conn, map_id, faction, race, min_level, max_level, set(quests.keys()), player_class=player_class
        )
        if include_cross_zone_pickups
        else []
    )
    foreign_zone_objectives = (
        load_foreign_zone_objectives(
            conn, map_id, faction, race, min_level, max_level, set(quests.keys()), player_class=player_class
        )
        if include_foreign_zone_objectives
        else []
    )
    class_trainers = load_class_trainers(conn, map_id, faction, player_class=player_class)
    graveyards = load_graveyards(conn, map_id) if allow_death_skips else []
    conn.close()

    # Propagate dungeon pickup quest levels into their in-zone prerequisite chains
    if dungeon_pickups:
        for dp in dungeon_pickups:
            dp_lvl = dp["questLevel"]
            req_ids = (dp["onlyIf"] or {}).get("questsCompleted", [])
            stack = [pid for pid in req_ids if pid in quests]
            seen_p: set[int] = set(stack)
            while stack:
                pid = stack.pop()
                pq = quests[pid]
                if dp_lvl > pq.chain_max_level:
                    pq.chain_max_level = dp_lvl
                for prev_id in pq.prereq_single + pq.prereq_group:
                    if prev_id in quests and prev_id not in seen_p:
                        seen_p.add(prev_id)
                        stack.append(prev_id)

    if not quests:
        raise RuntimeError(f"No quests found for map_id={map_id}, faction={faction}, levels={min_level}..{max_level}")

    quests, prof_quests = partition_profession_quests(quests)
    if not quests:
        raise RuntimeError(f"No non-profession quests found for map_id={map_id}, faction={faction}, levels={min_level}..{max_level}")
    if player_class:
        class_quests: dict[int, QuestInfo] = {}
    else:
        quests, class_quests = partition_class_quests(quests)

    if solver == "sop":
        graph = build_quest_graph(
            quests,
            map_id,
            hub_merge_dist=HUB_MERGE_DIST,
            camp_merge_dist=CAMP_MERGE_DIST,
            graveyards=graveyards if allow_death_skips else None,
        )
        tour, metrics = solve_zone_sop(graph, start_level=min_level)
        guide, stats = lower_tour_to_guide(
            graph,
            tour,
            map_id=map_id,
            faction=faction,
            race=race,
            min_level=min_level,
            max_level=max_level,
            guide_id=guide_id,
            title=title,
            next_guide=next_guide,
            meta_rows=meta_rows,
            dungeon_pickups=dungeon_pickups,
            class_trainers=class_trainers,
            allow_ah=allow_ah,
            skip_grey=skip_grey,
            make_only_if_fn=make_only_if,
            overlap_waypoint_fn=overlap_waypoint,
            max_non_grey_level_fn=max_non_grey_level,
            hub_merge_dist=HUB_MERGE_DIST,
            trainer_hub_dist=TRAINER_HUB_DIST,
            capital_ui_maps=CAPITAL_UI_MAPS,
        )
        prof_attached = attach_profession_quests(
            guide, prof_quests, map_id, faction, skip_grey=skip_grey, allow_ah=allow_ah
        )
        cls_attached = attach_class_quests(
            guide, class_quests, map_id, faction, skip_grey=skip_grey, allow_ah=allow_ah
        )
        cz_attached = attach_cross_zone_pickups(
            guide, cross_zone_pickups, map_id, skip_grey=skip_grey, hub_merge_dist=HUB_MERGE_DIST
        )
        fz_attached = attach_foreign_zone_objectives(
            guide, foreign_zone_objectives, map_id, camp_merge_dist=CAMP_MERGE_DIST
        )
        annotate_ux_notes([guide], {qid: q.name for qid, q in quests.items()})
        if player_class:
            guide["classes"] = [player_class]
        validate_guide(guide)
        if metrics_out is not None:
            metrics_out.update(
                {
                    "kind": "zone",
                    "solver": "sop",
                    "guide_ids": [guide["id"]],
                    "solver_metrics": asdict(metrics),
                    "lowering_stats": {
                        k: (sorted(v) if isinstance(v, set) else v)
                        for k, v in stats.items()
                    },
                    "attachments": {
                        "profession": prof_attached,
                        "class": cls_attached,
                        "cross_zone_pickups": cz_attached,
                        "foreign_zone_objectives": fz_attached,
                    },
                }
            )
        ds_info = f", {stats['death_skips']} death-skips" if allow_death_skips else ""
        timed_info = f", {metrics.timed_overflows} timed overflows" if metrics.timed_overflows else ""
        prof_info = f", {prof_attached} profession quests tagged" if prof_attached else ""
        cls_info = f", {cls_attached} class quests tagged" if cls_attached else ""
        cz_info = f", {cz_attached} cross-zone pickups" if cz_attached else ""
        fz_info = f", {fz_attached} foreign-zone objectives" if fz_attached else ""
        print(
            f"Compiled '{title}' [SOP]: {len(guide['steps'])} steps, {stats['completed']}/{stats['total_quests']} quests completed "
            f"({stats['merged_camp_steps']} merged camp steps, {stats['dungeon_pickups']} optional dungeon pickups{cz_info}{fz_info}{ds_info}{timed_info}{prof_info}{cls_info}, "
            f"travel {metrics.travel_yards:.0f} yds / {metrics.hub_visits} hubs, final sim level {stats['final_sim_level']})"
        )
        return guide
    elif solver != "greedy":
        raise ValueError(f"Unknown solver: {solver!r} (expected 'greedy' or 'sop')")

    # Start at the lowest-level available NPC/object-started quest's starter
    opt_chain_qids = conditional_chain_qids(quests)
    starters_sorted = sorted(
        (q for q in quests.values() if prereqs_met(q, set()) and q.starter_pos and q.starter_type != "item"),
        key=lambda q: (q.required_level, q.quest_level, q.id),
    )
    pos = starters_sorted[0].starter_pos or (0.5, 0.5)

    sim_level = min_level
    sim_xp = 0
    last_trained_even = (min_level // 2) * 2
    completed: set[int] = set()
    active: set[int] = set()
    ready: set[int] = set()
    camp_units_by_quest: dict[int, list[tuple[int, ...] | None]] = {}
    for qid, q in quests.items():
        if q.camp_centroid and not q.is_auto_complete:
            groups = split_quest_objectives(q, CAMP_MERGE_DIST)
            camp_units_by_quest[qid] = [obj_indices for obj_indices, _ in groups] or [None]
        else:
            camp_units_by_quest[qid] = []

    camp_done: set[tuple[int, tuple[int, ...] | None]] = set()
    bought_vendor_items: set[tuple[int, int]] = set()
    picked_dungeon_qids: set[int] = set()
    steps: list[dict[str, Any]] = []
    step_num = 0
    merged_step_count = 0

    def add_xp(amount: int) -> None:
        nonlocal sim_level, sim_xp
        # Include ~35% bonus for mob kills along the way
        sim_xp += int(amount * 1.35)
        while sim_level in XP_TO_LEVEL and sim_xp >= XP_TO_LEVEL[sim_level]:
            sim_xp -= XP_TO_LEVEL[sim_level]
            sim_level += 1

    def next_step_id() -> str:
        nonlocal step_num
        step_num += 1
        return f"s{step_num:03d}"

    def quest_vendor_items_done(q: QuestInfo) -> bool:
        return all((q.id, vi["itemId"]) in bought_vendor_items for vi in q.vendor_items)

    def quest_camps_done(q: QuestInfo) -> bool:
        return all((q.id, oi) in camp_done for oi in camp_units_by_quest.get(q.id, []))

    def refresh_ready(q: QuestInfo) -> None:
        if (q.is_auto_complete or quest_camps_done(q) or not q.camp_centroid) and quest_vendor_items_done(q):
            ready.add(q.id)

    # Optional AH / Crafting shopping list at start of guide when --allow-ah is set
    if allow_ah:
        ah_tasks: list[dict[str, Any]] = []
        seen_ah: set[tuple[int, int]] = set()
        for q in sorted(quests.values(), key=lambda x: (x.quest_level, x.id)):
            for ai in q.ah_items:
                key = (q.id, ai["itemId"])
                if key in seen_ah:
                    continue
                seen_ah.add(key)
                t_ah: dict[str, Any] = {
                    "type": "item",
                    "itemId": ai["itemId"],
                    "count": ai["count"],
                    "label": f"Buy {ai['count']}x [{ai['itemName']}] from AH/craft (for [{q.name}])",
                    "optional": True,
                }
                oi = make_only_if(q, faction, skip_grey=skip_grey)
                if oi:
                    t_ah["onlyIf"] = oi
                ah_tasks.append(t_ah)
        if ah_tasks:
            steps.append({
                "id": next_step_id(),
                "title": "AH / Crafting Shopping List",
                "note": "Optional: grab these crafted/AH items before heading into the zone.",
                "tasks": ah_tasks,
            })

    def available_accepts() -> list[QuestInfo]:
        return [
            q for q in quests.values()
            if q.id not in completed
            and q.id not in active
            and q.required_level <= sim_level + 1
            and prereqs_met(q, completed)
            and q.starter_pos is not None
            and q.starter_type != "item"
        ]

    def available_item_accepts() -> list[QuestInfo]:
        return [
            q for q in quests.values()
            if q.id not in completed
            and q.id not in active
            and q.required_level <= sim_level + 1
            and prereqs_met(q, completed)
            and q.starter_pos is not None
            and q.starter_type == "item"
        ]

    def run_hub_at(hub_pos: tuple[float, float]) -> bool:
        """Batch all turn-ins and accepts within HUB_MERGE_DIST of hub_pos into one step."""
        nonlocal pos, last_trained_even
        tasks: list[dict[str, Any]] = []
        hub_pts: list[tuple[float, float]] = []
        hub_label: str | None = None

        # Loop so turning in a quest immediately picks up its follow-up at the same hub
        changed = True
        while changed:
            changed = False
            # 1. Turn-ins at this hub
            for qid in sorted(list(ready)):
                q = quests[qid]
                if q.finisher_pos and dist(q.finisher_pos, hub_pos) <= HUB_MERGE_DIST:
                    t: dict[str, Any] = {
                        "type": "turnin",
                        "questId": q.id,
                        "label": f"Turn in [{q.name}]",
                        "waypoint": {"mapId": map_id, "x": q.finisher_pos[0], "y": q.finisher_pos[1]},
                    }
                    if q.finisher_type == "npc" and q.finisher_id:
                        t["npcId"] = q.finisher_id
                        if q.finisher_name:
                            t["npcName"] = q.finisher_name
                            hub_label = hub_label or q.finisher_name
                    elif q.finisher_type == "object" and q.finisher_id:
                        t["objectId"] = q.finisher_id
                        if q.finisher_name:
                            t["arrowLabel"] = f"Interact with {q.finisher_name}"
                    oi = make_only_if(q, faction, skip_grey=skip_grey)
                    if q.id in opt_chain_qids:
                        oi = add_quests_active(oi, q.id)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    hub_pts.append(q.finisher_pos)
                    ready.remove(qid)
                    active.discard(qid)
                    completed.add(qid)
                    add_xp(q.xp)
                    changed = True

            # 2. Accepts at this hub (breadcrumbs first so they aren't invalidated by their target)
            for q in sorted(
                available_accepts(),
                key=lambda x: (0 if x.breadcrumb_for else 1, x.required_level, x.quest_level, x.id),
            ):
                if q.starter_pos and dist(q.starter_pos, hub_pos) <= HUB_MERGE_DIST:
                    t = {
                        "type": "accept",
                        "questId": q.id,
                        "label": f"Accept [{q.name}]",
                        "waypoint": {"mapId": map_id, "x": q.starter_pos[0], "y": q.starter_pos[1]},
                    }
                    if q.starter_type == "npc" and q.starter_id:
                        t["npcId"] = q.starter_id
                        if q.starter_name:
                            t["npcName"] = q.starter_name
                            hub_label = hub_label or q.starter_name
                    elif q.starter_type == "object" and q.starter_id:
                        t["objectId"] = q.starter_id
                        if q.starter_name:
                            t["arrowLabel"] = f"Interact with {q.starter_name}"
                    oi = make_only_if(q, faction, include_prereqs=True, skip_grey=skip_grey)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    hub_pts.append(q.starter_pos)
                    active.add(q.id)
                    refresh_ready(q)
                    changed = True

            # 2b. Vendor purchases for active quests at this hub
            for qid in sorted(list(active - ready)):
                q = quests[qid]
                for vi in q.vendor_items:
                    if (qid, vi["itemId"]) in bought_vendor_items:
                        continue
                    if dist(vi["pos"], hub_pos) <= HUB_MERGE_DIST:
                        vt: dict[str, Any] = {
                            "type": "item",
                            "itemId": vi["itemId"],
                            "count": vi["count"],
                            "vendorNpcId": vi["vendorNpcId"],
                            "vendorName": vi["vendorName"],
                            "label": f"Buy {vi['count']}x [{vi['itemName']}] from {vi['vendorName']}",
                            "waypoint": {"mapId": map_id, "x": vi["pos"][0], "y": vi["pos"][1]},
                        }
                        oi = make_only_if(q, faction, skip_grey=skip_grey)
                        if q.id in opt_chain_qids:
                            oi = add_quests_active(oi, q.id)
                        if oi:
                            vt["onlyIf"] = oi
                        tasks.append(vt)
                        hub_pts.append(vi["pos"])
                        bought_vendor_items.add((qid, vi["itemId"]))
                        refresh_ready(q)
                        changed = True

        # 3. Piggyback optional dungeon quest pickups at this hub (Mode 2, default on)
        if tasks and dungeon_pickups:
            for dp in dungeon_pickups:
                if dp["questId"] in picked_dungeon_qids:
                    continue
                req_done = (dp.get("onlyIf") or {}).get("questsCompleted") or ()
                if any(pid in quests and pid not in completed for pid in req_done):
                    continue
                if dist(dp["pos"], hub_pos) <= HUB_MERGE_DIST:
                    dt_task: dict[str, Any] = {
                        "type": "accept",
                        "questId": dp["questId"],
                        "label": f"Accept [{dp['name']}] ({dp['dungeonName']})",
                        "npcId": dp["npcId"],
                        "waypoint": {"mapId": map_id, "x": dp["pos"][0], "y": dp["pos"][1]},
                        "optional": True,
                    }
                    if dp["npcName"]:
                        dt_task["npcName"] = dp["npcName"]
                    dp_cond = dict(dp["onlyIf"]) if dp["onlyIf"] else {}
                    if skip_grey and dp["questLevel"] > 0:
                        dp_max = max_non_grey_level(dp["questLevel"])
                        if dp_max < 60:
                            dp_cond["maxLevel"] = dp_max
                    if dp_cond:
                        dt_task["onlyIf"] = dp_cond
                    tasks.append(dt_task)
                    picked_dungeon_qids.add(dp["questId"])

        # 4. Opportunistic class trainer tasks when passing a trainer hub after crossing an even level
        cur_even = (sim_level // 2) * 2
        if tasks and class_trainers and cur_even >= last_trained_even + 2:
            # Pick nearest trainer per class within TRAINER_HUB_DIST (or anywhere if map is a capital)
            best_by_class: dict[str, tuple[float, dict[str, Any]]] = {}
            max_r = 2.0 if map_id in CAPITAL_UI_MAPS else TRAINER_HUB_DIST
            for tr in class_trainers:
                d_tr = dist(tr["pos"], hub_pos)
                if d_tr <= max_r:
                    prev = best_by_class.get(tr["class"])
                    if prev is None or d_tr < prev[0]:
                        best_by_class[tr["class"]] = (d_tr, tr)
            if best_by_class:
                for cls in sorted(best_by_class.keys()):
                    _, tr = best_by_class[cls]
                    tasks.append({
                        "type": "train",
                        "npcId": tr["npcId"],
                        "npcName": tr["npcName"],
                        "label": f"Train {cls} skills at {tr['npcName']} (Lvl {cur_even}+)",
                        "optional": True,
                        "onlyIf": {"classes": [cls], "minLevel": cur_even},
                        "waypoint": {"mapId": map_id, "x": tr["pos"][0], "y": tr["pos"][1]},
                    })
                last_trained_even = cur_even

        if not tasks:
            return False

        cx = round(sum(p[0] for p in hub_pts) / len(hub_pts), 4)
        cy = round(sum(p[1] for p in hub_pts) / len(hub_pts), 4)
        pos = (cx, cy)
        steps.append({
            "id": next_step_id(),
            "title": f"Hub: {hub_label}" if hub_label else "Quest Hub",
            "waypoint": {"mapId": map_id, "x": cx, "y": cy},
            "tasks": tasks,
        })
        return True

    # Main greedy routing loop
    for _ in range(500):
        # Always sweep current hub first if anything is turnin/accept-able right here
        if run_hub_at(pos):
            continue

        # Collect candidate next destinations:
        # (A) Merged objective camps for active uncompleted quests
        # (B) Nearby quest hubs (turn-ins or newly available accepts)
        candidates: list[tuple[float, str, Any]] = []

        # Build connected components of overlapping active objectives + item-started accepts
        camp_entries: list[tuple[QuestInfo, bool, tuple[int, ...] | None]] = [
            (quests[qid], False, obj_indices)
            for qid in sorted(active - ready)
            for obj_indices in camp_units_by_quest.get(qid, [])
            if (qid, obj_indices) not in camp_done
        ] + [
            (q, True, None) for q in sorted(available_item_accepts(), key=lambda x: (x.quest_level, x.id))
        ]
        visited_keys: set[tuple[int, bool, tuple[int, ...] | None]] = set()
        for entry in camp_entries:
            ekey = (entry[0].id, entry[1], entry[2])
            if ekey in visited_keys:
                continue
            comp = [entry]
            visited_keys.add(ekey)
            queue = [entry]
            while queue:
                cur_e = queue.pop()
                for other in camp_entries:
                    okey = (other[0].id, other[1], other[2])
                    if okey not in visited_keys and camp_items_overlap(cur_e, other):
                        visited_keys.add(okey)
                        comp.append(other)
                        queue.append(other)
            wp = overlap_waypoint(comp, map_id)
            if wp:
                d = dist(pos, (wp["x"], wp["y"]))
                total_xp = sum(x.chain_xp for x, _, _ in comp)
                avg_qlvl = sum(x.quest_level for x, _, _ in comp) / len(comp)
                lvl_penalty = max(0.0, avg_qlvl - sim_level - 1) * 0.35
                score = (total_xp * (1.0 + 0.5 * (len(comp) - 1))) / ((d * 2.5) ** 1.3 + 0.05 + lvl_penalty)
                candidates.append((score, "camp", (comp, wp)))

        # Hub candidates (ready turn-ins + available accepts + pending vendor purchases)
        hub_anchors: list[tuple[float, float]] = []
        for qid in ready:
            if quests[qid].finisher_pos:
                hub_anchors.append(quests[qid].finisher_pos)
        for q in available_accepts():
            if q.starter_pos:
                hub_anchors.append(q.starter_pos)
        for qid in active - ready:
            for vi in quests[qid].vendor_items:
                if (qid, vi["itemId"]) not in bought_vendor_items:
                    hub_anchors.append(vi["pos"])

        # Deduplicate hub anchors within HUB_MERGE_DIST
        dedup_hubs: list[tuple[float, float]] = []
        for h in hub_anchors:
            if all(dist(h, existing) > HUB_MERGE_DIST for existing in dedup_hubs):
                dedup_hubs.append(h)

        for h in dedup_hubs:
            d = dist(pos, h)
            turnins_here = [quests[qid] for qid in ready if quests[qid].finisher_pos and dist(quests[qid].finisher_pos, h) <= HUB_MERGE_DIST]
            accepts_here = [q for q in available_accepts() if q.starter_pos and dist(q.starter_pos, h) <= HUB_MERGE_DIST]
            vendors_here = [
                quests[qid]
                for qid in active - ready
                for vi in quests[qid].vendor_items
                if (qid, vi["itemId"]) not in bought_vendor_items and dist(vi["pos"], h) <= HUB_MERGE_DIST
            ]
            # Strongly favor turning in batches, vendor stops & picking up quests at nearby hubs
            value = (
                sum(q.chain_xp for q in turnins_here) * 1.3
                + sum(q.chain_xp for q in accepts_here) * 0.7
                + sum(q.chain_xp for q in vendors_here) * 1.1
            )
            if value > 0:
                score = value / ((d * 2.5) ** 1.3 + 0.04)
                candidates.append((score, "hub", h))

        if not candidates:
            # If any quests remain gated only by simulated level, bump sim_level once to unlock them
            remaining = [
                q for q in quests.values()
                if q.id not in completed and q.id not in active and prereqs_met(q, completed)
            ]
            if remaining and sim_level < max_level:
                sim_level += 1
                continue
            break

        candidates.sort(key=lambda c: c[0], reverse=True)
        _, ctype, payload = candidates[0]

        if ctype == "hub":
            run_hub_at(payload)
        else:
            comp, wp = payload
            tasks: list[dict[str, Any]] = []
            for q, is_ia, obj_indices in sorted(comp, key=lambda x: (x[0].quest_level, x[0].id, x[2] or ())):
                if is_ia:
                    item_label = (
                        f"Loot & use [{q.starter_name}]"
                        if q.starter_name == q.name
                        else f"Loot & use [{q.starter_name}] ({q.name})"
                    )
                    t: dict[str, Any] = {
                        "type": "accept",
                        "questId": q.id,
                        "itemId": q.starter_id,
                        "label": item_label,
                    }
                    if q.starter_arrow_label and q.starter_arrow_label != item_label:
                        t["arrowLabel"] = q.starter_arrow_label
                    if q.starter_pos:
                        twp: dict[str, Any] = {"mapId": map_id, "x": q.starter_pos[0], "y": q.starter_pos[1]}
                        if q.starter_spots:
                            twp["spots"] = [[s[0], s[1]] for s in q.starter_spots]
                        t["waypoint"] = twp
                    if q.starter_npcs:
                        t["npcIds"] = sorted(q.starter_npcs)[:12]
                    if is_optional_item_accept(q):
                        t["optional"] = True
                        if q.quest_level > 0:
                            t["questLevel"] = q.quest_level
                        t["chainXp"] = max(q.chain_total_xp, q.xp, 0)
                        t["chainTimeSec"] = max(90, q.chain_len * 60)
                    oi = make_only_if(q, faction, include_prereqs=True, skip_grey=skip_grey)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    active.add(q.id)
                    refresh_ready(q)
                elif obj_indices is not None:
                    oi = make_only_if(q, faction, skip_grey=skip_grey)
                    if q.id in opt_chain_qids:
                        oi = add_quests_active(oi, q.id)
                    obj_by_order = {o.obj_order: o for o in q.objectives}
                    for obj_order in obj_indices:
                        o = obj_by_order.get(obj_order)
                        if not o:
                            continue
                        t = {
                            "type": "complete",
                            "questId": q.id,
                            "objIndex": o.obj_order,
                            "label": o.label or f"Complete [{q.name}]",
                        }
                        if o.arrow_label and o.arrow_label != t["label"]:
                            t["arrowLabel"] = o.arrow_label
                        if o.centroid:
                            twp = {"mapId": map_id, "x": o.centroid[0], "y": o.centroid[1]}
                            if o.spots:
                                twp["spots"] = [[s[0], s[1]] for s in o.spots]
                            t["waypoint"] = twp
                        if o.target_npcs:
                            t["npcIds"] = sorted(o.target_npcs)[:6]
                        if oi:
                            t["onlyIf"] = dict(oi)
                        tasks.append(t)
                    camp_done.add((q.id, obj_indices))
                    refresh_ready(q)
                else:
                    t = {
                        "type": "complete",
                        "questId": q.id,
                        "label": q.objectives[0].label if len(q.objectives) == 1 else f"Complete [{q.name}]",
                    }
                    if len(q.objectives) == 1:
                        albl = q.objectives[0].arrow_label
                        if albl and albl != t["label"]:
                            t["arrowLabel"] = albl
                    elif len(q.objectives) > 1:
                        obj_labels = [o.label for o in q.objectives if o.label]
                        if obj_labels:
                            t["objectives"] = obj_labels
                        obj_arrow_labels = [o.arrow_label or o.label for o in q.objectives]
                        if obj_arrow_labels and obj_arrow_labels != obj_labels:
                            t["objectiveArrowLabels"] = obj_arrow_labels
                        comb_arrow = combine_effort_labels(obj_arrow_labels)
                        if comb_arrow and comb_arrow != t["label"]:
                            t["arrowLabel"] = comb_arrow
                        obj_wps: list[dict[str, Any]] = []
                        for o in q.objectives:
                            if o.centroid:
                                owp: dict[str, Any] = {"mapId": map_id, "x": o.centroid[0], "y": o.centroid[1]}
                                if o.spots:
                                    owp["spots"] = [[s[0], s[1]] for s in o.spots]
                                obj_wps.append(owp)
                        if len(obj_wps) == len(q.objectives):
                            t["objectiveWaypoints"] = obj_wps
                    if q.camp_centroid:
                        twp = {"mapId": map_id, "x": q.camp_centroid[0], "y": q.camp_centroid[1]}
                        if q.camp_spots:
                            twp["spots"] = [[s[0], s[1]] for s in q.camp_spots]
                        t["waypoint"] = twp
                    if q.target_npcs:
                        t["npcIds"] = sorted(q.target_npcs)[:6]
                    oi = make_only_if(q, faction, skip_grey=skip_grey)
                    if q.id in opt_chain_qids:
                        oi = add_quests_active(oi, q.id)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    camp_done.add((q.id, None))
                    refresh_ready(q)

            if len(comp) > 1:
                merged_step_count += 1
                step_title = f"{comp[0][0].name} (+{len(comp) - 1} merged)"
            else:
                step_title = comp[0][0].name

            pos = (wp["x"], wp["y"])
            steps.append({
                "id": next_step_id(),
                "title": step_title,
                "waypoint": wp,
                "tasks": tasks,
            })

    guide: dict[str, Any] = {
        "schemaVersion": 1,
        "id": guide_id,
        "title": title,
        "faction": faction,
        "races": [race] if race else None,
        "classes": None,
        "minLevel": min_level,
        "maxLevel": max_level,
        "nextGuide": next_guide,
        "meta": {
            "gameBuild": "1.60.1",
            "interfaceVersion": 16001,
            "questieDbCommit": meta_rows.get("questiedb_commit", "unknown"),
            "compiledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
        "steps": steps,
    }
    prof_attached = attach_profession_quests(
        guide, prof_quests, map_id, faction, skip_grey=skip_grey, allow_ah=allow_ah
    )
    cls_attached = attach_class_quests(
        guide, class_quests, map_id, faction, skip_grey=skip_grey, allow_ah=allow_ah
    )
    cz_attached = attach_cross_zone_pickups(
        guide, cross_zone_pickups, map_id, skip_grey=skip_grey, hub_merge_dist=HUB_MERGE_DIST
    )
    fz_attached = attach_foreign_zone_objectives(
        guide, foreign_zone_objectives, map_id, camp_merge_dist=CAMP_MERGE_DIST
    )
    annotate_ux_notes([guide], {qid: q.name for qid, q in quests.items()})
    if player_class:
        guide["classes"] = [player_class]
    validate_guide(guide)
    if metrics_out is not None:
        metrics_out.update(
            {
                "kind": "zone",
                "solver": "greedy",
                "guide_ids": [guide["id"]],
                "lowering_stats": {
                    "completed": len(completed),
                    "total_quests": len(quests),
                    "merged_camp_steps": merged_step_count,
                    "dungeon_pickups": len(picked_dungeon_qids),
                    "final_sim_level": sim_level,
                },
                "attachments": {
                    "profession": prof_attached,
                    "class": cls_attached,
                    "cross_zone_pickups": cz_attached,
                    "foreign_zone_objectives": fz_attached,
                },
            }
        )
    prof_info = f", {prof_attached} profession quests tagged" if prof_attached else ""
    cls_info = f", {cls_attached} class quests tagged" if cls_attached else ""
    cz_info = f", {cz_attached} cross-zone pickups" if cz_attached else ""
    fz_info = f", {fz_attached} foreign-zone objectives" if fz_attached else ""
    print(
        f"Compiled '{title}': {len(guide['steps'])} steps, {len(completed)}/{len(quests)} quests completed "
        f"({merged_step_count} merged camp steps, {len(picked_dungeon_qids)} optional dungeon pickups{cz_info}{fz_info}{prof_info}{cls_info}, final sim level {sim_level})"
    )
    return guide


def compile_multi_zone_guides(
    db_path: Path,
    map_ids: list[int],
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    guide_id_prefix: str,
    next_guide: str | None = None,
    accumulate_dungeons: bool = True,
    include_cross_zone_pickups: bool = True,
    include_foreign_zone_objectives: bool = True,
    allow_ah: bool = False,
    skip_grey: bool = True,
    allow_death_skips: bool = False,
    start_map_id: int | None = None,
    ils_iterations: int = 8,
    transit_override_sec: float | None = None,
    player_class: str | None = None,
    metrics_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Compile a multi-zone bracket via SOP and auto-split into chained per-visit guides.

    The SOP solver routes across all zones in `map_ids` simultaneously using real Classic
    XP progression and inter-zone transit costs, naturally splitting zones when a level wall
    makes switching zones cheaper than eating orange/red penalties.
    """
    if not map_ids:
        raise ValueError("map_ids must be non-empty")

    conn = sqlite3.connect(str(db_path))
    meta_rows = dict(conn.execute("SELECT key, value FROM ingest_meta").fetchall())

    zone_quests: dict[int, dict[int, QuestInfo]] = {}
    zone_prof_quests: dict[int, dict[int, QuestInfo]] = {}
    zone_class_quests: dict[int, dict[int, QuestInfo]] = {}
    dungeon_pickups_by_map: dict[int, list[dict[str, Any]]] = {}
    cross_zone_pickups_by_map: dict[int, list[dict[str, Any]]] = {}
    foreign_zone_objs_by_map: dict[int, list[dict[str, Any]]] = {}
    class_trainers_by_map: dict[int, list[dict[str, Any]]] = {}
    zone_graveyards: dict[int, list[tuple[float, float]]] = {}

    all_loaded_qids: set[int] = set()
    for mid in map_ids:
        q_all = load_zone_quests(
            conn, mid, faction, race, min_level, max_level, allow_ah=allow_ah, player_class=player_class
        )
        all_loaded_qids.update(q_all.keys())
        q_main, q_prof = partition_profession_quests(q_all)
        if player_class:
            q_cls: dict[int, QuestInfo] = {}
        else:
            q_main, q_cls = partition_class_quests(q_main)
        if q_main:
            zone_quests[mid] = q_main
        if q_prof:
            zone_prof_quests[mid] = q_prof
        if q_cls:
            zone_class_quests[mid] = q_cls
        dungeon_pickups_by_map[mid] = (
            load_dungeon_pickups(conn, mid, faction, race, max_level, player_class=player_class)
            if accumulate_dungeons
            else []
        )
        class_trainers_by_map[mid] = load_class_trainers(conn, mid, faction, player_class=player_class)
        if allow_death_skips:
            zone_graveyards[mid] = load_graveyards(conn, mid)

    # Pull in cross-map quests whose starter and finisher are on different maps within map_ids
    cross_map_prof_quests: dict[int, QuestInfo] = {}
    cross_map_class_quests: dict[int, QuestInfo] = {}
    if len(map_ids) > 1:
        cross_map_all = load_cross_map_quests(
            conn, map_ids, faction, race, min_level, max_level, all_loaded_qids,
            allow_ah=allow_ah, player_class=player_class,
        )
        if cross_map_all:
            cm_main, cm_prof = partition_profession_quests(cross_map_all)
            if player_class:
                cm_cls: dict[int, QuestInfo] = {}
            else:
                cm_main, cm_cls = partition_class_quests(cm_main)
            all_loaded_qids.update(cross_map_all.keys())
            for qid, q in cm_main.items():
                s_mid = q.starter_map_id or map_ids[0]
                zone_quests.setdefault(s_mid, {})[qid] = q
            cross_map_prof_quests.update(cm_prof)
            cross_map_class_quests.update(cm_cls)

    for mid in map_ids:
        cross_zone_pickups_by_map[mid] = (
            load_cross_zone_pickups(
                conn, mid, faction, race, min_level, max_level, all_loaded_qids, player_class=player_class
            )
            if include_cross_zone_pickups
            else []
        )
        foreign_zone_objs_by_map[mid] = (
            load_foreign_zone_objectives(
                conn, mid, faction, race, min_level, max_level, all_loaded_qids, player_class=player_class
            )
            if include_foreign_zone_objectives
            else []
        )

    # Restore cross-zone prerequisites between quests present in the combined multi-zone pool
    # and clean external_prereq_* for any prerequisites now satisfied in-tour.
    q_by_id = {qid: q for qdict in zone_quests.values() for qid, q in qdict.items()}
    all_qids = set(q_by_id.keys())
    side_q_by_id: dict[int, QuestInfo] = {}
    for qdict in zone_prof_quests.values():
        side_q_by_id.update(qdict)
    for qdict in zone_class_quests.values():
        side_q_by_id.update(qdict)
    side_q_by_id.update(cross_map_prof_quests)
    side_q_by_id.update(cross_map_class_quests)
    all_combined_qids = all_qids | set(side_q_by_id.keys())
    if all_combined_qids and (len(zone_quests) > 1 or cross_map_prof_quests or cross_map_class_quests):
        raw_single_mz: dict[int, list[int]] = defaultdict(list)
        raw_group_mz: dict[int, list[int]] = defaultdict(list)
        raw_exclusive_mz: dict[int, list[int]] = defaultdict(list)
        for qid, ptype, tid in conn.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
            if qid in all_combined_qids:
                if ptype == "single":
                    raw_single_mz[qid].append(tid)
                elif ptype == "group":
                    raw_group_mz[qid].append(tid)
                elif ptype == "exclusive":
                    raw_exclusive_mz[qid].append(tid)
        if len(zone_quests) > 1 and all_qids:
            for qid, qi in q_by_id.items():
                in_single = [p for p in raw_single_mz[qid] if p in all_qids]
                ext_single = [p for p in raw_single_mz[qid] if p not in all_qids]
                in_group = [p for p in raw_group_mz[qid] if p in all_qids]
                ext_group = [p for p in raw_group_mz[qid] if p not in all_qids]
                qi.prereq_single = in_single
                qi.prereq_group = in_group
                qi.external_prereq_single = ext_single if not in_single else []
                qi.external_prereq_group = ext_group
                qi.exclusive_to = [p for p in raw_exclusive_mz[qid] if p in all_qids]
            _recompute_chain_metrics(q_by_id)
        if side_q_by_id:
            for qid, qi in side_q_by_id.items():
                in_single = [p for p in raw_single_mz[qid] if p in all_combined_qids]
                ext_single = [p for p in raw_single_mz[qid] if p not in all_combined_qids]
                in_group = [p for p in raw_group_mz[qid] if p in all_combined_qids]
                ext_group = [p for p in raw_group_mz[qid] if p not in all_combined_qids]
                qi.prereq_single = in_single
                qi.prereq_group = in_group
                qi.external_prereq_single = ext_single if not in_single else []
                qi.external_prereq_group = ext_group
                qi.exclusive_to = [p for p in raw_exclusive_mz[qid] if p in all_combined_qids]
            _recompute_chain_metrics(side_q_by_id)

    conn.close()

    if not zone_quests:
        raise RuntimeError(f"No quests found for map_ids={map_ids}, faction={faction}, levels={min_level}..{max_level}")

    # Propagate dungeon pickup levels into their in-zone prerequisite chains
    for mid, q_main in zone_quests.items():
        for dp in dungeon_pickups_by_map.get(mid, []):
            dp_lvl = dp["questLevel"]
            req_ids = (dp["onlyIf"] or {}).get("questsCompleted", [])
            stack = [pid for pid in req_ids if pid in q_main]
            seen_p: set[int] = set(stack)
            while stack:
                pid = stack.pop()
                pq = q_main[pid]
                if dp_lvl > pq.chain_max_level:
                    pq.chain_max_level = dp_lvl
                for prev_id in pq.prereq_single + pq.prereq_group:
                    if prev_id in q_main and prev_id not in seen_p:
                        seen_p.add(prev_id)
                        stack.append(prev_id)

    graph = build_multi_zone_graph(
        zone_quests,
        hub_merge_dist=HUB_MERGE_DIST,
        camp_merge_dist=CAMP_MERGE_DIST,
        zone_graveyards=zone_graveyards if allow_death_skips else None,
        transit_override_sec=transit_override_sec,
    )
    tour, metrics = solve_zone_sop(
        graph,
        start_level=min_level,
        ils_iterations=ils_iterations,
        start_map_id=start_map_id,
    )
    lowered = lower_multi_zone_tour(
        graph,
        tour,
        faction=faction,
        race=race,
        min_level=min_level,
        max_level=max_level,
        guide_id_prefix=guide_id_prefix,
        next_guide=next_guide,
        meta_rows=meta_rows,
        dungeon_pickups_by_map=dungeon_pickups_by_map,
        class_trainers_by_map=class_trainers_by_map,
        allow_ah=allow_ah,
        skip_grey=skip_grey,
        make_only_if_fn=make_only_if,
        overlap_waypoint_fn=overlap_waypoint,
        max_non_grey_level_fn=max_non_grey_level,
        hub_merge_dist=HUB_MERGE_DIST,
        trainer_hub_dist=TRAINER_HUB_DIST,
        capital_ui_maps=CAPITAL_UI_MAPS,
    )

    # Attach profession, cross-zone, and foreign-zone tasks on the first visit to each map
    attached_maps: set[int] = set()
    guides: list[dict[str, Any]] = []
    lowered_parts: list[tuple[int, dict[str, Any]]] = []
    for mid, guide, stats in lowered:
        if mid not in attached_maps:
            attached_maps.add(mid)
            attach_profession_quests(
                guide, zone_prof_quests.get(mid, {}), mid, faction, skip_grey=skip_grey, allow_ah=allow_ah
            )
            attach_class_quests(
                guide, zone_class_quests.get(mid, {}), mid, faction, skip_grey=skip_grey, allow_ah=allow_ah
            )
            attach_cross_zone_pickups(
                guide, cross_zone_pickups_by_map.get(mid, []), mid, skip_grey=skip_grey, hub_merge_dist=HUB_MERGE_DIST
            )
            attach_foreign_zone_objectives(
                guide, foreign_zone_objs_by_map.get(mid, []), mid, camp_merge_dist=CAMP_MERGE_DIST
            )
        if player_class:
            guide["classes"] = [player_class]
        guides.append(guide)
        lowered_parts.append((mid, guide))

    # Attach cross-map profession/class quests across the matching-map guide parts in visit order
    if cross_map_prof_quests:
        attach_profession_quests_across_parts(
            lowered_parts, cross_map_prof_quests, faction, skip_grey=skip_grey, allow_ah=allow_ah
        )
    if cross_map_class_quests:
        attach_profession_quests_across_parts(
            lowered_parts, cross_map_class_quests, faction, skip_grey=skip_grey, allow_ah=allow_ah
        )

    annotate_ux_notes(guides, {qid: q.name for qid, q in graph.quests.items()})
    for guide in guides:
        validate_guide(guide)

    seg_summary = " -> ".join(f"{g['title']} ({len(g['steps'])} steps)" for g in guides)
    timed_info = f", {metrics.timed_overflows} timed overflows" if metrics.timed_overflows else ""
    if metrics_out is not None:
        metrics_out.update(
            {
                "kind": "multi_zone",
                "solver": "sop",
                "guide_ids": [g["id"] for g in guides],
                "solver_metrics": asdict(metrics),
                "total_quests": len(graph.quests),
                "parts": len(guides),
            }
        )
    print(
        f"Compiled multi-zone '{guide_id_prefix}' [SOP]: {len(guides)} parts [{seg_summary}], "
        f"{len(graph.quests)} quests, travel {metrics.travel_yards:.0f} yds / {metrics.hub_visits} hubs{timed_info}, "
        f"final sim level {metrics.final_level}"
    )
    return guides


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile a WoW: Forever zone guide.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--map-id", type=int, default=None, help="Single ui_map_id to compile.")
    parser.add_argument(
        "--map-ids",
        type=str,
        default=None,
        help="Comma-separated ui_map_ids for multi-zone SOP compilation with auto-splitting (e.g. 1436,1439).",
    )
    parser.add_argument(
        "--any-start-zone",
        action="store_true",
        help="With --map-ids, let the SOP solver choose the globally optimal starting zone instead of pinning to the first map_id.",
    )
    parser.add_argument("--faction", choices=("Alliance", "Horde"), required=True)
    parser.add_argument("--race", type=str, default=None)
    parser.add_argument("--class", dest="player_class", type=str, default=None)
    parser.add_argument("--min-level", type=int, default=1)
    parser.add_argument("--max-level", type=int, default=12)
    parser.add_argument("--id", required=True)
    parser.add_argument("--title", default=None)
    parser.add_argument("--next-guide", type=str, default=None)
    parser.add_argument("--no-dungeon-pickups", action="store_true", help="Disable optional dungeon quest accumulation at outdoor hubs.")
    parser.add_argument("--no-cross-zone-pickups", action="store_true", help="Disable optional cross-zone pickup quests (e.g. Cozy Sleeping Bag, zone-exit deliveries).")
    parser.add_argument("--no-foreign-zone-objectives", action="store_true", help="Disable conditional in-zone objectives for quests started/turned in elsewhere (e.g. Humble Beginnings).")
    parser.add_argument("--allow-ah", action="store_true", help="Include crafted/AH-only quests with an optional shopping list step.")
    parser.add_argument("--include-grey", action="store_true", help="Do not emit maxLevel grey-quest guards (e.g. for completionist or rep guides).")
    parser.add_argument("--solver", choices=("greedy", "sop"), default="sop", help="Routing solver backend (default: sop).")
    parser.add_argument("--allow-death-skips", action="store_true", help="Allow level <=10 Spirit Healer death-skip edges (SOP solver only).")
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--out-lua", type=Path, default=None)
    parser.add_argument("--no-lua", action="store_true", help="Skip emitting and verifying Lua guide output.")
    parser.add_argument("--metrics-out", type=Path, default=None, help="Optional path to write compiler/solver metrics JSON sidecar.")
    args = parser.parse_args()

    t0 = time.perf_counter()
    metrics_payload: dict[str, Any] = {}

    if args.map_ids:
        map_ids = [int(tok.strip()) for tok in args.map_ids.split(",") if tok.strip()]
        guides = compile_multi_zone_guides(
            db_path=args.db,
            map_ids=map_ids,
            faction=args.faction,
            race=args.race,
            min_level=args.min_level,
            max_level=args.max_level,
            guide_id_prefix=args.id,
            next_guide=args.next_guide,
            accumulate_dungeons=not args.no_dungeon_pickups,
            include_cross_zone_pickups=not args.no_cross_zone_pickups,
            include_foreign_zone_objectives=not args.no_foreign_zone_objectives,
            allow_ah=args.allow_ah,
            skip_grey=not args.include_grey,
            allow_death_skips=args.allow_death_skips,
            start_map_id=None if args.any_start_zone else map_ids[0],
            player_class=args.player_class,
            metrics_out=metrics_payload,
        )
        compile_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        metrics_payload["compile_ms"] = compile_ms
        json_dir = args.out_json if args.out_json is not None else (REPO_ROOT / "build" / "guides")
        lua_dir = args.out_lua if args.out_lua is not None else (REPO_ROOT / "addon" / "Guides")
        json_dir.mkdir(parents=True, exist_ok=True)
        # Prune stale multi-zone parts from earlier compiles of the same prefix
        for stale in json_dir.glob(f"{args.id}_p*.json"):
            stale.unlink(missing_ok=True)
        if not args.no_lua:
            lua_dir.mkdir(parents=True, exist_ok=True)
            for stale in lua_dir.glob(f"{args.id}_p*.lua"):
                stale.unlink(missing_ok=True)
        for g in guides:
            gid = g["id"]
            oj = json_dir / f"{gid}.json"
            oj.write_text(json.dumps(g, indent=2) + "\n", encoding="utf-8")
            if not args.no_lua:
                ol = lua_dir / f"{gid}.lua"
                lua_src = emit_lua(g)
                ol.write_text(lua_src, encoding="utf-8")
                verify_lua_syntax(ol)
                print(f"Wrote {oj} and {ol} ({len(lua_src):,} bytes, Lua 5.1 verified)")
            else:
                print(f"Wrote {oj}")
        if args.metrics_out is not None:
            args.metrics_out.parent.mkdir(parents=True, exist_ok=True)
            args.metrics_out.write_text(json.dumps(metrics_payload, indent=2) + "\n", encoding="utf-8")
        return

    if args.map_id is None:
        parser.error("Either --map-id or --map-ids is required.")
    if not args.title:
        parser.error("--title is required when compiling a single --map-id.")

    if args.out_json is None:
        out_json = REPO_ROOT / "build" / "guides" / f"{args.id}.json"
    elif args.out_json.is_dir():
        out_json = args.out_json / f"{args.id}.json"
    else:
        out_json = args.out_json

    if args.out_lua is None:
        out_lua = REPO_ROOT / "addon" / "Guides" / f"{args.id}.lua"
    elif args.out_lua.is_dir():
        out_lua = args.out_lua / f"{args.id}.lua"
    else:
        out_lua = args.out_lua

    guide = compile_zone_guide(
        db_path=args.db,
        map_id=args.map_id,
        faction=args.faction,
        race=args.race,
        min_level=args.min_level,
        max_level=args.max_level,
        guide_id=args.id,
        title=args.title,
        next_guide=args.next_guide,
        accumulate_dungeons=not args.no_dungeon_pickups,
        include_cross_zone_pickups=not args.no_cross_zone_pickups,
        include_foreign_zone_objectives=not args.no_foreign_zone_objectives,
        allow_ah=args.allow_ah,
        skip_grey=not args.include_grey,
        solver=args.solver,
        allow_death_skips=args.allow_death_skips,
        player_class=args.player_class,
        metrics_out=metrics_payload,
    )
    compile_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    metrics_payload["compile_ms"] = compile_ms

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(guide, indent=2) + "\n", encoding="utf-8")

    if not args.no_lua:
        lua_src = emit_lua(guide)
        out_lua.parent.mkdir(parents=True, exist_ok=True)
        out_lua.write_text(lua_src, encoding="utf-8")
        verify_lua_syntax(out_lua)
        print(f"Wrote {out_json} and {out_lua} ({len(lua_src):,} bytes, Lua 5.1 verified)")
    else:
        print(f"Wrote {out_json}")

    if args.metrics_out is not None:
        args.metrics_out.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_out.write_text(json.dumps(metrics_payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
