#!/usr/bin/env python3
"""Compile a full-coverage WoW: Forever dungeon guide (prereqs -> pickups -> run -> turn-ins).

Works for any dungeon in build/forever.sqlite (e.g. Deadmines, Wailing Caverns, Stockade, etc.).

Usage:
    python3 pipeline/compile/dungeon_compiler.py --dungeon Deadmines --faction Alliance
    python3 pipeline/compile/dungeon_compiler.py --dungeon 1581 --faction Alliance --race Human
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from compiler import (
    CAPITAL_UI_MAPS,
    DEFAULT_DB,
    HUB_MERGE_DIST,
    REPO_ROOT,
    class_matches,
    decode_classes,
    decode_races,
    dist,
    is_friendly_vendor,
    is_non_hostile_npc,
    load_class_trainers,
    primary_cluster,
    race_matches,
)
from effort import (
    combine_effort_labels,
    make_item_accept_effort_label,
    make_objective_effort_label,
)
from emitter import emit_lua, validate_guide, verify_lua_syntax


@dataclass
class DungeonQuest:
    id: int
    name: str
    required_level: int
    quest_level: int
    required_races: int
    required_classes: int
    faction: str
    xp: int
    is_dungeon_quest: bool
    prereq_single: list[int] = field(default_factory=list)
    prereq_group: list[int] = field(default_factory=list)
    starter_type: str | None = None
    starter_id: int | None = None
    starter_name: str | None = None
    starter_map: int | None = None
    starter_pos: tuple[float, float] | None = None
    finisher_type: str | None = None
    finisher_id: int | None = None
    finisher_name: str | None = None
    finisher_map: int | None = None
    finisher_pos: tuple[float, float] | None = None
    obj_map: int | None = None
    obj_pos: tuple[float, float] | None = None
    obj_spots: list[tuple[float, float]] = field(default_factory=list)
    obj_label: str | None = None
    obj_arrow_label: str = ""
    starter_arrow_label: str = ""
    is_auto_complete: bool = False


def resolve_dungeon(conn: sqlite3.Connection, query: str) -> tuple[int, str, int | None, float | None, float | None, set[int]]:
    cur = conn.cursor()
    row = None
    if query.isdigit():
        row = cur.execute(
            "SELECT area_id, name, entrance_ui_map_id, entrance_x, entrance_y FROM dungeons WHERE area_id = ?",
            (int(query),),
        ).fetchone()
    if not row:
        rows = cur.execute(
            "SELECT area_id, name, entrance_ui_map_id, entrance_x, entrance_y FROM dungeons WHERE LOWER(name) LIKE ? ORDER BY LENGTH(name)",
            (f"%{query.lower()}%",),
        ).fetchall()
        if rows:
            row = rows[0]
    if not row:
        raise ValueError(f"Dungeon not found for query: {query!r}")

    area_id, name, ent_map, ent_x, ent_y = row
    aliases = {
        r[0]
        for r in cur.execute("SELECT alias_area_id FROM dungeon_area_aliases WHERE dungeon_area_id = ?", (area_id,))
    }
    aliases.add(area_id)
    return area_id, name, ent_map, ent_x, ent_y, aliases


def best_spawn_for_entity(
    spawns_by_map: dict[int, list[tuple[float, float]]],
    preferred_maps: list[int | None],
    dungeon_maps: set[int],
) -> tuple[int | None, tuple[float, float] | None, list[tuple[float, float]]]:
    """Pick the best outdoor map + cluster for an NPC/object (fallback to dungeon map if inside)."""
    if not spawns_by_map:
        return None, None, []
    for pm in preferred_maps:
        if pm and pm in spawns_by_map:
            c, spots = primary_cluster(spawns_by_map[pm])
            if c:
                return pm, c, spots
    outdoor = [(m, pts) for m, pts in spawns_by_map.items() if m not in dungeon_maps]
    pool = outdoor if outdoor else list(spawns_by_map.items())
    pool.sort(key=lambda kv: len(kv[1]), reverse=True)
    m, pts = pool[0]
    c, spots = primary_cluster(pts)
    return m, c, spots


def make_dq_only_if(q: DungeonQuest, faction: str, include_prereqs: bool = False) -> dict[str, Any] | None:
    cond: dict[str, Any] = {}
    cls = decode_classes(q.required_classes)
    if cls:
        cond["classes"] = cls
    races = decode_races(q.required_races, faction)
    if races:
        cond["races"] = races
    if include_prereqs:
        req = list(q.prereq_group)
        if len(q.prereq_single) == 1 and q.prereq_single[0] not in req:
            req.append(q.prereq_single[0])
        if req:
            cond["questsCompleted"] = sorted(req)
    return cond or None


def compile_dungeon_guide(
    db_path: Path,
    dungeon_query: str,
    faction: str,
    race: str | None = None,
    player_class: str | None = None,
    guide_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    meta_rows = dict(cur.execute("SELECT key, value FROM ingest_meta").fetchall())

    dung_area_id, dung_name, ent_map, ent_x, ent_y, dung_aliases = resolve_dungeon(conn, dungeon_query)
    dungeon_ui_maps = {
        r[0]
        for r in cur.execute(
            f"SELECT ui_map_id FROM area_to_uimap WHERE area_id IN ({','.join('?' for _ in dung_aliases)})",
            tuple(dung_aliases),
        )
        if r[0] and r[0] > 0
    }

    # 1. Pull all dungeon quests for this dungeon
    placeholders = ",".join("?" for _ in dung_aliases)
    dung_rows = cur.execute(
        f"""
        SELECT id, name, COALESCE(required_level, 1), COALESCE(quest_level, 1),
               COALESCE(required_races, 0), COALESCE(required_classes, 0),
               faction, xp, COALESCE(special_flags, 0)
        FROM quests
        WHERE zone_or_sort IN ({placeholders})
          AND faction IN (?, 'Both')
          AND (COALESCE(special_flags, 0) & 1) = 0
        """,
        (*dung_aliases, faction),
    ).fetchall()

    dungeon_qids: set[int] = set()
    for r in dung_rows:
        qid, _, _, _, req_races, req_classes, _, xp, _ = r
        # Include untraced custom dungeon quests (xp IS NULL) as well as xp > 0; skip explicit xp == 0
        if race_matches(req_races, faction, race) and class_matches(req_classes, player_class) and (xp is None or xp > 0):
            dungeon_qids.add(qid)

    if not dungeon_qids:
        conn.close()
        raise RuntimeError(f"No {faction} quests found for dungeon '{dung_name}' (area {dung_area_id})")

    # 2. Recursively collect all outdoor prerequisite quests needed to unlock dungeon_qids
    all_prereqs_single: dict[int, list[int]] = defaultdict(list)
    all_prereqs_group: dict[int, list[int]] = defaultdict(list)
    for qid, ptype, tid in cur.execute("SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"):
        if ptype == "single":
            all_prereqs_single[qid].append(tid)
        elif ptype == "group":
            all_prereqs_group[qid].append(tid)

    all_q_meta = {
        r[0]: r
        for r in cur.execute(
            """
            SELECT id, name, COALESCE(required_level, 1), COALESCE(quest_level, 1),
                   COALESCE(required_races, 0), COALESCE(required_classes, 0),
                   faction, COALESCE(xp, 0), ui_map_id, objectives_text_json
            FROM quests
            """
        ).fetchall()
    }

    needed_qids: set[int] = set(dungeon_qids)
    queue = list(dungeon_qids)
    while queue:
        cur_qid = queue.pop()
        for tid in all_prereqs_group.get(cur_qid, ()):
            if tid not in needed_qids and tid in all_q_meta:
                meta = all_q_meta[tid]
                if meta[6] in (faction, "Both") and race_matches(meta[4], faction, race) and class_matches(meta[5], player_class):
                    needed_qids.add(tid)
                    queue.append(tid)
        singles = all_prereqs_single.get(cur_qid, ())
        if singles and not any(s in needed_qids for s in singles):
            # Pick the first compatible single-prereq alternative
            for tid in singles:
                if tid in all_q_meta:
                    meta = all_q_meta[tid]
                    if meta[6] in (faction, "Both") and race_matches(meta[4], faction, race) and class_matches(meta[5], player_class):
                        needed_qids.add(tid)
                        queue.append(tid)
                        break

    # 3. Resolve NPCs, objects, spawns, starters, finishers, objectives for needed_qids
    npc_names: dict[int, str | None] = {}
    npc_friendly: dict[int, str | None] = {}
    npc_flags_map: dict[int, int] = {}
    for nid, nname, friendly, nflags in cur.execute("SELECT id, name, friendly_to_faction, COALESCE(npc_flags, 0) FROM npcs"):
        npc_names[nid] = nname
        npc_friendly[nid] = friendly
        npc_flags_map[nid] = int(nflags or 0)
    obj_names = dict(cur.execute("SELECT id, name FROM objects").fetchall())
    item_names = dict(cur.execute("SELECT id, name FROM items").fetchall())

    npc_spawns: dict[int, dict[int, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for nid, uimap, x, y in cur.execute("SELECT npc_id, ui_map_id, x, y FROM npc_spawns WHERE ui_map_id IS NOT NULL"):
        npc_spawns[nid][uimap].append((x, y))

    obj_spawns: dict[int, dict[int, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for oid, uimap, x, y in cur.execute("SELECT object_id, ui_map_id, x, y FROM object_spawns WHERE ui_map_id IS NOT NULL"):
        obj_spawns[oid][uimap].append((x, y))

    item_npc_drops: dict[int, list[int]] = defaultdict(list)
    for iid, sid in cur.execute("SELECT item_id, source_id FROM item_drops WHERE source_type = 'npc'"):
        item_npc_drops[iid].append(sid)

    item_vendors: dict[int, list[int]] = defaultdict(list)
    for iid, vid in cur.execute("SELECT item_id, npc_id FROM item_vendors"):
        item_vendors[iid].append(vid)

    n_placeholders = ",".join("?" for _ in needed_qids)
    starters: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, stype, eid in cur.execute(
        f"SELECT quest_id, starter_type, entity_id FROM quest_starters WHERE quest_id IN ({n_placeholders})",
        tuple(needed_qids),
    ):
        starters[qid].append((stype, eid))

    finishers: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, ftype, eid in cur.execute(
        f"SELECT quest_id, finisher_type, entity_id FROM quest_finishers WHERE quest_id IN ({n_placeholders})",
        tuple(needed_qids),
    ):
        finishers[qid].append((ftype, eid))

    raw_objs: dict[int, list[tuple]] = defaultdict(list)
    for row in cur.execute(
        f"SELECT quest_id, obj_order, obj_type, entity_id, text, extra_json FROM quest_objectives WHERE quest_id IN ({n_placeholders}) ORDER BY quest_id, obj_order",
        tuple(needed_qids),
    ):
        raw_objs[row[0]].append(row)

    capital_trainers: dict[int, list[dict[str, Any]]] = {
        m: load_class_trainers(conn, m, faction, player_class=player_class) for m in CAPITAL_UI_MAPS
    }

    conn.close()

    qmap: dict[int, DungeonQuest] = {}
    for qid in needed_qids:
        _, name, req_lvl, q_lvl, req_races, req_classes, q_fac, xp, q_uimap, obj_text_json = all_q_meta[qid]
        dq = DungeonQuest(
            id=qid,
            name=name or f"Quest {qid}",
            required_level=req_lvl,
            quest_level=q_lvl,
            required_races=req_races,
            required_classes=req_classes,
            faction=q_fac,
            xp=xp,
            is_dungeon_quest=(qid in dungeon_qids),
            prereq_single=[p for p in all_prereqs_single.get(qid, ()) if p in needed_qids],
            prereq_group=[p for p in all_prereqs_group.get(qid, ()) if p in needed_qids],
        )

        # Starter
        for stype, eid in starters[qid]:
            if stype == "npc" and npc_spawns.get(eid):
                m, c, _ = best_spawn_for_entity(npc_spawns[eid], [q_uimap, ent_map], dungeon_ui_maps)
                dq.starter_type, dq.starter_id, dq.starter_name, dq.starter_map, dq.starter_pos = stype, eid, npc_names.get(eid), m, c
                break
            if stype == "object" and obj_spawns.get(eid):
                m, c, _ = best_spawn_for_entity(obj_spawns[eid], [q_uimap, ent_map], dungeon_ui_maps)
                dq.starter_type, dq.starter_id, dq.starter_name, dq.starter_map, dq.starter_pos = stype, eid, obj_names.get(eid), m, c
                break
            if stype == "item":
                merged_spawns: dict[int, list[tuple[float, float]]] = defaultdict(list)
                for nid in item_npc_drops.get(eid, ()):
                    for mm, pts in npc_spawns.get(nid, {}).items():
                        merged_spawns[mm].extend(pts)
                m, c, _ = best_spawn_for_entity(merged_spawns, [q_uimap, ent_map], dungeon_ui_maps)
                dq.starter_type, dq.starter_id, dq.starter_name, dq.starter_map, dq.starter_pos = stype, eid, item_names.get(eid), m, c
                dq.starter_arrow_label = make_item_accept_effort_label(
                    dq.starter_name or dq.name,
                    [npc_names.get(nid, "") for nid in item_npc_drops.get(eid, ())],
                )
                break

        # Finisher
        for ftype, eid in finishers[qid]:
            if ftype == "npc" and npc_spawns.get(eid):
                m, c, _ = best_spawn_for_entity(npc_spawns[eid], [q_uimap, ent_map], dungeon_ui_maps)
                dq.finisher_type, dq.finisher_id, dq.finisher_name, dq.finisher_map, dq.finisher_pos = ftype, eid, npc_names.get(eid), m, c
                break
            if ftype == "object" and obj_spawns.get(eid):
                m, c, _ = best_spawn_for_entity(obj_spawns[eid], [q_uimap, ent_map], dungeon_ui_maps)
                dq.finisher_type, dq.finisher_id, dq.finisher_name, dq.finisher_map, dq.finisher_pos = ftype, eid, obj_names.get(eid), m, c
                break

        # Objectives (for outdoor prereq quests)
        if not dq.is_dungeon_quest:
            obj_spawns_by_map: dict[int, list[tuple[float, float]]] = defaultdict(list)
            labels: list[str] = []
            arrow_labels: list[str] = []
            for _, _, otype, eid, otext, extra_json in raw_objs[qid]:
                if otype == "creature":
                    for mm, pts in npc_spawns.get(eid, {}).items():
                        obj_spawns_by_map[mm].extend(pts)
                    friendly_npc = is_non_hostile_npc(
                        npc_friendly.get(eid), npc_flags_map.get(eid), faction, npc_names.get(eid), obj_text_json
                    )
                    verb = "Talk to" if friendly_npc else "Kill"
                    raw_lbl = otext or f"{verb} {npc_names.get(eid, f'NPC {eid}')}"
                    labels.append(raw_lbl)
                    arrow_labels.append(
                        make_objective_effort_label(otype, raw_lbl, [npc_names.get(eid, "")], friendly_npc=friendly_npc)
                    )
                elif otype == "object":
                    for mm, pts in obj_spawns.get(eid, {}).items():
                        obj_spawns_by_map[mm].extend(pts)
                    raw_lbl = otext or f"Interact with {obj_names.get(eid, f'Object {eid}')}"
                    labels.append(raw_lbl)
                    arrow_labels.append(make_objective_effort_label(otype, raw_lbl, (), [obj_names.get(eid, "")]))
                elif otype == "item":
                    friendly_vendor_ids = {
                        vid for vid in item_vendors.get(eid, ())
                        if is_friendly_vendor(npc_friendly.get(vid), faction)
                    }
                    drop_nids = [nid for nid in item_npc_drops.get(eid, ()) if nid not in friendly_vendor_ids]
                    for nid in drop_nids:
                        for mm, pts in npc_spawns.get(nid, {}).items():
                            obj_spawns_by_map[mm].extend(pts)
                    friendly_npc = bool(drop_nids) and all(
                        is_non_hostile_npc(
                            npc_friendly.get(nid), npc_flags_map.get(nid), faction, npc_names.get(nid), obj_text_json
                        )
                        for nid in drop_nids
                    )
                    iname = item_names.get(eid, f"Item {eid}")
                    raw_lbl = otext or f"Collect {iname}"
                    labels.append(raw_lbl)
                    arrow_labels.append(make_objective_effort_label(
                        otype,
                        raw_lbl,
                        [npc_names.get(nid, "") for nid in drop_nids],
                        (),
                        item_name=iname,
                        friendly_npc=friendly_npc,
                    ))
            if obj_spawns_by_map:
                m, c, spots = best_spawn_for_entity(obj_spawns_by_map, [q_uimap, ent_map], dungeon_ui_maps)
                dq.obj_map, dq.obj_pos, dq.obj_spots = m, c, spots
                dq.obj_label = labels[0] if len(labels) == 1 else f"Complete [{dq.name}]"
                dq.obj_arrow_label = combine_effort_labels(arrow_labels)
            else:
                dq.is_auto_complete = True

        qmap[qid] = dq

    # Helper to build steps
    steps: list[dict[str, Any]] = []
    step_num = 0
    trained_capitals: set[int] = set()

    def next_step_id() -> str:
        nonlocal step_num
        step_num += 1
        return f"s{step_num:03d}"

    def maybe_emit_capital_train(cap_map: int, near_pos: tuple[float, float]) -> None:
        if cap_map not in CAPITAL_UI_MAPS or cap_map in trained_capitals:
            return
        trainers = capital_trainers.get(cap_map) or []
        if not trainers:
            return
        best_by_class: dict[str, tuple[float, dict[str, Any]]] = {}
        for tr in trainers:
            d_tr = dist(tr["pos"], near_pos)
            prev = best_by_class.get(tr["class"])
            if prev is None or d_tr < prev[0]:
                best_by_class[tr["class"]] = (d_tr, tr)
        tasks = [
            {
                "type": "train",
                "npcId": tr["npcId"],
                "npcName": tr["npcName"],
                "label": f"Train {cls} skills at {tr['npcName']}",
                "optional": True,
                "onlyIf": {"classes": [cls]},
                "waypoint": {"mapId": cap_map, "x": tr["pos"][0], "y": tr["pos"][1]},
            }
            for cls, (_, tr) in sorted(best_by_class.items())
        ]
        if tasks:
            trained_capitals.add(cap_map)
            steps.append({
                "id": next_step_id(),
                "title": "Train Class Skills (Optional)",
                "tasks": tasks,
            })

    def make_accept_task(q: DungeonQuest) -> dict[str, Any]:
        lbl = f"Loot & use [{q.starter_name}] ({q.name})" if q.starter_type == "item" else f"Accept [{q.name}]"
        t: dict[str, Any] = {"type": "accept", "questId": q.id, "label": lbl}
        if q.starter_type == "npc" and q.starter_id:
            t["npcId"] = q.starter_id
            if q.starter_name:
                t["npcName"] = q.starter_name
        elif q.starter_type == "object" and q.starter_id:
            t["objectId"] = q.starter_id
        elif q.starter_type == "item" and q.starter_id:
            t["itemId"] = q.starter_id
            if q.starter_arrow_label and q.starter_arrow_label != lbl:
                t["arrowLabel"] = q.starter_arrow_label
        if q.starter_map and q.starter_pos and q.starter_map not in dungeon_ui_maps:
            t["waypoint"] = {"mapId": q.starter_map, "x": q.starter_pos[0], "y": q.starter_pos[1]}
        oi = make_dq_only_if(q, faction, include_prereqs=True)
        if oi:
            t["onlyIf"] = oi
        return t

    def make_turnin_task(q: DungeonQuest) -> dict[str, Any]:
        t: dict[str, Any] = {"type": "turnin", "questId": q.id, "label": f"Turn in [{q.name}]"}
        if q.finisher_type == "npc" and q.finisher_id:
            t["npcId"] = q.finisher_id
            if q.finisher_name:
                t["npcName"] = q.finisher_name
        elif q.finisher_type == "object" and q.finisher_id:
            t["objectId"] = q.finisher_id
        if q.finisher_map and q.finisher_pos and q.finisher_map not in dungeon_ui_maps:
            t["waypoint"] = {"mapId": q.finisher_map, "x": q.finisher_pos[0], "y": q.finisher_pos[1]}
        oi = make_dq_only_if(q, faction)
        if oi:
            t["onlyIf"] = oi
        return t

    # 4. Phase 1: Route outdoor prereqs + dungeon quest pickups (finish near entrance map)
    completed_outdoor: set[int] = set()
    active_outdoor: set[int] = set()
    ready_outdoor: set[int] = set()
    picked_dungeon: set[int] = set()

    def prereqs_done(q: DungeonQuest) -> bool:
        if q.prereq_group and not all(p in completed_outdoor for p in q.prereq_group):
            return False
        if q.prereq_single and not any(p in completed_outdoor for p in q.prereq_single):
            return False
        return True

    def outdoor_pickups_ready() -> list[DungeonQuest]:
        out = []
        for q in qmap.values():
            if q.is_dungeon_quest:
                if q.id not in picked_dungeon and prereqs_done(q) and q.starter_map not in dungeon_ui_maps and q.starter_pos:
                    out.append(q)
            else:
                if q.id not in completed_outdoor and q.id not in active_outdoor and prereqs_done(q) and q.starter_pos:
                    out.append(q)
        return out

    # Prefer visiting non-entrance maps first, ending on ent_map right next to the dungeon!
    cur_map: int | None = None
    cur_pos: tuple[float, float] = (0.5, 0.5)

    for _ in range(300):
        # Collect all outdoor hub events (turn-ins + accepts) and outdoor prereq objectives
        events_by_map: dict[int, list[tuple[str, DungeonQuest, tuple[float, float]]]] = defaultdict(list)
        for qid in sorted(ready_outdoor):
            q = qmap[qid]
            if q.finisher_map and q.finisher_pos:
                events_by_map[q.finisher_map].append(("turnin", q, q.finisher_pos))
        for q in outdoor_pickups_ready():
            if q.starter_map and q.starter_pos:
                events_by_map[q.starter_map].append(("accept", q, q.starter_pos))
        for qid in sorted(active_outdoor - ready_outdoor):
            q = qmap[qid]
            if q.obj_map and q.obj_pos:
                events_by_map[q.obj_map].append(("complete", q, q.obj_pos))

        if not events_by_map:
            break

        # Choose map: stay on cur_map if it still has events; otherwise pick a non-entrance map before ent_map
        if cur_map in events_by_map:
            target_map = cur_map
        else:
            if cur_map is not None:
                maybe_emit_capital_train(cur_map, cur_pos)
            non_ent = [m for m in sorted(events_by_map.keys()) if m != ent_map]
            target_map = non_ent[0] if non_ent else ent_map
            cur_map = target_map
            cur_pos = (0.5, 0.5)

        evts = events_by_map[target_map]
        # Prefer hub events near cur_pos; else nearest event on target_map
        evts.sort(key=lambda e: (0 if e[0] in ("turnin", "accept") else 1, dist(cur_pos, e[2])))
        etype, eq, epos = evts[0]

        if etype in ("turnin", "accept"):
            # Batch all turn-ins & accepts within HUB_MERGE_DIST on target_map (loop to chain)
            tasks: list[dict[str, Any]] = []
            pts: list[tuple[float, float]] = []
            hub_name: str | None = None
            changed = True
            while changed:
                changed = False
                for qid in sorted(list(ready_outdoor)):
                    q = qmap[qid]
                    if q.finisher_map == target_map and q.finisher_pos and dist(q.finisher_pos, epos) <= HUB_MERGE_DIST:
                        tasks.append(make_turnin_task(q))
                        pts.append(q.finisher_pos)
                        hub_name = hub_name or q.finisher_name
                        ready_outdoor.remove(qid)
                        active_outdoor.discard(qid)
                        completed_outdoor.add(qid)
                        changed = True
                for q in sorted(outdoor_pickups_ready(), key=lambda x: (0 if not x.is_dungeon_quest else 1, x.id)):
                    if q.starter_map == target_map and q.starter_pos and dist(q.starter_pos, epos) <= HUB_MERGE_DIST:
                        tasks.append(make_accept_task(q))
                        pts.append(q.starter_pos)
                        hub_name = hub_name or q.starter_name
                        if q.is_dungeon_quest:
                            picked_dungeon.add(q.id)
                        else:
                            active_outdoor.add(q.id)
                            if q.is_auto_complete:
                                ready_outdoor.add(q.id)
                        changed = True
            cx = round(sum(p[0] for p in pts) / len(pts), 4)
            cy = round(sum(p[1] for p in pts) / len(pts), 4)
            cur_pos = (cx, cy)
            steps.append({
                "id": next_step_id(),
                "title": f"Prep Hub: {hub_name}" if hub_name else "Dungeon Prep Hub",
                "waypoint": {"mapId": target_map, "x": cx, "y": cy},
                "tasks": tasks,
            })
        else:
            # Complete outdoor prereq objective
            t: dict[str, Any] = {
                "type": "complete",
                "questId": eq.id,
                "label": eq.obj_label or f"Complete [{eq.name}]",
                "waypoint": {"mapId": target_map, "x": epos[0], "y": epos[1]},
            }
            if eq.obj_arrow_label and eq.obj_arrow_label != t["label"]:
                t["arrowLabel"] = eq.obj_arrow_label
            if eq.obj_spots:
                t["waypoint"]["spots"] = [[s[0], s[1]] for s in eq.obj_spots]
            oi = make_dq_only_if(eq, faction)
            if oi:
                t["onlyIf"] = oi
            cur_pos = epos
            ready_outdoor.add(eq.id)
            steps.append({
                "id": next_step_id(),
                "title": f"Prereq: {eq.name}",
                "waypoint": t["waypoint"],
                "tasks": [t],
            })

    # 5. Phase 2: The Dungeon Run Step (bundle all dungeon completes + any inside-dungeon accepts)
    run_tasks: list[dict[str, Any]] = []
    for qid in sorted(dungeon_qids, key=lambda x: (qmap[x].quest_level, x)):
        q = qmap[qid]
        if q.id not in picked_dungeon:
            # Quest starts inside the dungeon (or via an in-dungeon drop)
            run_tasks.append(make_accept_task(q))
            picked_dungeon.add(q.id)
        ct: dict[str, Any] = {
            "type": "complete",
            "questId": q.id,
            "label": f"Complete [{q.name}]",
            "arrowLabel": f"Enter {dung_name}",
        }
        oi = make_dq_only_if(q, faction)
        if oi:
            ct["onlyIf"] = oi
        run_tasks.append(ct)

    run_step: dict[str, Any] = {
        "id": next_step_id(),
        "title": f"Run {dung_name}",
        "note": f"Enter {dung_name} and complete all {len(dungeon_qids)} dungeon quests.",
        "tasks": run_tasks,
    }
    if ent_map and ent_x is not None and ent_y is not None:
        run_step["waypoint"] = {"mapId": ent_map, "x": ent_x, "y": ent_y}
    steps.append(run_step)

    # 6. Phase 3: Outdoor Turn-in Tour (start on entrance map, then other maps)
    remaining_turnins = [qmap[qid] for qid in sorted(dungeon_qids) if qmap[qid].finisher_map and qmap[qid].finisher_pos]
    turnin_by_map: dict[int, list[DungeonQuest]] = defaultdict(list)
    for q in remaining_turnins:
        assert q.finisher_map is not None
        turnin_by_map[q.finisher_map].append(q)

    map_order = ([ent_map] if ent_map in turnin_by_map else []) + [m for m in sorted(turnin_by_map.keys()) if m != ent_map]
    for m in map_order:
        pending = list(turnin_by_map[m])
        while pending:
            anchor = pending[0]
            assert anchor.finisher_pos is not None
            batch = [q for q in pending if q.finisher_pos and dist(q.finisher_pos, anchor.finisher_pos) <= HUB_MERGE_DIST]
            pending = [q for q in pending if q not in batch]
            pts = [q.finisher_pos for q in batch if q.finisher_pos]
            cx = round(sum(p[0] for p in pts) / len(pts), 4)
            cy = round(sum(p[1] for p in pts) / len(pts), 4)
            hub_name = next((q.finisher_name for q in batch if q.finisher_name), "Turn-in Hub")
            steps.append({
                "id": next_step_id(),
                "title": f"Turn-in: {hub_name}",
                "waypoint": {"mapId": m, "x": cx, "y": cy},
                "tasks": [make_turnin_task(q) for q in batch],
            })

    slug = re.sub(r"[^a-z0-9]+", "_", dung_name.lower()).strip("_")
    min_lvl = min(qmap[qid].required_level for qid in dungeon_qids)
    max_lvl = max(qmap[qid].quest_level for qid in dungeon_qids)
    gid = guide_id or f"{faction.lower()}_dungeon_{slug}"
    gtitle = title or f"{dung_name} Full Prep ({min_lvl}-{max_lvl})"

    guide: dict[str, Any] = {
        "schemaVersion": 1,
        "id": gid,
        "title": gtitle,
        "faction": faction,
        "races": [race] if race else None,
        "classes": [player_class] if player_class else None,
        "minLevel": min_lvl,
        "maxLevel": max_lvl,
        "nextGuide": None,
        "meta": {
            "gameBuild": "1.60.1",
            "interfaceVersion": 16001,
            "questieDbCommit": meta_rows.get("questiedb_commit", "unknown"),
            "compiledAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
        "steps": steps,
    }
    validate_guide(guide)
    prereq_count = len(needed_qids) - len(dungeon_qids)
    print(
        f"Compiled '{gtitle}': {len(steps)} steps, {len(dungeon_qids)} dungeon quests "
        f"+ {prereq_count} outdoor prereq quests"
    )
    return guide


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile a full-prep WoW: Forever dungeon guide.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--dungeon", required=True, help="Dungeon AreaID or name substring (e.g. 1581 or Deadmines).")
    parser.add_argument("--faction", choices=("Alliance", "Horde"), required=True)
    parser.add_argument("--race", type=str, default=None)
    parser.add_argument("--class", dest="player_class", type=str, default=None)
    parser.add_argument("--id", type=str, default=None)
    parser.add_argument("--title", type=str, default=None)
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--out-lua", type=Path, default=None)
    parser.add_argument("--no-lua", action="store_true", help="Skip emitting and verifying Lua guide output.")
    parser.add_argument("--metrics-out", type=Path, default=None, help="Optional path to write compiler metrics JSON sidecar.")
    args = parser.parse_args()

    t0 = time.perf_counter()
    guide = compile_dungeon_guide(
        db_path=args.db,
        dungeon_query=args.dungeon,
        faction=args.faction,
        race=args.race,
        player_class=args.player_class,
        guide_id=args.id,
        title=args.title,
    )
    compile_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    if args.out_json is None:
        out_json = REPO_ROOT / "build" / "guides" / f"{guide['id']}.json"
    elif args.out_json.is_dir():
        out_json = args.out_json / f"{guide['id']}.json"
    else:
        out_json = args.out_json

    if args.out_lua is None:
        out_lua = REPO_ROOT / "addon" / "Guides" / f"{guide['id']}.lua"
    elif args.out_lua.is_dir():
        out_lua = args.out_lua / f"{guide['id']}.lua"
    else:
        out_lua = args.out_lua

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
        args.metrics_out.write_text(
            json.dumps(
                {
                    "kind": "dungeon",
                    "guide_ids": [guide["id"]],
                    "compile_ms": compile_ms,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
