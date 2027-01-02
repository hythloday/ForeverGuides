#!/usr/bin/env python3
"""Unit tests and fixtures for pipeline/compile/compiler.py.

Run:
    python3 -m unittest -v pipeline/compile/test_compiler.py
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

COMPILE_DIR = Path(__file__).resolve().parent
if str(COMPILE_DIR) not in sys.path:
    sys.path.insert(0, str(COMPILE_DIR))

import compiler  # noqa: E402

SCHEMA_SQL = """
CREATE TABLE ingest_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE area_to_uimap (area_id INTEGER PRIMARY KEY, ui_map_id INTEGER NOT NULL);
CREATE TABLE subzone_to_parent (subzone_id INTEGER PRIMARY KEY, parent_area_id INTEGER NOT NULL);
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
    faction TEXT NOT NULL,
    zone_or_sort INTEGER,
    ui_map_id INTEGER,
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
    starter_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, starter_type, entity_id)
);
CREATE TABLE quest_finishers (
    quest_id INTEGER NOT NULL,
    finisher_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, finisher_type, entity_id)
);
CREATE TABLE quest_prereqs (
    quest_id INTEGER NOT NULL,
    prereq_type TEXT NOT NULL,
    target_quest_id INTEGER NOT NULL,
    PRIMARY KEY (quest_id, prereq_type, target_quest_id)
);
CREATE TABLE quest_objectives (
    quest_id INTEGER NOT NULL,
    obj_order INTEGER NOT NULL,
    obj_type TEXT NOT NULL,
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
    x REAL NOT NULL,
    y REAL NOT NULL,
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
    x REAL NOT NULL,
    y REAL NOT NULL,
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
    source_type TEXT NOT NULL,
    source_id INTEGER NOT NULL,
    drop_rate REAL,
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

ELWYNN_MAP_ID = 1429
WESTFALL_MAP_ID = 1436
DEADMINES_AREA_ID = 1581


class FixtureDB:
    """Minimal SQLite fixture matching build/forever.sqlite schema."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(SCHEMA_SQL)
        self.conn.execute("INSERT INTO ingest_meta (key, value) VALUES ('questiedb_commit', 'test-fixture')")
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def add_npc(
        self,
        npc_id: int,
        name: str,
        spawns: list[tuple[int, float, float]],
        friendly: str | None = "A",
        area_id: int = 40,
        npc_flags: int = 0,
    ) -> None:
        self.conn.execute(
            "INSERT INTO npcs (id, name, friendly_to_faction, npc_flags) VALUES (?, ?, ?, ?)",
            (npc_id, name, friendly, npc_flags),
        )
        for map_id, x, y in spawns:
            self.conn.execute(
                "INSERT INTO npc_spawns (npc_id, area_id, ui_map_id, x, y) VALUES (?, ?, ?, ?, ?)",
                (npc_id, area_id, map_id, x, y),
            )

    def add_object(
        self,
        object_id: int,
        name: str,
        spawns: list[tuple[int, float, float]],
        area_id: int = 40,
    ) -> None:
        self.conn.execute(
            "INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (?, ?, ?, ?)",
            (object_id, name, area_id, spawns[0][0] if spawns else None),
        )
        for map_id, x, y in spawns:
            self.conn.execute(
                "INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (?, ?, ?, ?, ?)",
                (object_id, area_id, map_id, x, y),
            )

    def add_quest(
        self,
        quest_id: int,
        name: str,
        *,
        ui_map_id: int | None,
        zone_or_sort: int,
        required_level: int,
        quest_level: int,
        xp: int | None,
        starters: list[tuple[str, int]],
        finishers: list[tuple[str, int]],
        faction: str = "Alliance",
        breadcrumb_for: int | None = None,
        prereq_single: list[int] | None = None,
        prereq_group: list[int] | None = None,
        exclusive_to: list[int] | None = None,
        objectives: list[tuple[str, int, str | None]] | None = None,
        required_classes: int = 0,
        required_skill_id: int | None = None,
        required_skill_value: int | None = None,
        quest_flags: int = 0,
        special_flags: int = 0,
        parent_quest: int | None = None,
        objectives_text_json: str | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO quests (
                id, name, required_level, quest_level, required_races, required_classes,
                faction, zone_or_sort, ui_map_id, quest_flags, special_flags, parent_quest,
                breadcrumb_for_quest_id, xp,
                required_skill_id, required_skill_value, objectives_text_json
            ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quest_id, name, required_level, quest_level, required_classes, faction, zone_or_sort,
                ui_map_id, quest_flags, special_flags, parent_quest, breadcrumb_for, xp,
                required_skill_id, required_skill_value, objectives_text_json,
            ),
        )
        for stype, eid in starters:
            self.conn.execute(
                "INSERT INTO quest_starters (quest_id, starter_type, entity_id) VALUES (?, ?, ?)",
                (quest_id, stype, eid),
            )
        for ftype, eid in finishers:
            self.conn.execute(
                "INSERT INTO quest_finishers (quest_id, finisher_type, entity_id) VALUES (?, ?, ?)",
                (quest_id, ftype, eid),
            )
        for pid in prereq_single or []:
            self.conn.execute(
                "INSERT INTO quest_prereqs (quest_id, prereq_type, target_quest_id) VALUES (?, 'single', ?)",
                (quest_id, pid),
            )
        for pid in prereq_group or []:
            self.conn.execute(
                "INSERT INTO quest_prereqs (quest_id, prereq_type, target_quest_id) VALUES (?, 'group', ?)",
                (quest_id, pid),
            )
        for eid in exclusive_to or []:
            self.conn.execute(
                "INSERT INTO quest_prereqs (quest_id, prereq_type, target_quest_id) VALUES (?, 'exclusive', ?)",
                (quest_id, eid),
            )
        for idx, (otype, eid, text) in enumerate(objectives or [], start=1):
            self.conn.execute(
                "INSERT INTO quest_objectives (quest_id, obj_order, obj_type, entity_id, text) VALUES (?, ?, ?, ?, ?)",
                (quest_id, idx, otype, eid, text),
            )

    def add_dungeon(self, area_id: int, name: str) -> None:
        self.conn.execute("INSERT INTO dungeons (area_id, name) VALUES (?, ?)", (area_id, name))
        self.conn.execute(
            "INSERT INTO dungeon_area_aliases (alias_area_id, dungeon_area_id) VALUES (?, ?)",
            (area_id, area_id),
        )


def build_westfall_saldean_gryan_fixture(db_path: Path) -> None:
    """Build a focused Westfall fixture centered on Farmer Saldean -> Gryan Stoutmantle + Westfall Stew."""
    db = FixtureDB(db_path)

    # NPCs with real Westfall / Elwynn coordinates
    db.add_npc(238, "Verna Furlbrow", [(WESTFALL_MAP_ID, 0.5992, 0.1942)])
    db.add_npc(233, "Farmer Saldean", [(WESTFALL_MAP_ID, 0.5604, 0.3123)])
    db.add_npc(235, "Salma Saldean", [(WESTFALL_MAP_ID, 0.5642, 0.3052)])
    db.add_npc(234, "Gryan Stoutmantle", [(WESTFALL_MAP_ID, 0.5633, 0.4752)])
    db.add_npc(821, "Captain Danuvin", [(WESTFALL_MAP_ID, 0.5642, 0.4762)])
    db.add_npc(240, "Marshal Dughan", [(ELWYNN_MAP_ID, 0.4211, 0.6593)], area_id=12)

    # Objective mobs
    db.add_npc(95, "Defias Trapper", [(WESTFALL_MAP_ID, 0.4609, 0.2246)], friendly="")
    db.add_npc(454, "Young Goretusk", [(WESTFALL_MAP_ID, 0.5523, 0.4294)], friendly="")
    db.add_npc(117, "Riverpaw Gnoll", [(WESTFALL_MAP_ID, 0.6106, 0.7360)], friendly="")

    # Cross-map delivery quest: tagged Elwynn (1429), started at Farmer Saldean (or Marshal Dughan),
    # finished at Gryan Stoutmantle on Westfall (1436).
    db.add_quest(
        109,
        "Report to Gryan Stoutmantle",
        ui_map_id=ELWYNN_MAP_ID,
        zone_or_sort=12,
        required_level=9,
        quest_level=10,
        xp=630,
        starters=[("npc", 233), ("npc", 240)],
        finishers=[("npc", 234)],
    )

    # Westfall Stew chain (Furlbrow -> Salma Saldean -> Young Goretusk)
    db.add_quest(
        36,
        "Westfall Stew",
        ui_map_id=WESTFALL_MAP_ID,
        zone_or_sort=40,
        required_level=9,
        quest_level=10,
        xp=420,
        starters=[("npc", 238)],
        finishers=[("npc", 235)],
    )
    db.add_quest(
        38,
        "Westfall Stew",
        ui_map_id=WESTFALL_MAP_ID,
        zone_or_sort=40,
        required_level=9,
        quest_level=13,
        xp=910,
        starters=[("npc", 235)],
        finishers=[("npc", 235)],
        prereq_single=[36],
        objectives=[("creature", 454, "Kill Young Goretusk")],
    )

    # Sentinel Hill quests
    db.add_quest(
        12,
        "The People's Militia",
        ui_map_id=WESTFALL_MAP_ID,
        zone_or_sort=40,
        required_level=9,
        quest_level=12,
        xp=910,
        starters=[("npc", 234)],
        finishers=[("npc", 234)],
        objectives=[("creature", 95, "Kill Defias Trapper")],
    )
    db.add_quest(
        102,
        "Patrolling Westfall",
        ui_map_id=WESTFALL_MAP_ID,
        zone_or_sort=40,
        required_level=8,
        quest_level=14,
        xp=980,
        starters=[("npc", 821)],
        finishers=[("npc", 821)],
        objectives=[("creature", 117, "Kill Riverpaw Gnoll")],
    )

    db.close()


def task_positions(guide: dict[str, Any]) -> dict[tuple[str, int], tuple[int, dict[str, Any]]]:
    """Return {(task_type, quest_id): (step_index, task)} for every quest task in guide."""
    out: dict[tuple[str, int], tuple[int, dict[str, Any]]] = {}
    for idx, step in enumerate(guide["steps"]):
        for task in step["tasks"]:
            qid = task.get("questId")
            if qid is not None:
                out[(task["type"], qid)] = (idx, task)
    return out


class TestSaldeanToGryanFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "westfall_fixture.sqlite"
        build_westfall_saldean_gryan_fixture(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cross_map_report_to_gryan_recovered_in_westfall(self) -> None:
        conn = sqlite3.connect(str(self.db_path))
        wf_quests = compiler.load_zone_quests(conn, WESTFALL_MAP_ID, "Alliance", None, 10, 20)
        elwynn_quests = compiler.load_zone_quests(conn, ELWYNN_MAP_ID, "Alliance", None, 1, 12)
        conn.close()

        self.assertIn(109, wf_quests)
        q109 = wf_quests[109]
        self.assertEqual(q109.starter_id, 233)
        self.assertEqual(q109.starter_name, "Farmer Saldean")
        self.assertEqual(q109.finisher_id, 234)
        self.assertEqual(q109.finisher_name, "Gryan Stoutmantle")
        self.assertTrue(q109.is_auto_complete)

        # Not loaded in Elwynn since Gryan Stoutmantle isn't on Elwynn
        self.assertNotIn(109, elwynn_quests)

        guide = compiler.compile_zone_guide(
            db_path=self.db_path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="test_westfall",
            title="Westfall Fixture",
            accumulate_dungeons=False,
        )
        pos = task_positions(guide)
        self.assertIn(("accept", 109), pos)
        self.assertIn(("turnin", 109), pos)
        accept_idx, accept_task = pos[("accept", 109)]
        turnin_idx, turnin_task = pos[("turnin", 109)]
        self.assertEqual(accept_task["npcName"], "Farmer Saldean")
        self.assertEqual(turnin_task["npcName"], "Gryan Stoutmantle")
        self.assertLess(accept_idx, turnin_idx)

    def test_cross_map_excludes_dungeons_unresolvable_objectives_and_own_map_duplicates(self) -> None:
        db = FixtureDB(Path(self._tmp.name) / "edge_cases.sqlite")
        db.add_npc(233, "Farmer Saldean", [(WESTFALL_MAP_ID, 0.5604, 0.3123)])
        db.add_npc(234, "Gryan Stoutmantle", [(WESTFALL_MAP_ID, 0.5633, 0.4752)])
        db.add_npc(240, "Marshal Dughan", [(ELWYNN_MAP_ID, 0.4211, 0.6593)], area_id=12)
        db.add_npc(999, "Elwynn Wolf", [(ELWYNN_MAP_ID, 0.50, 0.50)], friendly="", area_id=12)
        db.add_npc(998, "Dual-Zone Herald", [(ELWYNN_MAP_ID, 0.40, 0.60), (WESTFALL_MAP_ID, 0.55, 0.35)])

        # 1. Dungeon quest with starter & finisher on Westfall -> must stay excluded
        db.add_dungeon(DEADMINES_AREA_ID, "The Deadmines")
        db.add_quest(
            166,
            "The Defias Brotherhood",
            ui_map_id=291,
            zone_or_sort=DEADMINES_AREA_ID,
            required_level=14,
            quest_level=20,
            xp=2600,
            starters=[("npc", 234)],
            finishers=[("npc", 234)],
        )

        # 2. Cross-map quest whose objective mob only spawns in Elwynn -> must stay excluded
        db.add_quest(
            9001,
            "Hunt in Elwynn",
            ui_map_id=ELWYNN_MAP_ID,
            zone_or_sort=12,
            required_level=10,
            quest_level=12,
            xp=700,
            starters=[("npc", 233)],
            finishers=[("npc", 234)],
            objectives=[("creature", 999, "Kill Elwynn Wolf")],
        )

        # 3. Cross-map quest already completable on its own ui_map_id (Elwynn) -> must not duplicate into Westfall
        db.add_quest(
            9002,
            "Already Completable in Elwynn",
            ui_map_id=ELWYNN_MAP_ID,
            zone_or_sort=12,
            required_level=10,
            quest_level=12,
            xp=500,
            starters=[("npc", 998)],
            finishers=[("npc", 998)],
        )
        db.close()

        conn = sqlite3.connect(str(db.path))
        wf_quests = compiler.load_zone_quests(conn, WESTFALL_MAP_ID, "Alliance", None, 10, 20)
        elwynn_quests = compiler.load_zone_quests(conn, ELWYNN_MAP_ID, "Alliance", None, 10, 20)
        conn.close()

        self.assertNotIn(166, wf_quests)
        self.assertNotIn(9001, wf_quests)
        self.assertNotIn(9002, wf_quests)
        self.assertIn(9002, elwynn_quests)

    def test_saldean_and_westfall_stew_picked_up_before_sentinel_hill(self) -> None:
        """Target sorting behavior: Furlbrow (Westfall Stew) & Saldean (Report to Gryan) before Sentinel Hill."""
        guide = compiler.compile_zone_guide(
            db_path=self.db_path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="test_westfall_order",
            title="Westfall Ordering Fixture",
            accumulate_dungeons=False,
        )
        pos = task_positions(guide)
        stew_accept_idx, _ = pos[("accept", 36)]
        report_accept_idx, _ = pos[("accept", 109)]
        militia_accept_idx, _ = pos[("accept", 12)]
        patrol_accept_idx, _ = pos[("accept", 102)]

        self.assertLess(stew_accept_idx, militia_accept_idx)
        self.assertLess(report_accept_idx, militia_accept_idx)
        self.assertLess(stew_accept_idx, patrol_accept_idx)

    def test_sop_solver_saldean_and_westfall_stew_before_sentinel_hill(self) -> None:
        """SOP solver should naturally sweep Furlbrow -> Saldean -> Sentinel Hill with less backtracking."""
        guide_sop = compiler.compile_zone_guide(
            db_path=self.db_path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="test_westfall_sop",
            title="Westfall SOP Fixture",
            accumulate_dungeons=False,
            solver="sop",
        )
        pos = task_positions(guide_sop)
        stew_accept_idx, _ = pos[("accept", 36)]
        report_accept_idx, _ = pos[("accept", 109)]
        militia_accept_idx, _ = pos[("accept", 12)]
        patrol_accept_idx, _ = pos[("accept", 102)]

        # Precedence invariants hold for all 5 quests
        for qid in (109, 36, 38, 12, 102):
            self.assertIn(("accept", qid), pos)
            self.assertIn(("turnin", qid), pos)
            self.assertLessEqual(pos[("accept", qid)][0], pos[("turnin", qid)][0])
        self.assertLessEqual(pos[("turnin", 36)][0], pos[("accept", 38)][0])

        # Target ordering: Furlbrow & Saldean before Sentinel Hill
        self.assertLess(stew_accept_idx, militia_accept_idx)
        self.assertLess(report_accept_idx, militia_accept_idx)
        self.assertLess(stew_accept_idx, patrol_accept_idx)

    def test_sop_solver_is_deterministic(self) -> None:
        g1 = compiler.compile_zone_guide(
            db_path=self.db_path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="test_det_1",
            title="Det Test",
            accumulate_dungeons=False,
            solver="sop",
        )
        g2 = compiler.compile_zone_guide(
            db_path=self.db_path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="test_det_1",
            title="Det Test",
            accumulate_dungeons=False,
            solver="sop",
        )
        self.assertEqual(g1["steps"], g2["steps"])

    def test_sop_death_skip_level_10_vs_11_before_and_after_combat(self) -> None:
        """Death-skip > level 10 is forbidden before combat, but allowed when no combat follows."""
        db = FixtureDB(Path(self._tmp.name) / "deathskip_fixture.sqlite")
        # Hub & Spirit Healer on the west side of Elwynn
        db.add_npc(240, "Marshal Dughan", [(ELWYNN_MAP_ID, 0.40, 0.60)])
        db.add_npc(6491, "Spirit Healer", [(ELWYNN_MAP_ID, 0.395, 0.605)], friendly="AH")
        # Two chained far-east quests: Q7001 -> Q7002 (so combat follows Q7001's turn-in,
        # while NO combat follows Q7002's camp!)
        db.add_npc(500, "Far East Wolf", [(ELWYNN_MAP_ID, 0.85, 0.60)], friendly="")
        db.add_npc(501, "Far North-East Bear", [(ELWYNN_MAP_ID, 0.85, 0.20)], friendly="")
        db.add_quest(
            7001,
            "Far East Hunt I",
            ui_map_id=ELWYNN_MAP_ID,
            zone_or_sort=12,
            required_level=1,
            quest_level=11,
            xp=500,
            starters=[("npc", 240)],
            finishers=[("npc", 240)],
            objectives=[("creature", 500, "Kill Far East Wolf")],
        )
        db.add_quest(
            7002,
            "Far East Hunt II",
            ui_map_id=ELWYNN_MAP_ID,
            zone_or_sort=12,
            required_level=1,
            quest_level=12,
            xp=500,
            starters=[("npc", 240)],
            finishers=[("npc", 240)],
            prereq_single=[7001],
            objectives=[("creature", 501, "Kill Far North-East Bear")],
        )
        db.close()

        # At level 10 (<= 10): both camps can death-skip back to Marshal Dughan
        # (first has maxLevel=10 because Q7002 combat follows; second has no combat after so no maxLevel needed)
        g_low = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=ELWYNN_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=15,
            guide_id="test_ds_low",
            title="DS Low",
            accumulate_dungeons=False,
            solver="sop",
            allow_death_skips=True,
        )
        ds_steps_low = [s for s in g_low["steps"] if s["title"] == "Death-Skip to Graveyard"]
        self.assertEqual(len(ds_steps_low), 2)
        self.assertEqual(ds_steps_low[0].get("onlyIf"), {"maxLevel": 10})
        self.assertIsNone(ds_steps_low[1].get("onlyIf"))

        # At level 11 (> 10): first camp CANNOT death-skip (Q7002 combat follows),
        # but the final camp CAN death-skip (no combat follows)!
        g_high = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=ELWYNN_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=11,
            max_level=15,
            guide_id="test_ds_high",
            title="DS High",
            accumulate_dungeons=False,
            solver="sop",
            allow_death_skips=True,
        )
        ds_steps_high = [s for s in g_high["steps"] if s["title"] == "Death-Skip to Graveyard"]
        self.assertEqual(len(ds_steps_high), 1)
        self.assertIsNone(ds_steps_high[0].get("onlyIf"))
        # Verify the death-skip happens after the last camp (no complete task after it)
        ds_idx = g_high["steps"].index(ds_steps_high[0])
        for later_step in g_high["steps"][ds_idx + 1 :]:
            for t in later_step["tasks"]:
                self.assertNotEqual(t["type"], "complete")

    def test_split_widely_separated_objectives_into_separate_graph_vertices(self) -> None:
        """Widely separated objectives become separate camp vertices with objIndex; co-located objectives stay merged."""
        db = FixtureDB(self.db_path.parent / "split_obj.sqlite")
        db.add_npc(253092, "Alba Fairmoon", [(WESTFALL_MAP_ID, 0.525, 0.530)], friendly="A", area_id=40)

        # Two distant wells (distance ~0.22 > CAMP_MERGE_DIST=0.055)
        db.add_npc(601, "North Well Mob", [(WESTFALL_MAP_ID, 0.566, 0.187)], friendly="", area_id=40)
        db.add_npc(602, "Central Well Mob", [(WESTFALL_MAP_ID, 0.461, 0.381)], friendly="", area_id=40)

        # Two co-located mobs (distance ~0.01 <= CAMP_MERGE_DIST)
        db.add_npc(603, "Co-located Mob A", [(WESTFALL_MAP_ID, 0.436, 0.689)], friendly="", area_id=40)
        db.add_npc(604, "Co-located Mob B", [(WESTFALL_MAP_ID, 0.440, 0.692)], friendly="", area_id=40)

        db.add_quest(
            8001,
            "Two Distant Wells",
            zone_or_sort=40,
            ui_map_id=WESTFALL_MAP_ID,
            required_level=10,
            quest_level=12,
            xp=450,
            starters=[("npc", 253092)],
            finishers=[("npc", 253092)],
            objectives=[("creature", 601, "Sample North Well"), ("creature", 602, "Sample Central Well")],
        )
        db.add_quest(
            8002,
            "Co-located Pair",
            zone_or_sort=40,
            ui_map_id=WESTFALL_MAP_ID,
            required_level=10,
            quest_level=12,
            xp=450,
            starters=[("npc", 253092)],
            finishers=[("npc", 253092)],
            objectives=[("creature", 603, "Kill Mob A"), ("creature", 604, "Kill Mob B")],
        )
        db.close()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"test_split_{solver_name}",
                title=f"Split Test ({solver_name})",
                accumulate_dungeons=False,
                solver=solver_name,
            )
            q8001_completes = [
                t for s in guide["steps"] for t in s["tasks"]
                if t["type"] == "complete" and t["questId"] == 8001
            ]
            self.assertEqual(len(q8001_completes), 2, f"{solver_name}: expected 2 split complete tasks for Q8001")
            self.assertEqual(sorted(t.get("objIndex") for t in q8001_completes), [1, 2])

            q8002_completes = [
                t for s in guide["steps"] for t in s["tasks"]
                if t["type"] == "complete" and t["questId"] == 8002
            ]
            self.assertEqual(len(q8002_completes), 1, f"{solver_name}: expected 1 unsplit complete task for Q8002")
            self.assertIsNone(q8002_completes[0].get("objIndex"))
            self.assertEqual(len(q8002_completes[0].get("objectiveWaypoints") or []), 2)

    def test_profession_quests_excluded_from_routing_and_tagged_post_solve(self) -> None:
        """Profession-gated quests must not alter the main route and must be attached with onlyIf.skills."""
        db_base = FixtureDB(self.db_path.parent / "prof_base.sqlite")
        db_prof = FixtureDB(self.db_path.parent / "prof_with.sqlite")
        for db in (db_base, db_prof):
            db.add_npc(253395, "Ozwin Ironsprocket", [(WESTFALL_MAP_ID, 0.5153, 0.3231)])
            db.add_npc(36, "Harvest Golem", [(WESTFALL_MAP_ID, 0.5284, 0.3100)])
            db.add_quest(
                92909,
                "Harvesting the Harvesters",
                zone_or_sort=40,
                ui_map_id=WESTFALL_MAP_ID,
                required_level=8,
                quest_level=15,
                xp=1050,
                starters=[("npc", 253395)],
                finishers=[("npc", 253395)],
                objectives=[("creature", 36, "Kill Harvest Golem")],
            )

        # Add an Engineering-only item-drop quest + follow-up to db_prof only
        db_prof.conn.execute(
            "INSERT INTO items (id, name, start_quest) VALUES (255155, 'Precessive Autocognition Assembly', 92910)"
        )
        db_prof.conn.execute(
            "INSERT INTO item_drops (item_id, source_type, source_id, drop_rate) VALUES (255155, 'npc', 36, NULL)"
        )
        db_prof.add_quest(
            92910,
            "Harvesting the Harvesters",
            zone_or_sort=40,
            ui_map_id=WESTFALL_MAP_ID,
            required_level=8,
            quest_level=15,
            xp=525,
            starters=[("item", 255155)],
            finishers=[("npc", 253395)],
            required_skill_id=202,
            required_skill_value=1,
        )
        db_base.close()
        db_prof.close()

        for solver_name in ("sop", "greedy"):
            g_base = compiler.compile_zone_guide(
                db_path=db_base.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"prof_base_{solver_name}",
                title=f"Prof Base ({solver_name})",
                accumulate_dungeons=False,
                solver=solver_name,
            )
            g_prof = compiler.compile_zone_guide(
                db_path=db_prof.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"prof_with_{solver_name}",
                title=f"Prof With ({solver_name})",
                accumulate_dungeons=False,
                solver=solver_name,
            )
            # Main route step count and step waypoints must be identical
            self.assertEqual(len(g_prof["steps"]), len(g_base["steps"]))
            self.assertEqual(
                [s.get("waypoint") for s in g_prof["steps"]],
                [s.get("waypoint") for s in g_base["steps"]],
            )
            # Engineering quest tasks must be present and gated by onlyIf.skills
            q92910_tasks = [
                t for s in g_prof["steps"] for t in s["tasks"]
                if t.get("questId") == 92910
            ]
            self.assertEqual([t["type"] for t in q92910_tasks], ["accept", "turnin"])
            for t in q92910_tasks:
                self.assertEqual(
                    (t.get("onlyIf") or {}).get("skills"),
                    [{"id": 202, "name": "Engineering", "minRank": 1}],
                )


    def test_effort_arrow_label_synthesis(self) -> None:
        import effort

        self.assertEqual(
            effort.summarize_npcs(["Murloc Coastrunner", "Murloc Tidehunter", "Murloc Warrior"]),
            "Kill Murlocs",
        )
        self.assertEqual(
            effort.summarize_npcs(["Timber Wolf", "Young Wolf"]),
            "Kill Wolves",
        )
        self.assertEqual(
            effort.summarize_npcs(["Vile Fin Murloc", "Vile Fin Tidehunter"]),
            "Kill Vile Fin Murlocs",
        )
        self.assertEqual(
            effort.summarize_npcs(["Flesh Eater", "Bone Chewer", "Brain Eater"], hint="Ghoul Fang"),
            "Kill Ghouls",
        )
        self.assertEqual(
            effort.make_objective_effort_label(
                "item", "Collect Molsen Farm Water Sample", (), ["Molsen Farm Water Well"], item_name="Molsen Farm Water Sample"
            ),
            "Use Molsen Farm Water Well",
        )
        self.assertEqual(
            effort.make_objective_effort_label(
                "item", "Collect Milly's Harvest", (), ["Milly's Harvest"], item_name="Milly's Harvest"
            ),
            "Loot Milly's Harvest",
        )
        self.assertEqual(
            effort.combine_effort_labels(["Kill Murloc", "Kill Murloc Streamrunner"]),
            "Kill Murlocs",
        )
        # Shared two-word families must pluralize the head noun, never the leading modifier
        # (e.g. "Tunnel Rat ..." -> "Kill Tunnel Rats", not "Kill Tunnels").
        self.assertEqual(
            effort.summarize_npcs(
                ["Tunnel Rat Vermin", "Tunnel Rat Scout", "Tunnel Rat Geomancer", "Tunnel Rat Digger"],
                hint="Tunnel Rat Ear",
            ),
            "Kill Tunnel Rats",
        )
        self.assertEqual(
            effort.summarize_npcs(["Loch Crocolisk", "Large Loch Crocolisk"]),
            "Kill Loch Crocolisks",
        )
        self.assertEqual(
            effort.summarize_npcs(["Splinter Fist Warrior", "Splinter Fist Taskmaster"]),
            "Kill Splinter Fist Ogres",
        )
        self.assertEqual(
            effort.summarize_npcs(["Tarnished Drudge", "Tarnished Zealot"]),
            "Kill Tarnished",
        )
        self.assertEqual(
            effort.summarize_npcs(["Rockjaw Trogg", "Burly Rockjaw Trogg"]),
            "Kill Rockjaw Troggs",
        )
        self.assertEqual(
            effort.summarize_npcs(["Stonesplinter Trogg", "Stonesplinter Scout"]),
            "Kill Stonesplinter Troggs",
        )
        self.assertEqual(
            effort.summarize_npcs(["Nightbane Dark Runner", "Nightbane Worgen"]),
            "Kill Nightbane Worgen",
        )
        # Internal DNT / kill-credit dummy NPCs must never leak into labels
        self.assertTrue(effort.is_internal_npc_name("DNT KILL CREDIT"))
        self.assertFalse(effort.is_internal_npc_name("Lost Stalker"))
        self.assertEqual(
            effort.format_npc_objective_label("Kill", "DNT KILL CREDIT", "The Turncoat"),
            "Complete [The Turncoat]",
        )
        self.assertEqual(
            effort.summarize_npcs(["DNT KILL CREDIT", "Dead Cultist"]),
            "Kill Dead Cultist",
        )
        self.assertEqual(
            effort.combine_effort_labels(["Complete [The Turncoat]", "Kill Dead Cultist"]),
            "Kill Dead Cultist",
        )

    def test_optional_item_chain_guards_followup_tasks(self) -> None:
        """Follow-up quests chained off an optional item-drop quest must gate turnin/complete on questsActive."""
        db = FixtureDB(self.db_path.parent / "opt_chain.sqlite")
        db.add_npc(234, "Marshal McBride", [(WESTFALL_MAP_ID, 0.56, 0.47)], friendly="A")
        db.add_npc(126, "Murloc Coastrunner", [(WESTFALL_MAP_ID, 0.35, 0.17)], friendly=None)
        db.add_npc(127, "Murloc Tidehunter", [(WESTFALL_MAP_ID, 0.36, 0.18)], friendly=None)
        db.conn.execute("INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (35, 'Footlocker', 40, ?)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (35, 40, ?, 0.26, 0.48)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (36, 'Broken Barrel', 40, ?)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (36, 40, ?, 0.41, 0.48)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO items (id, name, start_quest) VALUES (1357, 'Treasure Map', 136)")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id, drop_rate) VALUES (1357, 'npc', 126, 2.0)")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id, drop_rate) VALUES (1357, 'npc', 127, 2.0)")

        # Anchor quest so the zone has a standard starting hub
        db.add_quest(
            100, "Anchor Quest", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=12, xp=500,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 126, "Kill Murloc Coastrunner")],
        )
        # Optional RNG item-drop root quest (136) -> object follow-up (138)
        db.add_quest(
            136, "Hidden Treasure 1", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=16, xp=600,
            starters=[("item", 1357)], finishers=[("object", 35)],
        )
        db.add_quest(
            138, "Hidden Treasure 2", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=16, xp=700,
            starters=[("object", 35)], finishers=[("object", 36)],
            prereq_single=[136],
        )
        db.close()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"opt_chain_{solver_name}",
                title=f"Opt Chain ({solver_name})",
                accumulate_dungeons=False,
                solver=solver_name,
            )
            tasks = [t for s in guide["steps"] for t in s["tasks"]]
            t136_acc = [t for t in tasks if t.get("questId") == 136 and t["type"] == "accept"]
            t136_turn = [t for t in tasks if t.get("questId") == 136 and t["type"] == "turnin"]
            t138_acc = [t for t in tasks if t.get("questId") == 138 and t["type"] == "accept"]
            t138_turn = [t for t in tasks if t.get("questId") == 138 and t["type"] == "turnin"]
            self.assertEqual(len(t136_acc), 1)
            self.assertTrue(t136_acc[0].get("optional"))
            self.assertEqual((t136_turn[0].get("onlyIf") or {}).get("questsActive"), [136])
            self.assertEqual((t138_acc[0].get("onlyIf") or {}).get("questsCompleted"), [136])
            self.assertEqual((t138_turn[0].get("onlyIf") or {}).get("questsActive"), [138])

    def test_cross_zone_pickups_hub_and_standalone_object(self) -> None:
        """Cross-zone pickups attach to matching hubs or insert minimal-detour standalone steps."""
        db = FixtureDB(self.db_path.parent / "cross_zone.sqlite")
        # Hub at Sentinel Hill (0.53, 0.53), mob camp at Jangolode Mine (0.30, 0.52)
        db.add_npc(234, "Gryan Stoutmantle", [(WESTFALL_MAP_ID, 0.53, 0.53)], friendly="A")
        db.add_npc(1426, "Riverpaw Miner", [(WESTFALL_MAP_ID, 0.30, 0.52)], friendly=None)
        # Off-map finishers (Redridge 1433, The Barrens 1413)
        db.add_npc(266, "Wiley the Black", [(1433, 0.27, 0.45)], friendly="A")
        db.conn.execute("INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (415107, 'Burned-Out Remains', 40, ?)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (415107, 40, ?, 0.3741, 0.507)", (WESTFALL_MAP_ID,))
        db.conn.execute("INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (415106, 'Burned-Out Remains', 17, 1413)")
        db.conn.execute("INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (415106, 17, 1413, 0.4636, 0.739)")

        # Main in-zone quest
        db.add_quest(
            100, "Clear the Mine", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=14, xp=800,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 1426, "Kill Riverpaw Miner")],
        )
        # Cross-zone hub follow-up (requires q=100, turns in at Redridge)
        db.add_quest(
            65, "The Defias Brotherhood", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=14, quest_level=18, xp=1350,
            starters=[("npc", 234)], finishers=[("npc", 266)],
            prereq_single=[100],
        )
        # Cross-zone standalone object pickup (Cozy Sleeping Bag start -> The Barrens)
        db.add_quest(
            79008, "... and that note you found", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=14, quest_level=22, xp=1750,
            starters=[("object", 415107)], finishers=[("object", 415106)],
        )
        # Cross-zone quest with unmet out-of-zone prereq -> must NOT be included
        db.add_quest(
            135, "Unmet Prereq Chain", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=14, quest_level=18, xp=680,
            starters=[("npc", 234)], finishers=[("npc", 266)],
            prereq_single=[9999],
        )
        db.close()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"cz_{solver_name}",
                title=f"Cross-Zone ({solver_name})",
                accumulate_dungeons=False,
                solver=solver_name,
            )
            steps = guide["steps"]
            # Step IDs must remain contiguous s001..sNNN after standalone insertion
            self.assertEqual([s["id"] for s in steps], [f"s{i:03d}" for i in range(1, len(steps) + 1)])

            # q=65 must be attached to the hub turnin step of q=100 (after q=100 turnin)
            q100_turn_idx = next(
                i for i, s in enumerate(steps)
                if any(t.get("questId") == 100 and t["type"] == "turnin" for t in s["tasks"])
            )
            q65_idx = next(
                i for i, s in enumerate(steps)
                if any(t.get("questId") == 65 and t["type"] == "accept" for t in s["tasks"])
            )
            self.assertEqual(q65_idx, q100_turn_idx)
            t65 = next(t for t in steps[q65_idx]["tasks"] if t.get("questId") == 65)
            self.assertTrue(t65.get("optional"))
            self.assertEqual(t65["label"], "Accept [The Defias Brotherhood] (Redridge Mountains)")
            self.assertEqual((t65.get("onlyIf") or {}).get("questsCompleted"), [100])

            # q=79008 must be a standalone pickup step with objectId=415107 and optional=True
            q79008_steps = [
                (i, s) for i, s in enumerate(steps)
                if any(t.get("questId") == 79008 and t["type"] == "accept" for t in s["tasks"])
            ]
            self.assertEqual(len(q79008_steps), 1)
            _, st_sb = q79008_steps[0]
            self.assertEqual(len(st_sb["tasks"]), 1)
            t_sb = st_sb["tasks"][0]
            self.assertTrue(t_sb.get("optional"))
            self.assertEqual(t_sb["objectId"], 415107)
            self.assertEqual(t_sb["arrowLabel"], "Interact with Burned-Out Remains")
            self.assertEqual(t_sb["label"], "Accept [... and that note you found] (The Barrens)")

            # q=135 (unmet prereq) must be excluded
            all_qids = {t.get("questId") for s in steps for t in s["tasks"]}
            self.assertNotIn(135, all_qids)

        # Opt-out flag disables cross-zone pickups cleanly
        guide_no_cz = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="cz_off",
            title="Cross-Zone Off",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            solver="sop",
        )
        all_qids_off = {t.get("questId") for s in guide_no_cz["steps"] for t in s["tasks"]}
        self.assertNotIn(65, all_qids_off)
        self.assertNotIn(79008, all_qids_off)

    def test_foreign_zone_objectives_standalone_merged_and_filtered(self) -> None:
        """Foreign-zone quests with in-zone objectives emit questsActive-gated complete tasks."""
        db = FixtureDB(self.db_path.parent / "foreign_objs.sqlite")
        # Hub at Sentinel Hill (0.53, 0.53), mob camp at Jangolode Mine (0.30, 0.52)
        db.add_npc(234, "Gryan Stoutmantle", [(WESTFALL_MAP_ID, 0.53, 0.53)], friendly="A")
        db.add_npc(1426, "Riverpaw Miner", [(WESTFALL_MAP_ID, 0.30, 0.52)], friendly=None)
        # Stormwind NPC (Baros Alexston) on map 1453
        db.add_npc(1646, "Baros Alexston", [(1453, 0.5774, 0.4786)], friendly="A")
        # Redridge NPC + Redridge Goretusk (spawns in both Redridge 1433 and Westfall 1436)
        db.add_npc(344, "Chef Breanna", [(1433, 0.22, 0.43)], friendly="A")
        db.add_npc(547, "Great Goretusk", [(1433, 0.30, 0.50), (WESTFALL_MAP_ID, 0.50, 0.40)], friendly=None)
        # Simple Compass object in Westfall (away from camp > CAMP_MERGE_DIST)
        db.conn.execute(
            "INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (1166, 'Simple Compass', 40, ?)",
            (WESTFALL_MAP_ID,),
        )
        db.conn.execute(
            "INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (1166, 40, ?, 0.3624, 0.5452)",
            (WESTFALL_MAP_ID,),
        )
        db.conn.execute("INSERT INTO items (id, name) VALUES (2998, 'Simple Compass')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (2998, 'object', 1166)")
        # Multi-objective foreign quest item: obj 1 drops from Riverpaw Miner (Westfall), obj 2 in Redridge
        db.conn.execute("INSERT INTO items (id, name) VALUES (5555, 'Miner Relic')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (5555, 'npc', 1426)")
        db.conn.execute("INSERT INTO items (id, name) VALUES (5556, 'Redridge Relic')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (5556, 'npc', 344)")
        # Own-zone-completable foreign quest item (drops in both Redridge & Westfall)
        db.conn.execute("INSERT INTO items (id, name) VALUES (2296, 'Great Goretusk Snout')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (2296, 'npc', 547)")

        # Main in-zone quest
        db.add_quest(
            100, "Clear the Mine", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=14, xp=800,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 1426, "Kill Riverpaw Miner")],
        )
        # 1. Standalone foreign-zone objective (Humble Beginnings)
        db.add_quest(
            399, "Humble Beginnings", ui_map_id=1453, zone_or_sort=1519,
            required_level=10, quest_level=15, xp=1050,
            starters=[("npc", 1646)], finishers=[("npc", 1646)],
            objectives=[("item", 2998, None)],
        )
        # 2. Multi-objective foreign-zone quest sharing target NPC with in-zone camp
        db.add_quest(
            500, "Relics of the Mines", ui_map_id=1453, zone_or_sort=1519,
            required_level=10, quest_level=15, xp=1000,
            starters=[("npc", 1646)], finishers=[("npc", 1646)],
            objectives=[("item", 5555, None), ("item", 5556, None)],
        )
        # 3. Foreign-zone quest whose objective also spawns in its own zone (Redridge) -> must be excluded
        db.add_quest(
            92, "Redridge Goulash", ui_map_id=1433, zone_or_sort=44,
            required_level=15, quest_level=18, xp=1350,
            starters=[("npc", 344)], finishers=[("npc", 344)],
            objectives=[("item", 2296, None)],
        )
        db.close()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"fz_{solver_name}",
                title=f"Foreign Objs ({solver_name})",
                accumulate_dungeons=False,
                include_cross_zone_pickups=False,
                solver=solver_name,
            )
            steps = guide["steps"]
            self.assertEqual([s["id"] for s in steps], [f"s{i:03d}" for i in range(1, len(steps) + 1)])

            # q=399 must be a standalone conditional complete step gated by questsActive={399}
            q399_steps = [
                s for s in steps
                if any(t.get("questId") == 399 and t["type"] == "complete" for t in s["tasks"])
            ]
            self.assertEqual(len(q399_steps), 1)
            self.assertEqual(q399_steps[0]["title"], "Humble Beginnings")
            self.assertEqual(len(q399_steps[0]["tasks"]), 1)
            t399 = q399_steps[0]["tasks"][0]
            self.assertEqual(t399["onlyIf"], {"questsActive": [399]})
            self.assertNotIn("optional", t399)
            self.assertNotIn("objIndex", t399)
            self.assertAlmostEqual(t399["waypoint"]["x"], 0.3624, places=3)
            self.assertAlmostEqual(t399["waypoint"]["y"], 0.5452, places=3)

            # q=500 obj 1 must merge into the Riverpaw Miner camp step with objIndex=1
            q100_camp = next(
                s for s in steps
                if any(t.get("questId") == 100 and t["type"] == "complete" for t in s["tasks"])
            )
            t500_list = [t for t in q100_camp["tasks"] if t.get("questId") == 500]
            self.assertEqual(len(t500_list), 1)
            self.assertEqual(t500_list[0]["objIndex"], 1)
            self.assertEqual(t500_list[0]["onlyIf"], {"questsActive": [500]})

            # q=92 (already completable in its own zone) must be excluded
            all_qids = {t.get("questId") for s in steps for t in s["tasks"]}
            self.assertNotIn(92, all_qids)

        # Opt-out flag disables foreign-zone objectives cleanly
        guide_off = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="fz_off",
            title="Foreign Objs Off",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        all_qids_off = {t.get("questId") for s in guide_off["steps"] for t in s["tasks"]}
        self.assertNotIn(399, all_qids_off)
        self.assertNotIn(500, all_qids_off)

    def test_multi_zone_sop_auto_splits_on_level_wall(self) -> None:
        """Multi-zone SOP naturally splits Zone A -> Zone B -> Zone A when Zone A hits a level wall."""
        DARKSHORE_MAP_ID = 1439
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "multi_zone.sqlite")

        # Zone A (Westfall, 1436): 1 low-level quest + 1 high-level quest (req=15, qlvl=19)
        db.add_npc(101, "Westfall Hub", [(WESTFALL_MAP_ID, 0.56, 0.52)], area_id=40)
        db.add_npc(102, "Westfall Boar", [(WESTFALL_MAP_ID, 0.52, 0.48)], friendly="H", area_id=40)
        db.add_npc(103, "Old Murk-Eye", [(WESTFALL_MAP_ID, 0.30, 0.76)], friendly="H", area_id=40)

        db.add_quest(
            1, "Early Westfall",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=10, xp=7000,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            objectives=[("creature", 102, "Kill Boar")],
        )
        db.add_quest(
            2, "Late Westfall Menace",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=15, quest_level=19, xp=2000,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            objectives=[("creature", 103, "Kill Old Murk-Eye")],
        )

        # Zone B (Darkshore, 1439): mid-level quests that level the player from 11 -> 15
        db.add_npc(201, "Auberdine Hub", [(DARKSHORE_MAP_ID, 0.36, 0.45)], area_id=148)
        db.add_npc(202, "Darkshore Crawler", [(DARKSHORE_MAP_ID, 0.38, 0.48)], friendly="H", area_id=148)
        for qid, qlvl in [(10, 11), (11, 12), (12, 13), (13, 14)]:
            db.add_quest(
                qid, f"Darkshore Quest {qid}",
                ui_map_id=DARKSHORE_MAP_ID, zone_or_sort=148,
                required_level=11, quest_level=qlvl, xp=8000,
                starters=[("npc", 201)], finishers=[("npc", 201)],
                objectives=[("creature", 202, f"Kill Crawler {qid}")],
            )
        db.close()

        guides = compiler.compile_multi_zone_guides(
            db_path=db.path,
            map_ids=[WESTFALL_MAP_ID, DARKSHORE_MAP_ID],
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id_prefix="alliance_wf_ds",
            next_guide="alliance_deadmines",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            start_map_id=WESTFALL_MAP_ID,
            ils_iterations=4,
        )

        # Must auto-split into 3 parts: Westfall Part 1 -> Darkshore -> Westfall Part 2
        self.assertEqual(len(guides), 3)
        self.assertIn("Westfall Part 1", guides[0]["title"])
        self.assertIn("Darkshore", guides[1]["title"])
        self.assertIn("Westfall Part 2", guides[2]["title"])

        # nextGuide chain must link p1 -> p2 -> p3 -> alliance_deadmines
        self.assertEqual(guides[0]["nextGuide"], guides[1]["id"])
        self.assertEqual(guides[1]["nextGuide"], guides[2]["id"])
        self.assertEqual(guides[2]["nextGuide"], "alliance_deadmines")

        # Boundary travel steps on parts 1 and 2, none on final part
        self.assertEqual(guides[0]["steps"][-1]["title"], "Travel to Darkshore")
        self.assertEqual(guides[1]["steps"][-1]["title"], "Travel to Westfall")
        self.assertNotIn("Travel to", guides[2]["steps"][-1]["title"])

        # Verify quest placement across the split
        p1_qids = {t.get("questId") for s in guides[0]["steps"] for t in s["tasks"] if t.get("questId")}
        p2_qids = {t.get("questId") for s in guides[1]["steps"] for t in s["tasks"] if t.get("questId")}
        p3_qids = {t.get("questId") for s in guides[2]["steps"] for t in s["tasks"] if t.get("questId")}
        self.assertEqual(p1_qids, {1})
        self.assertEqual(p2_qids, {10, 11, 12, 13})
        self.assertEqual(p3_qids, {2})

        # All emitted guides must produce valid Lua
        for g in guides:
            lua_src = compiler.emit_lua(g)
            self.assertIn(g["id"], lua_src)

    def test_external_prereq_preserved_and_chain_gated(self) -> None:
        """Quests whose prerequisite is outside the zone keep questsCompleted and gate follow-ups on questsActive."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "ext_prereq.sqlite")

        db.add_npc(234, "Darkshire Clerk", [(WESTFALL_MAP_ID, 0.53, 0.53)], friendly="A")
        db.add_npc(999, "Elwynn Courier", [(1429, 0.42, 0.65)], friendly="A")
        db.add_npc(1426, "Riverpaw Miner", [(WESTFALL_MAP_ID, 0.30, 0.52)], friendly=None)

        # Normal in-zone quest
        db.add_quest(
            100, "In-Zone Starter", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=12, xp=800,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 1426, "Kill Riverpaw Miner")],
        )
        # Out-of-zone bridge quest (Elwynn -> Westfall, not loadable in single-zone Westfall)
        db.add_quest(
            78, "Stalvan Bridge", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=12, xp=500,
            starters=[("npc", 999)], finishers=[("npc", 234)],
        )
        # In-zone continuation depending on out-of-zone Q78, plus follow-up Q80
        db.add_quest(
            79, "Stalvan Return", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=12, xp=400,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            prereq_single=[78],
        )
        db.add_quest(
            80, "Stalvan Finale", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=12, xp=600,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            prereq_single=[79],
        )
        db.close()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"ext_{solver_name}",
                title=f"External Prereq ({solver_name})",
                accumulate_dungeons=False,
                include_cross_zone_pickups=False,
                include_foreign_zone_objectives=False,
                solver=solver_name,
            )
            tasks = [t for s in guide["steps"] for t in s["tasks"]]
            t79_acc = next(t for t in tasks if t.get("questId") == 79 and t["type"] == "accept")
            t79_trn = next(t for t in tasks if t.get("questId") == 79 and t["type"] == "turnin")
            t80_acc = next(t for t in tasks if t.get("questId") == 80 and t["type"] == "accept")
            t80_trn = next(t for t in tasks if t.get("questId") == 80 and t["type"] == "turnin")

            # Q79 must retain its external prereq [78] on accept and gate turnin on questsActive
            self.assertEqual((t79_acc.get("onlyIf") or {}).get("questsCompleted"), [78])
            self.assertEqual((t79_trn.get("onlyIf") or {}).get("questsActive"), [79])
            # Downstream Q80 must gate accept on [79] and turnin on questsActive=[80]
            self.assertEqual((t80_acc.get("onlyIf") or {}).get("questsCompleted"), [79])
            self.assertEqual((t80_trn.get("onlyIf") or {}).get("questsActive"), [80])

    def test_foreign_tagged_cross_zone_pickup_discovered(self) -> None:
        """Cross-zone delivery tagged to another zone is still attached if it starts here with met prereqs."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "foreign_cz.sqlite")

        db.add_npc(234, "Watcher", [(WESTFALL_MAP_ID, 0.53, 0.53)], friendly="A")
        db.add_npc(1426, "Defias Thug", [(WESTFALL_MAP_ID, 0.30, 0.52)], friendly=None)
        db.add_npc(4961, "Stormwind Envoy", [(1453, 0.60, 0.60)], friendly="A")

        db.add_quest(
            1244, "The Missing Diplomat (In-Zone)", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=14, xp=800,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 1426, "Kill Defias Thug")],
        )
        # Tagged to Stormwind (1453), but starts in Westfall at NPC 234 and turns in at Stormwind
        db.add_quest(
            1245, "The Missing Diplomat", ui_map_id=1453, zone_or_sort=1519,
            required_level=10, quest_level=14, xp=500,
            starters=[("npc", 234)], finishers=[("npc", 4961)],
            prereq_single=[1244],
        )
        db.close()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=10,
            max_level=20,
            guide_id="fcz_sop",
            title="Foreign-Tagged Cross-Zone Pickup",
            accumulate_dungeons=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        tasks = [t for s in guide["steps"] for t in s["tasks"]]
        t1245 = [t for t in tasks if t.get("questId") == 1245 and t["type"] == "accept"]
        self.assertEqual(len(t1245), 1)
        self.assertTrue(t1245[0].get("optional"))
        self.assertEqual(t1245[0]["label"], "Accept [The Missing Diplomat] (Stormwind City)")
        self.assertEqual((t1245[0].get("onlyIf") or {}).get("questsCompleted"), [1244])

    def test_multi_zone_cross_map_chain_end_to_end(self) -> None:
        """Multi-zone SOP loads cross-map bridge quests and routes a Stalvan-style chain in full order."""
        DUSKWOOD_MAP_ID = 1431
        ELWYNN_MAP_ID = 1429
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "stalvan_mz.sqlite")

        db.add_npc(263, "Lord Ello", [(DUSKWOOD_MAP_ID, 0.72, 0.46)], friendly="A", area_id=10)
        db.add_npc(295, "Marshal Dughan", [(ELWYNN_MAP_ID, 0.42, 0.65)], friendly="A", area_id=12)
        db.add_npc(400, "Elwynn Informant", [(ELWYNN_MAP_ID, 0.45, 0.60)], friendly=None, area_id=12)

        # Q66: Duskwood -> Duskwood
        db.add_quest(
            66, "Stalvan Part 1", ui_map_id=DUSKWOOD_MAP_ID, zone_or_sort=10,
            required_level=18, quest_level=22, xp=500,
            starters=[("npc", 263)], finishers=[("npc", 263)],
        )
        # Q69: Duskwood -> Elwynn (cross-map delivery)
        db.add_quest(
            69, "Stalvan Part 2", ui_map_id=DUSKWOOD_MAP_ID, zone_or_sort=10,
            required_level=18, quest_level=22, xp=800,
            starters=[("npc", 263)], finishers=[("npc", 295)],
            prereq_single=[66],
        )
        # Q78: Elwynn -> Duskwood (with objective in Elwynn)
        db.add_quest(
            78, "Stalvan Part 3", ui_map_id=DUSKWOOD_MAP_ID, zone_or_sort=10,
            required_level=18, quest_level=22, xp=1200,
            starters=[("npc", 295)], finishers=[("npc", 263)],
            objectives=[("creature", 400, "Question Elwynn Informant")],
            prereq_single=[69],
        )
        # Q79: Duskwood -> Duskwood (depends on cross-map Q78)
        db.add_quest(
            79, "Stalvan Part 4", ui_map_id=DUSKWOOD_MAP_ID, zone_or_sort=10,
            required_level=18, quest_level=22, xp=1500,
            starters=[("npc", 263)], finishers=[("npc", 263)],
            prereq_single=[78],
        )
        db.close()

        guides = compiler.compile_multi_zone_guides(
            db_path=db.path,
            map_ids=[DUSKWOOD_MAP_ID, ELWYNN_MAP_ID],
            faction="Alliance",
            race=None,
            min_level=18,
            max_level=30,
            guide_id_prefix="alliance_stalvan_test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=True,
            include_foreign_zone_objectives=True,
            start_map_id=DUSKWOOD_MAP_ID,
            ils_iterations=2,
        )

        # Flatten all quest tasks in execution order across parts
        seq = [
            (t["type"], t["questId"], (t.get("waypoint") or s.get("waypoint") or {}).get("mapId"))
            for g in guides
            for s in g["steps"]
            for t in s["tasks"]
            if t.get("questId") in {66, 69, 78, 79}
        ]
        # Every quest in the chain must be accepted and turned in, in strict precedence order
        expected_order = [
            ("accept", 66, DUSKWOOD_MAP_ID),
            ("turnin", 66, DUSKWOOD_MAP_ID),
            ("accept", 69, DUSKWOOD_MAP_ID),
            ("turnin", 69, ELWYNN_MAP_ID),
            ("accept", 78, ELWYNN_MAP_ID),
            ("complete", 78, ELWYNN_MAP_ID),
            ("turnin", 78, DUSKWOOD_MAP_ID),
            ("accept", 79, DUSKWOOD_MAP_ID),
            ("turnin", 79, DUSKWOOD_MAP_ID),
        ]
        self.assertEqual(seq, expected_order)

        # Because Q78 is in-tour, Q79 turnin must NOT be gated on questsActive (not an external chain)
        t79_trn = next(
            t for g in guides for s in g["steps"] for t in s["tasks"]
            if t.get("questId") == 79 and t["type"] == "turnin"
        )
        self.assertNotIn("questsActive", t79_trn.get("onlyIf") or {})

    def test_class_quests_partitioned_without_distorting_tour(self) -> None:
        """Class-gated quests attach post-routing with onlyIf.classes and never add steps to the main tour."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)

        db_base = FixtureDB(Path(tmpdir.name) / "cls_base.sqlite")
        db_base.add_npc(101, "Hub NPC", [(WESTFALL_MAP_ID, 0.56, 0.52)], friendly="A")
        db_base.add_npc(102, "Boar", [(WESTFALL_MAP_ID, 0.45, 0.45)], friendly=None)
        db_base.add_quest(
            1, "Universal Quest", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=11, xp=500,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            objectives=[("creature", 102, "Kill Boar")],
        )
        db_base.close()

        db_with = FixtureDB(Path(tmpdir.name) / "cls_with.sqlite")
        db_with.add_npc(101, "Hub NPC", [(WESTFALL_MAP_ID, 0.56, 0.52)], friendly="A")
        db_with.add_npc(102, "Boar", [(WESTFALL_MAP_ID, 0.45, 0.45)], friendly=None)
        db_with.add_npc(201, "Paladin Trainer", [(WESTFALL_MAP_ID, 0.80, 0.80)], friendly="A")
        db_with.add_npc(202, "Far Undead", [(WESTFALL_MAP_ID, 0.10, 0.10)], friendly=None)
        db_with.add_quest(
            1, "Universal Quest", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=11, xp=500,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            objectives=[("creature", 102, "Kill Boar")],
        )
        # Paladin-only quest (class mask 2) + follow-up inheriting class gate
        db_with.add_quest(
            2, "Tome of Divinity", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=-141,
            required_level=10, quest_level=12, xp=600, required_classes=2,
            starters=[("npc", 201)], finishers=[("npc", 201)],
            objectives=[("creature", 202, "Slay Far Undead")],
        )
        db_with.add_quest(
            3, "Tome Follow-up", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=-141,
            required_level=10, quest_level=12, xp=400, required_classes=0,
            starters=[("npc", 201)], finishers=[("npc", 201)],
            prereq_single=[2],
        )
        db_with.close()

        for solver_name in ("sop", "greedy"):
            g_base = compiler.compile_zone_guide(
                db_path=db_base.path, map_id=WESTFALL_MAP_ID, faction="Alliance", race=None,
                min_level=10, max_level=20, guide_id=f"cls_base_{solver_name}",
                title=f"Class Base ({solver_name})", accumulate_dungeons=False,
                include_cross_zone_pickups=False, include_foreign_zone_objectives=False,
                solver=solver_name,
            )
            g_with = compiler.compile_zone_guide(
                db_path=db_with.path, map_id=WESTFALL_MAP_ID, faction="Alliance", race=None,
                min_level=10, max_level=20, guide_id=f"cls_with_{solver_name}",
                title=f"Class With ({solver_name})", accumulate_dungeons=False,
                include_cross_zone_pickups=False, include_foreign_zone_objectives=False,
                solver=solver_name,
            )
            # Adding far-away class quests must not add steps or shift main waypoints
            self.assertEqual(len(g_with["steps"]), len(g_base["steps"]))
            self.assertEqual(
                [s.get("waypoint") for s in g_with["steps"]],
                [s.get("waypoint") for s in g_base["steps"]],
            )
            for qid in (2, 3):
                q_tasks = [t for s in g_with["steps"] for t in s["tasks"] if t.get("questId") == qid]
                self.assertGreaterEqual(len(q_tasks), 2)
                for t in q_tasks:
                    self.assertEqual((t.get("onlyIf") or {}).get("classes"), ["Paladin"])

    def test_ingest_lua_map_and_ui_map_inference(self) -> None:
        """iter_lua_map handles 1-based JSON arrays (Dun Morogh area_id=1) and infer_quest_ui_maps honors allowlist."""
        import importlib.util
        ingest_path = Path(__file__).resolve().parents[1] / "ingest" / "ingest.py"
        spec = importlib.util.spec_from_file_location("forever_ingest", ingest_path)
        assert spec and spec.loader
        ingest_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ingest_mod)

        # 1. iter_lua_map handles both dict and 1-based list (area_id=1)
        self.assertEqual(ingest_mod.iter_lua_map([[[29.9, 71.2]]]), [(1, [[29.9, 71.2]])])
        self.assertEqual(ingest_mod.iter_lua_map({"12": [[42.1, 65.9]]}), [(12, [[42.1, 65.9]])])
        self.assertEqual(ingest_mod.iter_lua_map([]), [])

        # 2. infer_quest_ui_maps infers class/camping/profession quests but skips holidays/special
        conn = sqlite3.connect(":memory:")
        conn.executescript(ingest_mod.SCHEMA_SQL)
        cur = conn.cursor()
        # Outdoor Elwynn (1429) vs Capital Stormwind (1453)
        cur.execute("INSERT INTO npc_spawns VALUES (10, 12, 1429, 0.42, 0.65, NULL)")
        cur.execute("INSERT INTO npc_spawns VALUES (11, 1519, 1453, 0.50, 0.50, NULL)")
        # Q1: Class quest (-141) starting & finishing in Elwynn -> inferred 1429
        cur.execute(
            "INSERT INTO quests (id, name, faction, zone_or_sort, ui_map_id, ui_map_source, xp) VALUES (1, 'Paladin Trial', 'Alliance', -141, NULL, NULL, 500)"
        )
        cur.execute("INSERT INTO quest_starters VALUES (1, 'npc', 10)")
        cur.execute("INSERT INTO quest_finishers VALUES (1, 'npc', 10)")
        # Q2: Cross-zone Camping (-666) starting in Elwynn (1429), finishing in Stormwind (1453) -> inferred 1429 (starter)
        cur.execute(
            "INSERT INTO quests (id, name, faction, zone_or_sort, ui_map_id, ui_map_source, xp) VALUES (2, 'Camping 101', 'Alliance', -666, NULL, NULL, 300)"
        )
        cur.execute("INSERT INTO quest_starters VALUES (2, 'npc', 10)")
        cur.execute("INSERT INTO quest_finishers VALUES (2, 'npc', 11)")
        # Q3: Holiday/Special (-284) -> must stay NULL
        cur.execute(
            "INSERT INTO quests (id, name, faction, zone_or_sort, ui_map_id, ui_map_source, xp) VALUES (3, 'Childrens Week', 'Alliance', -284, NULL, NULL, 500)"
        )
        cur.execute("INSERT INTO quest_starters VALUES (3, 'npc', 11)")
        cur.execute("INSERT INTO quest_finishers VALUES (3, 'npc', 11)")

        count = ingest_mod.infer_quest_ui_maps(cur)
        self.assertEqual(count, 2)
        rows = dict(cur.execute("SELECT id, ui_map_id || ':' || COALESCE(ui_map_source, 'NULL') FROM quests").fetchall())
        self.assertEqual(rows[1], "1429:inferred")
        self.assertEqual(rows[2], "1429:inferred")
        self.assertIsNone(cur.execute("SELECT ui_map_id FROM quests WHERE id = 3").fetchone()[0])
        conn.close()

    def test_multi_point_object_quest_not_merged_with_kill_camp(self) -> None:
        """Multi-point fixed-object quests (e.g. 3 scattered chests/boxes) must not merge into a nearby kill camp."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "multi_obj_merge.sqlite")

        db.add_npc(10, "Hub NPC", [(WESTFALL_MAP_ID, 0.25, 0.70)], friendly="A", area_id=40)
        db.add_npc(20, "Frostmane Troll Whelp", [(WESTFALL_MAP_ID, 0.2630, 0.7960)], friendly=None, area_id=40)
        for oid, oname, ox, oy, iid in [
            (301, "Felix's Box", 0.2088, 0.7607, 401),
            (302, "Felix's Chest", 0.2278, 0.8000, 402),
            (303, "Felix's Bucket of Bolts", 0.2633, 0.7928, 403),
        ]:
            db.conn.execute(
                "INSERT INTO objects (id, name, zone_id, ui_map_id) VALUES (?, ?, 40, ?)",
                (oid, oname, WESTFALL_MAP_ID),
            )
            db.conn.execute(
                "INSERT INTO object_spawns (object_id, area_id, ui_map_id, x, y) VALUES (?, 40, ?, ?, ?)",
                (oid, WESTFALL_MAP_ID, ox, oy),
            )
            db.conn.execute("INSERT INTO items (id, name) VALUES (?, ?)", (iid, oname))
            db.conn.execute(
                "INSERT INTO item_drops (item_id, source_type, source_id) VALUES (?, 'object', ?)",
                (iid, oid),
            )

        db.add_quest(
            182, "The Troll Cave",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=4, xp=360,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[("npc", 20, "Frostmane Troll Whelp")],
        )
        db.add_quest(
            3361, "A Refugee's Quandary",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=3, xp=250,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[
                ("item", 401, "Felix's Box"),
                ("item", 402, "Felix's Chest"),
                ("item", 403, "Felix's Bucket of Bolts"),
            ],
        )
        db.conn.commit()

        for solver_name in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=1,
                max_level=10,
                guide_id=f"multi_obj_{solver_name}",
                title=f"Multi Obj ({solver_name})",
                accumulate_dungeons=False,
                include_cross_zone_pickups=False,
                include_foreign_zone_objectives=False,
                solver=solver_name,
            )
            steps = guide["steps"]
            q3361_steps = [
                s for s in steps
                if any(t.get("questId") == 3361 and t["type"] == "complete" for t in s["tasks"])
            ]
            self.assertEqual(len(q3361_steps), 1, f"{solver_name}: expected standalone q=3361 complete step")
            complete_qids = {t.get("questId") for t in q3361_steps[0]["tasks"] if t["type"] == "complete"}
            self.assertEqual(
                complete_qids, {3361},
                f"{solver_name}: q=3361 must not merge with q=182 kill camp, got {complete_qids}",
            )
        db.conn.close()

    def test_timed_quest_metadata_resolution(self) -> None:
        """Timed quest overrides, text fallback parsing, false-positive guards, and STAY_ALIVE flags."""
        import timed_quests

        # Curated overrides
        self.assertEqual(timed_quests.resolve_quest_timing(3364, 0, None), (300, False))
        self.assertEqual(timed_quests.resolve_quest_timing(257, 8, None), (900, False))
        self.assertEqual(timed_quests.resolve_quest_timing(258, 8, None), (720, False))
        self.assertEqual(timed_quests.resolve_quest_timing(647, 1, None), (900, True))

        # Text fallback parsing (numeric + spelled-out words + hours)
        self.assertEqual(
            timed_quests.resolve_quest_timing(99901, 0, '["Kill 6 Boars within 15 minutes."]'),
            (900, False),
        )
        self.assertEqual(
            timed_quests.resolve_quest_timing(99902, 0, '["Deliver the soup before it gets cold in five minutes!"]'),
            (300, False),
        )
        self.assertEqual(
            timed_quests.resolve_quest_timing(99903, 0, '["Return to the hunter within one hour."]'),
            (3600, False),
        )
        self.assertEqual(
            timed_quests.resolve_quest_timing(99904, 1, '["Protect the villager without dying."]'),
            (None, True),
        )

        # False positives must NOT trigger timers
        for non_timed_text in (
            '["Remy \\"Two Times\\" wants you to speak with Marshal Dughan."]',
            '["Provide Blightcaller with 50 gold for his time."]',
            '["Gather Expired Poison for Innkeeper Zizplink."]',
            '["Kill Grik\'nir the Cold and retrieve his journal."]',
        ):
            limit_sec, stay_alive = timed_quests.resolve_quest_timing(99999, 0, non_timed_text)
            self.assertIsNone(limit_sec, f"Unexpected timer parsed from {non_timed_text}")
            self.assertFalse(stay_alive)

    def test_timed_delivery_avoids_combat_detour(self) -> None:
        """A tight 5-minute delivery (e.g. Scalding Mornbrew) must not detour through a multi-quest combat cave."""
        DUN_MOROGH_MAP_ID = 1426
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "timed_delivery.sqlite")

        # Real Coldridge Valley geometry: Anvilmar (north), Grelin/Nori camp (south), Troll Cave (further south)
        db.add_npc(836, "Durnan Furcutter", [(DUN_MOROGH_MAP_ID, 0.2877, 0.6637)], friendly="A", area_id=1)
        db.add_npc(12738, "Nori Pridedrift", [(DUN_MOROGH_MAP_ID, 0.2498, 0.7596)], friendly="A", area_id=1)
        db.add_npc(786, "Grelin Whitebeard", [(DUN_MOROGH_MAP_ID, 0.2505, 0.7570)], friendly="A", area_id=1)
        db.add_npc(706, "Frostmane Troll Whelp", [(DUN_MOROGH_MAP_ID, 0.2630, 0.7960)], friendly=None, area_id=1)
        db.add_npc(808, "Grik'nir the Cold", [(DUN_MOROGH_MAP_ID, 0.3050, 0.8010)], friendly=None, area_id=1)

        # Two cave combat quests between Grelin and Anvilmar
        db.add_quest(
            1599, "Beginnings", ui_map_id=DUN_MOROGH_MAP_ID, zone_or_sort=1,
            required_level=1, quest_level=4, xp=360,
            starters=[("npc", 836)], finishers=[("npc", 836)],
            objectives=[("creature", 706, "Collect Feather Charm")],
        )
        db.add_quest(
            218, "The Stolen Journal", ui_map_id=DUN_MOROGH_MAP_ID, zone_or_sort=1,
            required_level=1, quest_level=5, xp=450,
            starters=[("npc", 786)], finishers=[("npc", 786)],
            objectives=[("creature", 808, "Kill Grik'nir the Cold")],
        )
        # Timed 5-minute delivery from Nori Pridedrift -> Durnan Furcutter
        db.add_quest(
            3364, "Scalding Mornbrew Delivery", ui_map_id=DUN_MOROGH_MAP_ID, zone_or_sort=1,
            required_level=4, quest_level=5, xp=225,
            starters=[("npc", 12738)], finishers=[("npc", 836)],
            objectives_text_json='["Take a Scalding Mornbrew to Durnan Furcutter inside Anvilmar before it gets cold in five minutes!"]',
        )
        db.close()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=DUN_MOROGH_MAP_ID,
            faction="Alliance",
            race="Gnome",
            min_level=1,
            max_level=10,
            guide_id="timed_delivery_sop",
            title="Timed Delivery SOP",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        pos = task_positions(guide)
        acc_idx, _ = pos[("accept", 3364)]
        trn_idx, _ = pos[("turnin", 3364)]
        self.assertLess(acc_idx, trn_idx)

        # No combat ("complete") steps may occur between accepting and turning in the 5-minute delivery
        between_types = [
            t["type"]
            for s in guide["steps"][acc_idx + 1 : trn_idx]
            for t in s["tasks"]
        ]
        self.assertNotIn("complete", between_types)

        # Accept hub step carries a player-facing timed-quest note
        acc_note = guide["steps"][acc_idx].get("note", "")
        self.assertIn("Scalding Mornbrew Delivery", acc_note)
        self.assertIn("5 min", acc_note)

    def test_timed_combat_quest_avoids_long_detour(self) -> None:
        """A timed combat quest (e.g. A Hunter's Challenge, 12m) must not detour across distant unrelated camps."""
        LOCH_MODAN_MAP_ID = 1432
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "timed_combat.sqlite")

        # Farstrider Lodge (east), Boars (central-east), Bingles & distant islands (west/north)
        db.add_npc(1187, "Daryl the Youngling", [(LOCH_MODAN_MAP_ID, 0.8347, 0.6546)], friendly="A", area_id=38)
        db.add_npc(6577, "Bingles Blastenheimer", [(LOCH_MODAN_MAP_ID, 0.6350, 0.4780)], friendly="A", area_id=38)
        db.add_npc(1192, "Elder Mountain Boar", [(LOCH_MODAN_MAP_ID, 0.6640, 0.4035)], friendly=None, area_id=38)
        db.add_npc(2001, "Distant Island Mob 1", [(LOCH_MODAN_MAP_ID, 0.4800, 0.3000)], friendly=None, area_id=38)
        db.add_npc(2002, "Distant Island Mob 2", [(LOCH_MODAN_MAP_ID, 0.4200, 0.5500)], friendly=None, area_id=38)
        db.add_npc(2003, "Distant Island Mob 3", [(LOCH_MODAN_MAP_ID, 0.3500, 0.2500)], friendly=None, area_id=38)

        # Timed 12-minute combat quest at Farstrider Lodge
        db.add_quest(
            258, "A Hunter's Challenge", ui_map_id=LOCH_MODAN_MAP_ID, zone_or_sort=38,
            required_level=11, quest_level=15, xp=950,
            starters=[("npc", 1187)], finishers=[("npc", 1187)],
            objectives=[("creature", 1192, "Kill Elder Mountain Boar")],
            objectives_text_json='["Kill 5 Elder Mountain Boars and return to Daryl the Youngling in the Farstrider Lodge within 12 minutes."]',
        )
        # Several distant untimed quests that would blow the 12-minute timer if sandwiched inside 258
        for qid, mob_id, qname in (
            (2038, 2001, "Island Run 1"),
            (2039, 2002, "Island Run 2"),
            (2040, 2003, "Island Run 3"),
        ):
            db.add_quest(
                qid, qname, ui_map_id=LOCH_MODAN_MAP_ID, zone_or_sort=38,
                required_level=11, quest_level=14, xp=800,
                starters=[("npc", 6577)], finishers=[("npc", 6577)],
                objectives=[("creature", mob_id, f"Kill Mob {mob_id}")],
            )
        db.close()

        conn = sqlite3.connect(str(db.path))
        quests = compiler.load_zone_quests(conn, LOCH_MODAN_MAP_ID, "Alliance", None, 10, 16)
        conn.close()
        graph = compiler.build_quest_graph(quests, LOCH_MODAN_MAP_ID)
        self.assertTrue(graph.has_timed_quests)
        tour, metrics = compiler.solve_zone_sop(graph, start_level=12)
        self.assertEqual(metrics.timed_overflows, 0)
        self.assertEqual(metrics.timed_penalty, 0.0)

    def test_stay_alive_quest_forbids_death_skip_while_active(self) -> None:
        """A STAY_ALIVE (quest_flags & 1) quest must block Spirit Healer death-skips while active."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)

        def compile_with_flags(q_flags: int) -> dict[str, Any]:
            db = FixtureDB(Path(tmpdir.name) / f"sa_{q_flags}.sqlite")
            # Hub right next to Spirit Healer; combat camp very far away -> death-skip saves huge walk time
            db.add_npc(6491, "Spirit Healer", [(WESTFALL_MAP_ID, 0.50, 0.50)], friendly="AH")
            db.add_npc(100, "Quest Giver", [(WESTFALL_MAP_ID, 0.51, 0.50)], friendly="A")
            db.add_npc(200, "Far Mob", [(WESTFALL_MAP_ID, 0.10, 0.10)], friendly=None)
            db.add_quest(
                647, "MacKreel's Test", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
                required_level=1, quest_level=5, xp=500,
                starters=[("npc", 100)], finishers=[("npc", 100)],
                objectives=[("creature", 200, "Kill Far Mob")],
                quest_flags=q_flags,
            )
            db.close()
            # Use quest ID 99647 (not in timed_quests.json) so ONLY quest_flags controls stay_alive
            conn = sqlite3.connect(str(db.path))
            conn.execute("UPDATE quests SET id = 99647 WHERE id = 647")
            conn.execute("UPDATE quest_starters SET quest_id = 99647 WHERE quest_id = 647")
            conn.execute("UPDATE quest_finishers SET quest_id = 99647 WHERE quest_id = 647")
            conn.execute("UPDATE quest_objectives SET quest_id = 99647 WHERE quest_id = 647")
            conn.commit()
            conn.close()
            return compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=5,
                max_level=10,
                guide_id=f"sa_test_{q_flags}",
                title=f"Stay Alive {q_flags}",
                accumulate_dungeons=False,
                include_cross_zone_pickups=False,
                include_foreign_zone_objectives=False,
                solver="sop",
                allow_death_skips=True,
            )

        g_normal = compile_with_flags(0)
        g_stay_alive = compile_with_flags(1)

        normal_ds = [s for s in g_normal["steps"] if s["title"] == "Death-Skip to Graveyard"]
        sa_ds = [s for s in g_stay_alive["steps"] if s["title"] == "Death-Skip to Graveyard"]

        self.assertEqual(len(normal_ds), 1, "Expected death-skip when STAY_ALIVE is not set")
        self.assertEqual(len(sa_ds), 0, "Death-skip must be forbidden while STAY_ALIVE quest is active")
        self.assertIn("Do not die", g_stay_alive["steps"][0].get("note", ""))

    def test_vendor_in_item_drops_resolves_as_vendor_purchase_not_kill(self) -> None:
        """Friendly vendor listed in both item_drops and item_vendors must emit a vendor buy, not 'Kill <Vendor>'."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "vendor_overlap.sqlite")
        # Kharanos-style hub: quest giver + friendly innkeeper vendor + hostile boars
        db.add_npc(1267, "Ragnar Thunderbrew", [(WESTFALL_MAP_ID, 0.4683, 0.5236)], friendly="A", npc_flags=3)
        db.add_npc(1247, "Innkeeper Belm", [(WESTFALL_MAP_ID, 0.4738, 0.5252)], friendly="A", npc_flags=135)
        db.add_npc(1125, "Crag Boar", [(WESTFALL_MAP_ID, 0.4545, 0.6200)], friendly=None, npc_flags=0)

        db.conn.execute("INSERT INTO items (id, name) VALUES (2886, 'Crag Boar Rib')")
        db.conn.execute("INSERT INTO items (id, name) VALUES (2894, 'Rhapsody Malt')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (2886, 'npc', 1125)")
        # QuestieDB overlap: Rhapsody Malt has Innkeeper Belm in BOTH item_drops and item_vendors
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (2894, 'npc', 1247)")
        db.conn.execute("INSERT INTO item_vendors (item_id, npc_id) VALUES (2894, 1247)")

        db.add_quest(
            384, "Beer Basted Boar Ribs",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=5, quest_level=7, xp=630,
            starters=[("npc", 1267)], finishers=[("npc", 1267)],
            objectives=[("item", 2886, None), ("item", 2894, None)],
            objectives_text_json='["Ragnar Thunderbrew wants 6 Crag Boar Ribs and a mug of Rhapsody Malt."]',
        )
        db.conn.commit()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=10,
            guide_id="vendor_overlap_test",
            title="Vendor Overlap Test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        all_tasks = [t for s in guide["steps"] for t in s["tasks"]]
        self.assertFalse(
            any("Kill Innkeeper Belm" in str(t.get("arrowLabel", "")) for t in all_tasks),
            f"Must never emit 'Kill Innkeeper Belm', got tasks: {all_tasks}",
        )
        buy_tasks = [t for t in all_tasks if t["type"] == "item" and t.get("itemId") == 2894]
        self.assertEqual(len(buy_tasks), 1, f"Expected 1 vendor item buy task for Rhapsody Malt, got {buy_tasks}")
        self.assertEqual(buy_tasks[0]["vendorNpcId"], 1247)
        self.assertEqual(buy_tasks[0]["vendorName"], "Innkeeper Belm")
        # Boar rib objective still compiles as a kill task
        rib_tasks = [t for t in all_tasks if t["type"] == "complete" and t.get("questId") == 384]
        self.assertEqual(len(rib_tasks), 1)
        self.assertEqual(rib_tasks[0].get("arrowLabel"), "Kill Crag Boar")
        db.conn.close()

    def test_friendly_npc_objectives_use_talk_to_not_kill(self) -> None:
        """Friendly NPC creature/item objectives emit 'Talk to ...' while neutral mobs & explicit kills stay 'Kill ...'."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "friendly_objs.sqlite")
        db.add_npc(10, "Quest Giver", [(WESTFALL_MAP_ID, 0.50, 0.50)], friendly="A", npc_flags=3)
        # Friendly own-faction NPC + neutral innkeeper (npc_flags > 0)
        db.add_npc(101, "Rathiril Sunlance", [(WESTFALL_MAP_ID, 0.52, 0.50)], friendly="A", npc_flags=0)
        db.add_npc(102, "Coriella Calmbreeze", [(WESTFALL_MAP_ID, 0.53, 0.50)], friendly="AH", npc_flags=132)
        # Friendly NPC giving a report item
        db.add_npc(103, "Watchman Dillinger", [(WESTFALL_MAP_ID, 0.54, 0.50)], friendly="A", npc_flags=3)
        # Neutral attackable mob (friendly='AH', npc_flags=0) -> must stay "Kill Princess"
        db.add_npc(330, "Princess", [(WESTFALL_MAP_ID, 0.65, 0.65)], friendly="AH", npc_flags=0)
        # Scripted turn-hostile NPC (friendly='A', npc_flags=0, explicit 'kill' in text) -> must stay "Kill ..."
        db.add_npc(1754, "Lord Gregor Lescovar", [(WESTFALL_MAP_ID, 0.70, 0.70)], friendly="A", npc_flags=0)

        db.conn.execute("INSERT INTO items (id, name) VALUES (5001, 'Dillinger Report')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (5001, 'npc', 103)")
        db.conn.execute("INSERT INTO items (id, name) VALUES (1006, 'Brass Collar')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (1006, 'npc', 330)")

        db.add_quest(
            901, "Welcome to Village",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=300,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[("creature", 101, None), ("creature", 102, None)],
            objectives_text_json='["Speak with Rathiril Sunlance and Coriella Calmbreeze."]',
        )
        db.add_quest(
            902, "Patience",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=300,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[("item", 5001, None)],
            objectives_text_json='["Obtain a report from Watchman Dillinger."]',
        )
        db.add_quest(
            88, "Princess Must Die!",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=400,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[("item", 1006, None)],
            objectives_text_json='["Kill Princess and bring back her collar."]',
        )
        db.add_quest(
            434, "The Attack!",
            ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=400,
            starters=[("npc", 10)], finishers=[("npc", 10)],
            objectives=[("creature", 1754, None)],
            objectives_text_json='["Wait for their conversation, then kill Lord Gregor Lescovar."]',
        )
        db.conn.commit()

        quests = compiler.load_zone_quests(db.conn, WESTFALL_MAP_ID, "Alliance", None, 1, 10)
        self.assertEqual([o.arrow_label for o in quests[901].objectives], [
            "Talk to Rathiril Sunlance",
            "Talk to Coriella Calmbreeze",
        ])
        self.assertEqual(quests[902].objectives[0].arrow_label, "Talk to Watchman Dillinger")
        self.assertEqual(quests[88].objectives[0].arrow_label, "Kill Princess")
        self.assertEqual(quests[434].objectives[0].arrow_label, "Kill Lord Gregor Lescovar")
        # Compound effort label preservation
        import effort

        self.assertEqual(
            effort.combine_effort_labels(["Kill Boars & Bears", "Kill Boars"]),
            "Kill Boars & Bears",
        )
        self.assertEqual(
            effort.combine_effort_labels(["Talk to Rathiril Sunlance", "Talk to Coriella Calmbreeze"]),
            "Talk to Rathiril Sunlance (+1)",
        )
        self.assertEqual(
            effort.combine_effort_labels(["Talk to Gordo", "Talk to Dillinger"]),
            "Talk to Gordo & Dillinger",
        )
        db.conn.close()

    def test_annotate_ux_notes_deferred_split_objectives_and_emitter(self) -> None:
        """Post-lowering annotate_ux_notes flags split quests hidden beyond preview_horizon and skips near/conditional splits."""
        import emitter
        import lower

        def make_step(sid: str, tasks: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
            st: dict[str, Any] = {"id": sid, "title": f"Step {sid}", "tasks": tasks}
            st.update(extra)
            return st

        # Build a guide with:
        # - q=99162 split across s001 (obj 3), s006 (obj 1, gap 5 > 3), s011 (obj 2, gap 5 > 3)
        # - q=500 split across s002 (obj 1), s004 (obj 2, gap 2 <= 3 -> should NOT annotate)
        # - q=600 conditional questsActive split mixed into unconditional s001 and s007 -> must NOT leak note
        # - q=700 cross-guide split from guide1 s009 (obj 1) to guide2 s001 (obj 2)
        guide1: dict[str, Any] = {
            "schemaVersion": 1,
            "id": "test_p1",
            "title": "Dun Morogh (1-10)",
            "faction": "Alliance",
            "minLevel": 1,
            "maxLevel": 10,
            "meta": {"gameBuild": "1.60.1", "interfaceVersion": 16001, "questieDbCommit": "abc", "compiledAt": "2027-01-01T00:00:00Z"},
            "steps": [
                make_step("s001", [
                    {"type": "complete", "questId": 99162, "objIndex": 3, "label": "Collect Coalbeard's Rifle"},
                    {"type": "complete", "questId": 600, "objIndex": 1, "label": "Foreign Obj 1", "onlyIf": {"questsActive": [600]}},
                ]),
                make_step("s002", [{"type": "complete", "questId": 500, "objIndex": 1, "label": "Near Obj 1"}]),
                make_step("s003", [{"type": "goto", "label": "Filler 3"}]),
                make_step("s004", [{"type": "complete", "questId": 500, "objIndex": 2, "label": "Near Obj 2"}]),
                make_step("s005", [{"type": "goto", "label": "Filler 5"}]),
                make_step("s006", [
                    {"type": "complete", "questId": 99162, "objIndex": 1, "label": "Collect Stoneanvil's Rifle"},
                ], note="Existing tip."),
                make_step("s007", [
                    {"type": "goto", "label": "Filler 7"},
                    {"type": "complete", "questId": 600, "objIndex": 2, "label": "Foreign Obj 2", "onlyIf": {"questsActive": [600]}},
                ]),
                make_step("s008", [{"type": "goto", "label": "Filler 8"}]),
                make_step("s009", [{"type": "complete", "questId": 700, "objIndex": 1, "label": "Cross Obj 1"}]),
                make_step("s010", [{"type": "goto", "label": "Filler 10"}]),
                make_step("s011", [{"type": "complete", "questId": 99162, "objIndex": 2, "label": "Collect Sunhammer's Rifle"}]),
            ],
        }
        guide2: dict[str, Any] = {
            "schemaVersion": 1,
            "id": "test_p2",
            "title": "Loch Modan (10-14)",
            "faction": "Alliance",
            "minLevel": 10,
            "maxLevel": 14,
            "meta": {"gameBuild": "1.60.1", "interfaceVersion": 16001, "questieDbCommit": "abc", "compiledAt": "2027-01-01T00:00:00Z"},
            "steps": [
                make_step("s001", [{"type": "complete", "questId": 700, "objIndex": 2, "label": "Cross Obj 2"}]),
            ],
        }
        qnames = {99162: "Treacherous Cold", 500: "Near Quest", 600: "Foreign Quest", 700: "Cross Zone Quest"}

        count = lower.annotate_ux_notes([guide1, guide2], qnames, preview_horizon=3)
        self.assertEqual(count, 3)

        # s001: 1/3 for Treacherous Cold, no leak from conditional q=600
        s1 = guide1["steps"][0]
        self.assertEqual(
            s1.get("note"),
            "Only 1/3 for [Treacherous Cold] here — remaining 2 collected later on the route.",
        )
        self.assertTrue(s1.get("noteOnComplete"))

        # s002: gap=2 <= 3 -> untouched
        self.assertNotIn("note", guide1["steps"][1])
        self.assertNotIn("noteOnComplete", guide1["steps"][1])

        # s006: appends cleanly to existing note, 2/3 -> final objective
        s6 = guide1["steps"][5]
        self.assertEqual(
            s6.get("note"),
            "Existing tip. 2/3 for [Treacherous Cold] here — final objective collected later on the route.",
        )
        self.assertTrue(s6.get("noteOnComplete"))

        # s009: cross-guide split mentions next guide title
        s9 = guide1["steps"][8]
        self.assertEqual(
            s9.get("note"),
            "Only 1/2 for [Cross Zone Quest] here — final objective is in Loch Modan (10-14).",
        )
        self.assertTrue(s9.get("noteOnComplete"))

        # Final parts (s011 in guide1, s001 in guide2) are not annotated
        self.assertNotIn("note", guide1["steps"][10])
        self.assertNotIn("note", guide2["steps"][0])

        # Idempotent if run a second time
        self.assertEqual(lower.annotate_ux_notes([guide1, guide2], qnames, preview_horizon=3), 0)

        # Validates against schema and emits noteOnComplete = true cleanly in Lua (omitting false)
        guide1["steps"][2]["note"] = "Pre-step hint."
        guide1["steps"][2]["noteOnComplete"] = False
        lua_src = emitter.emit_lua(guide1)
        self.assertIn("noteOnComplete = true,", lua_src)
        self.assertNotIn("noteOnComplete = false", lua_src)

    def test_timed_and_stay_alive_hub_notes_set_note_on_complete(self) -> None:
        """Timed and STAY_ALIVE accept-hub notes set noteOnComplete=True so auto-accept echoes them to chat."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "timed_noc.sqlite")
        db.add_npc(100, "Quest Giver", [(WESTFALL_MAP_ID, 0.50, 0.50)], friendly="A")
        db.add_npc(200, "Far Mob", [(WESTFALL_MAP_ID, 0.10, 0.10)], friendly=None)
        db.add_quest(
            99648, "Fragile Delivery", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=500,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            objectives=[("creature", 200, "Kill Far Mob")],
            quest_flags=1,
        )
        db.close()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=5,
            max_level=10,
            guide_id="stay_alive_noc",
            title="Stay Alive NoteOnComplete",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        self.assertIn("Do not die", guide["steps"][0].get("note", ""))
        self.assertTrue(guide["steps"][0].get("noteOnComplete"))

    def test_asymmetric_exclusive_to_keeps_both_and_orders_accepts(self) -> None:
        """One-way A.exclusiveTo = [B] keeps both quests and orders Accept(A) before Accept(B).

        Regression test for Dun Morogh q=282 (Senir's Observations, exclusiveTo=[287]) vs
        q=287 (Frostmane Hold, exclusiveTo=[]), where _resolve_exclusions previously
        dropped q=287 even though q=287 had higher chain_xp and doing 282 -> 287 is valid.
        """
        import graph

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "asym_excl.sqlite")
        # Hub 1 (breadcrumb starter), Hub 2 (main quest giver + breadcrumb turnin), Mob camp
        db.add_npc(100, "Grelin Whitebeard", [(WESTFALL_MAP_ID, 0.25, 0.70)], friendly="A")
        db.add_npc(101, "Senir Whitebeard", [(WESTFALL_MAP_ID, 0.47, 0.54)], friendly="A")
        db.add_npc(200, "Frostmane Headhunter", [(WESTFALL_MAP_ID, 0.24, 0.52)], friendly=None)

        # q=282: lower-level breadcrumb with asymmetric exclusiveTo=[287]
        db.add_quest(
            282, "Senir's Observations", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=335,
            starters=[("npc", 100)], finishers=[("npc", 101)],
            exclusive_to=[287],
        )
        # q=287: higher-level kill quest with no exclusiveTo
        db.add_quest(
            287, "Frostmane Hold", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=7, quest_level=9, xp=590,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            objectives=[("creature", 200, "Kill Frostmane Headhunter")],
        )
        # q=291: follow-up requiring 287
        db.add_quest(
            291, "The Reports", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=7, quest_level=10, xp=420,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            prereq_group=[287],
        )
        db.close()

        conn = sqlite3.connect(str(db.path))
        qs = compiler.load_zone_quests(conn, WESTFALL_MAP_ID, "Alliance", None, 1, 12)
        conn.close()

        g_single = graph.build_quest_graph(qs, WESTFALL_MAP_ID)
        self.assertEqual(set(g_single.quests.keys()), {282, 287, 291})
        acc_282 = g_single.node_lookup[(282, "accept")]
        acc_287 = g_single.node_lookup[(287, "accept")]
        self.assertIn(acc_282, g_single.preds[acc_287])

        g_multi = graph.build_multi_zone_graph({WESTFALL_MAP_ID: qs})
        self.assertEqual(set(g_multi.quests.keys()), {282, 287, 291})
        self.assertIn(
            g_multi.node_lookup[(282, "accept")],
            g_multi.preds[g_multi.node_lookup[(287, "accept")]],
        )

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=12,
            guide_id="asym_excl_test",
            title="Asymmetric Exclusive Test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        task_pos: dict[tuple[str, int], int] = {}
        for idx, step in enumerate(guide["steps"]):
            for task in step["tasks"]:
                qid = task.get("questId")
                if qid is not None:
                    task_pos[(task["type"], qid)] = idx

        self.assertIn(("accept", 282), task_pos)
        self.assertIn(("accept", 287), task_pos)
        self.assertIn(("complete", 287), task_pos)
        self.assertIn(("turnin", 287), task_pos)
        self.assertIn(("accept", 291), task_pos)
        self.assertLessEqual(task_pos[("accept", 282)], task_pos[("accept", 287)])

    def test_symmetric_exclusive_to_drops_loser_and_cascades_unsatisfiable_followups(self) -> None:
        """Symmetric mutual exclusion keeps higher chain_xp, drops peer, and cascades to dependent quests."""
        import graph

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "sym_excl.sqlite")
        db.add_npc(100, "Quest Giver", [(WESTFALL_MAP_ID, 0.50, 0.50)], friendly="A")

        # Winning branch: q=1001 (600 xp) <-> q=1002 (300 xp)
        db.add_quest(
            1001, "Winning Branch", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=600,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            exclusive_to=[1002],
        )
        db.add_quest(
            1002, "Losing Branch", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=300,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            exclusive_to=[1001],
        )
        # Follow-up exclusively requiring the losing branch -> must cascade-drop
        db.add_quest(
            1003, "Losing Followup", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=200,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            prereq_single=[1002],
        )
        # Shared OR-prereq follow-up satisfied by either 1001 or 1002 -> must be kept
        db.add_quest(
            1004, "Shared Followup", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=250,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            prereq_single=[1001, 1002],
        )
        db.close()

        conn = sqlite3.connect(str(db.path))
        qs = compiler.load_zone_quests(conn, WESTFALL_MAP_ID, "Alliance", None, 1, 10)
        conn.close()

        g = graph.build_quest_graph(qs, WESTFALL_MAP_ID)
        self.assertEqual(set(g.quests.keys()), {1001, 1004})
        self.assertIn(g.node_lookup[(1001, "turnin")], g.preds[g.node_lookup[(1004, "accept")]])

    def test_multi_zone_restores_cross_zone_exclusive_to(self) -> None:
        """Multi-zone compilation restores cross-zone exclusiveTo edges filtered out per-zone."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "mz_excl.sqlite")
        db.add_npc(100, "Elwynn NPC", [(ELWYNN_MAP_ID, 0.42, 0.66)], friendly="A", area_id=12)
        db.add_npc(101, "Westfall NPC", [(WESTFALL_MAP_ID, 0.56, 0.53)], friendly="A", area_id=40)

        # Cross-zone symmetric exclusion: 2001 (Elwynn, 500 xp) <-> 2002 (Westfall, 200 xp)
        db.add_quest(
            2001, "Elwynn Variant", ui_map_id=ELWYNN_MAP_ID, zone_or_sort=12,
            required_level=1, quest_level=5, xp=500,
            starters=[("npc", 100)], finishers=[("npc", 100)],
            exclusive_to=[2002],
        )
        db.add_quest(
            2002, "Westfall Variant", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=200,
            starters=[("npc", 101)], finishers=[("npc", 101)],
            exclusive_to=[2001],
        )
        # Anchor quest in Westfall so both maps stay non-empty
        db.add_quest(
            2003, "Westfall Anchor", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=400,
            starters=[("npc", 101)], finishers=[("npc", 101)],
        )
        db.close()

        guides = compiler.compile_multi_zone_guides(
            db_path=db.path,
            map_ids=[ELWYNN_MAP_ID, WESTFALL_MAP_ID],
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=10,
            guide_id_prefix="mz_excl_test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            ils_iterations=20,
        )
        all_qids = {
            t["questId"]
            for g in guides
            for s in g["steps"]
            for t in s["tasks"]
            if t.get("questId") is not None
        }
        self.assertIn(2001, all_qids)
        self.assertNotIn(2002, all_qids)
        self.assertIn(2003, all_qids)

    def test_parent_quest_vendor_helper_distracting_jarven(self) -> None:
        """Repeatable parent_quest helper (Distracting Jarven -> Bitter Rivals) emits vendor buy + repeatable turn-in and filters decoy barrel quest."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "bitter_rivals.sqlite")
        # Brewnall Village quest giver (far west) + Kharanos Inn (Belm, Jarven, Barrels)
        db.add_npc(1375, "Marleth Barleybrew", [(WESTFALL_MAP_ID, 0.3019, 0.4553)], friendly="A", npc_flags=2)
        db.add_npc(1247, "Innkeeper Belm", [(WESTFALL_MAP_ID, 0.4738, 0.5252)], friendly="A", npc_flags=135)
        db.add_npc(1373, "Jarven Thunderbrew", [(WESTFALL_MAP_ID, 0.4765, 0.5266)], friendly="A", npc_flags=2)
        db.add_object(269, "Guarded Thunder Ale Barrel", [(WESTFALL_MAP_ID, 0.4772, 0.5270)])
        db.add_object(270, "Unguarded Thunder Ale Barrel", [(WESTFALL_MAP_ID, 0.4772, 0.5270)])

        db.conn.execute("INSERT INTO items (id, name) VALUES (2686, 'Thunder Ale')")
        # Mirror QuestieDB overlap where vendor is in both item_drops and item_vendors
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (2686, 'npc', 1247)")
        db.conn.execute("INSERT INTO item_vendors (item_id, npc_id) VALUES (2686, 1247)")

        # Parent quest: Bitter Rivals (delivery, 0 objectives)
        db.add_quest(
            310, "Bitter Rivals", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=2, quest_level=6, xp=135,
            starters=[("npc", 1375)], finishers=[("object", 270)],
        )
        # Repeatable helper: Distracting Jarven (needs Thunder Ale)
        db.add_quest(
            308, "Distracting Jarven", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=7, xp=None,
            starters=[("npc", 1373)], finishers=[("npc", 1373)],
            objectives=[("item", 2686, None)],
            special_flags=1, parent_quest=310,
        )
        # Decoy empty-objective helper: Guarded Thunderbrew Barrel
        db.add_quest(
            403, "Guarded Thunderbrew Barrel", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=1, xp=None,
            starters=[("object", 269)], finishers=[("object", 269)],
            special_flags=1, parent_quest=310,
        )
        # Follow-up quest: Return to Marleth
        db.add_quest(
            311, "Return to Marleth", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=2, quest_level=7, xp=630,
            starters=[("object", 270)], finishers=[("npc", 1375)],
            prereq_single=[310],
        )
        db.conn.commit()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=10,
            guide_id="bitter_rivals_test",
            title="Bitter Rivals Test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        all_tasks = [t for s in guide["steps"] for t in s["tasks"]]
        # Decoy q=403 must be filtered out
        self.assertFalse(any(t.get("questId") == 403 for t in all_tasks), "Decoy q=403 must be excluded")

        # Locate Kharanos step containing Bitter Rivals turnin
        turnin_step = next(
            s for s in guide["steps"]
            if any(t["type"] == "turnin" and t.get("questId") == 310 for t in s["tasks"])
        )
        tlist = turnin_step["tasks"]
        buy_idx = next(i for i, t in enumerate(tlist) if t["type"] == "item" and t.get("itemId") == 2686)
        jarven_idx = next(i for i, t in enumerate(tlist) if t["type"] == "turnin" and t.get("questId") == 308)
        barrel_idx = next(i for i, t in enumerate(tlist) if t["type"] == "turnin" and t.get("questId") == 310)
        self.assertLess(buy_idx, jarven_idx)
        self.assertLess(jarven_idx, barrel_idx)

        buy_t = tlist[buy_idx]
        self.assertEqual(buy_t["vendorNpcId"], 1247)
        self.assertEqual(buy_t["questId"], 308)
        self.assertEqual(buy_t["parentQuestId"], 310)
        self.assertEqual(buy_t.get("onlyIf", {}).get("questsActive"), [310])

        jarven_t = tlist[jarven_idx]
        self.assertEqual(jarven_t["npcId"], 1373)
        self.assertEqual(jarven_t["parentQuestId"], 310)
        self.assertTrue(jarven_t.get("repeatable"))
        self.assertEqual(jarven_t.get("onlyIf", {}).get("questsActive"), [310])

        # Verify Lua emission includes new fields cleanly
        import emitter
        lua_src = emitter.emit_lua(guide)
        self.assertIn("parentQuestId = 310,", lua_src)
        self.assertIn("repeatable = true,", lua_src)
        db.conn.close()

    def test_parent_quest_pre_camp_object_helpers(self) -> None:
        """Pre-camp repeatable helpers (lootable object item + trigger object) order before parent combat and merge nearby triggers."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "pre_camp_helpers.sqlite")
        # Tirisfal-style: Gunther on island next to Crate of Candles; Lillith + Dinner Table on mainland
        db.add_npc(1497, "Gunther Arcanus", [(WESTFALL_MAP_ID, 0.6820, 0.4192)], friendly="A", npc_flags=2)
        db.add_npc(1946, "Lillith Nefara", [(WESTFALL_MAP_ID, 0.6667, 0.4497)], friendly=None, npc_flags=0)
        db.add_object(1586, "Crate of Candles", [(WESTFALL_MAP_ID, 0.6816, 0.4202)])
        db.add_object(1557, "Lillith's Dinner Table", [(WESTFALL_MAP_ID, 0.6664, 0.4488)])
        db.conn.execute("INSERT INTO items (id, name) VALUES (3080, 'Candle of Beckoning')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (3080, 'object', 1586)")

        db.add_quest(
            409, "Proving Allegiance", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=4, quest_level=8, xp=680,
            starters=[("npc", 1497)], finishers=[("npc", 1497)],
            objectives=[("creature", 1946, None)],
        )
        db.add_quest(
            410, "The Dormant Shade", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=4, quest_level=8, xp=None,
            starters=[("object", 1557)], finishers=[("object", 1557)],
            objectives=[("item", 3080, None)],
            special_flags=1, parent_quest=409,
        )
        # Redundant empty-obj sibling crate quest (covered by q=410's item drop)
        db.add_quest(
            431, "Candles of Beckoning", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=4, quest_level=8, xp=None,
            starters=[("object", 1586)], finishers=[("object", 1586)],
            special_flags=1, parent_quest=409,
        )

        # Duskwood-style: single empty-objective summon trigger (Eliza's Grave Dirt -> Kill Eliza)
        db.add_npc(263, "Lord Ello Ebonlocke", [(WESTFALL_MAP_ID, 0.7200, 0.4600)], friendly="A", npc_flags=2)
        db.add_npc(314, "Eliza", [(WESTFALL_MAP_ID, 0.2882, 0.3091)], friendly=None, npc_flags=0)
        db.add_object(51708, "Eliza's Grave Dirt", [(WESTFALL_MAP_ID, 0.2887, 0.3075)])
        db.add_quest(
            253, "Bride of the Embalmer", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=5, quest_level=8, xp=900,
            starters=[("npc", 263)], finishers=[("npc", 263)],
            objectives=[("creature", 314, None)],
        )
        db.add_quest(
            254, "Digging Through the Dirt", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=5, quest_level=8, xp=None,
            starters=[("object", 51708)], finishers=[("object", 51708)],
            special_flags=1, parent_quest=253,
        )
        db.conn.commit()

        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=10,
            guide_id="pre_camp_helpers_test",
            title="Pre-Camp Helpers Test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        flat = [(si, ti, t) for si, s in enumerate(guide["steps"]) for ti, t in enumerate(s["tasks"])]
        self.assertFalse(any(t.get("questId") == 431 for _, _, t in flat), "Redundant q=431 must be excluded")

        # Candle loot precedes Dinner Table trigger which shares step with Kill Lillith
        candle_pos = next((si, ti) for si, ti, t in flat if t["type"] == "item" and t.get("itemId") == 3080)
        table_pos = next((si, ti) for si, ti, t in flat if t["type"] == "turnin" and t.get("questId") == 410)
        lillith_pos = next((si, ti) for si, ti, t in flat if t["type"] == "complete" and t.get("questId") == 409)
        self.assertLess(candle_pos, table_pos)
        self.assertEqual(table_pos[0], lillith_pos[0], "Lillith's Dinner Table should merge into Lillith camp step")
        self.assertLess(table_pos[1], lillith_pos[1])

        candle_t = guide["steps"][candle_pos[0]]["tasks"][candle_pos[1]]
        self.assertEqual(candle_t["parentQuestId"], 409)
        self.assertEqual(candle_t["parentStage"], "complete")
        self.assertEqual(candle_t["objectId"], 1586)

        # Eliza's Grave Dirt trigger merges into Eliza camp step right before Kill Eliza
        grave_pos = next((si, ti) for si, ti, t in flat if t["type"] == "turnin" and t.get("questId") == 254)
        eliza_pos = next((si, ti) for si, ti, t in flat if t["type"] == "complete" and t.get("questId") == 253)
        self.assertEqual(grave_pos[0], eliza_pos[0], "Eliza's Grave Dirt should merge into Eliza camp step")
        self.assertLess(grave_pos[1], eliza_pos[1])
        grave_t = guide["steps"][grave_pos[0]]["tasks"][grave_pos[1]]
        self.assertEqual(grave_t["parentQuestId"], 253)
        self.assertEqual(grave_t["parentStage"], "complete")
        self.assertTrue(grave_t.get("repeatable"))
        db.conn.close()

    def test_hub_talk_batches_into_hub_and_never_bridges_into_cave(self) -> None:
        """Pure talk objectives at an existing hub become hub `talk` nodes and cannot bridge into nearby camps."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "hub_talk.sqlite")

        # Hub at Kharanos (~0.47, 0.53)
        db.add_npc(100, "Eric Brighthammer", [(WESTFALL_MAP_ID, 0.4670, 0.5394)], friendly="A", npc_flags=2)
        db.add_npc(101, "Gremlock Pilsnor", [(WESTFALL_MAP_ID, 0.4767, 0.5231)], friendly="A", npc_flags=16)
        db.add_npc(102, "Tognus Flintfire", [(WESTFALL_MAP_ID, 0.4534, 0.5194)], friendly="A", npc_flags=2)
        db.add_npc(103, "Mountaineer Gretchen", [(WESTFALL_MAP_ID, 0.4410, 0.5707)], friendly="A", npc_flags=2)

        # Cave objectives outside hub (~0.43, 0.496 and ~0.41, 0.480):
        # Note dist(Gremlock 0.4767,0.5231 -> Cornelius 0.4303,0.4962) = 0.0536 <= 0.055!
        db.add_npc(201, "Mountaineer Cornelius", [(WESTFALL_MAP_ID, 0.4303, 0.4962)], friendly="A", npc_flags=2)
        db.add_object(301, "Flintfire's Shipment", [(WESTFALL_MAP_ID, 0.4110, 0.4801)])
        db.conn.execute("INSERT INTO items (id, name) VALUES (401, 'Flintfire Shipment')")
        db.conn.execute("INSERT INTO item_drops (item_id, source_type, source_id) VALUES (401, 'object', 301)")

        # Pure hub talk quest (Camping 101: Cooking style)
        db.add_quest(
            9001, "Camping 101: Cooking", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=5, xp=270,
            starters=[("npc", 100)], finishers=[("npc", 101)],
            objectives=[("creature", 101, None)],
            objectives_text_json='["Speak with Gremlock Pilsnor in Kharanos to learn to become a cook."]',
        )
        # Cave find-friendly-NPC quest (Mountaineer Cornelius in Grizzled Den)
        db.add_quest(
            9002, "Secure the Mountain", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=350,
            starters=[("npc", 103)], finishers=[("npc", 103)],
            objectives=[("creature", 201, None)],
            objectives_text_json='["Find Mountaineer Cornelius in the Grizzled Den for Mountaineer Gretchen."]',
        )
        # Cave object-loot quest
        db.add_quest(
            9003, "Flintfire's Shipment", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=6, xp=630,
            starters=[("npc", 102)], finishers=[("npc", 102)],
            objectives=[("item", 401, None)],
            objectives_text_json='["Collect 8 Flintfire Shipments from the Grizzled Den."]',
        )
        db.conn.commit()

        from graph import WORK_TIME_NPC, build_quest_graph

        quests = compiler.load_zone_quests(db.conn, WESTFALL_MAP_ID, "Alliance", None, 1, 10)
        g = build_quest_graph(quests, WESTFALL_MAP_ID)

        # 9001 talk objective snaps onto the Kharanos hub as kind="talk" with 2.0s work and NO camp overlap
        self.assertIn((9001, "talk"), g.node_lookup)
        self.assertNotIn((9001, "camp"), g.node_lookup)
        talk_nd = g.nodes[g.node_lookup[(9001, "talk")]]
        fin_nd = g.nodes[g.node_lookup[(9001, "turnin")]]
        self.assertEqual(talk_nd.hub_id, fin_nd.hub_id)
        self.assertEqual(talk_nd.work_time, WORK_TIME_NPC)
        self.assertEqual(g.camp_overlap[talk_nd.idx], frozenset())

        # 9002 (Cornelius inside cave) stays a camp node and overlaps 9003 (Shipment inside cave)
        self.assertIn((9002, "camp"), g.node_lookup)
        c9002 = g.node_lookup[(9002, "camp")]
        c9003 = g.node_lookup[(9003, "camp")]
        self.assertIsNone(g.nodes[c9002].hub_id)
        self.assertIn(c9003, g.camp_overlap[c9002])

        # Lowered guide validates cleanly and batches Talk to Gremlock Pilsnor into the hub step
        guide = compiler.compile_zone_guide(
            db_path=db.path,
            map_id=WESTFALL_MAP_ID,
            faction="Alliance",
            race=None,
            min_level=1,
            max_level=10,
            guide_id="hub_talk_test",
            title="Hub Talk Test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            solver="sop",
        )
        talk_steps = [
            s for s in guide["steps"]
            if any(t["type"] == "complete" and t.get("questId") == 9001 for t in s["tasks"])
        ]
        self.assertEqual(len(talk_steps), 1)
        self.assertTrue(
            talk_steps[0]["title"].startswith("Hub:"),
            f"Expected 9001 talk task inside Hub step, got {talk_steps[0]['title']!r}",
        )
        self.assertFalse(
            any(t.get("questId") in (9002, 9003) and t["type"] == "complete" for t in talk_steps[0]["tasks"]),
            "Kharanos talk step must never merge with Grizzled Den cave objectives",
        )
        db.conn.close()

    def test_town_fights_remain_combat_camps_not_hub_talk(self) -> None:
        """Town fights against friendly-flagged NPCs (Menethil, Stormwind, Deathknell) must stay combat camps."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "town_fights.sqlite")

        # Menethil Harbor style: Mikhail + Tapoke "Slim" Jahn
        db.add_npc(4963, "Mikhail", [(WESTFALL_MAP_ID, 0.2000, 0.5000)], friendly="A", npc_flags=2)
        db.add_npc(4962, 'Tapoke "Slim" Jahn', [(WESTFALL_MAP_ID, 0.2050, 0.5020)], friendly="A", npc_flags=2)
        # Stormwind style: Bartleby (starter == finisher == target!) + Dashel Stonefist + Lord Gregor Lescovar
        db.add_npc(6090, "Bartleby", [(WESTFALL_MAP_ID, 0.5000, 0.5000)], friendly="A", npc_flags=2)
        db.add_npc(4961, "Dashel Stonefist", [(WESTFALL_MAP_ID, 0.5050, 0.5020)], friendly="A", npc_flags=2)
        db.add_npc(7766, "Tyrion", [(WESTFALL_MAP_ID, 0.5100, 0.5000)], friendly="A", npc_flags=2)
        db.add_npc(1754, "Lord Gregor Lescovar", [(WESTFALL_MAP_ID, 0.5120, 0.5040)], friendly="A", npc_flags=0)

        db.add_quest(
            1249, "The Missing Diplomat", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=10, xp=900,
            starters=[("npc", 4963)], finishers=[("npc", 4963)],
            objectives=[("creature", 4962, None)],
            objectives_text_json='["Subdue Tapoke Jahn before he escapes, and then return to Mikhail in Menethil."]',
        )
        db.add_quest(
            1640, "Beat Bartleby", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=10, xp=900,
            starters=[("npc", 6090)], finishers=[("npc", 6090)],
            objectives=[("creature", 6090, None)],
            objectives_text_json='["Beat Bartleby, then talk to him."]',
        )
        db.add_quest(
            1447, "The Missing Diplomat", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=10, xp=900,
            starters=[("npc", 4961)], finishers=[("npc", 4961)],
            objectives=[("creature", 4961, None)],
            objectives_text_json='["Defeat Dashel Stonefist in Stormwind."]',
        )
        db.add_quest(
            434, "The Attack!", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=1, quest_level=10, xp=900,
            starters=[("npc", 7766)], finishers=[("npc", 7766)],
            objectives=[("creature", 1754, None)],
            objectives_text_json='["Afterwards, kill them both before returning to Elling Trias in Stormwind."]',
        )
        db.conn.commit()

        from graph import WORK_TIME_CAMP_BASE, build_quest_graph

        quests = compiler.load_zone_quests(db.conn, WESTFALL_MAP_ID, "Alliance", None, 1, 12)
        g = build_quest_graph(quests, WESTFALL_MAP_ID)

        for qid in (1249, 1640, 1447, 434):
            self.assertIn((qid, "camp"), g.node_lookup, f"Town-fight quest {qid} must stay a combat camp")
            self.assertNotIn((qid, "talk"), g.node_lookup, f"Town-fight quest {qid} must NOT become hub talk")
            nd = g.nodes[g.node_lookup[(qid, "camp")]]
            self.assertIsNone(nd.hub_id)
            self.assertGreaterEqual(nd.work_time, WORK_TIME_CAMP_BASE)
            self.assertFalse(quests[qid].objectives[0].is_pure_talk)
            self.assertTrue(
                quests[qid].objectives[0].label.startswith("Kill "),
                f"Expected combat label for town-fight quest {qid}, got {quests[qid].objectives[0].label!r}",
            )
        db.conn.close()

    def test_complete_linkage_prevents_camp_chaining_and_bounds_shared_npc_overlap(self) -> None:
        """Complete-linkage stops A-B-C daisy chains, and shared-NPC overlap is distance-bounded."""
        from graph import SHARED_ENTITY_OVERLAP_MULT, build_quest_graph
        from solver import evaluate_tour, partition_logical_stops

        def make_q(qid: int, pos: tuple[float, float], npcs: set[int]) -> compiler.QuestInfo:
            obj = compiler.ObjectiveInfo(
                quest_id=qid, obj_order=1, obj_type="creature", entity_id=next(iter(npcs)),
                label=f"Kill Mob {qid}", map_id=WESTFALL_MAP_ID,
                target_npcs=set(npcs), centroid=pos, spawns=[pos],
            )
            return compiler.QuestInfo(
                id=qid, name=f"Quest {qid}", required_level=1, quest_level=5,
                required_races=0, required_classes=0, faction="Alliance", xp=500,
                starter_type="npc", starter_id=1, starter_name="Hub NPC",
                starter_pos=(0.10, 0.50), starter_map_id=WESTFALL_MAP_ID,
                finisher_type="npc", finisher_id=1, finisher_name="Hub NPC",
                finisher_pos=(0.10, 0.50), finisher_map_id=WESTFALL_MAP_ID,
                objectives=[obj], target_npcs=set(npcs),
                camp_spawns=[pos], camp_centroid=pos,
            )

        # Chain A(0.30) - B(0.35) - C(0.40): A~B (0.05) and B~C (0.05), but A!~C (0.10 > 0.055)
        # Plus D(0.32) which overlaps both A and B (forms clique with A & B? dist(D,A)=0.02, dist(D,B)=0.03)
        # Plus FarBoss(0.65) sharing NPC 999 with A at distance 0.35 >> 0.055 * SHARED_ENTITY_OVERLAP_MULT
        # Plus NearShared(0.39) sharing NPC 888 with A at distance 0.09 <= 0.055 * SHARED_ENTITY_OVERLAP_MULT
        quests = {
            1: make_q(1, (0.30, 0.50), {10, 888, 999}),
            2: make_q(2, (0.35, 0.50), {20}),
            3: make_q(3, (0.40, 0.50), {30}),
            4: make_q(4, (0.65, 0.50), {999}),
            5: make_q(5, (0.39, 0.50), {888}),
        }
        g = build_quest_graph(quests, WESTFALL_MAP_ID, camp_merge_dist=0.055)
        c1 = g.node_lookup[(1, "camp")]
        c2 = g.node_lookup[(2, "camp")]
        c3 = g.node_lookup[(3, "camp")]
        c4 = g.node_lookup[(4, "camp")]
        c5 = g.node_lookup[(5, "camp")]

        # Shared-NPC distance bound: 1 & 4 (dist=0.35) must NOT overlap; 1 & 5 (dist=0.09 <= 0.11) MUST overlap
        self.assertGreater(0.35, 0.055 * SHARED_ENTITY_OVERLAP_MULT)
        self.assertNotIn(c4, g.camp_overlap[c1])
        self.assertIn(c5, g.camp_overlap[c1])

        # Complete-linkage: [c1, c2, c3] must split into [c1, c2] + [c3] instead of daisy-chaining
        tour = (
            [g.node_lookup[(q, "accept")] for q in (1, 2, 3, 4, 5)]
            + [c1, c2, c3, c4, c5]
            + [g.node_lookup[(q, "turnin")] for q in (1, 2, 3, 4, 5)]
        )
        stops = partition_logical_stops(g, tour)
        camp_stops = [
            [tour[i] for i in range(a, b + 1)]
            for a, b in stops
            if g.nodes[tour[a]].hub_id is None
        ]
        self.assertEqual(camp_stops[0], [c1, c2], "A and B overlap directly and merge")
        self.assertEqual(camp_stops[1], [c3], "C does not overlap A, so complete-linkage must not chain A-B-C")

        # Complete-linkage clique: [c1, c2, c5] where all 3 pairs overlap (1~2, 2~5, 1~5 via shared NPC) merges as 1 stop
        tour_clique = (
            [g.node_lookup[(q, "accept")] for q in (1, 2, 3, 4, 5)]
            + [c1, c2, c5, c3, c4]
            + [g.node_lookup[(q, "turnin")] for q in (1, 2, 3, 4, 5)]
        )
        stops_clique = partition_logical_stops(g, tour_clique)
        camp_stops_clique = [
            [tour_clique[i] for i in range(a, b + 1)]
            for a, b in stops_clique
            if g.nodes[tour_clique[a]].hub_id is None
        ]
        self.assertEqual(camp_stops_clique[0], [c1, c2, c5], "Complete 3-clique must merge into a single camp stop")
        m_chain = evaluate_tour(g, tour, start_level=5)
        m_clique = evaluate_tour(g, tour_clique, start_level=5)
        self.assertLess(m_clique.work_sec, m_chain.work_sec)

    def test_dungeon_pickup_waits_for_in_zone_prereq_turnin(self) -> None:
        """Opportunistic dungeon pickups wait until in-zone questsCompleted prereqs turn in, while external prereqs still attach."""
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db = FixtureDB(Path(tmpdir.name) / "dungeon_pickup_prereq.sqlite")

        db.conn.execute(
            "INSERT INTO dungeons (area_id, name, parent_area_id, entrance_area_id, entrance_ui_map_id, entrance_x, entrance_y) "
            "VALUES (1581, 'The Deadmines', 40, 40, ?, 0.42, 0.72)",
            (WESTFALL_MAP_ID,),
        )
        db.conn.execute(
            "INSERT INTO dungeon_area_aliases (alias_area_id, dungeon_area_id) VALUES (1581, 1581)"
        )
        db.add_npc(234, "Gryan Stoutmantle", [(WESTFALL_MAP_ID, 0.563, 0.475)], friendly="A", npc_flags=2)
        db.add_npc(500, "Defias Traitor", [(WESTFALL_MAP_ID, 0.350, 0.650)], friendly=None, npc_flags=0)

        # In-zone prereq quest: accept at Gryan (visit 1), kill mob, turn in at Gryan (visit 2)
        db.add_quest(
            155, "The Defias Brotherhood", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=40,
            required_level=10, quest_level=14, xp=1000,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            objectives=[("creature", 500, None)],
        )
        # Dungeon quest requiring in-zone prereq 155
        db.add_quest(
            166, "The Defias Brotherhood (VanCleef)", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=1581,
            required_level=14, quest_level=18, xp=2000,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            prereq_single=[155],
        )
        # Dungeon quest requiring an external out-of-zone prereq 9999 (should still attach opportunistically)
        db.add_quest(
            200, "External Dungeon Quest", ui_map_id=WESTFALL_MAP_ID, zone_or_sort=1581,
            required_level=14, quest_level=18, xp=2000,
            starters=[("npc", 234)], finishers=[("npc", 234)],
            prereq_single=[9999],
        )
        db.conn.commit()

        for solver_mode in ("sop", "greedy"):
            guide = compiler.compile_zone_guide(
                db_path=db.path,
                map_id=WESTFALL_MAP_ID,
                faction="Alliance",
                race=None,
                min_level=10,
                max_level=20,
                guide_id=f"dungeon_prereq_{solver_mode}",
                title=f"Dungeon Prereq ({solver_mode})",
                accumulate_dungeons=True,
                include_cross_zone_pickups=False,
                include_foreign_zone_objectives=False,
                solver=solver_mode,
            )
            flat = [(si, ti, t) for si, s in enumerate(guide["steps"]) for ti, t in enumerate(s["tasks"])]
            turnin_155 = next((si, ti) for si, ti, t in flat if t["type"] == "turnin" and t.get("questId") == 155)
            accept_166 = next((si, ti) for si, ti, t in flat if t["type"] == "accept" and t.get("questId") == 166)
            accept_200 = next((si, ti) for si, ti, t in flat if t["type"] == "accept" and t.get("questId") == 200)

            self.assertEqual(
                accept_166[0], turnin_155[0],
                f"[{solver_mode}] Dungeon pickup 166 must attach on the hub visit where prereq 155 turns in",
            )
            self.assertGreater(
                accept_166, turnin_155,
                f"[{solver_mode}] Dungeon pickup 166 must appear after prereq 155 turn-in",
            )
            self.assertLess(
                accept_200[0], turnin_155[0],
                f"[{solver_mode}] External-prereq dungeon pickup 200 should still attach on first hub visit",
            )
        db.conn.close()

    def test_camp_coalesce_escapes_coupled_chain_local_optimum(self) -> None:
        """Neighborhood 4 merges overlapping camps separated by pinned turn-ins/accepts while respecting hard prereqs."""
        from graph import build_quest_graph
        from solver import evaluate_tour, is_tour_feasible, local_search, partition_logical_stops

        def make_q(
            qid: int,
            starter_pos: tuple[float, float],
            finisher_pos: tuple[float, float],
            camp_pos: tuple[float, float] | None,
            *,
            prereq_single: list[int] | None = None,
            npcs: set[int] | None = None,
        ) -> compiler.QuestInfo:
            objs = []
            tnpcs = set(npcs or {qid * 10})
            if camp_pos is not None:
                objs.append(
                    compiler.ObjectiveInfo(
                        quest_id=qid, obj_order=1, obj_type="creature", entity_id=next(iter(tnpcs)),
                        label=f"Kill Mob {qid}", map_id=WESTFALL_MAP_ID,
                        target_npcs=tnpcs, centroid=camp_pos, spawns=[camp_pos],
                    )
                )
            return compiler.QuestInfo(
                id=qid, name=f"Quest {qid}", required_level=1, quest_level=5,
                required_races=0, required_classes=0, faction="Alliance", xp=500,
                starter_type="npc", starter_id=qid, starter_name=f"Starter {qid}",
                starter_pos=starter_pos, starter_map_id=WESTFALL_MAP_ID,
                finisher_type="npc", finisher_id=qid, finisher_name=f"Finisher {qid}",
                finisher_pos=finisher_pos, finisher_map_id=WESTFALL_MAP_ID,
                prereq_single=list(prereq_single or []),
                objectives=objs, target_npcs=tnpcs if camp_pos else set(),
                camp_spawns=[camp_pos] if camp_pos else [],
                camp_centroid=camp_pos,
                is_auto_complete=(camp_pos is None),
            )

        # Hub A at (0.20, 0.50), Hub B at (0.80, 0.50), Shared Cave at (0.50, 0.80), Far Camp at (0.50, 0.20).
        # Q1 (Hub A -> Cave -> Hub A), Q2 (Hub A -> Far Camp -> Hub B), Q3 (Hub B -> Cave -> Hub B),
        # Q4 (Hub B -> Cave -> Hub B, prereq Q3 — MUST stay after Q3 turnin!).
        hub_a = (0.20, 0.50)
        hub_b = (0.80, 0.50)
        cave = (0.50, 0.80)
        far_camp = (0.50, 0.20)
        quests = {
            1: make_q(1, hub_a, hub_a, cave, npcs={100}),
            2: make_q(2, hub_a, hub_b, far_camp, npcs={200}),
            3: make_q(3, hub_b, hub_b, cave, npcs={100}),
            4: make_q(4, hub_b, hub_b, cave, prereq_single=[3], npcs={100}),
            5: make_q(5, hub_b, hub_a, None),  # Delivery back to Hub A at end so Hub A is revisited!
        }
        g = build_quest_graph(quests, WESTFALL_MAP_ID)
        lu = g.node_lookup

        # Construct a trapped split tour where Q1's cave camp is separated from Q3's cave camp by T1 at Hub A:
        # [A1, A2] -> [C1 (cave!)] -> [T1 (Hub A)] -> [C2 (far)] -> [T2, A3, A5 (Hub B)] -> [C3 (cave!)] -> [T3, A4 (Hub B)] -> [C4 (cave!)] -> [T4 (Hub B)] -> [T5 (Hub A)]
        trapped_tour = [
            lu[(1, "accept")], lu[(2, "accept")],
            lu[(1, "camp")],
            lu[(1, "turnin")],
            lu[(2, "camp")],
            lu[(2, "turnin")], lu[(3, "accept")], lu[(5, "accept")],
            lu[(3, "camp")],
            lu[(3, "turnin")], lu[(4, "accept")],
            lu[(4, "camp")],
            lu[(4, "turnin")],
            lu[(5, "turnin")],
        ]
        self.assertTrue(is_tour_feasible(g, trapped_tour))
        m_before = evaluate_tour(g, trapped_tour, start_level=5)

        improved_tour, improved_cost = local_search(g, trapped_tour, start_level=5, max_rounds=20)
        self.assertTrue(is_tour_feasible(g, improved_tour))
        self.assertLess(improved_cost, m_before.total_cost)

        # Q1's camp and Q3's camp should now be merged into the same cave logical stop!
        stops = partition_logical_stops(g, improved_tour)
        camp_stop_sets = [
            {g.nodes[improved_tour[k]].quest_id for k in range(a, b + 1)}
            for a, b in stops
            if g.nodes[improved_tour[a]].hub_id is None
        ]
        self.assertTrue(
            any({1, 3}.issubset(s) for s in camp_stop_sets),
            f"Expected Q1 and Q3 to coalesce into one cave stop, got {camp_stop_sets}",
        )
        # Hard precedence Q3 -> Q4 must still be strictly respected (C4 after T3 -> A4)
        self.assertLess(improved_tour.index(lu[(3, "turnin")]), improved_tour.index(lu[(4, "accept")]))
        self.assertLess(improved_tour.index(lu[(4, "accept")]), improved_tour.index(lu[(4, "camp")]))

    def test_cross_map_profession_quest_attaches_to_matching_map_parts(self) -> None:
        """Cross-map profession quests must attach each stage only to a matching-map part with accurate mapId."""
        dun_morogh = 1426
        ironforge = 1455
        db = FixtureDB(self.db_path.parent / "cross_map_prof.sqlite")

        # Dun Morogh NPCs: starter hub, prereq camp, and a camp numerically near Ironforge Reyna (0.559, 0.5913)
        db.add_npc(265813, "Eric Brighthammer", [(dun_morogh, 0.4670, 0.5394)], friendly="A")
        db.add_npc(9001, "Frost Troll", [(dun_morogh, 0.5316, 0.5878)], friendly="H")
        # Ironforge NPCs: delivery target + Herbalism Trainer Reyna Stonebranch
        db.add_npc(1573, "Gryth Thurden", [(ironforge, 0.5550, 0.4774)], friendly="A")
        db.add_npc(5137, "Reyna Stonebranch", [(ironforge, 0.5590, 0.5913)], friendly="A", npc_flags=16)

        # Main Dun Morogh quest 96608 (prereq for Camping 101)
        db.add_quest(
            96608,
            "The Great Outdoors",
            zone_or_sort=1,
            ui_map_id=dun_morogh,
            required_level=1,
            quest_level=6,
            xp=450,
            starters=[("npc", 265813)],
            finishers=[("npc", 265813)],
            objectives=[("creature", 9001, "Kill Frost Troll")],
        )
        # Main cross-map delivery quest taking the route from Dun Morogh -> Ironforge
        db.add_quest(
            6388,
            "Ride to Ironforge",
            zone_or_sort=1,
            ui_map_id=dun_morogh,
            required_level=1,
            quest_level=8,
            xp=450,
            starters=[("npc", 265813)],
            finishers=[("npc", 1573)],
            prereq_single=[96608],
        )
        # Cross-map profession quest: starts in Dun Morogh (after 96608), talks & turns in at Ironforge
        db.add_quest(
            96055,
            "Camping 101: Herbalism",
            zone_or_sort=-666,
            ui_map_id=dun_morogh,
            required_level=4,
            quest_level=6,
            xp=270,
            starters=[("npc", 265813)],
            finishers=[("npc", 5137)],
            objectives=[("creature", 5137, "")],
            prereq_single=[96608],
            required_skill_id=182,
            required_skill_value=1,
        )
        # Reverse cross-map profession quest (Ironforge -> Dun Morogh): unplaceable because Dun Morogh isn't revisited
        db.add_quest(
            96099,
            "Unrevisited Return",
            zone_or_sort=-666,
            ui_map_id=ironforge,
            required_level=4,
            quest_level=6,
            xp=270,
            starters=[("npc", 5137)],
            finishers=[("npc", 265813)],
            required_skill_id=182,
            required_skill_value=1,
        )
        db.close()

        guides = compiler.compile_multi_zone_guides(
            db_path=db.path,
            map_ids=[dun_morogh, ironforge],
            faction="Alliance",
            race="Gnome",
            min_level=1,
            max_level=15,
            guide_id_prefix="cross_map_prof_test",
            accumulate_dungeons=False,
            include_cross_zone_pickups=False,
            include_foreign_zone_objectives=False,
            start_map_id=dun_morogh,
            ils_iterations=2,
        )
        self.assertEqual(len(guides), 2)
        g_dm, g_if = guides[0], guides[1]

        # Every task in Dun Morogh must have mapId == 1426, and every task in Ironforge must have mapId == 1455
        for g, expected_mid in ((g_dm, dun_morogh), (g_if, ironforge)):
            for st in g["steps"]:
                if st.get("waypoint"):
                    self.assertEqual(st["waypoint"]["mapId"], expected_mid)
                for t in st["tasks"]:
                    if t.get("waypoint"):
                        self.assertEqual(
                            t["waypoint"]["mapId"],
                            expected_mid,
                            f"Mismatched waypoint mapId on {g['id']} {st['id']} {t.get('label')}",
                        )

        dm_96055 = [(idx, t) for idx, st in enumerate(g_dm["steps"]) for t in st["tasks"] if t.get("questId") == 96055]
        if_96055 = [(idx, t) for idx, st in enumerate(g_if["steps"]) for t in st["tasks"] if t.get("questId") == 96055]

        # Dun Morogh only accepts 96055 (at/after 96608 turnin), with maxLevel & questsCompleted=[96608]
        self.assertEqual([t["type"] for _, t in dm_96055], ["accept"])
        acc_idx, acc_task = dm_96055[0]
        turnin_96608_idx = next(
            idx for idx, st in enumerate(g_dm["steps"]) for t in st["tasks"]
            if t.get("type") == "turnin" and t.get("questId") == 96608
        )
        self.assertGreaterEqual(acc_idx, turnin_96608_idx)
        self.assertEqual((acc_task.get("onlyIf") or {}).get("questsCompleted"), [96608])
        self.assertEqual((acc_task.get("onlyIf") or {}).get("maxLevel"), 12)
        self.assertEqual(acc_task["waypoint"]["mapId"], dun_morogh)

        # Ironforge holds complete + turnin with mapId=1455 and questsActive=[96055]
        self.assertEqual([t["type"] for _, t in if_96055], ["complete", "turnin"])
        for _, t in if_96055:
            self.assertEqual(t["waypoint"]["mapId"], ironforge)
            self.assertAlmostEqual(t["waypoint"]["x"], 0.5590, places=4)
            self.assertAlmostEqual(t["waypoint"]["y"], 0.5913, places=4)
            self.assertEqual((t.get("onlyIf") or {}).get("questsActive"), [96055])

        # Reverse unplaceable quest 96099 must not be stamped onto the wrong map
        q96099_tasks = [t for g in guides for st in g["steps"] for t in st["tasks"] if t.get("questId") == 96099]
        self.assertEqual(q96099_tasks, [])


class PrimaryClusterTest(unittest.TestCase):
    def test_spots_exclude_distant_outliers(self) -> None:
        # 16 spawns clustered in Frostmane Hold + 2 distant eastern outliers (NPC 1123)
        cave_spawns = [
            (0.2107, 0.5163), (0.2117, 0.5095), (0.2125, 0.5448), (0.2203, 0.5013),
            (0.2237, 0.5178), (0.2263, 0.5462), (0.2317, 0.5088), (0.2342, 0.5140),
            (0.2357, 0.5093), (0.2390, 0.5325), (0.2429, 0.5088), (0.2460, 0.5094),
            (0.2550, 0.5086), (0.2599, 0.5149), (0.2603, 0.5220), (0.2615, 0.5145),
        ]
        outliers = [(0.4094, 0.4384), (0.3934, 0.3587)]
        centroid, spots = compiler.primary_cluster(cave_spawns + outliers)
        self.assertIsNotNone(centroid)
        assert centroid is not None
        self.assertLess(centroid[0], 0.27)
        self.assertGreater(len(spots), 1)
        for sx, sy in spots:
            self.assertNotIn((sx, sy), outliers)
            self.assertLessEqual(compiler.dist((sx, sy), centroid), 0.06)


class XpSimTest(unittest.TestCase):
    def test_mob_kill_xp_classic_curve_and_grey_decay(self) -> None:
        import xp_sim

        # Equal level: 45 + 5 * L
        self.assertEqual(xp_sim.mob_kill_xp(1, 1), 50)
        self.assertEqual(xp_sim.mob_kill_xp(10, 10), 95)
        self.assertEqual(xp_sim.mob_kill_xp(11, 11), 100)

        # Green decay at L11 (ZD=7): L9 mob (-2) -> int(100 * 5/7) = 71; L4 mob (-7) -> 0 (grey)
        self.assertEqual(xp_sim.mob_kill_xp(11, 9), 71)
        self.assertEqual(xp_sim.mob_kill_xp(11, 8), 57)
        self.assertEqual(xp_sim.mob_kill_xp(11, 4), 0)

        # Higher-level bonus capped at +4 levels (+20%)
        self.assertEqual(xp_sim.mob_kill_xp(10, 12), int(95 * 1.10))
        self.assertEqual(xp_sim.mob_kill_xp(10, 16), int(95 * 1.20))

    def test_estimate_camp_kills_and_talk_exclusion(self) -> None:
        import xp_sim

        c_obj = compiler.ObjectiveInfo(
            quest_id=1, obj_order=1, obj_type="creature", entity_id=100,
            label="Kill Boars", target_npcs={100},
        )
        i_obj = compiler.ObjectiveInfo(
            quest_id=2, obj_order=1, obj_type="item", entity_id=200,
            label="Collect Pelts", target_npcs={101},
        )
        talk_obj = compiler.ObjectiveInfo(
            quest_id=3, obj_order=1, obj_type="creature", entity_id=102,
            label="Speak with Farsen", target_npcs={102}, is_pure_talk=True,
        )
        world_obj = compiler.ObjectiveInfo(
            quest_id=4, obj_order=1, obj_type="object", entity_id=300,
            label="Loot Crate", target_objects={300},
        )

        self.assertAlmostEqual(
            xp_sim.estimate_camp_kills([c_obj], '["Kill 12 Small Crag Boars."]'), 12.0
        )
        self.assertAlmostEqual(
            xp_sim.estimate_camp_kills([i_obj], '["Collect 6 Pristine Leopard Pelts."]'),
            6.0 * xp_sim.ITEM_DROP_KILL_MULT,
        )
        # Named boss without number -> SINGLE_KILL_BOSS_EST
        self.assertAlmostEqual(
            xp_sim.estimate_camp_kills([c_obj], '["Slay Frosthowl."]'),
            xp_sim.SINGLE_KILL_BOSS_EST,
        )
        # Pure talk or world-object camp -> 0 kills
        self.assertEqual(xp_sim.estimate_camp_kills([talk_obj], '["Speak with 1 NPC."]', is_pure_talk=True), 0.0)
        self.assertEqual(xp_sim.estimate_camp_kills([world_obj], '["Collect 14 firewood."]'), 0.0)

    def test_camp_xp_credited_before_turnin_and_matches_solver_and_lower(self) -> None:
        import graph as gmod
        import lower as lmod
        import solver as smod

        # Two quests at L1 with 12-kill combat camps; camp XP alone should level L1 -> L2+
        q1 = compiler.QuestInfo(
            id=9001, name="Wolf Hunt", required_level=1, quest_level=2,
            required_races=0, required_classes=0, faction="Alliance", xp=80,
            starter_type="npc", starter_id=1, starter_name="Giver", starter_pos=(0.20, 0.20),
            finisher_type="npc", finisher_id=1, finisher_name="Giver", finisher_pos=(0.20, 0.20),
            objectives=[compiler.ObjectiveInfo(
                quest_id=9001, obj_order=1, obj_type="creature", entity_id=501,
                label="Kill Wolves", target_npcs={501}, centroid=(0.30, 0.20),
            )],
            target_npcs={501}, camp_centroid=(0.30, 0.20),
            objectives_text='["Kill 12 Wolves."]',
        )
        q2 = compiler.QuestInfo(
            id=9002, name="More Wolves", required_level=1, quest_level=2,
            required_races=0, required_classes=0, faction="Alliance", xp=80,
            starter_type="npc", starter_id=1, starter_name="Giver", starter_pos=(0.20, 0.20),
            finisher_type="npc", finisher_id=1, finisher_name="Giver", finisher_pos=(0.20, 0.20),
            objectives=[compiler.ObjectiveInfo(
                quest_id=9002, obj_order=1, obj_type="creature", entity_id=501,
                label="Kill Wolves", target_npcs={501}, centroid=(0.30, 0.20),
            )],
            target_npcs={501}, camp_centroid=(0.30, 0.20),
            objectives_text='["Kill 12 Wolves."]',
        )
        qg = gmod.build_quest_graph({9001: q1, 9002: q2}, 1426)
        tour, metrics = smod.solve_zone_sop(qg, start_level=1)
        # 12 kills * 50 XP = 600 XP on q1 camp alone -> already > L1 (400 XP)
        self.assertGreaterEqual(metrics.final_level, 2)

        _, stats = lmod.lower_tour_to_guide(
            graph=qg,
            tour=tour,
            map_id=1426,
            faction="Alliance",
            race="Gnome",
            min_level=1,
            max_level=5,
            guide_id="xp_sim_test",
            title="XP Sim Test",
            next_guide=None,
            meta_rows={},
            dungeon_pickups=[],
            class_trainers=[],
            allow_ah=False,
            skip_grey=False,
            hub_merge_dist=compiler.HUB_MERGE_DIST,
            make_only_if_fn=compiler.make_only_if,
            max_non_grey_level_fn=compiler.max_non_grey_level,
            overlap_waypoint_fn=compiler.overlap_waypoint,
        )
        self.assertEqual(stats["final_sim_level"], metrics.final_level)

    def test_inter_zone_travel_step_uses_border_waypoint_and_dest_map_id(self) -> None:
        import graph as gmod
        import lower as lmod

        # Dun Morogh -> Loch Modan should route via South Gate Pass, never fallback (0.5, 0.5)
        tx, ty, note = gmod.get_zone_exit_waypoint(1426, 1432)
        self.assertGreater(tx, 0.80)
        self.assertIn("South Gate Pass", note)
        self.assertIn(1426, gmod.ZONE_TRANSIT_HUBS)

        # Lower a minimal 2-zone Dun Morogh (1426) -> Loch Modan (1432) tour
        q_dm = compiler.QuestInfo(
            id=9101, name="DM Quest", required_level=1, quest_level=5,
            required_races=0, required_classes=0, faction="Alliance", xp=200,
            starter_type="npc", starter_id=10, starter_name="DM NPC", starter_pos=(0.80, 0.50),
            finisher_type="npc", finisher_id=10, finisher_name="DM NPC", finisher_pos=(0.80, 0.50),
            objectives=[], starter_map_id=1426, finisher_map_id=1426,
        )
        q_lm = compiler.QuestInfo(
            id=9102, name="LM Quest", required_level=1, quest_level=10,
            required_races=0, required_classes=0, faction="Alliance", xp=400,
            starter_type="npc", starter_id=20, starter_name="LM NPC", starter_pos=(0.33, 0.50),
            finisher_type="npc", finisher_id=20, finisher_name="LM NPC", finisher_pos=(0.33, 0.50),
            objectives=[], starter_map_id=1432, finisher_map_id=1432,
        )
        qg = gmod.build_multi_zone_graph({1426: {9101: q_dm}, 1432: {9102: q_lm}})
        tour = sorted(range(len(qg.nodes)), key=lambda i: (0 if qg.nodes[i].map_id == 1426 else 1, i))
        guides = lmod.lower_multi_zone_tour(
            graph=qg,
            tour=tour,
            faction="Alliance",
            race="Gnome",
            min_level=1,
            max_level=15,
            guide_id_prefix="test_dm_lm",
            next_guide=None,
            meta_rows={},
            dungeon_pickups_by_map={},
            class_trainers_by_map={},
            allow_ah=False,
            skip_grey=False,
            hub_merge_dist=compiler.HUB_MERGE_DIST,
            make_only_if_fn=compiler.make_only_if,
            max_non_grey_level_fn=compiler.max_non_grey_level,
            overlap_waypoint_fn=compiler.overlap_waypoint,
        )
        self.assertEqual(len(guides), 2)
        dm_guide = guides[0][1]
        travel_step = dm_guide["steps"][-1]
        self.assertEqual(travel_step["title"], "Travel to Loch Modan")
        self.assertGreater(travel_step["waypoint"]["x"], 0.80)
        self.assertEqual(travel_step["tasks"][0]["type"], "goto")
        self.assertEqual(travel_step["tasks"][0]["destMapId"], 1432)


if __name__ == "__main__":
    unittest.main()
