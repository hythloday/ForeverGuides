#!/usr/bin/env python3
"""Ingest QuestieDB (WoW: Forever flavor) into a normalized SQLite database.

Usage:
    python3 pipeline/ingest/ingest.py [--refresh] [--out build/forever.sqlite]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_DIR = REPO_ROOT / "pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from lua_env import require_lua51  # noqa: E402

QUESTIEDB_DIR = REPO_ROOT / "data" / "QuestieDB"
EXPORT_LUA = REPO_ROOT / "pipeline" / "ingest" / "export_forever_ndjson.lua"

# Forever race bitmasks from data/QuestieDB/src/corrections/enum/expansions.lua
ALLIANCE_RACE_MASK = (1 | 4 | 8 | 64) | (1 << 32)  # Human, Dwarf, NightElf, Gnome, Skyborne(A)
HORDE_RACE_MASK = (2 | 16 | 32 | 128) | (1 << 33)  # Orc, Undead, Tauren, Troll, Skyborne(H)

# Negative zone_or_sort (QuestSortID) categories eligible for spawn-based ui_map_id inference.
# Intentionally excludes holidays/world events, Special (-284, Children's Week), PvP/BGs, Legendary/Epic.
INFERRABLE_SORT_IDS = frozenset({
    # Classes (Druid, Priest, Hunter, Rogue, Mage, Paladin, Shaman, Warrior, Warlock)
    -263, -262, -261, -162, -161, -141, -82, -81, -61,
    # Professions & skills
    -398, -377, -373, -371, -324, -304, -264, -201, -182, -181, -121, -101, -24,
    # Forever custom levelling/race categories (Camping, Night Elf)
    -666, -676,
})
CAPITAL_UI_MAPS = frozenset({1453, 1454, 1455, 1456, 1457, 1458})

SCHEMA_SQL = """
PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;
PRAGMA temp_store = MEMORY;

CREATE TABLE ingest_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE area_to_uimap (
    area_id INTEGER PRIMARY KEY,
    ui_map_id INTEGER NOT NULL
);

CREATE TABLE subzone_to_parent (
    subzone_id INTEGER PRIMARY KEY,
    parent_area_id INTEGER NOT NULL
);

CREATE TABLE dungeons (
    area_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    parent_area_id INTEGER,
    entrance_area_id INTEGER,
    entrance_ui_map_id INTEGER,
    entrance_x REAL,
    entrance_y REAL
);

CREATE TABLE dungeon_area_aliases (
    alias_area_id INTEGER PRIMARY KEY,
    dungeon_area_id INTEGER NOT NULL
);

CREATE TABLE quests (
    id INTEGER PRIMARY KEY,
    name TEXT,
    required_level INTEGER,
    quest_level INTEGER,
    required_races INTEGER,
    required_classes INTEGER,
    faction TEXT NOT NULL, -- 'Alliance' | 'Horde' | 'Both'
    zone_or_sort INTEGER,
    ui_map_id INTEGER,
    ui_map_source TEXT, -- 'zone' | 'inferred' | NULL
    source_item_id INTEGER,
    next_quest_in_chain INTEGER,
    quest_flags INTEGER,
    special_flags INTEGER,
    parent_quest INTEGER,
    breadcrumb_for_quest_id INTEGER,
    required_max_level INTEGER,
    xp INTEGER,
    xp_level INTEGER,
    required_skill_id INTEGER,
    required_skill_value INTEGER,
    required_specialization INTEGER,
    objectives_text_json TEXT,
    trigger_end_json TEXT
);

CREATE TABLE quest_starters (
    quest_id INTEGER NOT NULL,
    starter_type TEXT NOT NULL, -- 'npc' | 'object' | 'item'
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, starter_type, entity_id)
);

CREATE TABLE quest_finishers (
    quest_id INTEGER NOT NULL,
    finisher_type TEXT NOT NULL, -- 'npc' | 'object'
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, finisher_type, entity_id)
);

CREATE TABLE quest_prereqs (
    quest_id INTEGER NOT NULL,
    prereq_type TEXT NOT NULL, -- 'single' | 'group' | 'exclusive' | 'breadcrumb' | 'in_group'
    target_quest_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, prereq_type, target_quest_id)
);

