#!/usr/bin/env python3
"""Unified guide metrics, progression replay, and post-lowering invariant checks.

All metrics and invariants are computed directly from the final compiled Guide IR
JSON (optionally enriched with quest metadata/prereqs from build/forever.sqlite),
so before-vs-after comparisons remain apples-to-apples across commits.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import math
from pathlib import Path
import sqlite3
import sys
from typing import Any

from .normalize import NormalizedGuide, NormalizedStep, NormalizedTask

_COMPILE_DIR = str(Path(__file__).resolve().parents[1] / "compile")
if _COMPILE_DIR not in sys.path:
    sys.path.insert(0, _COMPILE_DIR)

from xp_sim import (  # noqa: E402
    ITEM_DROP_KILL_MULT,
    MAX_CAMP_KILLS_PER_NODE,
    SINGLE_KILL_BOSS_EST,
    XP_TO_LEVEL,
    apply_xp_gain,
    estimate_mob_level,
    node_xp_gain,
    parse_objective_counts,
)

DEFAULT_MAP_WORLD_SIZE: tuple[float, float] = (2400.0, 1600.0)
MAP_WORLD_SIZES: dict[int, tuple[float, float]] = {
    1429: (3470.8, 2314.6),  # Elwynn Forest
    1436: (3499.9, 2333.3),  # Westfall
    1431: (2700.0, 1800.0),  # Duskwood
    1420: (4518.7, 3012.5),  # Tirisfal Glades
    1411: (5287.5, 3525.0),  # Durotar
    1412: (5137.5, 3425.0),  # Mulgore
    1413: (10133.3, 6756.2), # The Barrens
    1426: (4925.0, 3283.3),  # Dun Morogh
    1432: (2758.3, 1839.6),  # Loch Modan
    1433: (2170.8, 1447.9),  # Redridge Mountains
    1438: (5091.7, 3393.8),  # Teldrassil
    1439: (6550.0, 4366.7),  # Darkshore
    1453: (1344.2, 896.1),   # Stormwind City
    1454: (1402.6, 935.1),   # Orgrimmar
    1455: (790.6, 527.1),    # Ironforge
    1456: (1043.8, 695.8),   # Thunder Bluff
    1457: (1058.3, 705.5),   # Darnassus
    1458: (959.4, 640.1),    # Undercity
    2521: (2400.0, 1600.0),  # Zephras Isle
}

ZONE_NAMES: dict[int, str] = {
    1429: "Elwynn Forest",
    1436: "Westfall",
    1431: "Duskwood",
    1420: "Tirisfal Glades",
    1411: "Durotar",
    1412: "Mulgore",
    1413: "The Barrens",
    1426: "Dun Morogh",
    1432: "Loch Modan",
    1433: "Redridge Mountains",
    1438: "Teldrassil",
    1439: "Darkshore",
    1437: "Wetlands",
    1440: "Ashenvale",
    1453: "Stormwind City",
    1454: "Orgrimmar",
    1455: "Ironforge",
    1456: "Thunder Bluff",
    1457: "Darnassus",
    1458: "Undercity",
    2521: "Zephras Isle",
}

QUEST_LOG_CAP = 20


def yard_distance(
    a: tuple[float, float],
    b: tuple[float, float],
    map_id: int | None = None,
) -> float:
    w, h = MAP_WORLD_SIZES.get(map_id or 0, DEFAULT_MAP_WORLD_SIZE)
    return math.hypot((a[0] - b[0]) * w, (a[1] - b[1]) * h)


@dataclass
class QuestDBContext:
    quest_names: dict[int, str] = field(default_factory=dict)
    quest_xp: dict[int, int] = field(default_factory=dict)
    quest_req_level: dict[int, int] = field(default_factory=dict)
    quest_level: dict[int, int] = field(default_factory=dict)
    quest_camp_kills: dict[int, float] = field(default_factory=dict)
    prereq_single: dict[int, list[int]] = field(default_factory=lambda: defaultdict(list))
    prereq_group: dict[int, list[int]] = field(default_factory=lambda: defaultdict(list))
    db_commit: str = "unknown"

    @classmethod
    def from_sqlite(cls, db_path: Path | None) -> "QuestDBContext":
        ctx = cls()
        if db_path is None or not db_path.exists():
            return ctx
        conn = sqlite3.connect(str(db_path))
        try:
            cur = conn.cursor()
            try:
                meta = dict(cur.execute("SELECT key, value FROM ingest_meta").fetchall())
                ctx.db_commit = meta.get("questiedb_commit", "unknown")
            except sqlite3.Error:
                pass
            otext_by_q: dict[int, str] = {}
            for qid, name, req_lvl, q_lvl, xp, otext in cur.execute(
                "SELECT id, name, COALESCE(required_level, 1), COALESCE(quest_level, 1), COALESCE(xp, 0), COALESCE(objectives_text_json, '') FROM quests"
            ):
                ctx.quest_names[qid] = name or f"Quest {qid}"
                ctx.quest_req_level[qid] = int(req_lvl)
                ctx.quest_level[qid] = int(q_lvl)
                ctx.quest_xp[qid] = int(xp)
                otext_by_q[qid] = otext or ""
            try:
                npc_dropped = {
                    r[0] for r in cur.execute("SELECT DISTINCT item_id FROM item_drops WHERE source_type='npc'")
                }
                friendly_npcs = {
                    r[0] for r in cur.execute("SELECT id FROM npcs WHERE friendly_to_faction='Both'")
                }
                q_cobjs: dict[int, list[str]] = defaultdict(list)
                for qid, otype, eid in cur.execute("SELECT quest_id, obj_type, entity_id FROM quest_objectives"):
                    if otype == "creature" and eid not in friendly_npcs:
                        q_cobjs[qid].append("creature")
                    elif otype == "item" and eid in npc_dropped:
                        q_cobjs[qid].append("item")
                for qid, cobjs in q_cobjs.items():
                    nums = parse_objective_counts(otext_by_q.get(qid, ""))
                    if nums:
                        total = 0.0
                        for idx, otype in enumerate(cobjs):
                            cnt = nums[idx] if idx < len(nums) else nums[-1]
                            total += cnt * (ITEM_DROP_KILL_MULT if otype == "item" else 1.0)
                        ctx.quest_camp_kills[qid] = min(total, MAX_CAMP_KILLS_PER_NODE)
                    else:
                        ctx.quest_camp_kills[qid] = min(SINGLE_KILL_BOSS_EST * len(cobjs), MAX_CAMP_KILLS_PER_NODE)
            except sqlite3.Error:
                pass
            for qid, ptype, tid in cur.execute(
                "SELECT quest_id, prereq_type, target_quest_id FROM quest_prereqs"
            ):
                if ptype == "single":
                    ctx.prereq_single[qid].append(tid)
                elif ptype == "group":
                    ctx.prereq_group[qid].append(tid)
        finally:
            conn.close()
        return ctx

    def quest_label(self, qid: int) -> str:
        name = self.quest_names.get(qid)
        return f"[{name}] (#{qid})" if name else f"#{qid}"


def _is_conditional_attachment(task: NormalizedTask, step: NormalizedStep) -> bool:
    """Return True if task is optional or gated on profession/class/race/external prereq."""
    if task.optional:
        return True
    for oi in (step.only_if, task.only_if):
        if oi.get("skills") or oi.get("classes") or oi.get("races"):
            return True
    return False


def _is_same_condition_branch(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Return False if two tasks are gated on disjoint races/classes/skills."""
    for key in ("races", "classes"):
        av = a.get(key)
        bv = b.get(key)
        if av and bv and not (set(av) & set(bv)):
            return False
    return True


