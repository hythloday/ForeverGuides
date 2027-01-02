#!/usr/bin/env python3
"""Deterministic Sequential Ordering Problem (SOP) solver for WoW zone routing.

Optimizes a precedence-feasible permutation of QuestGraph event nodes to minimize:
  total_cost = travel_time + merged_work_time + hub_visit_overhead + level_penalty + log_penalty

All terms are expressed in seconds.
Uses multi-start topological construction + multi-neighborhood local search
(logical-stop Or-opt, precedence-feasible 2-opt, 1-opt relocate, coupled camp-coalesce)
+ deterministic ILS.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from graph import (
    DEATH_SKIP_MAX_LEVEL,
    DEATH_SKIP_MIN_SAVINGS_SEC,
    TIMED_CAMP_CLOCK_MULT,
    TIMED_NPC_CLOCK_MULT,
    TIMED_TRAVEL_CLOCK_MULT,
    QuestGraph,
    zone_transit_time,
)
from xp_sim import XP_TO_LEVEL, apply_xp_gain, node_xp_gain

# Cost parameters (all in seconds)
HUB_VISIT_OVERHEAD_SEC = 10.0     # Fixed overhead per distinct hub stop (encourages batching)
CAMP_OVERLAP_WORK_MULT = 0.35     # Overlapping camp pays 35% of work_time (65% synergy savings)
REQ_LEVEL_PENALTY_SEC = 400.0     # Per level below (req_level - 1) on accept
CAMP_DIFFICULTY_PENALTY_SEC = 55.0  # Per level above (sim_level + 2) on camp
QUEST_LOG_CAP = 20
QUEST_LOG_PENALTY_SEC = 500.0     # Per quest over cap
TIMED_OVERFLOW_BASE_PENALTY_SEC = 1000.0  # Fixed cliff penalty when a timed quest exceeds its budget
TIMED_OVERFLOW_PER_SEC = 5.0      # Smooth gradient per second of timer overflow


@dataclass(frozen=True)
class TourMetrics:
    total_cost: float
    travel_sec: float
    travel_yards: float
    work_sec: float
    hub_visits: int
    merged_camp_steps: int
    death_skips: int
    level_penalty: float
    log_penalty: float
    final_level: int
    timed_penalty: float = 0.0
    timed_overflows: int = 0


def is_tour_feasible(graph: QuestGraph, tour: list[int]) -> bool:
    """Verify tour is a permutation of 0..N-1 satisfying all AND and OR precedence edges."""
    n = len(graph.nodes)
    if len(tour) != n:
        return False
    pos = [-1] * n
    for i, u in enumerate(tour):
        if u < 0 or u >= n or pos[u] != -1:
            return False
        pos[u] = i
    for v in range(n):
        pv = pos[v]
        for p in graph.preds[v]:
            if pos[p] >= pv:
                return False
        for grp in graph.or_preds[v]:
            if not any(pos[p] < pv for p in grp):
                return False
    return True


def evaluate_tour(
    graph: QuestGraph,
    tour: list[int],
    start_level: int,
    start_map_id: int | None = None,
) -> TourMetrics:
    """Evaluate a precedence-feasible tour in a single O(N) pass."""
    nodes = graph.nodes
    travel_mat = graph.travel_time
    yard_mat = graph.yard_dist
    overlaps = graph.camp_overlap
    ds_gy = graph.death_skip_gy
    ds_time = graph.death_skip_time
    ds_yards = graph.death_skip_yards
    has_gy = bool(graph.graveyards)
    has_timed = graph.has_timed_quests
    has_sa = graph.has_stay_alive
    timed_slot = graph.node_timed_slot
    time_limit = graph.node_time_limit
    sa_delta = graph.node_stay_alive_delta
    last_combat_pos = -1
    if has_gy:
        for k in range(len(tour) - 1, -1, -1):
            if nodes[tour[k]].hub_id is None:
                last_combat_pos = k
                break

    travel_sec = 0.0
    if start_map_id is not None and tour and nodes[tour[0]].map_id != start_map_id:
        travel_sec += zone_transit_time(start_map_id, nodes[tour[0]].map_id)
    travel_yards = 0.0
    work_sec = 0.0
    hub_visits = 0
    merged_camp_steps = 0
    death_skips = 0
    level_penalty = 0.0
    log_penalty = 0.0
    timed_penalty = 0.0
    timed_overflows = 0

    sim_level = start_level
    sim_xp = 0
    active_quests = 0
    active_stay_alive = 0
    sim_clock = 0.0
    timed_start = [-1.0] * graph.num_timed_quests if has_timed else []

    prev_idx = -1
    cur_hub: int | None = None
    cur_camp_group: list[int] = []

    for idx, u in enumerate(tour):
        nd = nodes[u]
        step_travel = 0.0
        shares_merged_npcs = False

        # 1. Travel & grouping (hubs and overlapping camps)
        if nd.hub_id is not None:
            if len(cur_camp_group) > 1:
                merged_camp_steps += 1
            cur_camp_group = []

            if cur_hub != nd.hub_id:
                hub_visits += 1
                if prev_idx != -1:
                    walk_t = travel_mat[prev_idx][u]
                    if (
                        has_gy
                        and active_stay_alive == 0
                        and (sim_level <= DEATH_SKIP_MAX_LEVEL or idx > last_combat_pos)
                        and ds_gy[prev_idx] != -1
                        and ds_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t
                    ):
                        step_travel = ds_time[prev_idx][u]
                        travel_sec += step_travel
                        travel_yards += ds_yards[prev_idx][u]
                        death_skips += 1
                    else:
                        step_travel = walk_t
                        travel_sec += step_travel
                        travel_yards += yard_mat[prev_idx][u]
                cur_hub = nd.hub_id
            step_work = nd.work_time
            work_sec += step_work
            if has_timed:
                sim_clock += step_travel * TIMED_TRAVEL_CLOCK_MULT + step_work * TIMED_NPC_CLOCK_MULT
        else:
            cur_hub = None
            # Check if this camp/item_accept overlaps every member of the current camp group (complete-linkage)
            if cur_camp_group and all(u in overlaps[m] for m in cur_camp_group):
                if nd.camp_npcs:
                    for m in cur_camp_group:
                        if nd.camp_npcs & nodes[m].camp_npcs:
                            shares_merged_npcs = True
                            break
                cur_camp_group.append(u)
                # Overlapping camp: zero extra travel, discounted combat time
                step_work = nd.work_time * CAMP_OVERLAP_WORK_MULT
                work_sec += step_work
            else:
                if len(cur_camp_group) > 1:
                    merged_camp_steps += 1
                cur_camp_group = [u]
                if prev_idx != -1:
                    walk_t = travel_mat[prev_idx][u]
                    if (
                        has_gy
                        and active_stay_alive == 0
                        and (sim_level <= DEATH_SKIP_MAX_LEVEL or idx > last_combat_pos)
                        and ds_gy[prev_idx] != -1
                        and ds_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t
                    ):
                        step_travel = ds_time[prev_idx][u]
                        travel_sec += step_travel
                        travel_yards += ds_yards[prev_idx][u]
                        death_skips += 1
                    else:
                        step_travel = walk_t
                        travel_sec += step_travel
                        travel_yards += yard_mat[prev_idx][u]
                step_work = nd.work_time
                work_sec += step_work
            if has_timed:
                sim_clock += step_travel * TIMED_TRAVEL_CLOCK_MULT + step_work * TIMED_CAMP_CLOCK_MULT

        prev_idx = u

        # 2. Timed quest deadlines & STAY_ALIVE tracking
        if has_timed:
            slot = timed_slot[u]
            if slot >= 0:
                if nd.kind in ("accept", "item_accept"):
                    timed_start[slot] = sim_clock
                elif nd.kind == "turnin" and timed_start[slot] >= 0.0:
                    elapsed = sim_clock - timed_start[slot]
                    budget = time_limit[u]
                    if elapsed > budget:
                        timed_overflows += 1
                        timed_penalty += TIMED_OVERFLOW_BASE_PENALTY_SEC + (elapsed - budget) * TIMED_OVERFLOW_PER_SEC
        if has_sa:
            active_stay_alive += sa_delta[u]

        # 3. Level & quest-log state simulation
        if nd.kind in ("accept", "item_accept"):
            if nd.req_level > sim_level + 1:
                level_penalty += (nd.req_level - sim_level - 1) * REQ_LEVEL_PENALTY_SEC
            if nd.quest_level > sim_level + 3:
                level_penalty += (nd.quest_level - sim_level - 3) * (CAMP_DIFFICULTY_PENALTY_SEC * 0.5)
        elif nd.kind == "camp":
            if nd.quest_level > sim_level + 2:
                level_penalty += (nd.quest_level - sim_level - 2) * CAMP_DIFFICULTY_PENALTY_SEC

        active_quests += nd.log_delta
        if active_quests > QUEST_LOG_CAP:
            log_penalty += (active_quests - QUEST_LOG_CAP) * QUEST_LOG_PENALTY_SEC

        gained_xp = node_xp_gain(
            sim_level,
            turnin_xp=nd.xp,
            camp_kills=nd.camp_kills,
            camp_mob_level=nd.camp_mob_level,
            shares_merged_npcs=shares_merged_npcs,
        )
        if gained_xp > 0:
            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained_xp)

    if len(cur_camp_group) > 1:
        merged_camp_steps += 1

    total_cost = (
        travel_sec
        + work_sec
        + hub_visits * HUB_VISIT_OVERHEAD_SEC
        + level_penalty
        + log_penalty
        + timed_penalty
    )
    return TourMetrics(
        total_cost=total_cost,
        travel_sec=travel_sec,
        travel_yards=travel_yards,
        work_sec=work_sec,
        hub_visits=hub_visits,
        merged_camp_steps=merged_camp_steps,
        death_skips=death_skips,
        level_penalty=level_penalty,
        log_penalty=log_penalty,
        final_level=sim_level,
        timed_penalty=timed_penalty,
        timed_overflows=timed_overflows,
    )


def _fast_cost(
    graph: QuestGraph,
    tour: list[int],
    start_level: int,
    start_map_id: int | None = None,
) -> float:
    """Fast scalar cost evaluation (inlined hot path for local search)."""
    nodes = graph.nodes
    travel_mat = graph.travel_time
    overlaps = graph.camp_overlap
    ds_gy = graph.death_skip_gy
    ds_time = graph.death_skip_time
    has_gy = bool(graph.graveyards)
    has_timed = graph.has_timed_quests
    has_sa = graph.has_stay_alive
    timed_slot = graph.node_timed_slot
    time_limit = graph.node_time_limit
    sa_delta = graph.node_stay_alive_delta
    last_combat_pos = -1
    if has_gy:
        for k in range(len(tour) - 1, -1, -1):
            if nodes[tour[k]].hub_id is None:
                last_combat_pos = k
                break

    travel_sec = 0.0
    if start_map_id is not None and tour and nodes[tour[0]].map_id != start_map_id:
        travel_sec += zone_transit_time(start_map_id, nodes[tour[0]].map_id)
    work_sec = 0.0
    hub_visits = 0
    penalty = 0.0

    sim_level = start_level
    sim_xp = 0
    active_quests = 0
    active_stay_alive = 0
    sim_clock = 0.0
    timed_start = [-1.0] * graph.num_timed_quests if has_timed else None

    prev_idx = -1
    cur_hub: int | None = None
    cur_camp_group: list[int] = []

    for idx, u in enumerate(tour):
        nd = nodes[u]
        nhub = nd.hub_id
        step_travel = 0.0
        shares_merged_npcs = False
        if nhub is not None:
            if cur_camp_group:
                cur_camp_group = []
            if cur_hub != nhub:
                hub_visits += 1
                if prev_idx != -1:
                    walk_t = travel_mat[prev_idx][u]
                    if (
                        has_gy
                        and active_stay_alive == 0
                        and (sim_level <= DEATH_SKIP_MAX_LEVEL or idx > last_combat_pos)
                        and ds_gy[prev_idx] != -1
                        and ds_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t
                    ):
                        step_travel = ds_time[prev_idx][u]
                    else:
                        step_travel = walk_t
                    travel_sec += step_travel
                cur_hub = nhub
            step_work = nd.work_time
            work_sec += step_work
            if has_timed:
                sim_clock += step_travel * TIMED_TRAVEL_CLOCK_MULT + step_work * TIMED_NPC_CLOCK_MULT
        else:
            cur_hub = None
            if cur_camp_group:
                ov_u = overlaps[u]
                merged = True
                for m in cur_camp_group:
                    if m not in ov_u:
                        merged = False
                        break
                if merged:
                    if nd.camp_npcs:
                        for m in cur_camp_group:
                            if nd.camp_npcs & nodes[m].camp_npcs:
                                shares_merged_npcs = True
                                break
                    cur_camp_group.append(u)
                    step_work = nd.work_time * CAMP_OVERLAP_WORK_MULT
                    work_sec += step_work
                else:
                    cur_camp_group = [u]
                    if prev_idx != -1:
                        walk_t = travel_mat[prev_idx][u]
                        if (
                            has_gy
                            and active_stay_alive == 0
                            and (sim_level <= DEATH_SKIP_MAX_LEVEL or idx > last_combat_pos)
                            and ds_gy[prev_idx] != -1
                            and ds_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t
                        ):
                            step_travel = ds_time[prev_idx][u]
                        else:
                            step_travel = walk_t
                        travel_sec += step_travel
                    step_work = nd.work_time
                    work_sec += step_work
            else:
                cur_camp_group = [u]
                if prev_idx != -1:
                    walk_t = travel_mat[prev_idx][u]
                    if (
                        has_gy
                        and active_stay_alive == 0
                        and (sim_level <= DEATH_SKIP_MAX_LEVEL or idx > last_combat_pos)
                        and ds_gy[prev_idx] != -1
                        and ds_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < walk_t
                    ):
                        step_travel = ds_time[prev_idx][u]
                    else:
                        step_travel = walk_t
                    travel_sec += step_travel
                step_work = nd.work_time
                work_sec += step_work
            if has_timed:
                sim_clock += step_travel * TIMED_TRAVEL_CLOCK_MULT + step_work * TIMED_CAMP_CLOCK_MULT

        prev_idx = u

        kind = nd.kind
        if has_timed:
            slot = timed_slot[u]
            if slot >= 0:
                if kind == "accept" or kind == "item_accept":
                    timed_start[slot] = sim_clock  # type: ignore[index]
                elif kind == "turnin":
                    t0 = timed_start[slot]  # type: ignore[index]
                    if t0 >= 0.0:
                        elapsed = sim_clock - t0
                        budget = time_limit[u]
                        if elapsed > budget:
                            penalty += TIMED_OVERFLOW_BASE_PENALTY_SEC + (elapsed - budget) * TIMED_OVERFLOW_PER_SEC
        if has_sa:
            active_stay_alive += sa_delta[u]

        if kind == "accept" or kind == "item_accept":
            if nd.req_level > sim_level + 1:
                penalty += (nd.req_level - sim_level - 1) * REQ_LEVEL_PENALTY_SEC
            if nd.quest_level > sim_level + 3:
                penalty += (nd.quest_level - sim_level - 3) * (CAMP_DIFFICULTY_PENALTY_SEC * 0.5)
        elif kind == "camp":
            if nd.quest_level > sim_level + 2:
                penalty += (nd.quest_level - sim_level - 2) * CAMP_DIFFICULTY_PENALTY_SEC

        active_quests += nd.log_delta
        if active_quests > QUEST_LOG_CAP:
            penalty += (active_quests - QUEST_LOG_CAP) * QUEST_LOG_PENALTY_SEC

        gained_xp = node_xp_gain(
            sim_level,
            turnin_xp=nd.xp,
            camp_kills=nd.camp_kills,
            camp_mob_level=nd.camp_mob_level,
            shares_merged_npcs=shares_merged_npcs,
        )
        if gained_xp > 0:
            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained_xp)

    return travel_sec + work_sec + hub_visits * HUB_VISIT_OVERHEAD_SEC + penalty


def partition_logical_stops(graph: QuestGraph, tour: list[int]) -> list[tuple[int, int]]:
    """Partition tour into contiguous logical stop ranges (start_idx, end_idx inclusive).

    A logical stop is either:
      - a maximal consecutive run of events in the same hub_id, or
      - a maximal consecutive run of overlapping camp/item_accept events.
    """
    n = len(tour)
    if n == 0:
        return []
    nodes = graph.nodes
    overlaps = graph.camp_overlap
    stops: list[tuple[int, int]] = []

    i = 0
    while i < n:
        nd = nodes[tour[i]]
        if nd.hub_id is not None:
            hub = nd.hub_id
            j = i + 1
            while j < n and nodes[tour[j]].hub_id == hub:
                j += 1
            stops.append((i, j - 1))
            i = j
        else:
            group = [tour[i]]
            j = i + 1
            while j < n and nodes[tour[j]].hub_id is None:
                cand = tour[j]
                if all(cand in overlaps[m] for m in group):
                    group.append(cand)
                    j += 1
                else:
                    break
            stops.append((i, j - 1))
            i = j
    return stops


def _block_feasible_bounds(
    graph: QuestGraph,
    pos: list[int],
    block: list[int],
    n: int,
) -> tuple[int, int]:
    """Compute (min_insert_idx, max_insert_idx) in the reduced list (with block removed).

    Inserting `block` at any index `ins` in [min_insert_idx, max_insert_idx] of `rest`
    (where `rest` has length n - len(block)) is guaranteed precedence-feasible.
    """
    block_set = set(block)
    block_len = len(block)

    # First compute bounds in original index coordinates:
    # All external predecessors must lie strictly before the block (max_pred_pos).
    # All external successors must lie strictly after the block (min_succ_pos).
    max_pred = -1
    min_succ = n

    preds = graph.preds
    succs = graph.succs
    or_preds = graph.or_preds
    or_succs = graph.or_succs

    for u in block:
        for p in preds[u]:
            if p not in block_set:
                pp = pos[p]
                if pp > max_pred:
                    max_pred = pp
        for s in succs[u]:
            if s not in block_set:
                ps = pos[s]
                if ps < min_succ:
                    min_succ = ps

        # Handle OR-predecessors of u
        for grp in or_preds[u]:
            # If any member of grp is already inside block before u, that satisfies it;
            # otherwise we need at least one external member of grp before block.
            u_in_block = block.index(u)
            internal_ok = any(p in block_set and block.index(p) < u_in_block for p in grp)
            if not internal_ok:
                ext_positions = [pos[p] for p in grp if p not in block_set]
                if ext_positions:
                    earliest = min(ext_positions)
                    if earliest > max_pred:
                        max_pred = earliest

        # Handle OR-successors where u is in grp
        for dep, grp in or_succs[u]:
            if dep in block_set:
                continue
            # If another member of grp outside block is already before dep, u is free to move past dep
            other_ok = any(p not in block_set and pos[p] < pos[dep] for p in grp)
            if not other_ok:
                ps = pos[dep]
                if ps < min_succ:
                    min_succ = ps

    # Convert original-index bounds (max_pred, min_succ) into insertion indices in `rest`.
    # Block currently occupies [b_start, b_end] where b_end = b_start + block_len - 1.
    b_start = pos[block[0]]
    b_end = b_start + block_len - 1

    # Element at original index k maps to reduced index:
    #   k              if k < b_start
    #   k - block_len  if k > b_end
    if max_pred < 0:
        min_ins = 0
    elif max_pred < b_start:
        min_ins = max_pred + 1
    else:
        min_ins = max_pred - block_len + 1

    if min_succ >= n:
        max_ins = n - block_len
    elif min_succ < b_start:
        max_ins = min_succ
    else:
        max_ins = min_succ - block_len

    return min_ins, max_ins


def _can_reverse_segment(graph: QuestGraph, tour: list[int], pos: list[int], i: int, j: int) -> bool:
    """True iff reversing tour[i..j] preserves all AND and OR precedence constraints."""
    seg_set = set(tour[i : j + 1])
    preds = graph.preds
    or_preds = graph.or_preds
    for k in range(i, j + 1):
        u = tour[k]
        # Any hard predecessor inside seg_set would be inverted by reversal
        if preds[u] & seg_set:
            return False
        # Any OR-predecessor group that has NO member strictly before i would be broken if reversed
        for grp in or_preds[u]:
            if not any(pos[p] < i for p in grp):
                return False
    return True


def construct_initial_tour(
    graph: QuestGraph,
    start_level: int,
    start_hub_id: int | None = None,
) -> list[int]:
    """Build a deterministic precedence-feasible initial tour via nearest-neighbor heuristic."""
    n = len(graph.nodes)
    if n == 0:
        return []
    nodes = graph.nodes
    preds = graph.preds
    succs = graph.succs
    or_preds = graph.or_preds
    travel_mat = graph.travel_time
    overlaps = graph.camp_overlap

    in_deg = [len(preds[i]) for i in range(n)]
    done = [False] * n

    def is_ready(u: int) -> bool:
        if done[u] or in_deg[u] > 0:
            return False
        for grp in or_preds[u]:
            if not any(done[p] for p in grp):
                return False
        return True

    tour: list[int] = []
    camp_counts: dict[int, int] = {}
    for nd in nodes:
        if nd.kind == "camp":
            camp_counts[nd.quest_id] = camp_counts.get(nd.quest_id, 0) + 1
    sim_level = start_level
    sim_xp = 0
    prev_idx = -1
    cur_hub: int | None = None
    cur_camp_group: list[int] = []
    has_timed = graph.has_timed_quests
    has_sa = graph.has_stay_alive
    timed_slot = graph.node_timed_slot
    sa_delta = graph.node_stay_alive_delta
    active_timed_slots: set[int] = set()
    active_stay_alive = 0

    for step in range(n):
        avail = [u for u in range(n) if is_ready(u)]
        if not avail:
            # Should never happen on a DAG
            remaining = [u for u in range(n) if not done[u]]
            avail = remaining[:1]

        if step == 0 and start_hub_id is not None:
            hub_avail = [u for u in avail if nodes[u].hub_id == start_hub_id]
            if hub_avail:
                avail = hub_avail

        best_u = avail[0]
        best_score = float("inf")
        for u in avail:
            nd = nodes[u]
            if prev_idx == -1:
                # Prefer starting at low-level quests
                score = nd.quest_level * 15.0 + nd.req_level * 10.0 + u * 1e-4
            else:
                if nd.hub_id is not None and nd.hub_id == cur_hub:
                    t_cost = -50.0  # Strongly sweep current hub
                elif nd.hub_id is None and cur_camp_group and all(u in overlaps[m] for m in cur_camp_group):
                    t_cost = -30.0  # Strongly merge overlapping camp
                else:
                    t_cost = travel_mat[prev_idx][u]
                    if (
                        graph.graveyards
                        and active_stay_alive == 0
                        and sim_level <= DEATH_SKIP_MAX_LEVEL
                        and graph.death_skip_gy[prev_idx] != -1
                        and graph.death_skip_time[prev_idx][u] + DEATH_SKIP_MIN_SAVINGS_SEC < t_cost
                    ):
                        t_cost = graph.death_skip_time[prev_idx][u]
                    if nd.hub_id is not None:
                        t_cost += HUB_VISIT_OVERHEAD_SEC

                lvl_pen = 0.0
                if nd.kind in ("accept", "item_accept"):
                    if nd.req_level > sim_level + 1:
                        lvl_pen += (nd.req_level - sim_level - 1) * REQ_LEVEL_PENALTY_SEC
                    if nd.quest_level > sim_level + 3:
                        lvl_pen += (nd.quest_level - sim_level - 3) * (CAMP_DIFFICULTY_PENALTY_SEC * 0.5)
                    # Lookahead: account for upcoming camp difficulty so greedy construction
                    # prefers switching zones over accepting orange/red multi-camp quests.
                    cc = camp_counts.get(nd.quest_id, 0)
                    if cc > 0 and nd.quest_level > sim_level + 2:
                        lvl_pen += cc * (nd.quest_level - sim_level - 2) * CAMP_DIFFICULTY_PENALTY_SEC
                elif nd.kind == "camp":
                    if nd.quest_level > sim_level + 2:
                        lvl_pen += (nd.quest_level - sim_level - 2) * CAMP_DIFFICULTY_PENALTY_SEC

                # Timed-quest awareness: prioritize finishing active timed quests and accept timed quests last at a hub
                timed_bias = 0.0
                if has_timed:
                    u_slot = timed_slot[u]
                    if active_timed_slots:
                        if u_slot in active_timed_slots and nd.kind in (
                            "camp", "talk", "vendor", "turnin", "helper_item", "helper_turnin"
                        ):
                            timed_bias -= 180.0
                        elif nd.hub_id != cur_hub:
                            timed_bias += 120.0
                    if u_slot >= 0 and nd.kind in ("accept", "item_accept"):
                        # Defer accepting timed quests until other same-hub tasks are done
                        timed_bias += 20.0

                # Slight preference for turnins over accepts when tied
                kind_bias = -2.0 if nd.kind == "turnin" else (0.0 if nd.kind in ("talk", "vendor", "helper_turnin") else 1.0)
                score = t_cost + lvl_pen + timed_bias + kind_bias + u * 1e-6

            if score < best_score:
                best_score = score
                best_u = u

        tour.append(best_u)
        done[best_u] = True
        for s in succs[best_u]:
            in_deg[s] -= 1

        nd = nodes[best_u]
        if has_timed:
            b_slot = timed_slot[best_u]
            if b_slot >= 0:
                if nd.kind in ("accept", "item_accept"):
                    active_timed_slots.add(b_slot)
                elif nd.kind == "turnin":
                    active_timed_slots.discard(b_slot)
        if has_sa:
            active_stay_alive += sa_delta[best_u]
        shares_merged_npcs = False
        if nd.hub_id is not None:
            cur_hub = nd.hub_id
            cur_camp_group = []
        else:
            cur_hub = None
            if cur_camp_group and all(best_u in overlaps[m] for m in cur_camp_group):
                if nd.camp_npcs:
                    for m in cur_camp_group:
                        if nd.camp_npcs & nodes[m].camp_npcs:
                            shares_merged_npcs = True
                            break
                cur_camp_group.append(best_u)
            else:
                cur_camp_group = [best_u]
        prev_idx = best_u

        gained_xp = node_xp_gain(
            sim_level,
            turnin_xp=nd.xp,
            camp_kills=nd.camp_kills,
            camp_mob_level=nd.camp_mob_level,
            shares_merged_npcs=shares_merged_npcs,
        )
        if gained_xp > 0:
            sim_level, sim_xp = apply_xp_gain(sim_level, sim_xp, gained_xp)

    return tour


def local_search(
    graph: QuestGraph,
    tour: list[int],
    start_level: int,
    max_rounds: int = 30,
    start_map_id: int | None = None,
) -> tuple[list[int], float]:
    """Deterministic multi-neighborhood local search (Or-opt stops, 1-opt, 2-opt)."""
    n = len(tour)
    best_tour = list(tour)
    best_cost = _fast_cost(graph, best_tour, start_level, start_map_id)
    if n <= 2:
        return best_tour, best_cost

    eps = 1e-6

    for _ in range(max_rounds):
        improved = False

        # --- Neighborhood 1: Logical-stop block relocate (Or-opt on hubs & merged camps) ---
        stops = partition_logical_stops(graph, best_tour)
        pos = [0] * n
        for idx, u in enumerate(best_tour):
            pos[u] = idx

        # Try moving single logical stops (and pairs of adjacent stops) to stop boundaries
        stop_improved = False
        for block_span in (1, 2):
            if len(stops) <= block_span:
                continue
            for si in range(len(stops) - block_span + 1):
                b_start = stops[si][0]
                b_end = stops[si + block_span - 1][1]
                block = best_tour[b_start : b_end + 1]
                b_len = len(block)
                min_ins, max_ins = _block_feasible_bounds(graph, pos, block, n)
                if min_ins >= max_ins:
                    continue

                rest = best_tour[:b_start] + best_tour[b_end + 1 :]
                # Candidate insertion points: boundaries of remaining logical stops within [min_ins, max_ins]
                cand_ins: set[int] = {min_ins, max_ins}
                for sj, (st_a, st_b) in enumerate(stops):
                    if si <= sj < si + block_span:
                        continue
                    # Map st_a and st_b+1 into `rest` coordinates
                    ra = st_a if st_a < b_start else st_a - b_len
                    rb = (st_b + 1) if st_b < b_start else (st_b + 1) - b_len
                    if min_ins <= ra <= max_ins:
                        cand_ins.add(ra)
                    if min_ins <= rb <= max_ins:
                        cand_ins.add(rb)
                cand_ins.discard(b_start)

                best_ins = -1
                best_ins_cost = best_cost - eps
                for ins in sorted(cand_ins):
                    cand = rest[:ins] + block + rest[ins:]
                    c = _fast_cost(graph, cand, start_level, start_map_id)
                    if c < best_ins_cost:
                        best_ins_cost = c
                        best_ins = ins

                if best_ins != -1:
                    best_tour = rest[:best_ins] + block + rest[best_ins:]
                    best_cost = best_ins_cost
                    improved = True
                    stop_improved = True
                    break
            if stop_improved:
                break

        if stop_improved:
            continue

        # --- Neighborhood 2: Precedence-feasible 2-opt (stop-level & node-level reversals) ---
        pos = [0] * n
        for idx, u in enumerate(best_tour):
            pos[u] = idx
        stops = partition_logical_stops(graph, best_tour)

        two_opt_improved = False
        # Stop-level 2-opt: reverse a sequence of whole logical stops (preserving internal stop order!)
        num_stops = len(stops)
        for sa in range(num_stops - 1):
            for sb in range(sa + 1, num_stops):
                i = stops[sa][0]
                j = stops[sb][1]
                # Check that reversing the order of stops [sa..sb] doesn't invert any cross-stop precedence edge
                stop_slices = [best_tour[stops[k][0] : stops[k][1] + 1] for k in range(sa, sb + 1)]
                # Only need to check if any node in stop_slices[y] has a predecessor in stop_slices[x] for x < y
                if _can_reverse_stop_slices(graph, stop_slices, pos, i):
                    rev_mid: list[int] = []
                    for sl in reversed(stop_slices):
                        rev_mid.extend(sl)
                    cand = best_tour[:i] + rev_mid + best_tour[j + 1 :]
                    c = _fast_cost(graph, cand, start_level, start_map_id)
                    if c < best_cost - eps:
                        best_tour = cand
                        best_cost = c
                        improved = True
                        two_opt_improved = True
                        break
            if two_opt_improved:
                break

        if two_opt_improved:
            continue

        # --- Neighborhood 3: Single-node Relocate (1-opt: hub coalescing & camp merging) ---
        pos = [0] * n
        for idx, u in enumerate(best_tour):
            pos[u] = idx
        stops = partition_logical_stops(graph, best_tour)
        nodes = graph.nodes
        overlaps = graph.camp_overlap

        node_improved = False
        for u_idx in range(n):
            u = best_tour[u_idx]
            min_ins, max_ins = _block_feasible_bounds(graph, pos, [u], n)
            if min_ins >= max_ins:
                continue

            rest = best_tour[:u_idx] + best_tour[u_idx + 1 :]
            nd = nodes[u]

            # Smart candidate insertion points:
            # - If hub node: every stop boundary + inside every other visit of the same hub
            #   (for timed hub nodes, also every stop boundary so timed accepts/turnins can
            #    break out of a hub stop to tighten their timer window)
            # - If camp node: next to every overlapping camp + every stop boundary
            cand_ins = {min_ins, max_ins}
            if nd.hub_id is not None:
                is_timed_u = graph.has_timed_quests and graph.node_timed_slot[u] >= 0
                for st_a, st_b in stops:
                    if is_timed_u or nodes[best_tour[st_a]].hub_id == nd.hub_id:
                        ra = st_a if st_a < u_idx else st_a - 1
                        rb = (st_b + 1) if st_b < u_idx else st_b
                        if min_ins <= ra <= max_ins:
                            cand_ins.add(ra)
                        if min_ins <= rb <= max_ins:
                            cand_ins.add(rb)
            else:
                for ov in overlaps[u]:
                    ov_p = pos[ov]
                    ra = ov_p if ov_p < u_idx else ov_p - 1
                    rb = ra + 1
                    if min_ins <= ra <= max_ins:
                        cand_ins.add(ra)
                    if min_ins <= rb <= max_ins:
                        cand_ins.add(rb)
                for st_a, st_b in stops:
                    ra = st_a if st_a < u_idx else st_a - 1
                    if min_ins <= ra <= max_ins:
                        cand_ins.add(ra)

            cand_ins.discard(u_idx)

            best_ins = -1
            best_ins_cost = best_cost - eps
            for ins in sorted(cand_ins):
                cand = rest[:ins] + [u] + rest[ins:]
                c = _fast_cost(graph, cand, start_level, start_map_id)
                if c < best_ins_cost:
                    best_ins_cost = c
                    best_ins = ins

            if best_ins != -1:
                best_tour = rest[:best_ins] + [u] + rest[best_ins:]
                best_cost = best_ins_cost
                improved = True
                node_improved = True
                break

        if node_improved:
            continue

        # --- Neighborhood 4: Coupled Camp-Coalesce (merge non-adjacent overlapping camps with chain cascade) ---
        camp_stop_idxs = [si for si, (a, b) in enumerate(stops) if nodes[best_tour[a]].hub_id is None]
        if len(camp_stop_idxs) >= 2:
            best_cand: list[int] | None = None
            best_cand_cost = best_cost - eps

            for ia in range(len(camp_stop_idxs)):
                sa_a, sa_b = stops[camp_stop_idxs[ia]]
                sa_nodes = best_tour[sa_a : sa_b + 1]
                for ib in range(ia + 1, len(camp_stop_idxs)):
                    sb_a, sb_b = stops[camp_stop_idxs[ib]]
                    sb_nodes = best_tour[sb_a : sb_b + 1]
                    if not any(v in overlaps[u] for u in sa_nodes for v in sb_nodes):
                        continue

                    cand1 = _build_defer_coalesce(graph, best_tour, pos, sa_nodes, sb_nodes, sb_b)
                    if cand1 is not None:
                        c1 = _fast_cost(graph, cand1, start_level, start_map_id)
                        if c1 < best_cand_cost:
                            best_cand_cost = c1
                            best_cand = cand1

                    cand2 = _build_pull_coalesce(graph, best_tour, pos, sa_nodes, sb_nodes, sa_a)
                    if cand2 is not None:
                        c2 = _fast_cost(graph, cand2, start_level, start_map_id)
                        if c2 < best_cand_cost:
                            best_cand_cost = c2
                            best_cand = cand2

            if best_cand is not None:
                best_tour = best_cand
                best_cost = best_cand_cost
                improved = True

        if not improved:
            break

    return best_tour, best_cost


COALESCE_MAX_CASCADE = 10


def _collect_downstream_cascade(
    graph: QuestGraph,
    pos: list[int],
    seed_nodes: list[int],
    limit_pos: int,
) -> set[int]:
    """Collect all nodes at pos <= limit_pos that must stay after seed_nodes (AND + OR succs)."""
    cascade: set[int] = set(seed_nodes)
    queue = list(seed_nodes)
    succs = graph.succs
    or_succs = graph.or_succs
    while queue:
        u = queue.pop()
        for s in succs[u]:
            if s not in cascade and pos[s] <= limit_pos:
                cascade.add(s)
                queue.append(s)
        for dep, grp in or_succs[u]:
            if dep not in cascade and pos[dep] <= limit_pos:
                if not any(p not in cascade and pos[p] < pos[dep] for p in grp):
                    cascade.add(dep)
                    queue.append(dep)
    return cascade - set(seed_nodes)


def _collect_upstream_cascade(
    graph: QuestGraph,
    pos: list[int],
    seed_nodes: list[int],
    limit_pos: int,
) -> set[int]:
    """Collect all nodes at pos >= limit_pos that must stay before seed_nodes (AND + OR preds)."""
    cascade: set[int] = set(seed_nodes)
    queue = list(seed_nodes)
    preds = graph.preds
    or_preds = graph.or_preds
    while queue:
        u = queue.pop()
        for p in preds[u]:
            if p not in cascade and pos[p] >= limit_pos:
                cascade.add(p)
                queue.append(p)
        for grp in or_preds[u]:
            if not any(p in cascade or pos[p] < limit_pos for p in grp):
                earliest = min(grp, key=lambda p: pos[p])
                cascade.add(earliest)
                queue.append(earliest)
    return cascade - set(seed_nodes)


def _build_defer_coalesce(
    graph: QuestGraph,
    tour: list[int],
    pos: list[int],
    sa_nodes: list[int],
    sb_nodes: list[int],
    sb_end: int,
) -> list[int] | None:
    """Defer compatible camp subset U <= sa_nodes to merge into sb_nodes, cascading blocked descendants."""
    overlaps = graph.camp_overlap
    sb_set = set(sb_nodes)
    u_nodes = [
        u for u in sa_nodes
        if all(v in overlaps[u] for v in sb_nodes) and not (graph.descendants[u] & sb_set)
    ]
    if not u_nodes:
        return None
    u_set = set(u_nodes)
    desc_set = _collect_downstream_cascade(graph, pos, u_nodes, sb_end)
    if (desc_set & sb_set) or len(desc_set) > COALESCE_MAX_CASCADE:
        return None

    moved = u_set | desc_set
    rest = [x for x in tour if x not in moved]
    anchor_idx = rest.index(sb_nodes[-1]) + 1
    work = rest[:anchor_idx] + u_nodes + rest[anchor_idx:]
    min_after_camp = anchor_idx + len(u_nodes)

    desc_ordered = [x for x in tour if x in desc_set]
    nodes = graph.nodes
    preds = graph.preds
    succs = graph.succs
    or_preds = graph.or_preds
    or_succs = graph.or_succs
    for d in desc_ordered:
        wpos = {node_id: idx for idx, node_id in enumerate(work)}
        lo = min_after_camp
        for p in preds[d]:
            if p in wpos and wpos[p] + 1 > lo:
                lo = wpos[p] + 1
        for grp in or_preds[d]:
            present = [wpos[p] for p in grp if p in wpos]
            if present:
                earliest_p = min(present)
                if earliest_p + 1 > lo:
                    lo = earliest_p + 1
        hi = len(work)
        for s in succs[d]:
            if s in wpos and wpos[s] < hi:
                hi = wpos[s]
        for dep, grp in or_succs[d]:
            if dep in wpos:
                other_ok = any(p != d and p in wpos and wpos[p] < wpos[dep] for p in grp)
                if not other_ok and wpos[dep] < hi:
                    hi = wpos[dep]
        if lo > hi:
            return None

        ins = lo
        dhub = nodes[d].hub_id
        if dhub is not None:
            for k in range(lo, hi):
                if nodes[work[k]].hub_id == dhub:
                    ins = k
                    break
            else:
                if lo > 0 and nodes[work[lo - 1]].hub_id == dhub:
                    ins = lo
        work.insert(ins, d)

    return work if is_tour_feasible(graph, work) else None


def _build_pull_coalesce(
    graph: QuestGraph,
    tour: list[int],
    pos: list[int],
    sa_nodes: list[int],
    sb_nodes: list[int],
    sa_start: int,
) -> list[int] | None:
    """Pull compatible camp subset V <= sb_nodes earlier to merge into sa_nodes, cascading blocked ancestors."""
    overlaps = graph.camp_overlap
    sa_set = set(sa_nodes)
    v_nodes = [
        v for v in sb_nodes
        if all(u in overlaps[v] for u in sa_nodes) and not (graph.ancestors[v] & sa_set)
    ]
    if not v_nodes:
        return None
    v_set = set(v_nodes)
    anc_set = _collect_upstream_cascade(graph, pos, v_nodes, sa_start)
    if (anc_set & sa_set) or len(anc_set) > COALESCE_MAX_CASCADE:
        return None

    moved = v_set | anc_set
    work = [x for x in tour if x not in moved]
    anc_ordered = [x for x in tour if x in anc_set]
    nodes = graph.nodes
    preds = graph.preds
    succs = graph.succs
    or_preds = graph.or_preds
    or_succs = graph.or_succs
    for a in anc_ordered:
        wpos = {node_id: idx for idx, node_id in enumerate(work)}
        sa_cur = wpos[sa_nodes[0]]
        lo = 0
        for p in preds[a]:
            if p in wpos and wpos[p] + 1 > lo:
                lo = wpos[p] + 1
        for grp in or_preds[a]:
            present = [wpos[p] for p in grp if p in wpos]
            if present:
                earliest_p = min(present)
                if earliest_p + 1 > lo:
                    lo = earliest_p + 1
        hi = sa_cur
        for s in succs[a]:
            if s in wpos and wpos[s] < hi:
                hi = wpos[s]
        for dep, grp in or_succs[a]:
            if dep in wpos:
                other_ok = any(p != a and p in wpos and wpos[p] < wpos[dep] for p in grp)
                if not other_ok and wpos[dep] < hi:
                    hi = wpos[dep]
        if lo > hi:
            return None

        ins = hi
        ahub = nodes[a].hub_id
        if ahub is not None:
            for k in range(hi - 1, lo - 1, -1):
                if nodes[work[k]].hub_id == ahub:
                    ins = k + 1
                    break
        work.insert(ins, a)

    ins_v = work.index(sa_nodes[-1]) + 1
    work[ins_v:ins_v] = v_nodes
    return work if is_tour_feasible(graph, work) else None


def _can_reverse_stop_slices(
    graph: QuestGraph,
    stop_slices: list[list[int]],
    pos: list[int],
    seg_start: int,
) -> bool:
    """True iff reversing the order of stop_slices preserves all cross-stop precedence."""
    preds = graph.preds
    or_preds = graph.or_preds
    seen_earlier: set[int] = set()
    for sl in stop_slices:
        for u in sl:
            if preds[u] & seen_earlier:
                return False
            for grp in or_preds[u]:
                if not any(pos[p] < seg_start for p in grp) and any(p in seen_earlier for p in grp):
                    return False
        seen_earlier.update(sl)
    return True


def _perturb_tour(
    graph: QuestGraph,
    tour: list[int],
    rng: random.Random,
    num_moves: int = 3,
) -> list[int]:
    """Apply `num_moves` random precedence-feasible logical-stop relocations."""
    n = len(tour)
    cur = list(tour)
    for _ in range(num_moves):
        stops = partition_logical_stops(graph, cur)
        if len(stops) <= 2:
            break
        pos = [0] * n
        for idx, u in enumerate(cur):
            pos[u] = idx
        si = rng.randrange(len(stops))
        b_start, b_end = stops[si]
        block = cur[b_start : b_end + 1]
        min_ins, max_ins = _block_feasible_bounds(graph, pos, block, n)
        if min_ins >= max_ins:
            continue
        rest = cur[:b_start] + cur[b_end + 1 :]
        ins = rng.randint(min_ins, max_ins)
        if ins != b_start:
            cur = rest[:ins] + block + rest[ins:]
    return cur


def solve_zone_sop(
    graph: QuestGraph,
    start_level: int,
    *,
    ils_iterations: int = 12,
    seed: int = 42,
    start_map_id: int | None = None,
) -> tuple[list[int], TourMetrics]:
    """Solve the zone Sequential Ordering Problem deterministically.

    1. Multi-start construction from each distinct low-level starting hub.
    2. Local search on each start.
    3. Deterministic Iterated Local Search (ILS) around the best tour.
    """
    n = len(graph.nodes)
    if n == 0:
        return [], evaluate_tour(graph, [], start_level)

    # Identify candidate starting hubs: hubs with at least one precedence-free accept node
    root_hub_min_lvl: dict[int, int] = {}
    for u, nd in enumerate(graph.nodes):
        if start_map_id is not None and nd.map_id != start_map_id:
            continue
        if nd.hub_id is not None and not graph.preds[u] and not graph.or_preds[u]:
            prev = root_hub_min_lvl.get(nd.hub_id)
            if prev is None or nd.quest_level < prev:
                root_hub_min_lvl[nd.hub_id] = nd.quest_level

    candidate_hubs: list[int | None] = [None]
    if root_hub_min_lvl:
        min_qlvl = min(root_hub_min_lvl.values())
        # Try up to 6 lowest-level starting hubs (deterministically sorted)
        low_hubs = sorted(
            (lvl, hid) for hid, lvl in root_hub_min_lvl.items() if lvl <= min_qlvl + 4
        )[:6]
        candidate_hubs = [hid for _, hid in low_hubs]

    init_rounds = max(30, n // 2)
    ils_rounds = max(15, n // 6)

    best_tour: list[int] = []
    best_cost = float("inf")

    for hub_id in candidate_hubs:
        init = construct_initial_tour(graph, start_level, start_hub_id=hub_id)
        t, c = local_search(graph, init, start_level, max_rounds=init_rounds, start_map_id=start_map_id)
        if c < best_cost:
            best_tour = t
            best_cost = c

    # Deterministic Iterated Local Search
    rng = random.Random(seed)
    for _ in range(ils_iterations):
        perturbed = _perturb_tour(graph, best_tour, rng, num_moves=3)
        cand_tour, cand_cost = local_search(
            graph, perturbed, start_level, max_rounds=ils_rounds, start_map_id=start_map_id
        )
        if cand_cost < best_cost - 1e-6:
            best_tour = cand_tour
            best_cost = cand_cost

    assert is_tour_feasible(graph, best_tour), "SOP solver produced an infeasible tour!"
    metrics = evaluate_tour(graph, best_tour, start_level, start_map_id=start_map_id)
    return best_tour, metrics