CREATE TABLE quest_objectives (
    quest_id INTEGER NOT NULL,
    obj_order INTEGER NOT NULL,
    obj_type TEXT NOT NULL, -- 'creature' | 'object' | 'item' | 'reputation' | 'killcredit' | 'spell'
    entity_id INTEGER NOT NULL,
    text TEXT,
    extra_json TEXT,
    PRIMARY KEY (quest_id, obj_order)
);

CREATE TABLE npcs (
    id INTEGER PRIMARY KEY,
    name TEXT,
    sub_name TEXT,
    min_level INTEGER,
    max_level INTEGER,
    rank INTEGER,
    zone_id INTEGER,
    ui_map_id INTEGER,
    faction_id INTEGER,
    friendly_to_faction TEXT,
    npc_flags INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE npc_spawns (
    npc_id INTEGER NOT NULL,
    area_id INTEGER NOT NULL,
    ui_map_id INTEGER,
    x REAL NOT NULL, -- normalized 0.0..1.0
    y REAL NOT NULL, -- normalized 0.0..1.0
    phase INTEGER
);

CREATE TABLE objects (
    id INTEGER PRIMARY KEY,
    name TEXT,
    zone_id INTEGER,
    ui_map_id INTEGER,
    faction_id INTEGER
);

CREATE TABLE object_spawns (
    object_id INTEGER NOT NULL,
    area_id INTEGER NOT NULL,
    ui_map_id INTEGER,
    x REAL NOT NULL, -- normalized 0.0..1.0
    y REAL NOT NULL, -- normalized 0.0..1.0
    phase INTEGER
);

CREATE TABLE items (
    id INTEGER PRIMARY KEY,
    name TEXT,
    start_quest INTEGER,
    flags INTEGER,
    item_level INTEGER,
    required_level INTEGER,
    item_class INTEGER,
    item_subclass INTEGER
);

CREATE TABLE item_drops (
    item_id INTEGER NOT NULL,
    source_type TEXT NOT NULL, -- 'npc' | 'object' | 'item'
    source_id INTEGER NOT NULL,
    drop_rate REAL, -- 0.0..100.0 percentage when known, else NULL
    PRIMARY KEY (item_id, source_type, source_id)
);

CREATE TABLE item_vendors (
    item_id INTEGER NOT NULL,
    npc_id INTEGER NOT NULL,
    PRIMARY KEY (item_id, npc_id)
);

CREATE TABLE item_related_quests (
    item_id INTEGER NOT NULL,
    quest_id INTEGER NOT NULL,
    PRIMARY KEY (item_id, quest_id)
);
"""

INDEX_SQL = """
CREATE INDEX idx_quests_zone ON quests(zone_or_sort);
CREATE INDEX idx_quests_uimap ON quests(ui_map_id);
CREATE INDEX idx_quests_level ON quests(required_level, quest_level);
CREATE INDEX idx_quests_faction ON quests(faction);
CREATE INDEX idx_quest_starters_entity ON quest_starters(starter_type, entity_id);
CREATE INDEX idx_quest_finishers_entity ON quest_finishers(finisher_type, entity_id);
CREATE INDEX idx_quest_prereqs_target ON quest_prereqs(target_quest_id);
CREATE INDEX idx_quest_objectives_entity ON quest_objectives(obj_type, entity_id);
CREATE INDEX idx_npc_spawns_npc ON npc_spawns(npc_id);
CREATE INDEX idx_npc_spawns_uimap ON npc_spawns(ui_map_id);
CREATE INDEX idx_object_spawns_obj ON object_spawns(object_id);
CREATE INDEX idx_object_spawns_uimap ON object_spawns(ui_map_id);
CREATE INDEX idx_item_drops_source ON item_drops(source_type, source_id);
CREATE INDEX idx_item_related_quest ON item_related_quests(quest_id);
"""


def lua_get(row: Any, idx: int) -> Any:
    """Read 1-based positional Lua table field from either list or sparse dict."""
    if isinstance(row, list):
        return row[idx - 1] if idx - 1 < len(row) else None
    if isinstance(row, dict):
        return row.get(str(idx))
    return None


def iter_lua_array(val: Any) -> list[Any]:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, dict):
        return [v for _, v in sorted(val.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0)]
    return []


def iter_lua_map(val: Any) -> list[tuple[int, Any]]:
    """Iterate (int_key, value) pairs from a Lua int-keyed table serialized as dict or 1-based list.

    Lua's JSON serializer emits `{[1] = ...}` (e.g. Dun Morogh area_id=1) as a JSON array.
    """
    if isinstance(val, dict):
        return [(int(k), v) for k, v in val.items() if v is not None]
    if isinstance(val, list):
        return [(i + 1, v) for i, v in enumerate(val) if v is not None]
    return []


def as_str(val: Any) -> str | None:
    return val if isinstance(val, str) else None


def as_int(val: Any) -> int | None:
    return int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None


def decode_faction(required_races: int | None) -> str:
    if not required_races:
        return "Both"
    a = bool(required_races & ALLIANCE_RACE_MASK)
    h = bool(required_races & HORDE_RACE_MASK)
    if a and not h:
        return "Alliance"
    if h and not a:
        return "Horde"
    return "Both"


def resolve_ui_map(area_id: int | None, area_to_ui: dict[int, int], sub_to_parent: dict[int, int]) -> int | None:
    if not area_id or area_id <= 0:
        return None
    seen: set[int] = set()
    cur: int | None = area_id
    while cur and cur not in seen:
        seen.add(cur)
        if cur in area_to_ui:
            m = area_to_ui[cur]
            return m if m and m > 0 else None
        cur = sub_to_parent.get(cur)
    return None


def ensure_combined_exports(refresh: bool, lua_bin: Path) -> None:
    combined_dir = QUESTIEDB_DIR / "src" / "corrections" / "Forever" / "combined"
    expected = [
        combined_dir / "foreverQuestDB.lua",
        combined_dir / "foreverNpcDB.lua",
        combined_dir / "foreverItemDB.lua",
        combined_dir / "foreverObjectDB.lua",
    ]
    if refresh or not all(p.exists() for p in expected):
        print("Exporting merged Forever Lua tables from QuestieDB...", file=sys.stderr)
        subprocess.run(
            [str(lua_bin), "tools/export-forever.lua", "--include-authored"],
            cwd=QUESTIEDB_DIR,
            check=True,
        )


def get_questiedb_commit() -> str:
    env_commit = os.environ.get("QUESTIEDB_COMMIT", "").strip()
    if env_commit:
        return env_commit
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=QUESTIEDB_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def infer_quest_ui_maps(cur: sqlite3.Cursor) -> int:
    """Infer ui_map_id from entity spawns for allowlisted negative-sort quests (class, profession, camping).

    Resolution priority (excluding dungeon ui_map_ids whenever outdoor spawns exist):
      1. Shared starter ∩ finisher map (preferring maps containing objective spawns,
         then non-capital outdoor zones, then lowest ui_map_id).
      2. Starter map (for cross-zone chains, anchoring where the player picks up the quest).
      3. Finisher map (one-sided fallback when starter has no spawns).
    """
    placeholders = ",".join("?" for _ in sorted(INFERRABLE_SORT_IDS))
    candidate_ids = [
        r[0]
        for r in cur.execute(
            f"SELECT id FROM quests WHERE ui_map_id IS NULL AND zone_or_sort IN ({placeholders})",
            tuple(sorted(INFERRABLE_SORT_IDS)),
        ).fetchall()
    ]
    if not candidate_ids:
        return 0
    cand_set = set(candidate_ids)

    dungeon_ui_maps = {
        r[0]
        for r in cur.execute(
            """
            SELECT DISTINCT a.ui_map_id
            FROM area_to_uimap a
            JOIN dungeon_area_aliases da ON da.alias_area_id = a.area_id
            WHERE a.ui_map_id IS NOT NULL AND a.ui_map_id > 0
            """
        )
    } - CAPITAL_UI_MAPS

    npc_maps: dict[int, set[int]] = defaultdict(set)
    for nid, mid in cur.execute("SELECT npc_id, ui_map_id FROM npc_spawns WHERE ui_map_id IS NOT NULL"):
        npc_maps[nid].add(mid)

    obj_maps: dict[int, set[int]] = defaultdict(set)
    for oid, mid in cur.execute("SELECT object_id, ui_map_id FROM object_spawns WHERE ui_map_id IS NOT NULL"):
        obj_maps[oid].add(mid)

    item_drops: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for iid, stype, sid in cur.execute("SELECT item_id, source_type, source_id FROM item_drops"):
        if stype in ("npc", "object"):
            item_drops[iid].append((stype, sid))

    def entity_maps(etype: str, eid: int) -> set[int]:
        if etype == "npc" or etype == "creature":
            return npc_maps.get(eid, set())
        if etype == "object":
            return obj_maps.get(eid, set())
        if etype == "item":
            ms: set[int] = set()
            for st, sid in item_drops.get(eid, ()):
                if st == "npc":
                    ms |= npc_maps.get(sid, set())
                elif st == "object":
                    ms |= obj_maps.get(sid, set())
            return ms
        return set()

    q_starters: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, stype, eid in cur.execute("SELECT quest_id, starter_type, entity_id FROM quest_starters"):
        if qid in cand_set:
            q_starters[qid].append((stype, eid))

    q_finishers: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for qid, ftype, eid in cur.execute("SELECT quest_id, finisher_type, entity_id FROM quest_finishers"):
        if qid in cand_set:
            q_finishers[qid].append((ftype, eid))

    q_objs: dict[int, list[tuple[str, int, str | None]]] = defaultdict(list)
    for qid, otype, eid, extra in cur.execute("SELECT quest_id, obj_type, entity_id, extra_json FROM quest_objectives"):
        if qid in cand_set:
            q_objs[qid].append((otype, eid, extra))

    def pick_best(pool: set[int], obj_map_set: set[int]) -> int | None:
        if not pool:
            return None
        outdoor = pool - dungeon_ui_maps
        active = outdoor if outdoor else pool
        return min(active, key=lambda m: (0 if m in obj_map_set else 1, 1 if m in CAPITAL_UI_MAPS else 0, m))

    updates: list[tuple[int, int]] = []
    for qid in candidate_ids:
        s_maps: set[int] = set()
        for st, eid in q_starters.get(qid, ()):
            s_maps |= entity_maps(st, eid)

        f_maps: set[int] = set()
        for ft, eid in q_finishers.get(qid, ()):
            f_maps |= entity_maps(ft, eid)

        o_maps: set[int] = set()
        for ot, eid, extra in q_objs.get(qid, ()):
            if ot == "killcredit" and extra:
                for nid in json.loads(extra):
                    if isinstance(nid, int):
                        o_maps |= npc_maps.get(nid, set())
            else:
                o_maps |= entity_maps(ot, eid)

        shared = s_maps & f_maps
        inferred = pick_best(shared, o_maps) or pick_best(s_maps, o_maps) or pick_best(f_maps, o_maps)
        if inferred is not None:
            updates.append((inferred, qid))

    if updates:
        cur.executemany("UPDATE quests SET ui_map_id = ?, ui_map_source = 'inferred' WHERE id = ?", updates)
    return len(updates)


def ingest(out_path: Path, refresh: bool) -> None:
    lua_bin = require_lua51()
    ensure_combined_exports(refresh, lua_bin)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    conn.executescript(SCHEMA_SQL)
    cur = conn.cursor()

    area_to_ui: dict[int, int] = {}
    sub_to_parent: dict[int, int] = {}
    quest_xp: dict[int, tuple[int | None, int | None]] = {}
    drop_rates: dict[tuple[int, int], float] = {}

    quest_rows: list[tuple] = []
    starter_rows: list[tuple] = []
    finisher_rows: list[tuple] = []
    prereq_rows: list[tuple] = []
    objective_rows: list[tuple] = []
    npc_rows: list[tuple] = []
    npc_spawn_rows: list[tuple] = []
    obj_rows: list[tuple] = []
    obj_spawn_rows: list[tuple] = []
    item_rows: list[tuple] = []
    item_drop_rows: list[tuple] = []
    item_vendor_rows: list[tuple] = []
    item_quest_rows: list[tuple] = []
    dungeon_rows: list[tuple] = []
    dungeon_alias_rows: list[tuple] = []

    proc = subprocess.Popen(
        [str(lua_bin), str(EXPORT_LUA), str(QUESTIEDB_DIR)],
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1024 * 1024,
    )
    assert proc.stdout is not None

    for line in proc.stdout:
        rec = json.loads(line)
        rtype = rec["t"]
        rid = int(rec["id"])
        d = rec["d"]

        if rtype == "area_map":
            area_to_ui[rid] = int(d)
        elif rtype == "subzone":
            sub_to_parent[rid] = int(d)
        elif rtype == "dungeon":
            dname = as_str(lua_get(d, 1)) or f"Dungeon {rid}"
            alt_areas = lua_get(d, 2)
            parent_area = as_int(lua_get(d, 3))
            locs = iter_lua_array(lua_get(d, 4))
            ent_area, ent_map, ent_x, ent_y = None, None, None, None
            if locs:
                first_loc = iter_lua_array(locs[0])
                if len(first_loc) >= 3:
                    ent_area = as_int(first_loc[0])
                    ent_map = resolve_ui_map(ent_area, area_to_ui, sub_to_parent)
                    ent_x = round(float(first_loc[1]) / 100.0, 4)
                    ent_y = round(float(first_loc[2]) / 100.0, 4)
            dungeon_rows.append((rid, dname, parent_area, ent_area, ent_map, ent_x, ent_y))
            dungeon_alias_rows.append((rid, rid))
            for aid in iter_lua_array(alt_areas):
                if isinstance(aid, int):
                    dungeon_alias_rows.append((aid, rid))
        elif rtype == "quest_xp":
            arr = iter_lua_array(d)
            q_lvl = int(arr[0]) if len(arr) >= 1 and arr[0] is not None else None
            q_xp = int(arr[1]) if len(arr) >= 2 and arr[1] is not None else None
            quest_xp[rid] = (q_lvl, q_xp)
        elif rtype == "drop_rates":
            for npc_id, rate in iter_lua_map(d):
                drop_rates[(rid, npc_id)] = float(rate)

        elif rtype == "quest":
            name = lua_get(d, 1)
            started_by = lua_get(d, 2)
            finished_by = lua_get(d, 3)
            req_lvl = lua_get(d, 4)
            q_lvl = lua_get(d, 5)
            req_races = lua_get(d, 6)
            req_classes = lua_get(d, 7)
            obj_text = lua_get(d, 8)
            trigger_end = lua_get(d, 9)
            if isinstance(trigger_end, list) and len(trigger_end) >= 2 and isinstance(trigger_end[1], list):
                trigger_end = [
                    trigger_end[0],
                    {str(k): v for k, v in iter_lua_map(trigger_end[1])},
                    *trigger_end[2:],
                ]
            objectives = lua_get(d, 10)
            source_item_id = lua_get(d, 11)
            pre_group = lua_get(d, 12)
            pre_single = lua_get(d, 13)
            in_group = lua_get(d, 15)
            exclusive = lua_get(d, 16)
            zone_or_sort = lua_get(d, 17)
            req_skill = lua_get(d, 18)
            next_chain = lua_get(d, 22)
            q_flags = lua_get(d, 23)
            s_flags = lua_get(d, 24)
            parent_q = lua_get(d, 25)
            breadcrumb_for = lua_get(d, 27)
            breadcrumbs = lua_get(d, 28)
            req_spec = as_int(lua_get(d, 31))
            req_max_lvl = lua_get(d, 32)

            req_skill_arr = iter_lua_array(req_skill)
            req_skill_id = as_int(req_skill_arr[0]) if len(req_skill_arr) >= 1 else None
            req_skill_val = as_int(req_skill_arr[1]) if len(req_skill_arr) >= 2 else (1 if req_skill_id else None)

            xp_lvl, xp_val = quest_xp.get(rid, (None, None))
            ui_map_id = resolve_ui_map(zone_or_sort, area_to_ui, sub_to_parent)
            ui_map_source = "zone" if ui_map_id is not None else None

            quest_rows.append((
                rid, name, req_lvl, q_lvl, req_races, req_classes,
                decode_faction(req_races), zone_or_sort, ui_map_id, ui_map_source,
                source_item_id, next_chain, q_flags, s_flags, parent_q,
                breadcrumb_for, req_max_lvl, xp_val, xp_lvl,
                req_skill_id, req_skill_val, req_spec,
                json.dumps(obj_text) if obj_text else None,
                json.dumps(trigger_end) if trigger_end else None,
            ))

            if started_by:
                for st_idx, st_type in ((1, "npc"), (2, "object"), (3, "item")):
                    for eid in iter_lua_array(lua_get(started_by, st_idx)):
                        if eid:
                            starter_rows.append((rid, st_type, int(eid)))

            if finished_by:
                for fn_idx, fn_type in ((1, "npc"), (2, "object")):
                    for eid in iter_lua_array(lua_get(finished_by, fn_idx)):
                        if eid:
                            finisher_rows.append((rid, fn_type, int(eid)))

            for ptype, plist in (
                ("single", pre_single),
                ("group", pre_group),
                ("exclusive", exclusive),
                ("breadcrumb", breadcrumbs),
                ("in_group", in_group),
            ):
                for tid in iter_lua_array(plist):
                    if tid:
                        prereq_rows.append((rid, ptype, int(tid)))

            if objectives:
                obj_order = 0
                for o_idx, o_type in (
                    (1, "creature"),
                    (2, "object"),
                    (3, "item"),
                    (4, "reputation"),
                    (5, "killcredit"),
                    (6, "spell"),
                ):
                    group = lua_get(objectives, o_idx)
                    if not group:
                        continue
                    if o_type == "reputation":
                        # {factionId, value}
                        arr = iter_lua_array(group)
                        if len(arr) >= 1 and isinstance(arr[0], int):
                            obj_order += 1
                            objective_rows.append((rid, obj_order, o_type, int(arr[0]), None, json.dumps(arr)))
                        continue
                    for entry in iter_lua_array(group):
                        arr = iter_lua_array(entry)
                        if not arr:
                            continue
                        obj_order += 1
                        if o_type == "killcredit":
                            # { {npcId1, npcId2, ...}, rootNpcId, text? }
                            root_id = int(arr[1]) if len(arr) >= 2 and isinstance(arr[1], int) else 0
                            txt = arr[2] if len(arr) >= 3 and isinstance(arr[2], str) else None
                            objective_rows.append((rid, obj_order, o_type, root_id, txt, json.dumps(arr[0])))
                        else:
                            eid = int(arr[0]) if isinstance(arr[0], int) else 0
                            txt = arr[1] if len(arr) >= 2 and isinstance(arr[1], str) else None
                            extra = json.dumps(arr[2:]) if len(arr) > 2 else None
                            objective_rows.append((rid, obj_order, o_type, eid, txt, extra))

        elif rtype == "npc":
            name = as_str(lua_get(d, 1))
            min_lvl = as_int(lua_get(d, 4))
            max_lvl = as_int(lua_get(d, 5))
            rank = as_int(lua_get(d, 6))
            spawns = lua_get(d, 7)
            zone_id = as_int(lua_get(d, 9))
            faction_id = as_int(lua_get(d, 12))
            friendly = as_str(lua_get(d, 13))
            sub_name = as_str(lua_get(d, 14))
            npc_flags = as_int(lua_get(d, 15)) or 0

            npc_rows.append((
                rid, name, sub_name, min_lvl, max_lvl, rank,
                zone_id, resolve_ui_map(zone_id, area_to_ui, sub_to_parent),
                faction_id, friendly, npc_flags,
            ))

            for area_id, pts in iter_lua_map(spawns):
                ui_map = resolve_ui_map(area_id, area_to_ui, sub_to_parent)
                for pt in iter_lua_array(pts):
                    arr = iter_lua_array(pt)
                    if len(arr) >= 2 and arr[0] is not None and arr[1] is not None:
                        x = round(float(arr[0]) / 100.0, 4)
                        y = round(float(arr[1]) / 100.0, 4)
                        phase = int(arr[2]) if len(arr) >= 3 and arr[2] is not None else None
                        npc_spawn_rows.append((rid, area_id, ui_map, x, y, phase))

        elif rtype == "object":
            name = lua_get(d, 1)
            spawns = lua_get(d, 4)
            zone_id = lua_get(d, 5)
            faction_id = lua_get(d, 6)

            obj_rows.append((
                rid, name, zone_id,
                resolve_ui_map(zone_id, area_to_ui, sub_to_parent),
                faction_id,
            ))

            for area_id, pts in iter_lua_map(spawns):
                ui_map = resolve_ui_map(area_id, area_to_ui, sub_to_parent)
                for pt in iter_lua_array(pts):
                    arr = iter_lua_array(pt)
                    if len(arr) >= 2 and arr[0] is not None and arr[1] is not None:
                        x = round(float(arr[0]) / 100.0, 4)
                        y = round(float(arr[1]) / 100.0, 4)
                        phase = int(arr[2]) if len(arr) >= 3 and arr[2] is not None else None
                        obj_spawn_rows.append((rid, area_id, ui_map, x, y, phase))

        elif rtype == "item":
            name = lua_get(d, 1)
            npc_drops = lua_get(d, 2)
            obj_drops = lua_get(d, 3)
            itm_drops = lua_get(d, 4)
            start_quest = lua_get(d, 5)
            flags = lua_get(d, 7)
            item_lvl = lua_get(d, 9)
            req_lvl = lua_get(d, 10)
            item_cls = lua_get(d, 12)
            item_sub = lua_get(d, 13)
            vendors = lua_get(d, 14)
            rel_quests = lua_get(d, 15)

            item_rows.append((rid, name, start_quest, flags, item_lvl, req_lvl, item_cls, item_sub))

            for nid in iter_lua_array(npc_drops):
                if nid:
                    nid_i = int(nid)
                    item_drop_rows.append((rid, "npc", nid_i, drop_rates.get((rid, nid_i))))
            for oid in iter_lua_array(obj_drops):
                if oid:
                    item_drop_rows.append((rid, "object", int(oid), None))
            for iid in iter_lua_array(itm_drops):
                if iid:
                    item_drop_rows.append((rid, "item", int(iid), None))
            for vid in iter_lua_array(vendors):
                if vid:
                    item_vendor_rows.append((rid, int(vid)))
            for qid in iter_lua_array(rel_quests):
                if qid:
                    item_quest_rows.append((rid, int(qid)))

    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"export_forever_ndjson.lua exited with code {rc}")

    cur.executemany("INSERT INTO area_to_uimap VALUES (?, ?)", area_to_ui.items())
    cur.executemany("INSERT INTO subzone_to_parent VALUES (?, ?)", sub_to_parent.items())
    cur.executemany("INSERT OR IGNORE INTO dungeons VALUES (?,?,?,?,?,?,?)", dungeon_rows)
    cur.executemany("INSERT OR IGNORE INTO dungeon_area_aliases VALUES (?,?)", dungeon_alias_rows)
    cur.executemany("INSERT INTO quests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", quest_rows)
    cur.executemany("INSERT OR IGNORE INTO quest_starters VALUES (?,?,?)", starter_rows)
    cur.executemany("INSERT OR IGNORE INTO quest_finishers VALUES (?,?,?)", finisher_rows)
    cur.executemany("INSERT OR IGNORE INTO quest_prereqs VALUES (?,?,?)", prereq_rows)
    cur.executemany("INSERT OR IGNORE INTO quest_objectives VALUES (?,?,?,?,?,?)", objective_rows)
    cur.executemany("INSERT INTO npcs VALUES (?,?,?,?,?,?,?,?,?,?,?)", npc_rows)
    cur.executemany("INSERT INTO npc_spawns VALUES (?,?,?,?,?,?)", npc_spawn_rows)
    cur.executemany("INSERT INTO objects VALUES (?,?,?,?,?)", obj_rows)
    cur.executemany("INSERT INTO object_spawns VALUES (?,?,?,?,?,?)", obj_spawn_rows)
    cur.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?)", item_rows)
    cur.executemany("INSERT OR IGNORE INTO item_drops VALUES (?,?,?,?)", item_drop_rows)
    cur.executemany("INSERT OR IGNORE INTO item_vendors VALUES (?,?)", item_vendor_rows)
    cur.executemany("INSERT OR IGNORE INTO item_related_quests VALUES (?,?)", item_quest_rows)

    inferred_count = infer_quest_ui_maps(cur)

    meta = {
        "questiedb_commit": get_questiedb_commit(),
        "ingested_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "flavor": "Forever",
    }
    cur.executemany("INSERT INTO ingest_meta VALUES (?, ?)", meta.items())
    conn.executescript(INDEX_SQL)
    conn.commit()
    conn.close()

    os.replace(tmp_path, out_path)
    print(f"Wrote {out_path} ({out_path.stat().st_size / (1024 * 1024):.2f} MiB)")
    print(f"  quests:           {len(quest_rows):,} ({inferred_count:,} inferred ui_map_id)")
    print(f"  quest_objectives: {len(objective_rows):,}")
    print(f"  quest_prereqs:    {len(prereq_rows):,}")
    print(f"  npcs:             {len(npc_rows):,} ({len(npc_spawn_rows):,} spawns)")
    print(f"  objects:          {len(obj_rows):,} ({len(obj_spawn_rows):,} spawns)")
    print(f"  items:            {len(item_rows):,} ({len(item_drop_rows):,} drop links)")
    print(f"  dungeons:         {len(dungeon_rows):,} ({len(dungeon_alias_rows):,} area aliases)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest QuestieDB Forever into SQLite.")
    parser.add_argument("--refresh", action="store_true", help="Re-run QuestieDB export-forever.lua first.")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "build" / "forever.sqlite")
    args = parser.parse_args()
    ingest(args.out, args.refresh)


if __name__ == "__main__":
    main()