def compute_guide_metrics(
    norm: NormalizedGuide,
    db: QuestDBContext | None = None,
) -> dict[str, Any]:
    """Compute canonical routing, structure, and progression metrics from Guide IR."""
    prev_map: int | None = None
    prev_pos: tuple[float, float] | None = None
    task_prev_map: int | None = None
    task_prev_pos: tuple[float, float] | None = None

    walk_yards = 0.0
    max_leg_yards = 0.0
    task_walk_yards = 0.0
    intra_step_yards = 0.0
    max_intra_step_yards = 0.0
    map_transitions = 0
    maps_visited: list[int] = []

    hub_steps = 0
    camp_steps = 0
    merged_camp_steps = 0
    death_skips = 0
    travel_steps = 0
    other_steps = 0

    accepted_qids: set[int] = set()
    completed_qids: set[int] = set()
    turned_in_qids: set[int] = set()
    optional_tasks = 0
    profession_tasks = 0
    class_tasks = 0
    train_tasks = 0
    task_count = 0

    # Progression replay
    active_core: set[int] = set()
    active_all: set[int] = set()
    peak_active_core = 0
    peak_active_all = 0
    log_overflow_steps = 0
    sim_level = norm.min_level
    sim_xp = 0
    turned_in_for_xp: set[int] = set()
    camp_credited_for_xp: set[int] = set()

    for step in norm.steps:
        if step.kind == "hub":
            hub_steps += 1
        elif step.kind == "merged_camp":
            camp_steps += 1
            merged_camp_steps += 1
        elif step.kind == "camp":
            camp_steps += 1
        elif step.kind == "death_skip":
            death_skips += 1
        elif step.kind == "travel":
            travel_steps += 1
        else:
            other_steps += 1

        cur_map = step.map_id
        cur_pos = step.pos
        if cur_map is not None and (not maps_visited or maps_visited[-1] != cur_map):
            maps_visited.append(cur_map)

        if step.kind == "death_skip":
            # Teleport to Spirit Healer: reset position without charging walking yards
            if cur_map is not None:
                prev_map = cur_map
                task_prev_map = cur_map
            if cur_pos is not None:
                prev_pos = cur_pos
                task_prev_pos = cur_pos
        else:
            if cur_map is not None and cur_pos is not None:
                if prev_map is not None and cur_map != prev_map:
                    map_transitions += 1
                elif prev_pos is not None and prev_map == cur_map:
                    leg = yard_distance(prev_pos, cur_pos, cur_map)
                    walk_yards += leg
                    if leg > max_leg_yards:
                        max_leg_yards = leg
                prev_map = cur_map
                prev_pos = cur_pos

            # Task-level real in-game walking across core task waypoints (catches hidden intra-step travel)
            core_wps: list[tuple[int, tuple[float, float]]] = []
            for t in step.tasks:
                if _is_conditional_attachment(t, step):
                    continue
                twp = t.waypoint or step.waypoint
                if twp and isinstance(twp.get("mapId"), int) and "x" in twp and "y" in twp:
                    core_wps.append((int(twp["mapId"]), (float(twp["x"]), float(twp["y"]))))
            if not core_wps and cur_map is not None and cur_pos is not None:
                core_wps.append((cur_map, cur_pos))

            step_intra = 0.0
            for k, (tm, tp) in enumerate(core_wps):
                if task_prev_map == tm and task_prev_pos is not None:
                    d_t = yard_distance(task_prev_pos, tp, tm)
                    task_walk_yards += d_t
                    if k > 0:
                        step_intra += d_t
                task_prev_map = tm
                task_prev_pos = tp
            intra_step_yards += step_intra
            if step_intra > max_intra_step_yards:
                max_intra_step_yards = step_intra

        step_overflow = False
        for t in step.tasks:
            task_count += 1
            if t.optional:
                optional_tasks += 1
            if (t.only_if.get("skills") or step.only_if.get("skills")):
                profession_tasks += 1
            if (t.only_if.get("classes") or step.only_if.get("classes")):
                class_tasks += 1
            if t.type == "train":
                train_tasks += 1

            qid = t.quest_id
            if qid is not None:
                is_cond = _is_conditional_attachment(t, step)
                if t.type == "accept":
                    accepted_qids.add(qid)
                    active_all.add(qid)
                    if not is_cond:
                        active_core.add(qid)
                elif t.type == "complete":
                    completed_qids.add(qid)
                    if db is not None and not is_cond and qid not in camp_credited_for_xp:
                        camp_credited_for_xp.add(qid)
                        ck = db.quest_camp_kills.get(qid, 0.0)
                        if ck > 0.0:
                            qlvl = db.quest_level.get(qid, sim_level)
                            gained = node_xp_gain(
                                sim_level,
                                camp_kills=ck,
                                camp_mob_level=estimate_mob_level(qlvl),
                            )
                            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained)
                elif t.type == "turnin":
                    turned_in_qids.add(qid)
                    active_all.discard(qid)
                    active_core.discard(qid)
                    if db is not None and not is_cond and qid not in turned_in_for_xp:
                        turned_in_for_xp.add(qid)
                        qxp = db.quest_xp.get(qid, 0)
                        if qxp > 0:
                            gained = node_xp_gain(sim_level, turnin_xp=qxp)
                            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained)

            if len(active_core) > peak_active_core:
                peak_active_core = len(active_core)
            if len(active_all) > peak_active_all:
                peak_active_all = len(active_all)
            if len(active_core) > QUEST_LOG_CAP:
                step_overflow = True

        if step_overflow:
            log_overflow_steps += 1

    return {
        "steps": len(norm.steps),
        "tasks": task_count,
        "hub_steps": hub_steps,
        "camp_steps": camp_steps,
        "merged_camp_steps": merged_camp_steps,
        "death_skips": death_skips,
        "travel_steps": travel_steps,
        "other_steps": other_steps,
        "quests_accepted": len(accepted_qids),
        "quests_completed": len(completed_qids),
        "quests_turned_in": len(turned_in_qids),
        "optional_tasks": optional_tasks,
        "profession_tasks": profession_tasks,
        "class_tasks": class_tasks,
        "train_tasks": train_tasks,
        "walk_yards": round(walk_yards, 1),
        "max_leg_yards": round(max_leg_yards, 1),
        "task_walk_yards": round(task_walk_yards, 1),
        "intra_step_yards": round(intra_step_yards, 1),
        "max_intra_step_yards": round(max_intra_step_yards, 1),
        "map_transitions": map_transitions,
        "maps": maps_visited,
        "peak_active_quests": peak_active_core,
        "peak_active_quests_all": peak_active_all,
        "log_overflow_steps": log_overflow_steps,
        "final_sim_level": sim_level,
    }


