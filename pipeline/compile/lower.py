#!/usr/bin/env python3
"""Lower an optimized SOP event tour back into the standard Guide IR (specs/guide-schema.json)."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

from effort import combine_effort_labels
from emitter import validate_guide
from graph import (
    DEATH_SKIP_MAX_LEVEL,
    DEATH_SKIP_MIN_SAVINGS_SEC,
    ZONE_NAMES,
    ZONE_TRANSIT_HUBS,
    QuestGraph,
)
from hubs import hub_matches_point
from solver import partition_logical_stops
from timed_quests import format_duration
from xp_sim import XP_TO_LEVEL, apply_xp_gain, node_xp_gain


def is_optional_item_accept(q: Any) -> bool:
    """Return True for RNG/multi-mob item-started quests that should not stall a camp step."""
    if getattr(q, "starter_type", None) != "item":
        return False
    drop_rate = getattr(q, "starter_drop_rate", None)
    if drop_rate is not None:
        return drop_rate < 15.0
    return len(getattr(q, "starter_npcs", ())) >= 2


def has_external_prereq(q: Any) -> bool:
    """Return True if quest has an unmet prerequisite outside the compiled quest pool."""
    if getattr(q, "external_prereq_group", None):
        return True
    ext_single = getattr(q, "external_prereq_single", None) or ()
    in_single = getattr(q, "prereq_single", None) or ()
    return bool(ext_single) and not bool(in_single)


def optional_item_chain_qids(quests: dict[int, Any]) -> set[int]:
    """Return quest IDs for optional item-started quests and all transitive follow-up quests."""
    chain = {qid for qid, q in quests.items() if is_optional_item_accept(q)}
    if not chain:
        return chain
    changed = True
    while changed:
        changed = False
        for qid, q in quests.items():
            if qid in chain:
                continue
            p_group = getattr(q, "prereq_group", ()) or ()
            p_single = getattr(q, "prereq_single", ()) or ()
            if any(p in chain for p in p_group) or (p_single and all(p in chain for p in p_single)):
                chain.add(qid)
                changed = True
    return chain


def conditional_chain_qids(quests: dict[int, Any]) -> set[int]:
    """Return quest IDs whose turn-in/complete/vendor tasks should be gated on questsActive.

    Includes optional item-started chains AND quests gated on an external (out-of-zone)
    prerequisite, plus all transitive follow-ups.
    """
    chain = {
        qid for qid, q in quests.items()
        if is_optional_item_accept(q) or has_external_prereq(q)
    }
    if not chain:
        return chain
    changed = True
    while changed:
        changed = False
        for qid, q in quests.items():
            if qid in chain:
                continue
            p_group = getattr(q, "prereq_group", ()) or ()
            p_single = getattr(q, "prereq_single", ()) or ()
            if any(p in chain for p in p_group) or (p_single and all(p in chain for p in p_single)):
                chain.add(qid)
                changed = True
    return chain


def add_quests_active(oi: dict[str, Any] | None, quest_id: int) -> dict[str, Any]:
    out = dict(oi) if oi else {}
    existing = list(out.get("questsActive") or [])
    if quest_id not in existing:
        existing.append(quest_id)
    out["questsActive"] = existing
    return out


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _build_complete_tasks(
    q: Any,
    obj_indices: tuple[int, ...] | None,
    *,
    map_id: int,
    faction: str,
    skip_grey: bool,
    opt_chain_qids: set[int],
    make_only_if_fn: Any,
) -> list[dict[str, Any]]:
    """Build standard `complete` task dict(s) for a quest's objective group (camp or hub talk)."""
    tasks: list[dict[str, Any]] = []
    if obj_indices is not None:
        oi = make_only_if_fn(q, faction, skip_grey=skip_grey)
        if q.id in opt_chain_qids:
            oi = add_quests_active(oi, q.id)
        obj_by_order = {o.obj_order: o for o in q.objectives}
        for obj_order in obj_indices:
            o = obj_by_order.get(obj_order)
            if not o:
                continue
            t: dict[str, Any] = {
                "type": "complete",
                "questId": q.id,
                "objIndex": o.obj_order,
                "label": o.label or f"Complete [{q.name}]",
            }
            if o.arrow_label and o.arrow_label != t["label"]:
                t["arrowLabel"] = o.arrow_label
            if o.centroid:
                twp: dict[str, Any] = {"mapId": map_id, "x": o.centroid[0], "y": o.centroid[1]}
                if o.spots:
                    twp["spots"] = [[s[0], s[1]] for s in o.spots]
                t["waypoint"] = twp
            if o.target_npcs:
                t["npcIds"] = sorted(o.target_npcs)[:6]
            if oi:
                t["onlyIf"] = dict(oi)
            tasks.append(t)
        return tasks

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
    oi = make_only_if_fn(q, faction, skip_grey=skip_grey)
    if q.id in opt_chain_qids:
        oi = add_quests_active(oi, q.id)
    if oi:
        t["onlyIf"] = oi
    tasks.append(t)
    return tasks