def _multizone_prefix(guide_id: str) -> str | None:
    """Return the shared prefix for auto-split multi-zone parts (`<prefix>_p<N>_<zone>`), else None."""
    idx = guide_id.find("_p")
    while idx != -1:
        rest = guide_id[idx + 2 :]
        digits = ""
        for ch in rest:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits and rest[len(digits) : len(digits) + 1] == "_":
            return guide_id[:idx]
        idx = guide_id.find("_p", idx + 2)
    return None


def _find_guide_chains(guides: dict[str, NormalizedGuide]) -> list[list[str]]:
    """Group auto-split multi-zone part guides linked by nextGuide into linear chains.

    Standalone guides (such as a dungeon guide referenced via nextGuide from the
    final part of a leveling guide) remain in their own chain because standalone
    guides intentionally repeat outdoor prereq pickups so they work independently.
    """
    incoming: dict[str, list[str]] = defaultdict(list)

    def _same_split_chain(a_id: str, b_id: str) -> bool:
        pa = _multizone_prefix(a_id)
        pb = _multizone_prefix(b_id)
        return pa is not None and pa == pb

    for gid, g in guides.items():
        if g.next_guide and g.next_guide in guides and g.next_guide != gid and _same_split_chain(gid, g.next_guide):
            incoming[g.next_guide].append(gid)

    heads = sorted(gid for gid in guides if not incoming.get(gid))
    visited: set[str] = set()
    chains: list[list[str]] = []

    for head in heads:
        if head in visited:
            continue
        chain: list[str] = []
        cur: str | None = head
        while cur is not None and cur not in visited:
            visited.add(cur)
            chain.append(cur)
            nxt = guides[cur].next_guide
            cur = nxt if (nxt and nxt in guides and nxt not in visited and _same_split_chain(cur, nxt)) else None
        if chain:
            chains.append(chain)

    # Catch any cycles or remaining guides
    for gid in sorted(guides):
        if gid not in visited:
            chains.append([gid])
            visited.add(gid)

    return chains


def _make_violation(
    code: str,
    severity: str,
    message: str,
    *,
    step_id: str | None = None,
    quest_id: int | None = None,
) -> dict[str, Any]:
    v: dict[str, Any] = {
        "code": code,
        "severity": severity,
        "message": message,
    }
    if step_id is not None:
        v["step_id"] = step_id
    if quest_id is not None:
        v["quest_id"] = quest_id
    return v


def _check_single_guide_structure(norm: NormalizedGuide) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _check_wp(wp: dict[str, Any] | None, step_id: str, ctx: str) -> None:
        if wp is None:
            return
        mid = wp.get("mapId")
        if not isinstance(mid, int) or mid < 1:
            violations.append(_make_violation("invalid_waypoint", "error", f"{ctx}: invalid mapId {mid!r}", step_id=step_id))
        for axis in ("x", "y"):
            val = wp.get(axis)
            if not isinstance(val, (int, float)) or not (0.0 <= float(val) <= 1.0):
                violations.append(_make_violation("invalid_waypoint", "error", f"{ctx}: {axis}={val!r} out of [0,1]", step_id=step_id))

    for step in norm.steps:
        if step.id in seen_ids:
            violations.append(_make_violation("duplicate_step_id", "error", f"Duplicate step id '{step.id}'", step_id=step.id))
        seen_ids.add(step.id)
        if not step.tasks:
            violations.append(_make_violation("empty_step", "error", f"Step '{step.id}' has no tasks", step_id=step.id))
        _check_wp(step.waypoint, step.id, f"step {step.id}")
        for t in step.tasks:
            _check_wp(t.waypoint, step.id, f"step {step.id} task {t.type}")
            for owp in t.raw.get("objectiveWaypoints") or []:
                if isinstance(owp, dict):
                    _check_wp(owp, step.id, f"step {step.id} objectiveWaypoint")
    return violations