def lower_tour_to_guide(
    graph: QuestGraph,
    tour: list[int],
    *,
    map_id: int,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    guide_id: str,
    title: str,
    next_guide: str | None,
    meta_rows: dict[str, str],
    dungeon_pickups: list[dict[str, Any]],
    class_trainers: list[dict[str, Any]],
    allow_ah: bool,
    skip_grey: bool,
    make_only_if_fn: Any,
    overlap_waypoint_fn: Any,
    max_non_grey_level_fn: Any,
    hub_merge_dist: float = 0.035,
    trainer_hub_dist: float = 0.055,
    capital_ui_maps: set[int] | None = None,
    initial_completed_qids: set[int] | None = None,
    initial_picked_dungeon_qids: set[int] | None = None,
    initial_sim_xp: int = 0,
    has_later_combat: bool = False,
    trailing_step: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lower a solved SOP tour into a validated Guide IR dict.

    Returns (guide_dict, stats_dict).
    """
    capital_maps = capital_ui_maps or {1453, 1454, 1455, 1456, 1457, 1458}
    quests = graph.quests
    nodes = graph.nodes
    opt_chain_qids = conditional_chain_qids(quests)

    steps: list[dict[str, Any]] = []
    step_num = 0
    merged_step_count = 0
    death_skip_count = 0
    picked_dungeon_qids: set[int] = set(initial_picked_dungeon_qids or ())
    completed_qids: set[int] = set(initial_completed_qids or ())
    sim_level = min_level
    sim_xp = initial_sim_xp
    last_trained_even = (min_level // 2) * 2

    def next_step_id() -> str:
        nonlocal step_num
        step_num += 1
        return f"s{step_num:03d}"

    def add_node_xp(nd: Any, shares_merged_npcs: bool = False) -> None:
        nonlocal sim_level, sim_xp
        gained = node_xp_gain(
            sim_level,
            turnin_xp=nd.xp,
            camp_kills=getattr(nd, "camp_kills", 0.0),
            camp_mob_level=getattr(nd, "camp_mob_level", 0),
            shares_merged_npcs=shares_merged_npcs,
        )
        if gained > 0:
            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained)

    # Optional AH / Crafting shopping list at start of guide
    if allow_ah:
        ah_tasks: list[dict[str, Any]] = []
        seen_ah: set[tuple[int, int]] = set()
        for q in sorted(quests.values(), key=lambda x: (x.quest_level, x.id)):
            all_ah_entries = list(q.ah_items)
            for h in getattr(q, "helper_quests", ()):
                all_ah_entries.extend(h.ah_items)
            for ai in all_ah_entries:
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
                if ai.get("helperQuestId"):
                    t_ah["questId"] = ai["helperQuestId"]
                    t_ah["parentQuestId"] = q.id
                    if ai.get("parentStage") == "complete":
                        t_ah["parentStage"] = "complete"
                else:
                    t_ah["questId"] = q.id
                oi = make_only_if_fn(q, faction, skip_grey=skip_grey)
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

    stops = partition_logical_stops(graph, tour)
    last_combat_pos = -1
    if graph.graveyards:
        for k in range(len(tour) - 1, -1, -1):
            if nodes[tour[k]].hub_id is None:
                last_combat_pos = k
                break
    prev_node_idx = -1
    active_stay_alive = 0
    has_sa = graph.has_stay_alive
    sa_delta = graph.node_stay_alive_delta

    for st_start, st_end in stops:
        slice_idxs = tour[st_start : st_end + 1]
        first_u = slice_idxs[0]
        first_nd = nodes[first_u]

        # Check if the optimal transition from the previous stop used a death-skip edge:
        # Allowed at level <= 10 (no Rez Sickness) OR at any level when no combat follows in the zone.
        # Never allowed while a STAY_ALIVE (fail-on-death) quest is active.
        no_combat_follows = (not has_later_combat) and (st_start > last_combat_pos)
        if (
            prev_node_idx != -1
            and graph.graveyards
            and active_stay_alive == 0
            and (sim_level <= DEATH_SKIP_MAX_LEVEL or no_combat_follows)
            and graph.death_skip_gy[prev_node_idx] != -1
        ):
            walk_t = graph.travel_time[prev_node_idx][first_u]
            ds_t = graph.death_skip_time[prev_node_idx][first_u]
            if ds_t + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t:
                gy = graph.graveyards[graph.death_skip_gy[prev_node_idx]]
                saved_sec = walk_t - ds_t
                saved_yds = graph.yard_dist[prev_node_idx][first_u] - graph.death_skip_yards[prev_node_idx][first_u]
                death_skip_count += 1
                ds_step: dict[str, Any] = {
                    "id": next_step_id(),
                    "title": "Death-Skip to Graveyard",
                    "waypoint": {"mapId": map_id, "x": gy[0], "y": gy[1], "radius": 40},
                    "tasks": [
                        {
                            "type": "goto",
                            "label": f"Die & resurrect at Spirit Healer (saves ~{saved_sec:.0f}s)",
                            "waypoint": {"mapId": map_id, "x": gy[0], "y": gy[1], "radius": 40},
                        }
                    ],
                }
                if no_combat_follows:
                    ds_step["note"] = (
                        f"No combat follows: die to nearby mobs, release spirit, and resurrect at "
                        f"Spirit Healer (saves ~{saved_sec:.0f}s / {saved_yds:.0f} yds)."
                    )
                else:
                    ds_step["onlyIf"] = {"maxLevel": DEATH_SKIP_MAX_LEVEL}
                    ds_step["note"] = (
                        f"Level <= {DEATH_SKIP_MAX_LEVEL} (no Rez Sickness): die to nearby mobs, "
                        f"release spirit, and resurrect at Spirit Healer (saves ~{saved_sec:.0f}s / {saved_yds:.0f} yds)."
                    )
                steps.append(ds_step)

        if first_nd.hub_id is not None:
            # --- Hub Step ---
            # Order events within the hub cleanly while respecting intra-hub precedence:
            # The tour order itself is already precedence-valid; preserve it so turnin -> follow-up accept works.
            tasks: list[dict[str, Any]] = []
            hub_pts: list[tuple[float, float]] = []
            hub_label: str | None = None

            for u in slice_idxs:
                nd = nodes[u]
                q = quests[nd.quest_id]
                if nd.kind == "turnin":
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
                    oi = make_only_if_fn(q, faction, skip_grey=skip_grey)
                    if q.id in opt_chain_qids:
                        oi = add_quests_active(oi, q.id)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    hub_pts.append(q.finisher_pos)
                    completed_qids.add(q.id)
                    add_node_xp(nd)

                elif nd.kind == "accept":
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
                    oi = make_only_if_fn(q, faction, include_prereqs=True, skip_grey=skip_grey)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                    hub_pts.append(q.starter_pos)

                elif nd.kind == "vendor" and nd.vendor_item is not None:
                    vi = nd.vendor_item
                    vt: dict[str, Any] = {
                        "type": "item",
                        "itemId": vi["itemId"],
                        "count": vi["count"],
                        "questId": vi.get("helperQuestId") or q.id,
                        "vendorNpcId": vi["vendorNpcId"],
                        "vendorName": vi["vendorName"],
                        "label": f"Buy {vi['count']}x [{vi['itemName']}] from {vi['vendorName']}",
                        "waypoint": {"mapId": map_id, "x": vi["pos"][0], "y": vi["pos"][1]},
                    }
                    oi = make_only_if_fn(q, faction, skip_grey=skip_grey)
                    if vi.get("helperQuestId"):
                        vt["parentQuestId"] = q.id
                        if vi.get("parentStage") == "complete":
                            vt["parentStage"] = "complete"
                        oi = add_quests_active(oi, q.id)
                    elif q.id in opt_chain_qids:
                        oi = add_quests_active(oi, q.id)
                    if oi:
                        vt["onlyIf"] = oi
                    tasks.append(vt)
                    hub_pts.append(vi["pos"])

                elif nd.kind == "helper_turnin" and nd.helper_quest is not None:
                    h = nd.helper_quest
                    ht: dict[str, Any] = {
                        "type": "turnin",
                        "questId": h.id,
                        "parentQuestId": q.id,
                        "label": (
                            f"Turn in [{h.name}]"
                            if h.finisher_type == "npc"
                            else f"Interact with {h.finisher_name or h.name}"
                        ),
                        "waypoint": {"mapId": map_id, "x": h.finisher_pos[0], "y": h.finisher_pos[1]},
                    }
                    if h.repeatable:
                        ht["repeatable"] = True
                    if h.parent_stage == "complete":
                        ht["parentStage"] = "complete"
                    if h.finisher_type == "npc" and h.finisher_id:
                        ht["npcId"] = h.finisher_id
                        if h.finisher_name:
                            ht["npcName"] = h.finisher_name
                            hub_label = hub_label or h.finisher_name
                    elif h.finisher_type == "object" and h.finisher_id:
                        ht["objectId"] = h.finisher_id
                        if h.finisher_name:
                            ht["arrowLabel"] = f"Interact with {h.finisher_name}"
                    oi = add_quests_active(make_only_if_fn(q, faction, skip_grey=skip_grey), q.id)
                    if oi:
                        ht["onlyIf"] = oi
                    tasks.append(ht)
                    hub_pts.append(h.finisher_pos)

                elif nd.kind == "talk":
                    tasks.extend(
                        _build_complete_tasks(
                            q,
                            nd.obj_indices,
                            map_id=map_id,
                            faction=faction,
                            skip_grey=skip_grey,
                            opt_chain_qids=opt_chain_qids,
                            make_only_if_fn=make_only_if_fn,
                        )
                    )
                    hub_pts.append(nd.pos)

            cx = round(sum(p[0] for p in hub_pts) / len(hub_pts), 4)
            cy = round(sum(p[1] for p in hub_pts) / len(hub_pts), 4)
            hub_pos = (cx, cy)
            hub_ov = (
                graph.hub_overrides[first_nd.hub_id]
                if first_nd.hub_id < len(graph.hub_overrides)
                else None
            )
            hub_name = (
                graph.hub_names[first_nd.hub_id]
                if first_nd.hub_id < len(graph.hub_names)
                else None
            )

            # Opportunistic dungeon quest pickups at this hub
            if tasks and dungeon_pickups:
                for dp in dungeon_pickups:
                    if dp["questId"] in picked_dungeon_qids:
                        continue
                    req_done = (dp.get("onlyIf") or {}).get("questsCompleted") or ()
                    if any(pid in quests and pid not in completed_qids for pid in req_done):
                        continue
                    if hub_matches_point(
                        map_id,
                        hub_pos,
                        dp["pos"],
                        hub_merge_dist,
                        hub_override=hub_ov,
                        pt_npc_id=dp.get("npcId"),
                    ):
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
                            dp_max = max_non_grey_level_fn(dp["questLevel"])
                            if dp_max < 60:
                                dp_cond["maxLevel"] = dp_max
                        if dp_cond:
                            dt_task["onlyIf"] = dp_cond
                        tasks.append(dt_task)
                        picked_dungeon_qids.add(dp["questId"])

            # Opportunistic class trainer tasks after crossing an even level
            cur_even = (sim_level // 2) * 2
            if tasks and class_trainers and cur_even >= last_trained_even + 2:
                best_by_class: dict[str, tuple[float, dict[str, Any]]] = {}
                max_r = 2.0 if map_id in capital_maps else trainer_hub_dist
                for tr in class_trainers:
                    d_tr = _dist(tr["pos"], hub_pos)
                    if hub_matches_point(
                        map_id,
                        hub_pos,
                        tr["pos"],
                        max_r,
                        hub_override=hub_ov,
                        pt_npc_id=tr.get("npcId"),
                    ):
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

            title_label = hub_name or hub_label
            hub_step: dict[str, Any] = {
                "id": next_step_id(),
                "title": f"Hub: {title_label}" if title_label else "Quest Hub",
                "waypoint": {"mapId": map_id, "x": cx, "y": cy},
                "tasks": tasks,
            }
            timed_notes: list[str] = []
            sa_notes: list[str] = []
            for u in slice_idxs:
                nd = nodes[u]
                if nd.kind == "accept":
                    q = quests[nd.quest_id]
                    if nd.time_limit_sec:
                        suffix = ", fails on death" if nd.stay_alive else ""
                        timed_notes.append(f"[{q.name}] ({format_duration(nd.time_limit_sec)}{suffix})")
                    elif nd.stay_alive:
                        sa_notes.append(f"[{q.name}]")
            note_parts: list[str] = []
            if timed_notes:
                note_parts.append(f"Timed: {', '.join(timed_notes)} — complete promptly after accepting.")
            if sa_notes:
                note_parts.append(f"Do not die/release spirit while {', '.join(sa_notes)} is active.")
            if note_parts:
                hub_step["note"] = " ".join(note_parts)
                hub_step["noteOnComplete"] = True
            steps.append(hub_step)

        else:
            # --- Camp / Item-Accept / Helper Step (single or merged) ---
            comp: list[tuple[Any, bool, tuple[int, ...] | None]] = []
            helper_nodes: list[Any] = []
            seen_camp_npcs: set[int] = set()
            for u in slice_idxs:
                nd = nodes[u]
                shares_npcs = bool(nd.camp_npcs and (nd.camp_npcs & seen_camp_npcs))
                add_node_xp(nd, shares_merged_npcs=shares_npcs)
                if nd.camp_npcs:
                    seen_camp_npcs.update(nd.camp_npcs)
                if nd.kind in ("helper_item", "helper_turnin"):
                    helper_nodes.append(nd)
                else:
                    comp.append((quests[nd.quest_id], nd.kind == "item_accept", nd.obj_indices))

            wp = overlap_waypoint_fn(comp, map_id) if comp else None
            tasks = []

            # Emit helper tasks first so they display and resolve before the parent objective
            for nd in helper_nodes:
                q = quests[nd.quest_id]
                h = nd.helper_quest
                if nd.kind == "helper_item" and nd.helper_item is not None and h is not None:
                    li = nd.helper_item
                    twp: dict[str, Any] = {"mapId": map_id, "x": li["pos"][0], "y": li["pos"][1]}
                    if li.get("spots"):
                        twp["spots"] = [[s[0], s[1]] for s in li["spots"]]
                    if wp is None:
                        wp = dict(twp)
                    hi_task: dict[str, Any] = {
                        "type": "item",
                        "itemId": li["itemId"],
                        "count": li["count"],
                        "questId": h.id,
                        "parentQuestId": q.id,
                        "label": li["label"],
                        "waypoint": twp,
                    }
                    if h.parent_stage == "complete":
                        hi_task["parentStage"] = "complete"
                    if li.get("arrowLabel") and li["arrowLabel"] != li["label"]:
                        hi_task["arrowLabel"] = li["arrowLabel"]
                    if li.get("objectId"):
                        hi_task["objectId"] = li["objectId"]
                    if li.get("npcIds"):
                        hi_task["npcIds"] = li["npcIds"]
                    oi = add_quests_active(make_only_if_fn(q, faction, skip_grey=skip_grey), q.id)
                    if oi:
                        hi_task["onlyIf"] = oi
                    tasks.append(hi_task)
                elif nd.kind == "helper_turnin" and h is not None:
                    twp = {"mapId": map_id, "x": h.finisher_pos[0], "y": h.finisher_pos[1]}
                    if wp is None:
                        wp = dict(twp)
                    ht_task: dict[str, Any] = {
                        "type": "turnin",
                        "questId": h.id,
                        "parentQuestId": q.id,
                        "label": (
                            f"Turn in [{h.name}]"
                            if h.finisher_type == "npc"
                            else f"Interact with {h.finisher_name or h.name}"
                        ),
                        "waypoint": twp,
                    }
                    if h.repeatable:
                        ht_task["repeatable"] = True
                    if h.parent_stage == "complete":
                        ht_task["parentStage"] = "complete"
                    if h.finisher_type == "npc" and h.finisher_id:
                        ht_task["npcId"] = h.finisher_id
                        if h.finisher_name:
                            ht_task["npcName"] = h.finisher_name
                    elif h.finisher_type == "object" and h.finisher_id:
                        ht_task["objectId"] = h.finisher_id
                        if h.finisher_name:
                            ht_task["arrowLabel"] = f"Interact with {h.finisher_name}"
                    oi = add_quests_active(make_only_if_fn(q, faction, skip_grey=skip_grey), q.id)
                    if oi:
                        ht_task["onlyIf"] = oi
                    tasks.append(ht_task)

            for q, is_ia, obj_indices in sorted(comp, key=lambda x: (x[0].quest_level, x[0].id, x[2] or ())):
                if is_ia:
                    item_label = (
                        f"Loot & use [{q.starter_name}]"
                        if q.starter_name == q.name
                        else f"Loot & use [{q.starter_name}] ({q.name})"
                    )
                    t = {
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
                    if getattr(q, "starter_npcs", None):
                        t["npcIds"] = sorted(q.starter_npcs)[:12]
                    if is_optional_item_accept(q):
                        t["optional"] = True
                        qlvl = getattr(q, "quest_level", 0) or 0
                        if qlvl > 0:
                            t["questLevel"] = qlvl
                        t["chainXp"] = max(getattr(q, "chain_total_xp", 0) or 0, getattr(q, "xp", 0) or 0, 0)
                        t["chainTimeSec"] = max(90, (getattr(q, "chain_len", 1) or 1) * 60)
                    oi = make_only_if_fn(q, faction, include_prereqs=True, skip_grey=skip_grey)
                    if oi:
                        t["onlyIf"] = oi
                    tasks.append(t)
                else:
                    tasks.extend(
                        _build_complete_tasks(
                            q,
                            obj_indices,
                            map_id=map_id,
                            faction=faction,
                            skip_grey=skip_grey,
                            opt_chain_qids=opt_chain_qids,
                            make_only_if_fn=make_only_if_fn,
                        )
                    )

            if len(comp) > 1:
                merged_step_count += 1
                step_title = f"{comp[0][0].name} (+{len(comp) - 1} merged)"
            elif len(comp) == 1:
                step_title = comp[0][0].name
            elif helper_nodes:
                h0 = helper_nodes[0]
                if h0.kind == "helper_item" and h0.helper_item is not None:
                    step_title = h0.helper_item.get("arrowLabel") or h0.helper_item.get("label") or h0.helper_quest.name
                elif h0.helper_quest is not None:
                    step_title = h0.helper_quest.name
                else:
                    step_title = quests[h0.quest_id].name
            else:
                step_title = "Quest Objective"

            step_dict: dict[str, Any] = {
                "id": next_step_id(),
                "title": step_title,
                "tasks": tasks,
            }
            if wp:
                step_dict["waypoint"] = wp
            steps.append(step_dict)

        if has_sa:
            for u in slice_idxs:
                active_stay_alive += sa_delta[u]
        prev_node_idx = slice_idxs[-1]

    if trailing_step is not None:
        t_step = dict(trailing_step)
        t_step["id"] = next_step_id()
        steps.append(t_step)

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
    validate_guide(guide)
    stats: dict[str, Any] = {
        "steps": len(steps),
        "completed": len(completed_qids),
        "total_quests": len(quests),
        "merged_camp_steps": merged_step_count,
        "death_skips": death_skip_count,
        "dungeon_pickups": len(picked_dungeon_qids),
        "final_sim_level": sim_level,
        "final_sim_xp": sim_xp,
        "completed_qids": completed_qids,
        "picked_dungeon_qids": picked_dungeon_qids,
    }
    return guide, stats


def _zone_slug(map_id: int) -> str:
    name = ZONE_NAMES.get(map_id, f"zone_{map_id}")
    return "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")


def lower_multi_zone_tour(
    graph: QuestGraph,
    tour: list[int],
    *,
    faction: str,
    race: str | None,
    min_level: int,
    max_level: int,
    guide_id_prefix: str,
    next_guide: str | None,
    meta_rows: dict[str, str],
    dungeon_pickups_by_map: dict[int, list[dict[str, Any]]],
    class_trainers_by_map: dict[int, list[dict[str, Any]]],
    allow_ah: bool,
    skip_grey: bool,
    make_only_if_fn: Any,
    overlap_waypoint_fn: Any,
    max_non_grey_level_fn: Any,
    hub_merge_dist: float = 0.035,
    trainer_hub_dist: float = 0.055,
    capital_ui_maps: set[int] | None = None,
) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    """Split a multi-zone SOP tour at map_id boundaries into chained Guide IR dicts.

    Returns a list of (map_id, guide_dict, stats_dict) tuples in visit order, with
    `nextGuide` automatically chained from each part to the next and a boundary
    `Travel to <Next Zone>` goto step appended to every non-final segment.
    """
    nodes = graph.nodes
    segments: list[tuple[int, list[int]]] = []
    for u in tour:
        mid = nodes[u].map_id
        if segments and segments[-1][0] == mid:
            segments[-1][1].append(u)
        else:
            segments.append((mid, [u]))

    if not segments:
        return []

    # Count occurrences of each map_id to label Part 1 / Part 2 cleanly when a zone is revisited
    total_visits: dict[int, int] = {}
    for mid, _ in segments:
        total_visits[mid] = total_visits.get(mid, 0) + 1

    # Pre-assign deterministic guide IDs so nextGuide links can be wired in a single pass
    seg_ids: list[str] = []
    for idx, (mid, _) in enumerate(segments, 1):
        seg_ids.append(f"{guide_id_prefix}_p{idx}_{_zone_slug(mid)}")

    # Precompute whether combat occurs in any later segment
    seg_has_combat = [
        any(nodes[u].hub_id is None for u in seg_tour)
        for _, seg_tour in segments
    ]

    results: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    cur_sim_level = min_level
    cur_sim_xp = 0
    completed_qids: set[int] = set()
    picked_dungeon_qids: set[int] = set()
    visit_counts: dict[int, int] = {}

    for i, (mid, seg_tour) in enumerate(segments):
        visit_counts[mid] = visit_counts.get(mid, 0) + 1
        zone_name = ZONE_NAMES.get(mid, f"Zone {mid}")
        seg_start_lvl = cur_sim_level

        seg_next = seg_ids[i + 1] if i + 1 < len(segments) else next_guide
        trailing_step: dict[str, Any] | None = None
        if i + 1 < len(segments):
            next_mid = segments[i + 1][0]
            next_zone_name = ZONE_NAMES.get(next_mid, f"Zone {next_mid}")
            tx, ty = ZONE_TRANSIT_HUBS.get(mid, (0.5, 0.5))
            trailing_step = {
                "title": f"Travel to {next_zone_name}",
                "note": f"Head to the {zone_name} transit hub and travel to {next_zone_name} for the next part.",
                "waypoint": {"mapId": mid, "x": tx, "y": ty, "radius": 40},
                "tasks": [
                    {
                        "type": "goto",
                        "label": f"Travel to {next_zone_name}",
                        "waypoint": {"mapId": mid, "x": tx, "y": ty, "radius": 40},
                    }
                ],
            }

        has_later_combat = any(seg_has_combat[i + 1 :])
        # Placeholder title updated once seg_end_lvl is known
        part_suffix = f" Part {visit_counts[mid]}" if total_visits[mid] > 1 else ""
        guide, stats = lower_tour_to_guide(
            graph,
            seg_tour,
            map_id=mid,
            faction=faction,
            race=race,
            min_level=seg_start_lvl,
            max_level=max_level,
            guide_id=seg_ids[i],
            title=f"{zone_name}{part_suffix}",
            next_guide=seg_next,
            meta_rows=meta_rows,
            dungeon_pickups=dungeon_pickups_by_map.get(mid, []),
            class_trainers=class_trainers_by_map.get(mid, []),
            allow_ah=allow_ah and (visit_counts[mid] == 1),
            skip_grey=skip_grey,
            make_only_if_fn=make_only_if_fn,
            overlap_waypoint_fn=overlap_waypoint_fn,
            max_non_grey_level_fn=max_non_grey_level_fn,
            hub_merge_dist=hub_merge_dist,
            trainer_hub_dist=trainer_hub_dist,
            capital_ui_maps=capital_ui_maps,
            initial_completed_qids=completed_qids,
            initial_picked_dungeon_qids=picked_dungeon_qids,
            initial_sim_xp=cur_sim_xp,
            has_later_combat=has_later_combat,
            trailing_step=trailing_step,
        )

        seg_end_lvl = max(seg_start_lvl, min(max_level, int(stats["final_sim_level"])))
        guide["minLevel"] = seg_start_lvl
        guide["maxLevel"] = seg_end_lvl
        guide["title"] = f"{zone_name}{part_suffix} ({seg_start_lvl}-{seg_end_lvl})"
        validate_guide(guide)

        cur_sim_level = int(stats["final_sim_level"])
        cur_sim_xp = int(stats["final_sim_xp"])
        completed_qids = set(stats["completed_qids"])
        picked_dungeon_qids = set(stats["picked_dungeon_qids"])
        results.append((mid, guide, stats))

    return results


DEFAULT_PREVIEW_HORIZON = 3


def _task_gate_signature(task: dict[str, Any]) -> tuple[Any, ...]:
    """Return a hashable signature of non-level visibility gates on a task."""
    oi = task.get("onlyIf")
    if not isinstance(oi, dict):
        return ()
    parts: list[tuple[str, Any]] = []
    for key in ("races", "classes", "questsActive"):
        vals = oi.get(key)
        if vals:
            parts.append((key, tuple(sorted(vals))))
    skills = oi.get("skills")
    if skills:
        norm_skills = tuple(
            sorted(
                (sk.get("id"), sk.get("name"), sk.get("minRank", 1))
                for sk in skills
                if isinstance(sk, dict)
            )
        )
        if norm_skills:
            parts.append(("skills", norm_skills))
    return tuple(parts)


def _step_accepts_task_note(step: dict[str, Any], task: dict[str, Any]) -> bool:
    """True if a note about `task` is safe to display at step level without leaking to non-matching players."""
    sig = _task_gate_signature(task)
    if not sig:
        return True
    tasks = step.get("tasks") or []
    return bool(tasks) and all(_task_gate_signature(t) == sig for t in tasks)


def annotate_ux_notes(
    guides: list[dict[str, Any]],
    quest_names: dict[int, str],
    *,
    preview_horizon: int = DEFAULT_PREVIEW_HORIZON,
) -> int:
    """Post-lowering pass that adds surprise-driven UX notes to finalized Guide IR steps.

    Currently annotates deferred split-objective quests: when a quest's `complete` tasks
    with `objIndex` span multiple steps and the next part lies beyond `preview_horizon`
    (invisible in the addon's `Next:` preview) or in a later guide part, adds a concise
    inline `note` and sets `noteOnComplete = True` so the addon also echoes it on step advance.

    Returns the number of steps annotated.
    """
    # quest_id -> ordered dict mapping (g_idx, s_idx) -> set of objIndex values completed there
    quest_split_steps: dict[int, dict[tuple[int, int], set[int]]] = {}

    for g_idx, guide in enumerate(guides):
        for s_idx, step in enumerate(guide.get("steps") or []):
            for task in step.get("tasks") or []:
                if task.get("type") != "complete":
                    continue
                qid = task.get("questId")
                obj_idx = task.get("objIndex")
                if qid is None or obj_idx is None:
                    continue
                if not _step_accepts_task_note(step, task):
                    continue
                by_step = quest_split_steps.setdefault(int(qid), {})
                by_step.setdefault((g_idx, s_idx), set()).add(int(obj_idx))

    # (g_idx, s_idx) -> list of note sentences to attach (in deterministic quest_id order)
    pending_notes: dict[tuple[int, int], list[str]] = {}

    for qid in sorted(quest_split_steps.keys()):
        by_step = quest_split_steps[qid]
        if len(by_step) < 2:
            continue
        ordered_parts = sorted(by_step.items(), key=lambda kv: kv[0])
        total_objs = sum(len(objs) for _, objs in ordered_parts)
        qname = quest_names.get(qid) or f"Quest {qid}"

        cum_done = 0
        for part_idx in range(len(ordered_parts) - 1):
            (g_idx, s_idx), objs = ordered_parts[part_idx]
            (next_g_idx, next_s_idx), _ = ordered_parts[part_idx + 1]
            cum_done += len(objs)
            remaining = total_objs - cum_done

            cross_guide = next_g_idx != g_idx
            gap = (next_s_idx - s_idx) if not cross_guide else (preview_horizon + 1)
            if not cross_guide and gap <= preview_horizon:
                continue

            prefix = f"Only {cum_done}/{total_objs}" if part_idx == 0 else f"{cum_done}/{total_objs}"
            if cross_guide:
                next_title = guides[next_g_idx].get("title") or "a later part"
                tail = (
                    f"final objective is in {next_title}."
                    if remaining == 1
                    else f"remaining {remaining} are in {next_title}."
                )
            else:
                tail = (
                    "final objective collected later on the route."
                    if remaining == 1
                    else f"remaining {remaining} collected later on the route."
                )
            msg = f"{prefix} for [{qname}] here — {tail}"
            pending_notes.setdefault((g_idx, s_idx), []).append(msg)

    annotated_steps = 0
    for (g_idx, s_idx), msgs in sorted(pending_notes.items()):
        step = guides[g_idx]["steps"][s_idx]
        existing = (step.get("note") or "").strip()
        new_msgs = [m for m in msgs if m not in existing]
        if not new_msgs:
            continue
        combined = " ".join([existing, *new_msgs]) if existing else " ".join(new_msgs)
        step["note"] = combined
        step["noteOnComplete"] = True
        annotated_steps += 1

    return annotated_steps