def check_guide_invariants(
    guides: dict[str, NormalizedGuide],
    db: QuestDBContext | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Run post-lowering invariant checks across all guides (chain-aware for multi-part guides)."""
    results: dict[str, list[dict[str, Any]]] = {gid: _check_single_guide_structure(g) for gid, g in guides.items()}
    chains = _find_guide_chains(guides)

    for chain in chains:
        # Build flat global event stream across the chain so multi-zone parts
        # (accept in p1 -> complete/turnin in p2) validate seamlessly.
        accept_events: dict[int, list[tuple[int, str, str, dict[str, Any], bool]]] = defaultdict(list)
        complete_events: dict[int, list[tuple[int, str, str, dict[str, Any], int | None, bool]]] = defaultdict(list)
        turnin_events: dict[int, list[tuple[int, str, str, dict[str, Any], bool]]] = defaultdict(list)
        helper_turnin_parent: dict[int, int] = {}

        global_seq = 0
        active_core: set[int] = set()
        overflow_reported_guides: set[str] = set()

        for gid in chain:
            norm = guides[gid]
            for step in norm.steps:
                for t in step.tasks:
                    global_seq += 1
                    qid = t.quest_id
                    if qid is None:
                        continue
                    eff_oi = {**step.only_if, **t.only_if}
                    is_cond = _is_conditional_attachment(t, step)
                    if t.type == "accept":
                        accept_events[qid].append((global_seq, gid, step.id, eff_oi, is_cond))
                        if not is_cond:
                            active_core.add(qid)
                    elif t.type == "complete":
                        complete_events[qid].append((global_seq, gid, step.id, eff_oi, t.obj_index, is_cond))
                    elif t.type == "turnin":
                        turnin_events[qid].append((global_seq, gid, step.id, eff_oi, is_cond))
                        if t.raw.get("repeatable") and t.raw.get("parentQuestId"):
                            helper_turnin_parent[qid] = int(t.raw["parentQuestId"])
                        active_core.discard(qid)

                    if len(active_core) > QUEST_LOG_CAP and gid not in overflow_reported_guides:
                        overflow_reported_guides.add(gid)
                        results[gid].append(
                            _make_violation(
                                "quest_log_overflow",
                                "warning",
                                f"Core active quest count reached {len(active_core)} (cap {QUEST_LOG_CAP}) at {step.id}",
                                step_id=step.id,
                                quest_id=qid,
                            )
                        )

        all_qids = set(accept_events) | set(complete_events) | set(turnin_events)
        qlabel = db.quest_label if db else (lambda q: f"#{q}")

        for qid in sorted(all_qids):
            accs = accept_events.get(qid, [])
            comps = complete_events.get(qid, [])
            turns = turnin_events.get(qid, [])

            # Duplicate accept / turnin on compatible condition branches
            if len(accs) > 1:
                for i in range(len(accs)):
                    for j in range(i + 1, len(accs)):
                        if _is_same_condition_branch(accs[i][3], accs[j][3]):
                            _, gid_j, sid_j, _, _ = accs[j]
                            results[gid_j].append(
                                _make_violation(
                                    "duplicate_accept",
                                    "error",
                                    f"Duplicate accept for {qlabel(qid)} (first at {accs[i][1]}:{accs[i][2]}, again at {gid_j}:{sid_j})",
                                    step_id=sid_j,
                                    quest_id=qid,
                                )
                            )
                            break

            if len(turns) > 1:
                for i in range(len(turns)):
                    for j in range(i + 1, len(turns)):
                        if _is_same_condition_branch(turns[i][3], turns[j][3]):
                            _, gid_j, sid_j, _, _ = turns[j]
                            results[gid_j].append(
                                _make_violation(
                                    "duplicate_turnin",
                                    "error",
                                    f"Duplicate turnin for {qlabel(qid)} (first at {turns[i][1]}:{turns[i][2]}, again at {gid_j}:{sid_j})",
                                    step_id=sid_j,
                                    quest_id=qid,
                                )
                            )
                            break

            first_acc = accs[0] if accs else None
            first_turn = turns[0] if turns else None

            # Complete before accept / after turnin
            for seq, gid, sid, eff_oi, _obj_idx, _is_cond in comps:
                if first_acc is not None and seq < first_acc[0]:
                    results[gid].append(
                        _make_violation(
                            "complete_before_accept",
                            "error",
                            f"Quest {qlabel(qid)} completed at {sid} before accept at {first_acc[1]}:{first_acc[2]}",
                            step_id=sid,
                            quest_id=qid,
                        )
                    )
                if first_turn is not None and seq > first_turn[0]:
                    results[gid].append(
                        _make_violation(
                            "complete_after_turnin",
                            "error",
                            f"Quest {qlabel(qid)} completed at {sid} after turnin at {first_turn[1]}:{first_turn[2]}",
                            step_id=sid,
                            quest_id=qid,
                        )
                    )
                if first_acc is None and qid not in (eff_oi.get("questsActive") or []):
                    results[gid].append(
                        _make_violation(
                            "complete_without_accept",
                            "warning",
                            f"Quest {qlabel(qid)} completed at {sid} without prior accept or questsActive guard",
                            step_id=sid,
                            quest_id=qid,
                        )
                    )

            # Turnin before accept
            if first_turn is not None:
                tseq, tgid, tsid, toi, _ = first_turn
                if first_acc is not None and tseq < first_acc[0]:
                    results[tgid].append(
                        _make_violation(
                            "turnin_before_accept",
                            "error",
                            f"Quest {qlabel(qid)} turned in at {tsid} before accept at {first_acc[1]}:{first_acc[2]}",
                            step_id=tsid,
                            quest_id=qid,
                        )
                    )
                elif first_acc is None and qid not in (toi.get("questsActive") or []):
                    parent_qid = helper_turnin_parent.get(qid)
                    parent_ok = (
                        parent_qid is not None
                        and (
                            parent_qid in (toi.get("questsActive") or [])
                            or (accept_events.get(parent_qid) and accept_events[parent_qid][0][0] < tseq)
                        )
                    )
                    if not parent_ok:
                        results[tgid].append(
                            _make_violation(
                                "turnin_without_accept",
                                "warning",
                                f"Quest {qlabel(qid)} turned in at {tsid} without prior accept or questsActive guard",
                                step_id=tsid,
                                quest_id=qid,
                            )
                        )

            # Prerequisite ordering checks (when DB is available)
            if db is not None and first_acc is not None:
                aseq, agid, asid, _, _ = first_acc
                # AND prereqs
                for pid in db.prereq_group.get(qid, ()):
                    if pid in turnin_events:
                        p_turn_seq, p_gid, p_sid, _, _ = turnin_events[pid][0]
                        if p_turn_seq > aseq:
                            results[agid].append(
                                _make_violation(
                                    "prereq_order_violation",
                                    "error",
                                    f"Quest {qlabel(qid)} accepted at {asid} before required prereq {qlabel(pid)} turned in at {p_gid}:{p_sid}",
                                    step_id=asid,
                                    quest_id=qid,
                                )
                            )
                # OR prereqs (single): if any prereq in the group is turned in within the chain,
                # at least one must be turned in before accept
                singles = db.prereq_single.get(qid, ())
                in_chain_singles = [pid for pid in singles if pid in turnin_events]
                if in_chain_singles:
                    if not any(turnin_events[pid][0][0] < aseq for pid in in_chain_singles):
                        earliest = min(in_chain_singles, key=lambda p: turnin_events[p][0][0])
                        _, p_gid, p_sid, _, _ = turnin_events[earliest][0]
                        results[agid].append(
                            _make_violation(
                                "prereq_order_violation",
                                "error",
                                f"Quest {qlabel(qid)} accepted at {asid} before prereq {qlabel(earliest)} turned in at {p_gid}:{p_sid}",
                                step_id=asid,
                                quest_id=qid,
                            )
                        )

    return results
