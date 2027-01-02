#!/usr/bin/env python3
"""Quest Event Graph IR for deterministic SOP (Sequential Ordering Problem) routing.

Converts loaded Zone QuestInfo objects into a precedence-constrained event DAG:
  - Nodes: accept, item_accept, camp (objective), vendor, turnin
  - Hard precedence edges: intra-quest lifecycle + inter-quest prereq_group / prereq_single
  - Metric: real-yard travel time matrix (respecting 3:2 map aspect ratio) with 0 cost inside hubs
  - Spatial overlap adjacency: identifies mob camps that can be merged for discounted combat time
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

from hubs import HubOverride, get_hub_overrides, hub_matches_point
from xp_sim import estimate_camp_kills, estimate_item_accept_kills, estimate_mob_level

EventKind = Literal[
    "accept", "item_accept", "camp", "talk", "vendor", "turnin", "helper_item", "helper_turnin"
]

# Max normalized distance multiplier for shared-NPC/object camp overlap.
# Allows modest centroid offset between quests sharing a mob camp (e.g. 0.055 * 2 = 0.11)
# while rejecting cross-zone / outlier-boss drop-table overlaps (e.g. Vagash 1,000+ yds away).
SHARED_ENTITY_OVERLAP_MULT = 2.0

# Classic WoW base run speed is 7.0 yds/sec.
RUN_SPEED_YDS_PER_SEC = 7.0

# Default zone world dimensions (yards) matching Engine.lua's 3:2 fallback aspect ratio
# scaled to a typical Classic zone (~2400 x 1600 yds, e.g. Elwynn/Westfall).
DEFAULT_MAP_WORLD_SIZE: tuple[float, float] = (2400.0, 1600.0)

# Approximate world sizes (width_yds, height_yds) for known Classic/Forever zones.
# Used so X/Y travel distances reflect true yards rather than distorted normalized coords.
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

# Human-readable zone names for multi-zone guide splitting & travel steps.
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

# Primary flight-master / boat transit hub coordinates per map_id (Alliance/shared defaults).
# Used to compute walk-to-hub + transit + walk-from-hub travel costs across zones.
ZONE_TRANSIT_HUBS: dict[int, tuple[float, float]] = {
    1411: (0.4590, 0.1300),  # Durotar: Orgrimmar Gates
    1412: (0.4050, 0.3150),  # Mulgore: Thunder Bluff Lift
    1413: (0.5150, 0.3030),  # The Barrens: The Crossroads FP
    1420: (0.6180, 0.6800),  # Tirisfal Glades: Undercity Entrance
    1426: (0.5330, 0.3520),  # Dun Morogh: Ironforge Gates
    1429: (0.4210, 0.6590),  # Elwynn Forest: Goldshire
    1431: (0.7749, 0.4429),  # Duskwood: Felicia Maline (Darkshire)
    1432: (0.3394, 0.5095),  # Loch Modan: Thorgrum Borrelson (Thelsamar)
    1433: (0.2550, 0.5941),  # Redridge: Ariena Stormfeather (Lakeshire)
    1436: (0.5655, 0.5264),  # Westfall: Thor (Sentinel Hill)
    1437: (0.0950, 0.5970),  # Wetlands: Menethil Harbor
    1438: (0.5560, 0.5980),  # Teldrassil: Dolanaar / Rut'theran
    1439: (0.3634, 0.4558),  # Darkshore: Caylais Moonfeather / Auberdine Docks
    1440: (0.3440, 0.4800),  # Ashenvale: Astranaar FP
    1453: (0.6630, 0.6210),  # Stormwind City: Dungar Longdrink (Trade District FP)
    1454: (0.4510, 0.6390),  # Orgrimmar: Doras
    1455: (0.5550, 0.4780),  # Ironforge: Gryth Thurden
    1456: (0.4700, 0.4980),  # Thunder Bluff: Tal
    1457: (0.3040, 0.4140),  # Darnassus: Portal to Rut'theran
    1458: (0.6330, 0.4860),  # Undercity: Michael Garrett
}

# Directional border/gate/tram exit waypoints for directly connected zones:
# (from_map_id, to_map_id) -> (x, y, player_note).
ZONE_EXIT_WAYPOINTS: dict[tuple[int, int], tuple[float, float, str]] = {
    (1426, 1432): (0.8628, 0.5130, "Head east through South Gate Pass into Loch Modan for the next part."),
    (1432, 1426): (0.1850, 0.6500, "Head west through South Gate Pass into Dun Morogh for the next part."),
    (1426, 1455): (0.5330, 0.3520, "Head north through the Ironforge Gates into Ironforge for the next part."),
    (1455, 1426): (0.1800, 0.8600, "Exit through the Ironforge Gates into Dun Morogh for the next part."),
    (1429, 1453): (0.3200, 0.4950, "Head through the Stormwind Gates into Stormwind City for the next part."),
    (1453, 1429): (0.6500, 0.8400, "Exit through the Stormwind Gates into Elwynn Forest for the next part."),
    (1429, 1436): (0.2150, 0.7850, "Cross the bridge west into Westfall for the next part."),
    (1436, 1429): (0.6100, 0.1950, "Cross the bridge east into Elwynn Forest for the next part."),
    (1429, 1431): (0.4250, 0.9000, "Cross the bridge south into Duskwood for the next part."),
    (1431, 1429): (0.7650, 0.1450, "Cross the bridge north into Elwynn Forest for the next part."),
    (1431, 1433): (0.9150, 0.4150, "Follow the east road into Redridge Mountains for the next part."),
    (1433, 1431): (0.0550, 0.7200, "Follow the west road into Duskwood for the next part."),
    (1453, 1455): (0.6450, 0.0850, "Take the Deeprun Tram from the Dwarven District to Ironforge for the next part."),
    (1455, 1453): (0.7600, 0.5150, "Take the Deeprun Tram from Tinker Town to Stormwind City for the next part."),
    (1420, 1458): (0.6180, 0.6800, "Enter the Ruins of Lordaeron into Undercity for the next part."),
    (1458, 1420): (0.6600, 0.0950, "Exit Undercity into Tirisfal Glades for the next part."),
    (1411, 1454): (0.4590, 0.1300, "Head north through the gates into Orgrimmar for the next part."),
    (1454, 1411): (0.4500, 0.9200, "Exit south through the gates into Durotar for the next part."),
    (1439, 1440): (0.4350, 0.9400, "Follow the road south into Ashenvale for the next part."),
    (1440, 1439): (0.2900, 0.1350, "Follow the road north into Darkshore for the next part."),
}


def get_zone_exit_waypoint(from_map: int, to_map: int) -> tuple[float, float, str]:
    """Return (x, y, note) in from_map guiding the player toward to_map."""
    if (from_map, to_map) in ZONE_EXIT_WAYPOINTS:
        return ZONE_EXIT_WAYPOINTS[(from_map, to_map)]
    tx, ty = ZONE_TRANSIT_HUBS.get(from_map, (0.5, 0.5))
    from_name = ZONE_NAMES.get(from_map, f"Zone {from_map}")
    to_name = ZONE_NAMES.get(to_map, f"Zone {to_map}")
    return (
        tx,
        ty,
        f"Head to the {from_name} transit hub and travel to {to_name} for the next part.",
    )


# Symmetric inter-zone transit times in seconds (flight path / tram / boat).
DEFAULT_ZONE_TRANSIT_SEC = 300.0
ZONE_TRANSIT_SEC: dict[tuple[int, int], float] = {
    (1436, 1439): 360.0,  # Westfall <-> Darkshore (SW + Tram/Menethil + Boat)
    (1436, 1432): 240.0,  # Westfall <-> Loch Modan (SW + Tram + Flight)
    (1436, 1433): 150.0,  # Westfall <-> Redridge (Flight)
    (1436, 1431): 120.0,  # Westfall <-> Duskwood (Flight / road)
    (1436, 1429): 90.0,   # Westfall <-> Elwynn (Border)
    (1439, 1432): 300.0,  # Darkshore <-> Loch Modan (Boat + Flight)
    (1439, 1438): 120.0,  # Darkshore <-> Teldrassil (Boat)
    (1439, 1440): 120.0,  # Darkshore <-> Ashenvale (Border)
    (1432, 1433): 240.0,  # Loch Modan <-> Redridge
    (1431, 1433): 120.0,  # Duskwood <-> Redridge
    (1429, 1431): 90.0,   # Elwynn <-> Duskwood (Border / road)
    (1429, 1453): 45.0,   # Elwynn <-> Stormwind (Gates)
    (1436, 1453): 90.0,   # Westfall <-> Stormwind (Flight)
    (1431, 1453): 110.0,  # Duskwood <-> Stormwind (Flight)
    (1433, 1453): 110.0,  # Redridge <-> Stormwind (Flight)
    (1432, 1453): 180.0,  # Loch Modan <-> Stormwind (Tram + Flight)
    (1453, 1455): 120.0,  # Stormwind <-> Ironforge (Deeprun Tram)
    (1420, 1458): 45.0,   # Tirisfal <-> Undercity (Gates)
}


def zone_transit_time(map_a: int, map_b: int) -> float:
    """Return estimated inter-zone transit time in seconds between map_a and map_b."""
    if map_a == map_b:
        return 0.0
    key = (min(map_a, map_b), max(map_a, map_b))
    return ZONE_TRANSIT_SEC.get(key, DEFAULT_ZONE_TRANSIT_SEC)

# Estimated time (seconds) spent executing each event type (excluding travel).
WORK_TIME_NPC = 2.0
WORK_TIME_CAMP_BASE = 45.0
WORK_TIME_CAMP_PER_EXTRA_OBJ = 20.0
WORK_TIME_ITEM_ACCEPT = 25.0

# Death-skip parameters (Classic/Forever: level 1-10 has zero Resurrection Sickness).
DEATH_SKIP_MAX_LEVEL = 10
DEATH_SKIP_OVERHEAD_SEC = 25.0      # Pull mobs + die + release + Spirit Healer res
DEATH_SKIP_MIN_SAVINGS_SEC = 15.0   # Only take a death-skip if it saves at least 15s vs walking

# Realistic wall-clock multipliers used to evaluate timed-quest deadlines.
# Relative routing weights (45s camp, 2s NPC, straight-line Euclidean yards) deliberately
# compress combat/terrain time; these factors project them onto real Classic play time.
TIMED_QUEST_BUDGET_FACTOR = 0.85    # 15% safety margin for respawns/terrain/variance
TIMED_TRAVEL_CLOCK_MULT = 1.30      # Roads, hills, water, and indoor paths vs Euclidean
TIMED_CAMP_CLOCK_MULT = 3.5         # ~158s realistic wall-clock per base 45s camp
TIMED_NPC_CLOCK_MULT = 4.0          # ~8s realistic interaction per 2s NPC node


@dataclass(frozen=True)
class EventNode:
    idx: int
    kind: EventKind
    quest_id: int
    pos: tuple[float, float]
    hub_id: int | None
    xp: int
    req_level: int
    quest_level: int
    work_time: float
    log_delta: int
    map_id: int = 0
    camp_npcs: frozenset[int] = field(default_factory=frozenset)
    camp_objs: frozenset[int] = field(default_factory=frozenset)
    vendor_item: dict[str, Any] | None = None
    obj_indices: tuple[int, ...] | None = None
    multi_point_object: bool = False
    time_limit_sec: int | None = None
    stay_alive: bool = False
    helper_quest: Any | None = None
    helper_item: dict[str, Any] | None = None
    camp_kills: float = 0.0
    camp_mob_level: int = 0


@dataclass
class QuestGraph:
    map_id: int
    world_size: tuple[float, float]
    quests: dict[int, Any]  # quest_id -> QuestInfo
    nodes: list[EventNode]
    hub_centers: list[tuple[float, float]]
    # Direct hard AND predecessors / successors (node idx -> frozenset of node idxs)
    preds: list[frozenset[int]]
    succs: list[frozenset[int]]
    # OR-precedence groups: for node idx, list of tuples where AT LEAST ONE node in each tuple must precede idx
    or_preds: list[list[tuple[int, ...]]]
    # Reverse map for OR-precedence: node idx -> list of (dependent_node_idx, or_group_tuple)
    or_succs: list[list[tuple[int, tuple[int, ...]]]]
    # Transitive closures of hard AND edges (for fast O(1)/O(k) feasibility pruning)
    ancestors: list[frozenset[int]]
    descendants: list[frozenset[int]]
    # Dense N x N travel time matrix in seconds (0.0 between same-hub nodes)
    travel_time: list[list[float]]
    # Dense N x N real-yard Euclidean distance matrix (for reporting & metrics)
    yard_dist: list[list[float]]
    # For camp / item_accept nodes: set of other camp / item_accept node idxs that overlap spatially/by entity
    camp_overlap: list[frozenset[int]]
    # Quick lookup: (quest_id, kind) -> node idx (for single-instance kinds)
    node_lookup: dict[tuple[int, str], int]
    # Graveyard (Spirit Healer) coordinates on this map, if death-skips are enabled
    graveyards: list[tuple[float, float]] = field(default_factory=list)
    # For each node u: index into `graveyards` if u is a valid combat death-skip origin, else -1
    death_skip_gy: list[int] = field(default_factory=list)
    # Directed N x N death-skip time (seconds, incl. overhead) and post-res walk yards (inf if invalid)
    death_skip_time: list[list[float]] = field(default_factory=list)
    death_skip_yards: list[list[float]] = field(default_factory=list)
    # Parallel to hub_centers: canonical name & HubOverride when matched from hub_overrides.json
    hub_names: list[str | None] = field(default_factory=list)
    hub_overrides: list[HubOverride | None] = field(default_factory=list)
    # Compact timed-quest & STAY_ALIVE lookup arrays (parallel to nodes) for O(1) solver checks
    has_timed_quests: bool = False
    has_stay_alive: bool = False
    num_timed_quests: int = 0
    node_timed_slot: tuple[int, ...] = ()
    node_time_limit: tuple[float, ...] = ()
    node_stay_alive_delta: tuple[int, ...] = ()


def _build_timing_arrays(
    nodes: list[EventNode],
) -> tuple[bool, bool, int, tuple[int, ...], tuple[float, ...], tuple[int, ...]]:
    """Precompute dense per-node timing & stay-alive arrays for zero-dict hot-path evaluation."""
    timed_qids = sorted(
        {nd.quest_id for nd in nodes if nd.time_limit_sec is not None and nd.time_limit_sec > 0}
    )
    slot_by_qid = {qid: idx for idx, qid in enumerate(timed_qids)}
    slots: list[int] = []
    limits: list[float] = []
    sa_deltas: list[int] = []
    has_sa = False

    for nd in nodes:
        slot = slot_by_qid.get(nd.quest_id, -1)
        slots.append(slot)
        if slot >= 0 and nd.time_limit_sec is not None:
            limits.append(float(nd.time_limit_sec) * TIMED_QUEST_BUDGET_FACTOR)
        else:
            limits.append(0.0)

        if nd.stay_alive:
            if nd.kind in ("accept", "item_accept"):
                sa_deltas.append(1)
                has_sa = True
            elif nd.kind == "turnin":
                sa_deltas.append(-1)
                has_sa = True
            else:
                sa_deltas.append(0)
        else:
            sa_deltas.append(0)

    return (
        bool(timed_qids),
        has_sa,
        len(timed_qids),
        tuple(slots),
        tuple(limits),
        tuple(sa_deltas),
    )


def yard_distance(
    a: tuple[float, float],
    b: tuple[float, float],
    world_size: tuple[float, float],
) -> float:
    dx = (a[0] - b[0]) * world_size[0]
    dy = (a[1] - b[1]) * world_size[1]
    return math.hypot(dx, dy)


def _norm_dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def is_pure_talk_camp(objs: list[Any]) -> bool:
    """True when every objective in a camp group is a pure friendly-NPC talk objective."""
    return bool(objs) and all(
        getattr(o, "is_pure_talk", False) and not getattr(o, "target_objects", None)
        for o in objs
    )


def _match_existing_hub(
    pos: tuple[float, float],
    npc_ids: frozenset[int],
    map_id: int,
    hub_centers: list[tuple[float, float]],
    hub_ov_list: list[HubOverride | None],
    hub_ids_on_map: list[int],
    npc_to_hubs_on_map: dict[int, set[int]],
    hub_merge_dist: float,
    hub_overrides: dict[int, tuple[HubOverride, ...]] | None,
) -> int | None:
    """Snap a pure-talk event to an existing hub on `map_id` if it belongs to one, else None.

    Only matches hubs already formed by accept/turnin/vendor events so talk objectives
    never invent fake hubs in the wild or bridge two distinct hubs together.
    """
    # 1. Exact NPC match against a hub NPC on this map (bounded spatially for multi-spawn NPCs)
    npc_hub_cands: set[int] = set()
    for nid in npc_ids:
        npc_hub_cands.update(npc_to_hubs_on_map.get(nid, ()))
    if npc_hub_cands:
        best_npc_hid = min(npc_hub_cands, key=lambda hid: _norm_dist(pos, hub_centers[hid]))
        if _norm_dist(pos, hub_centers[best_npc_hid]) <= max(hub_merge_dist * 2.5, 0.08):
            return best_npc_hid

    # 2. Spatial / HubOverride match against existing hubs on this map
    best_hid: int | None = None
    best_d = float("inf")
    first_nid = min(npc_ids) if npc_ids else None
    for hid in hub_ids_on_map:
        if hub_matches_point(
            map_id,
            hub_centers[hid],
            pos,
            hub_merge_dist,
            hub_override=hub_ov_list[hid],
            pt_npc_id=first_nid,
            overrides=hub_overrides,
        ):
            d = _norm_dist(pos, hub_centers[hid])
            if d < best_d:
                best_d = d
                best_hid = hid
    return best_hid


def is_multi_point_object_camp(objs: list[Any], min_spread: float = 0.015) -> bool:
    """True when a camp group consists of 2+ distinct fixed world-object objectives at separate locations.

    Such quests (e.g. A Refugee's Quandary: Felix's Box / Chest / Bucket of Bolts) require per-objective
    navigation across distinct ground items and should not be merged into a single-area kill camp step
    purely by centroid proximity.
    """
    if len(objs) < 2:
        return False
    if not all(getattr(o, "target_objects", None) and not getattr(o, "target_npcs", None) for o in objs):
        return False
    centroids = [o.centroid for o in objs if getattr(o, "centroid", None)]
    if len(centroids) < 2:
        return False
    for i in range(len(centroids)):
        for j in range(i + 1, len(centroids)):
            if _norm_dist(centroids[i], centroids[j]) > min_spread:
                return True
    return False


def split_quest_objectives(
    q: Any,
    camp_merge_dist: float = 0.055,
) -> list[tuple[tuple[int, ...] | None, list[Any]]]:
    """Partition a quest's outdoor objectives into spatially coherent camp groups.

    Returns a list of (obj_indices, objectives):
      - If all objectives overlap (shared NPCs/objects or centroids within camp_merge_dist),
        returns [(None, list(q.objectives))] (single unsplit camp vertex).
      - If objectives form >= 2 disjoint spatial clusters, returns one entry per cluster
        with obj_indices = tuple of 1-based obj_order values, sorted deterministically.
    """
    objs = [o for o in (q.objectives or []) if o.centroid is not None]
    if not objs:
        return []
    if len(objs) == 1:
        return [(None, objs)]

    def objs_overlap(a: Any, b: Any) -> bool:
        if getattr(a, "map_id", None) != getattr(b, "map_id", None):
            return False
        if a.target_npcs & b.target_npcs:
            return True
        if a.target_objects & b.target_objects:
            return True
        if a.centroid and b.centroid and _norm_dist(a.centroid, b.centroid) <= camp_merge_dist:
            return True
        return False

    visited = [False] * len(objs)
    components: list[list[Any]] = []
    for i in range(len(objs)):
        if visited[i]:
            continue
        comp = [objs[i]]
        visited[i] = True
        stack = [i]
        while stack:
            u = stack.pop()
            for v in range(len(objs)):
                if not visited[v] and objs_overlap(objs[u], objs[v]):
                    visited[v] = True
                    comp.append(objs[v])
                    stack.append(v)
        comp.sort(key=lambda o: o.obj_order)
        components.append(comp)

    components.sort(key=lambda c: c[0].obj_order)
    if len(components) == 1:
        return [(None, components[0])]
    return [(tuple(o.obj_order for o in c), c) for c in components]


def _resolve_exclusions(quests: dict[int, Any]) -> dict[int, Any]:
    """Deterministically drop symmetrically mutually-exclusive quests so the event DAG is conflict-free.

    In QuestieDB, `A.exclusiveTo` has two distinct semantics:
      - Symmetric (`B in A.exclusiveTo` and `A in B.exclusiveTo`): true mutual exclusion
        (e.g., alternate city/branch versions); keep the one with higher chain_xp
        (tie-break: lower quest_level, lower id) and drop its symmetric peers (plus any
        follow-up quests whose prerequisites become unsatisfiable as a result).
      - Asymmetric (`B in A.exclusiveTo`, `A not in B.exclusiveTo`): one-way lockout
        (accepting/completing B locks out A, e.g., breadcrumb 282 -> 287). Both quests
        are completable when A is accepted before B, so keep both here and enforce the
        ordering `Accept(A) -> Accept(B)` in the precedence DAG.
    """
    sym_excl: dict[int, set[int]] = {}
    for qid, q in quests.items():
        peers = {
            ex_id
            for ex_id in getattr(q, "exclusive_to", ())
            if ex_id in quests and ex_id != qid and qid in getattr(quests[ex_id], "exclusive_to", ())
        }
        if peers:
            sym_excl[qid] = peers

    if not sym_excl:
        return quests

    excluded: set[int] = set()
    ordered = sorted(
        quests.values(),
        key=lambda q: (-q.chain_xp, q.quest_level, q.id),
    )
    for q in ordered:
        if q.id in excluded:
            continue
        for ex_id in sym_excl.get(q.id, ()):
            excluded.add(ex_id)

    if not excluded:
        return quests

    # Cascade exclusions to downstream quests whose in-zone prerequisites were dropped.
    changed = True
    while changed:
        changed = False
        for qid, q in quests.items():
            if qid in excluded:
                continue
            pre_group = getattr(q, "prereq_group", ())
            pre_single = getattr(q, "prereq_single", ())
            if any(p in excluded for p in pre_group) or (
                pre_single and all(p in excluded for p in pre_single)
            ):
                excluded.add(qid)
                changed = True

    return {qid: q for qid, q in quests.items() if qid not in excluded}


def _cluster_hub_points(
    points: list[tuple[float, float]],
    merge_dist: float,
    *,
    npc_ids: list[int | None] | None = None,
    overrides: tuple[HubOverride, ...] = (),
) -> tuple[list[tuple[float, float]], list[int], list[HubOverride | None]]:
    """Cluster hub coordinates via HubOverride rules + connected components within merge_dist.

    Returns (hub_centers, point_to_hub_id, hub_overrides).
    Deterministic: input points are indexed in canonical order.
    """
    n = len(points)
    if n == 0:
        return [], [], []

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    # Pass 1: Match points against declarative hub overrides and union points in the same override.
    point_ov: list[int | None] = [None] * n
    if overrides:
        ov_first: dict[int, int] = {}
        for i, pt in enumerate(points):
            nid = npc_ids[i] if npc_ids is not None else None
            for ov_idx, ov in enumerate(overrides):
                if ov.matches(pt, nid):
                    point_ov[i] = ov_idx
                    if ov_idx in ov_first:
                        union(ov_first[ov_idx], i)
                    else:
                        ov_first[ov_idx] = i
                    break

    # Pass 2: Distance-based connected components for non-sealed points.
    for i in range(n):
        ov_i = point_ov[i]
        if ov_i is not None and overrides[ov_i].sealed:
            continue
        for j in range(i + 1, n):
            ov_j = point_ov[j]
            if ov_j is not None and overrides[ov_j].sealed:
                continue
            if ov_i is not None and ov_j is not None and ov_i != ov_j:
                continue
            if _norm_dist(points[i], points[j]) <= merge_dist:
                union(i, j)

    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)

    hub_centers: list[tuple[float, float]] = []
    hub_ov_list: list[HubOverride | None] = []
    point_to_hub = [0] * n
    for hub_id, root in enumerate(sorted(groups.keys())):
        members = groups[root]
        cx = round(sum(points[i][0] for i in members) / len(members), 4)
        cy = round(sum(points[i][1] for i in members) / len(members), 4)
        hub_centers.append((cx, cy))
        matched_ov: HubOverride | None = None
        for i in members:
            if point_ov[i] is not None:
                matched_ov = overrides[point_ov[i]]
                break
        hub_ov_list.append(matched_ov)
        for i in members:
            point_to_hub[i] = hub_id

    return hub_centers, point_to_hub, hub_ov_list


def build_quest_graph(
    quests: dict[int, Any],
    map_id: int,
    *,
    hub_merge_dist: float = 0.035,
    camp_merge_dist: float = 0.055,
    graveyards: list[tuple[float, float]] | None = None,
    hub_overrides: dict[int, tuple[HubOverride, ...]] | None = None,
) -> QuestGraph:
    """Build a precedence-constrained QuestGraph from loaded QuestInfo records."""
    active_quests = _resolve_exclusions(quests)
    world_size = MAP_WORLD_SIZES.get(map_id, DEFAULT_MAP_WORLD_SIZE)

    # First collect all hub point locations (NPC/object accepts, vendors, turnins)
    # so we can assign deterministic hub_ids before constructing EventNodes.
    raw_events: list[dict[str, Any]] = []
    hub_point_indices: list[int] = []
    hub_point_coords: list[tuple[float, float]] = []
    hub_point_npcs: list[int | None] = []

    for qid in sorted(active_quests.keys()):
        q = active_quests[qid]
        if not q.starter_pos or not q.finisher_pos:
            continue

        # 1. Accept event
        if q.starter_type == "item":
            ia_kills = estimate_item_accept_kills(
                getattr(q, "starter_drop_rate", None), bool(q.starter_npcs)
            )
            raw_events.append({
                "kind": "item_accept",
                "quest_id": qid,
                "pos": q.starter_pos,
                "is_hub": False,
                "xp": 0,
                "req_level": q.required_level,
                "quest_level": q.quest_level,
                "work_time": WORK_TIME_ITEM_ACCEPT,
                "log_delta": 1,
                "camp_npcs": frozenset(q.starter_npcs),
                "camp_objs": frozenset(),
                "vendor_item": None,
                "camp_kills": ia_kills,
                "camp_mob_level": estimate_mob_level(q.quest_level) if ia_kills > 0.0 else 0,
            })
        else:
            hub_point_indices.append(len(raw_events))
            hub_point_coords.append(q.starter_pos)
            hub_point_npcs.append(q.starter_id if q.starter_type == "npc" else None)
            raw_events.append({
                "kind": "accept",
                "quest_id": qid,
                "pos": q.starter_pos,
                "is_hub": True,
                "xp": 0,
                "req_level": q.required_level,
                "quest_level": q.quest_level,
                "work_time": WORK_TIME_NPC,
                "log_delta": 1,
                "camp_npcs": frozenset(),
                "camp_objs": frozenset(),
                "vendor_item": None,
            })

        # 2. Camp (objective) event(s) if quest has outdoor objectives.
        # Spatially separated objectives (e.g. two distant wells/mines) become separate camp vertices
        # so the solver can route each one alongside nearby steps.
        if q.camp_centroid and not q.is_auto_complete:
            obj_groups = split_quest_objectives(q, camp_merge_dist)
            q_obj_text = getattr(q, "objectives_text", "")
            q_mob_lvl = estimate_mob_level(q.quest_level)
            total_combat_objs = sum(
                1 for o in q.objectives
                if getattr(o, "target_npcs", None) and not getattr(o, "is_pure_talk", False)
            )
            if len(obj_groups) <= 1:
                extra_objs = max(0, len(q.objectives) - 1)
                grp_objs = obj_groups[0][1] if obj_groups else list(q.objectives)
                pure_talk = is_pure_talk_camp(grp_objs)
                c_kills = estimate_camp_kills(
                    grp_objs, q_obj_text, is_pure_talk=pure_talk
                )
                raw_events.append({
                    "kind": "camp",
                    "quest_id": qid,
                    "pos": q.camp_centroid,
                    "is_hub": False,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_CAMP_BASE + extra_objs * WORK_TIME_CAMP_PER_EXTRA_OBJ,
                    "log_delta": 0,
                    "camp_npcs": frozenset(q.target_npcs),
                    "camp_objs": frozenset(q.target_objects),
                    "vendor_item": None,
                    "obj_indices": None,
                    "multi_point_object": is_multi_point_object_camp(grp_objs),
                    "is_pure_talk": pure_talk,
                    "camp_kills": c_kills,
                    "camp_mob_level": q_mob_lvl if c_kills > 0.0 else 0,
                })
            else:
                total_objs = max(1, len(q.objectives))
                for obj_indices, grp in obj_groups:
                    if len(grp) == 1:
                        g_pos = grp[0].centroid
                    else:
                        g_pos = (
                            round(sum(o.centroid[0] for o in grp) / len(grp), 4),
                            round(sum(o.centroid[1] for o in grp) / len(grp), 4),
                        )
                    g_npcs: set[int] = set()
                    g_objs: set[int] = set()
                    for o in grp:
                        g_npcs.update(o.target_npcs)
                        g_objs.update(o.target_objects)
                    g_work = max(20.0, WORK_TIME_CAMP_BASE * len(grp) / total_objs) + max(0, len(grp) - 1) * WORK_TIME_CAMP_PER_EXTRA_OBJ
                    pure_talk = is_pure_talk_camp(grp)
                    c_kills = estimate_camp_kills(
                        grp,
                        q_obj_text,
                        is_pure_talk=pure_talk,
                        total_quest_combat_objs=total_combat_objs,
                    )
                    raw_events.append({
                        "kind": "camp",
                        "quest_id": qid,
                        "pos": g_pos,
                        "is_hub": False,
                        "xp": 0,
                        "req_level": q.required_level,
                        "quest_level": q.quest_level,
                        "work_time": g_work,
                        "log_delta": 0,
                        "camp_npcs": frozenset(g_npcs),
                        "camp_objs": frozenset(g_objs),
                        "vendor_item": None,
                        "obj_indices": obj_indices,
                        "multi_point_object": is_multi_point_object_camp(grp),
                        "is_pure_talk": pure_talk,
                        "camp_kills": c_kills,
                        "camp_mob_level": q_mob_lvl if c_kills > 0.0 else 0,
                    })

        # 3. Vendor purchase events (if any)
        for vi in q.vendor_items:
            hub_point_indices.append(len(raw_events))
            hub_point_coords.append(vi["pos"])
            hub_point_npcs.append(vi.get("vendorNpcId"))
            raw_events.append({
                "kind": "vendor",
                "quest_id": qid,
                "pos": vi["pos"],
                "is_hub": True,
                "xp": 0,
                "req_level": q.required_level,
                "quest_level": q.quest_level,
                "work_time": WORK_TIME_NPC,
                "log_delta": 0,
                "camp_npcs": frozenset(),
                "camp_objs": frozenset(),
                "vendor_item": vi,
            })

        # 3b. Repeatable / 0-XP parent_quest helper subquests (if any)
        for h in getattr(q, "helper_quests", ()):
            for vi in h.vendor_items:
                hub_point_indices.append(len(raw_events))
                hub_point_coords.append(vi["pos"])
                hub_point_npcs.append(vi.get("vendorNpcId"))
                raw_events.append({
                    "kind": "vendor",
                    "quest_id": qid,
                    "pos": vi["pos"],
                    "is_hub": True,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_NPC,
                    "log_delta": 0,
                    "camp_npcs": frozenset(),
                    "camp_objs": frozenset(),
                    "vendor_item": vi,
                    "helper_quest": h,
                })
            for li in h.loot_items:
                is_obj_only = bool(li.get("isObjectOnly"))
                raw_events.append({
                    "kind": "helper_item",
                    "quest_id": qid,
                    "pos": li["pos"],
                    "is_hub": False,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_NPC if is_obj_only else WORK_TIME_CAMP_BASE,
                    "log_delta": 0,
                    "camp_npcs": frozenset(li.get("targetNpcs", ())),
                    "camp_objs": frozenset(li.get("targetObjects", ())),
                    "vendor_item": None,
                    "multi_point_object": is_obj_only,
                    "helper_quest": h,
                    "helper_item": li,
                })
            ht_is_hub = (h.parent_stage == "turnin")
            if ht_is_hub:
                hub_point_indices.append(len(raw_events))
                hub_point_coords.append(h.finisher_pos)
                hub_point_npcs.append(h.finisher_id if h.finisher_type == "npc" else None)
            raw_events.append({
                "kind": "helper_turnin",
                "quest_id": qid,
                "pos": h.finisher_pos,
                "is_hub": ht_is_hub,
                "xp": 0,
                "req_level": q.required_level,
                "quest_level": q.quest_level,
                "work_time": WORK_TIME_NPC,
                "log_delta": 0,
                "camp_npcs": frozenset({h.finisher_id}) if (not ht_is_hub and h.finisher_type == "npc") else frozenset(),
                "camp_objs": frozenset({h.finisher_id}) if (not ht_is_hub and h.finisher_type == "object") else frozenset(),
                "vendor_item": None,
                "helper_quest": h,
            })

        # 4. Turn-in event
        hub_point_indices.append(len(raw_events))
        hub_point_coords.append(q.finisher_pos)
        hub_point_npcs.append(q.finisher_id if q.finisher_type == "npc" else None)
        raw_events.append({
            "kind": "turnin",
            "quest_id": qid,
            "pos": q.finisher_pos,
            "is_hub": True,
            "xp": q.xp,
            "req_level": q.required_level,
            "quest_level": q.quest_level,
            "work_time": WORK_TIME_NPC,
            "log_delta": -1,
            "camp_npcs": frozenset(),
            "camp_objs": frozenset(),
            "vendor_item": None,
        })

    hub_centers, pt_to_hub, hub_ov_list = _cluster_hub_points(
        hub_point_coords,
        hub_merge_dist,
        npc_ids=hub_point_npcs,
        overrides=get_hub_overrides(map_id, hub_overrides),
    )
    hub_names = [ov.name if ov is not None else None for ov in hub_ov_list]
    event_to_hub: dict[int, int] = {}
    npc_to_hubs: dict[int, set[int]] = defaultdict(set)
    for pt_i, ev_i in enumerate(hub_point_indices):
        hid = pt_to_hub[pt_i]
        event_to_hub[ev_i] = hid
        nid = hub_point_npcs[pt_i]
        if nid is not None:
            npc_to_hubs[nid].add(hid)

    # Convert pure-talk objectives that already sit at an existing hub into lightweight hub `talk` events
    # so they batch into hub steps instead of masquerading as 45s combat camps.
    all_hub_ids = list(range(len(hub_centers)))
    for idx, ev in enumerate(raw_events):
        if ev["kind"] == "camp" and ev.get("is_pure_talk"):
            matched_hid = _match_existing_hub(
                ev["pos"],
                ev["camp_npcs"],
                map_id,
                hub_centers,
                hub_ov_list,
                all_hub_ids,
                npc_to_hubs,
                hub_merge_dist,
                hub_overrides,
            )
            if matched_hid is not None:
                ev["kind"] = "talk"
                ev["is_hub"] = True
                ev["work_time"] = WORK_TIME_NPC
                event_to_hub[idx] = matched_hid

    nodes: list[EventNode] = []
    node_lookup: dict[tuple[int, str], int] = {}
    camp_nodes_by_quest: dict[int, list[int]] = defaultdict(list)
    vendor_nodes_by_quest: dict[int, list[int]] = defaultdict(list)
    helper_item_nodes: dict[tuple[int, int], list[int]] = defaultdict(list)
    helper_turnin_nodes: dict[tuple[int, int], int] = {}

    for idx, ev in enumerate(raw_events):
        q_ref = active_quests[ev["quest_id"]]
        hq = ev.get("helper_quest")
        node = EventNode(
            idx=idx,
            kind=ev["kind"],
            quest_id=ev["quest_id"],
            pos=ev["pos"],
            hub_id=event_to_hub.get(idx),
            xp=ev["xp"],
            req_level=ev["req_level"],
            quest_level=ev["quest_level"],
            work_time=ev["work_time"],
            log_delta=ev["log_delta"],
            map_id=map_id,
            camp_npcs=ev["camp_npcs"],
            camp_objs=ev["camp_objs"],
            vendor_item=ev["vendor_item"],
            obj_indices=ev.get("obj_indices"),
            multi_point_object=ev.get("multi_point_object", False),
            time_limit_sec=getattr(q_ref, "time_limit_sec", None),
            stay_alive=bool(getattr(q_ref, "stay_alive", False)),
            helper_quest=hq,
            helper_item=ev.get("helper_item"),
            camp_kills=ev.get("camp_kills", 0.0),
            camp_mob_level=ev.get("camp_mob_level", 0),
        )
        nodes.append(node)
        if ev["kind"] == "vendor":
            if hq is not None:
                helper_item_nodes[(ev["quest_id"], hq.id)].append(idx)
            else:
                vendor_nodes_by_quest[ev["quest_id"]].append(idx)
        elif ev["kind"] == "helper_item" and hq is not None:
            helper_item_nodes[(ev["quest_id"], hq.id)].append(idx)
        elif ev["kind"] == "helper_turnin" and hq is not None:
            helper_turnin_nodes[(ev["quest_id"], hq.id)] = idx
        elif ev["kind"] in ("camp", "talk"):
            camp_nodes_by_quest[ev["quest_id"]].append(idx)
            node_lookup.setdefault((ev["quest_id"], ev["kind"]), idx)
        else:
            node_lookup[(ev["quest_id"], ev["kind"])] = idx

    n = len(nodes)
    preds_mut: list[set[int]] = [set() for _ in range(n)]
    succs_mut: list[set[int]] = [set() for _ in range(n)]
    or_preds: list[list[tuple[int, ...]]] = [[] for _ in range(n)]
    or_succs: list[list[tuple[int, tuple[int, ...]]]] = [[] for _ in range(n)]

    def add_edge(u: int, v: int) -> None:
        if u == v:
            return
        preds_mut[v].add(u)
        succs_mut[u].add(v)

    # Intra-quest lifecycle edges: Accept -> Camp / Vendor -> TurnIn
    for qid in sorted(active_quests.keys()):
        acc = node_lookup.get((qid, "accept"))
        if acc is None:
            acc = node_lookup.get((qid, "item_accept"))
        trn = node_lookup.get((qid, "turnin"))
        if acc is None or trn is None:
            continue

        mid_nodes: list[int] = []
        mid_nodes.extend(camp_nodes_by_quest.get(qid, []))
        mid_nodes.extend(vendor_nodes_by_quest.get(qid, []))

        q = active_quests[qid]
        q_helpers = list(getattr(q, "helper_quests", ()))
        if mid_nodes:
            for m in mid_nodes:
                add_edge(acc, m)
                add_edge(m, trn)
        elif not q_helpers:
            add_edge(acc, trn)

        for h in q_helpers:
            ht = helper_turnin_nodes.get((qid, h.id))
            if ht is None:
                continue
            h_items = helper_item_nodes.get((qid, h.id), [])
            if h_items:
                for hi in h_items:
                    add_edge(acc, hi)
                    add_edge(hi, ht)
            else:
                add_edge(acc, ht)
            if h.parent_stage == "complete" and camp_nodes_by_quest.get(qid):
                for cn in camp_nodes_by_quest[qid]:
                    add_edge(ht, cn)
            else:
                add_edge(ht, trn)

        # Inter-quest prerequisite edges
        for pid in q.prereq_group:
            p_trn = node_lookup.get((pid, "turnin"))
            if p_trn is not None:
                add_edge(p_trn, acc)

        single_turns = [
            node_lookup[(pid, "turnin")]
            for pid in q.prereq_single
            if (pid, "turnin") in node_lookup
        ]
        if len(single_turns) == 1:
            add_edge(single_turns[0], acc)
        elif len(single_turns) > 1:
            grp = tuple(sorted(set(single_turns)))
            or_preds[acc].append(grp)
            for p_trn in grp:
                or_succs[p_trn].append((acc, grp))

        # Breadcrumb ordering: if q is a breadcrumb for target_qid and both are in the same zone,
        # prefer accepting the breadcrumb before turning in/accepting its target when possible
        # (only if it doesn't create a cycle).
        if q.breadcrumb_for and (q.breadcrumb_for, "accept") in node_lookup:
            # Breadcrumbs are invalidated if target is accepted first in Classic,
            # so Accept(breadcrumb) should precede Accept(target) unless target already precedes breadcrumb.
            target_acc = node_lookup[(q.breadcrumb_for, "accept")]
            if target_acc != acc:
                # We'll add this edge only if it doesn't create a cycle (checked below).
                add_edge(acc, target_acc)

        # Asymmetric one-way exclusiveTo lockout: accepting/completing ex_id makes qid
        # unavailable, so Accept(qid) must precede Accept(ex_id).
        for ex_id in getattr(q, "exclusive_to", ()):
            if ex_id in active_quests and ex_id != qid:
                target_acc = node_lookup.get((ex_id, "accept"))
                if target_acc is None:
                    target_acc = node_lookup.get((ex_id, "item_accept"))
                if target_acc is not None and target_acc != acc:
                    add_edge(acc, target_acc)

    # Break any rare data-driven cycles deterministically (shouldn't happen on clean QuestieDB,
    # but guards against malformed prereq/breadcrumb loops).
    _break_cycles_if_any(n, preds_mut, succs_mut)

    preds = [frozenset(s) for s in preds_mut]
    succs = [frozenset(s) for s in succs_mut]

    # Compute transitive closures (ancestors & descendants)
    ancestors: list[frozenset[int]] = [frozenset() for _ in range(n)]
    descendants: list[frozenset[int]] = [frozenset() for _ in range(n)]

    # Topological order for fast DP closure
    in_deg = [len(preds[i]) for i in range(n)]
    topo: list[int] = []
    ready = [i for i in range(n) if in_deg[i] == 0]
    while ready:
        u = ready.pop(0)
        topo.append(u)
        for v in succs[u]:
            in_deg[v] -= 1
            if in_deg[v] == 0:
                ready.append(v)

    anc_mut: list[set[int]] = [set() for _ in range(n)]
    for u in topo:
        for p in preds[u]:
            anc_mut[u].add(p)
            anc_mut[u].update(anc_mut[p])
    ancestors = [frozenset(s) for s in anc_mut]

    desc_mut: list[set[int]] = [set() for _ in range(n)]
    for u in reversed(topo):
        for s in succs[u]:
            desc_mut[u].add(s)
            desc_mut[u].update(desc_mut[s])
    descendants = [frozenset(s) for s in desc_mut]

    # Precompute yard distance & travel time matrices
    yard_dist = [[0.0] * n for _ in range(n)]
    travel_time = [[0.0] * n for _ in range(n)]
    for i in range(n):
        ni = nodes[i]
        pi = hub_centers[ni.hub_id] if ni.hub_id is not None else ni.pos
        for j in range(i + 1, n):
            nj = nodes[j]
            if ni.hub_id is not None and ni.hub_id == nj.hub_id:
                d_yds = 0.0
            else:
                pj = hub_centers[nj.hub_id] if nj.hub_id is not None else nj.pos
                d_yds = yard_distance(pi, pj, world_size)
            yard_dist[i][j] = d_yds
            yard_dist[j][i] = d_yds
            t_sec = d_yds / RUN_SPEED_YDS_PER_SEC
            travel_time[i][j] = t_sec
            travel_time[j][i] = t_sec

    # Precompute camp overlap adjacency
    overlap_mut: list[set[int]] = [set() for _ in range(n)]
    shared_entity_max_dist = camp_merge_dist * SHARED_ENTITY_OVERLAP_MULT
    camp_idxs = [
        i for i, nd in enumerate(nodes)
        if nd.hub_id is None and nd.kind in ("camp", "item_accept", "helper_item", "helper_turnin")
    ]
    for a_pos in range(len(camp_idxs)):
        i = camp_idxs[a_pos]
        ni = nodes[i]
        for b_pos in range(a_pos + 1, len(camp_idxs)):
            j = camp_idxs[b_pos]
            nj = nodes[j]
            overlaps = False
            d_ij = _norm_dist(ni.pos, nj.pos)
            if ni.kind == "helper_turnin" or nj.kind == "helper_turnin":
                # Non-hub helper triggers only merge with their own parent quest's nearby camp
                other = nj if ni.kind == "helper_turnin" else ni
                if other.kind == "camp" and ni.quest_id == nj.quest_id and d_ij <= 0.025:
                    overlaps = True
            elif (ni.camp_npcs & nj.camp_npcs) and d_ij <= shared_entity_max_dist:
                overlaps = True
            elif (ni.camp_objs & nj.camp_objs) and d_ij <= shared_entity_max_dist:
                overlaps = True
            elif (
                not ni.multi_point_object
                and not nj.multi_point_object
                and d_ij <= camp_merge_dist
            ):
                overlaps = True
            if overlaps:
                overlap_mut[i].add(j)
                overlap_mut[j].add(i)
    camp_overlap = [frozenset(s) for s in overlap_mut]

    # Precompute directed death-skip shortcut edges from combat nodes -> nearest graveyard -> destination
    gy_list = list(graveyards) if graveyards else []
    death_skip_gy = [-1] * n
    inf = float("inf")
    death_skip_time = [[inf] * n for _ in range(n)]
    death_skip_yards = [[inf] * n for _ in range(n)]

    if gy_list:
        for i, ni in enumerate(nodes):
            # Can only intentionally die at combat camps / item-drop mob areas, not friendly hubs
            if ni.kind not in ("camp", "item_accept"):
                continue
            best_gy = 0
            best_gy_d = yard_distance(ni.pos, gy_list[0], world_size)
            for g_idx in range(1, len(gy_list)):
                d_g = yard_distance(ni.pos, gy_list[g_idx], world_size)
                if d_g < best_gy_d:
                    best_gy_d = d_g
                    best_gy = g_idx
            death_skip_gy[i] = best_gy
            gy_pos = gy_list[best_gy]
            for j, nj in enumerate(nodes):
                if i == j:
                    continue
                pj = hub_centers[nj.hub_id] if nj.hub_id is not None else nj.pos
                d_after_res = yard_distance(gy_pos, pj, world_size)
                death_skip_yards[i][j] = d_after_res
                death_skip_time[i][j] = DEATH_SKIP_OVERHEAD_SEC + (d_after_res / RUN_SPEED_YDS_PER_SEC)

    (
        has_timed_quests,
        has_stay_alive,
        num_timed_quests,
        node_timed_slot,
        node_time_limit,
        node_stay_alive_delta,
    ) = _build_timing_arrays(nodes)

    return QuestGraph(
        map_id=map_id,
        world_size=world_size,
        quests=active_quests,
        nodes=nodes,
        hub_centers=hub_centers,
        preds=preds,
        succs=succs,
        or_preds=or_preds,
        or_succs=or_succs,
        ancestors=ancestors,
        descendants=descendants,
        travel_time=travel_time,
        yard_dist=yard_dist,
        camp_overlap=camp_overlap,
        node_lookup=node_lookup,
        graveyards=gy_list,
        death_skip_gy=death_skip_gy,
        death_skip_time=death_skip_time,
        death_skip_yards=death_skip_yards,
        hub_names=hub_names,
        hub_overrides=hub_ov_list,
        has_timed_quests=has_timed_quests,
        has_stay_alive=has_stay_alive,
        num_timed_quests=num_timed_quests,
        node_timed_slot=node_timed_slot,
        node_time_limit=node_time_limit,
        node_stay_alive_delta=node_stay_alive_delta,
    )


def _break_cycles_if_any(n: int, preds: list[set[int]], succs: list[set[int]]) -> None:
    """Remove back-edges if any cycle exists in the precedence graph."""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = [WHITE] * n

    def dfs(u: int) -> None:
        color[u] = GRAY
        for v in sorted(list(succs[u])):
            if color[v] == GRAY:
                succs[u].discard(v)
                preds[v].discard(u)
            elif color[v] == WHITE:
                dfs(v)
        color[u] = BLACK

    for i in range(n):
        if color[i] == WHITE:
            dfs(i)


def build_multi_zone_graph(
    zone_quests: dict[int, dict[int, Any]],
    *,
    hub_merge_dist: float = 0.035,
    camp_merge_dist: float = 0.055,
    zone_graveyards: dict[int, list[tuple[float, float]]] | None = None,
    transit_override_sec: float | None = None,
    hub_overrides: dict[int, tuple[HubOverride, ...]] | None = None,
) -> QuestGraph:
    """Build a single precedence-constrained QuestGraph spanning multiple zones.

    Intra-zone travel uses per-map real-yard Euclidean distances; cross-zone travel uses
    walk(u -> exit transit hub) + transit_time(zone_u, zone_v) + walk(entry transit hub -> v).
    Hubs, camp overlaps, and death-skips are strictly scoped to each map_id.
    """
    if not zone_quests:
        raise ValueError("zone_quests must contain at least one zone")

    map_ids = list(zone_quests.keys())
    primary_map_id = map_ids[0]
    primary_world_size = MAP_WORLD_SIZES.get(primary_map_id, DEFAULT_MAP_WORLD_SIZE)

    # Deduplicate quest IDs across zones (first zone in list wins) and resolve exclusions
    combined_quests: dict[int, Any] = {}
    quest_to_map: dict[int, int] = {}
    for mid in map_ids:
        for qid, q in zone_quests[mid].items():
            if qid not in combined_quests:
                combined_quests[qid] = q
                quest_to_map[qid] = mid

    active_quests = _resolve_exclusions(combined_quests)

    # Emit raw events per zone in deterministic order, clustering hubs per zone
    raw_events: list[dict[str, Any]] = []
    hub_points_by_map: dict[int, list[tuple[int, tuple[float, float], int | None]]] = defaultdict(list)

    for mid in map_ids:
        z_qids = sorted(qid for qid in active_quests if quest_to_map[qid] == mid)
        for qid in z_qids:
            q = active_quests[qid]
            if not q.starter_pos or not q.finisher_pos:
                continue

            s_mid = getattr(q, "starter_map_id", None) or mid
            f_mid = getattr(q, "finisher_map_id", None) or mid

            if q.starter_type == "item":
                ia_kills = estimate_item_accept_kills(
                    getattr(q, "starter_drop_rate", None), bool(q.starter_npcs)
                )
                raw_events.append({
                    "kind": "item_accept",
                    "quest_id": qid,
                    "map_id": s_mid,
                    "pos": q.starter_pos,
                    "is_hub": False,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_ITEM_ACCEPT,
                    "log_delta": 1,
                    "camp_npcs": frozenset(q.starter_npcs),
                    "camp_objs": frozenset(),
                    "vendor_item": None,
                    "camp_kills": ia_kills,
                    "camp_mob_level": estimate_mob_level(q.quest_level) if ia_kills > 0.0 else 0,
                })
            else:
                hub_points_by_map[s_mid].append(
                    (len(raw_events), q.starter_pos, q.starter_id if q.starter_type == "npc" else None)
                )
                raw_events.append({
                    "kind": "accept",
                    "quest_id": qid,
                    "map_id": s_mid,
                    "pos": q.starter_pos,
                    "is_hub": True,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_NPC,
                    "log_delta": 1,
                    "camp_npcs": frozenset(),
                    "camp_objs": frozenset(),
                    "vendor_item": None,
                })

            if q.camp_centroid and not q.is_auto_complete:
                obj_groups = split_quest_objectives(q, camp_merge_dist)
                q_obj_text = getattr(q, "objectives_text", "")
                q_mob_lvl = estimate_mob_level(q.quest_level)
                total_combat_objs = sum(
                    1 for o in q.objectives
                    if getattr(o, "target_npcs", None) and not getattr(o, "is_pure_talk", False)
                )
                if len(obj_groups) <= 1:
                    extra_objs = max(0, len(q.objectives) - 1)
                    grp_objs = obj_groups[0][1] if obj_groups else list(q.objectives)
                    c_mid = (
                        getattr(obj_groups[0][1][0], "map_id", None)
                        if obj_groups and obj_groups[0][1]
                        else None
                    ) or s_mid
                    pure_talk = is_pure_talk_camp(grp_objs)
                    c_kills = estimate_camp_kills(
                        grp_objs, q_obj_text, is_pure_talk=pure_talk
                    )
                    raw_events.append({
                        "kind": "camp",
                        "quest_id": qid,
                        "map_id": c_mid,
                        "pos": q.camp_centroid,
                        "is_hub": False,
                        "xp": 0,
                        "req_level": q.required_level,
                        "quest_level": q.quest_level,
                        "work_time": WORK_TIME_CAMP_BASE + extra_objs * WORK_TIME_CAMP_PER_EXTRA_OBJ,
                        "log_delta": 0,
                        "camp_npcs": frozenset(q.target_npcs),
                        "camp_objs": frozenset(q.target_objects),
                        "vendor_item": None,
                        "obj_indices": None,
                        "multi_point_object": is_multi_point_object_camp(grp_objs),
                        "is_pure_talk": pure_talk,
                        "camp_kills": c_kills,
                        "camp_mob_level": q_mob_lvl if c_kills > 0.0 else 0,
                    })
                else:
                    total_objs = max(1, len(q.objectives))
                    for obj_indices, grp in obj_groups:
                        c_mid = getattr(grp[0], "map_id", None) or s_mid
                        if len(grp) == 1:
                            g_pos = grp[0].centroid
                        else:
                            g_pos = (
                                round(sum(o.centroid[0] for o in grp) / len(grp), 4),
                                round(sum(o.centroid[1] for o in grp) / len(grp), 4),
                            )
                        g_npcs: set[int] = set()
                        g_objs: set[int] = set()
                        for o in grp:
                            g_npcs.update(o.target_npcs)
                            g_objs.update(o.target_objects)
                        g_work = (
                            max(20.0, WORK_TIME_CAMP_BASE * len(grp) / total_objs)
                            + max(0, len(grp) - 1) * WORK_TIME_CAMP_PER_EXTRA_OBJ
                        )
                        pure_talk = is_pure_talk_camp(grp)
                        c_kills = estimate_camp_kills(
                            grp,
                            q_obj_text,
                            is_pure_talk=pure_talk,
                            total_quest_combat_objs=total_combat_objs,
                        )
                        raw_events.append({
                            "kind": "camp",
                            "quest_id": qid,
                            "map_id": c_mid,
                            "pos": g_pos,
                            "is_hub": False,
                            "xp": 0,
                            "req_level": q.required_level,
                            "quest_level": q.quest_level,
                            "work_time": g_work,
                            "log_delta": 0,
                            "camp_npcs": frozenset(g_npcs),
                            "camp_objs": frozenset(g_objs),
                            "vendor_item": None,
                            "obj_indices": obj_indices,
                            "multi_point_object": is_multi_point_object_camp(grp),
                            "is_pure_talk": pure_talk,
                            "camp_kills": c_kills,
                            "camp_mob_level": q_mob_lvl if c_kills > 0.0 else 0,
                        })

            for vi in q.vendor_items:
                v_mid = vi.get("mapId") or s_mid
                hub_points_by_map[v_mid].append((len(raw_events), vi["pos"], vi.get("vendorNpcId")))
                raw_events.append({
                    "kind": "vendor",
                    "quest_id": qid,
                    "map_id": v_mid,
                    "pos": vi["pos"],
                    "is_hub": True,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_NPC,
                    "log_delta": 0,
                    "camp_npcs": frozenset(),
                    "camp_objs": frozenset(),
                    "vendor_item": vi,
                })

            for h in getattr(q, "helper_quests", ()):
                for vi in h.vendor_items:
                    v_mid = vi.get("mapId") or h.finisher_map_id or f_mid
                    hub_points_by_map[v_mid].append((len(raw_events), vi["pos"], vi.get("vendorNpcId")))
                    raw_events.append({
                        "kind": "vendor",
                        "quest_id": qid,
                        "map_id": v_mid,
                        "pos": vi["pos"],
                        "is_hub": True,
                        "xp": 0,
                        "req_level": q.required_level,
                        "quest_level": q.quest_level,
                        "work_time": WORK_TIME_NPC,
                        "log_delta": 0,
                        "camp_npcs": frozenset(),
                        "camp_objs": frozenset(),
                        "vendor_item": vi,
                        "helper_quest": h,
                    })
                for li in h.loot_items:
                    l_mid = li.get("mapId") or h.finisher_map_id or f_mid
                    is_obj_only = bool(li.get("isObjectOnly"))
                    raw_events.append({
                        "kind": "helper_item",
                        "quest_id": qid,
                        "map_id": l_mid,
                        "pos": li["pos"],
                        "is_hub": False,
                        "xp": 0,
                        "req_level": q.required_level,
                        "quest_level": q.quest_level,
                        "work_time": WORK_TIME_NPC if is_obj_only else WORK_TIME_CAMP_BASE,
                        "log_delta": 0,
                        "camp_npcs": frozenset(li.get("targetNpcs", ())),
                        "camp_objs": frozenset(li.get("targetObjects", ())),
                        "vendor_item": None,
                        "multi_point_object": is_obj_only,
                        "helper_quest": h,
                        "helper_item": li,
                    })
                ht_mid = h.finisher_map_id or f_mid
                ht_is_hub = (h.parent_stage == "turnin")
                if ht_is_hub:
                    hub_points_by_map[ht_mid].append(
                        (len(raw_events), h.finisher_pos, h.finisher_id if h.finisher_type == "npc" else None)
                    )
                raw_events.append({
                    "kind": "helper_turnin",
                    "quest_id": qid,
                    "map_id": ht_mid,
                    "pos": h.finisher_pos,
                    "is_hub": ht_is_hub,
                    "xp": 0,
                    "req_level": q.required_level,
                    "quest_level": q.quest_level,
                    "work_time": WORK_TIME_NPC,
                    "log_delta": 0,
                    "camp_npcs": frozenset({h.finisher_id}) if (not ht_is_hub and h.finisher_type == "npc") else frozenset(),
                    "camp_objs": frozenset({h.finisher_id}) if (not ht_is_hub and h.finisher_type == "object") else frozenset(),
                    "vendor_item": None,
                    "helper_quest": h,
                })

            hub_points_by_map[f_mid].append(
                (len(raw_events), q.finisher_pos, q.finisher_id if q.finisher_type == "npc" else None)
            )
            raw_events.append({
                "kind": "turnin",
                "quest_id": qid,
                "map_id": f_mid,
                "pos": q.finisher_pos,
                "is_hub": True,
                "xp": q.xp,
                "req_level": q.required_level,
                "quest_level": q.quest_level,
                "work_time": WORK_TIME_NPC,
                "log_delta": -1,
                "camp_npcs": frozenset(),
                "camp_objs": frozenset(),
                "vendor_item": None,
            })

    # Ensure all referenced map_ids are present for hub clustering & transit lookups
    all_map_ids = list(map_ids)
    for ev in raw_events:
        if ev["map_id"] not in all_map_ids:
            all_map_ids.append(ev["map_id"])
    map_ids = all_map_ids

    # Cluster hubs per map_id with globally unique hub_ids
    hub_centers: list[tuple[float, float]] = []
    hub_ov_list: list[HubOverride | None] = []
    event_to_hub: dict[int, int] = {}
    hub_ids_by_map: dict[int, list[int]] = defaultdict(list)
    npc_to_hubs_by_map: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for mid in map_ids:
        pts_info = hub_points_by_map.get(mid, [])
        if not pts_info:
            continue
        ev_idxs = [p[0] for p in pts_info]
        coords = [p[1] for p in pts_info]
        npcs = [p[2] for p in pts_info]
        z_centers, z_pt_to_hub, z_ovs = _cluster_hub_points(
            coords,
            hub_merge_dist,
            npc_ids=npcs,
            overrides=get_hub_overrides(mid, hub_overrides),
        )
        offset = len(hub_centers)
        hub_centers.extend(z_centers)
        hub_ov_list.extend(z_ovs)
        hub_ids_by_map[mid].extend(range(offset, offset + len(z_centers)))
        for pt_i, ev_i in enumerate(ev_idxs):
            hid = offset + z_pt_to_hub[pt_i]
            event_to_hub[ev_i] = hid
            nid = npcs[pt_i]
            if nid is not None:
                npc_to_hubs_by_map[mid][nid].add(hid)
    hub_names = [ov.name if ov is not None else None for ov in hub_ov_list]

    # Convert pure-talk objectives that already sit at an existing hub into lightweight hub `talk` events
    for idx, ev in enumerate(raw_events):
        if ev["kind"] == "camp" and ev.get("is_pure_talk"):
            mid = ev["map_id"]
            matched_hid = _match_existing_hub(
                ev["pos"],
                ev["camp_npcs"],
                mid,
                hub_centers,
                hub_ov_list,
                hub_ids_by_map.get(mid, []),
                npc_to_hubs_by_map.get(mid, {}),
                hub_merge_dist,
                hub_overrides,
            )
            if matched_hid is not None:
                ev["kind"] = "talk"
                ev["is_hub"] = True
                ev["work_time"] = WORK_TIME_NPC
                event_to_hub[idx] = matched_hid

    nodes: list[EventNode] = []
    node_lookup: dict[tuple[int, str], int] = {}
    camp_nodes_by_quest: dict[int, list[int]] = defaultdict(list)
    vendor_nodes_by_quest: dict[int, list[int]] = defaultdict(list)
    helper_item_nodes: dict[tuple[int, int], list[int]] = defaultdict(list)
    helper_turnin_nodes: dict[tuple[int, int], int] = {}

    for idx, ev in enumerate(raw_events):
        q_ref = active_quests[ev["quest_id"]]
        hq = ev.get("helper_quest")
        node = EventNode(
            idx=idx,
            kind=ev["kind"],
            quest_id=ev["quest_id"],
            pos=ev["pos"],
            hub_id=event_to_hub.get(idx),
            xp=ev["xp"],
            req_level=ev["req_level"],
            quest_level=ev["quest_level"],
            work_time=ev["work_time"],
            log_delta=ev["log_delta"],
            map_id=ev["map_id"],
            camp_npcs=ev["camp_npcs"],
            camp_objs=ev["camp_objs"],
            vendor_item=ev["vendor_item"],
            obj_indices=ev.get("obj_indices"),
            multi_point_object=ev.get("multi_point_object", False),
            time_limit_sec=getattr(q_ref, "time_limit_sec", None),
            stay_alive=bool(getattr(q_ref, "stay_alive", False)),
            helper_quest=hq,
            helper_item=ev.get("helper_item"),
            camp_kills=ev.get("camp_kills", 0.0),
            camp_mob_level=ev.get("camp_mob_level", 0),
        )
        nodes.append(node)
        if ev["kind"] == "vendor":
            if hq is not None:
                helper_item_nodes[(ev["quest_id"], hq.id)].append(idx)
            else:
                vendor_nodes_by_quest[ev["quest_id"]].append(idx)
        elif ev["kind"] == "helper_item" and hq is not None:
            helper_item_nodes[(ev["quest_id"], hq.id)].append(idx)
        elif ev["kind"] == "helper_turnin" and hq is not None:
            helper_turnin_nodes[(ev["quest_id"], hq.id)] = idx
        elif ev["kind"] in ("camp", "talk"):
            camp_nodes_by_quest[ev["quest_id"]].append(idx)
            node_lookup.setdefault((ev["quest_id"], ev["kind"]), idx)
        else:
            node_lookup[(ev["quest_id"], ev["kind"])] = idx

    n = len(nodes)
    preds_mut: list[set[int]] = [set() for _ in range(n)]
    succs_mut: list[set[int]] = [set() for _ in range(n)]
    or_preds: list[list[tuple[int, ...]]] = [[] for _ in range(n)]
    or_succs: list[list[tuple[int, tuple[int, ...]]]] = [[] for _ in range(n)]

    def add_edge(u: int, v: int) -> None:
        if u == v:
            return
        preds_mut[v].add(u)
        succs_mut[u].add(v)

    for qid in sorted(active_quests.keys()):
        acc = node_lookup.get((qid, "accept"))
        if acc is None:
            acc = node_lookup.get((qid, "item_accept"))
        trn = node_lookup.get((qid, "turnin"))
        if acc is None or trn is None:
            continue

        mid_nodes: list[int] = []
        mid_nodes.extend(camp_nodes_by_quest.get(qid, []))
        mid_nodes.extend(vendor_nodes_by_quest.get(qid, []))
        q = active_quests[qid]
        q_helpers = list(getattr(q, "helper_quests", ()))
        if mid_nodes:
            for m in mid_nodes:
                add_edge(acc, m)
                add_edge(m, trn)
        elif not q_helpers:
            add_edge(acc, trn)

        for h in q_helpers:
            ht = helper_turnin_nodes.get((qid, h.id))
            if ht is None:
                continue
            h_items = helper_item_nodes.get((qid, h.id), [])
            if h_items:
                for hi in h_items:
                    add_edge(acc, hi)
                    add_edge(hi, ht)
            else:
                add_edge(acc, ht)
            if h.parent_stage == "complete" and camp_nodes_by_quest.get(qid):
                for cn in camp_nodes_by_quest[qid]:
                    add_edge(ht, cn)
            else:
                add_edge(ht, trn)

        for pid in q.prereq_group:
            p_trn = node_lookup.get((pid, "turnin"))
            if p_trn is not None:
                add_edge(p_trn, acc)

        single_turns = [
            node_lookup[(pid, "turnin")]
            for pid in q.prereq_single
            if (pid, "turnin") in node_lookup
        ]
        if len(single_turns) == 1:
            add_edge(single_turns[0], acc)
        elif len(single_turns) > 1:
            grp = tuple(sorted(set(single_turns)))
            or_preds[acc].append(grp)
            for p_trn in grp:
                or_succs[p_trn].append((acc, grp))

        if q.breadcrumb_for and (q.breadcrumb_for, "accept") in node_lookup:
            target_acc = node_lookup[(q.breadcrumb_for, "accept")]
            if target_acc != acc:
                add_edge(acc, target_acc)

        # Asymmetric one-way exclusiveTo lockout: accepting/completing ex_id makes qid
        # unavailable, so Accept(qid) must precede Accept(ex_id).
        for ex_id in getattr(q, "exclusive_to", ()):
            if ex_id in active_quests and ex_id != qid:
                target_acc = node_lookup.get((ex_id, "accept"))
                if target_acc is None:
                    target_acc = node_lookup.get((ex_id, "item_accept"))
                if target_acc is not None and target_acc != acc:
                    add_edge(acc, target_acc)

    _break_cycles_if_any(n, preds_mut, succs_mut)

    preds = [frozenset(s) for s in preds_mut]
    succs = [frozenset(s) for s in succs_mut]

    # Transitive closures
    in_deg = [len(preds[i]) for i in range(n)]
    topo: list[int] = []
    ready = [i for i in range(n) if in_deg[i] == 0]
    while ready:
        u = ready.pop(0)
        topo.append(u)
        for v in succs[u]:
            in_deg[v] -= 1
            if in_deg[v] == 0:
                ready.append(v)

    anc_mut: list[set[int]] = [set() for _ in range(n)]
    for u in topo:
        for p in preds[u]:
            anc_mut[u].add(p)
            anc_mut[u].update(anc_mut[p])
    ancestors = [frozenset(s) for s in anc_mut]

    desc_mut: list[set[int]] = [set() for _ in range(n)]
    for u in reversed(topo):
        for s in succs[u]:
            desc_mut[u].add(s)
            desc_mut[u].update(desc_mut[s])
    descendants = [frozenset(s) for s in desc_mut]

    # Precompute transit hub coordinates & world sizes per map
    world_sizes = {mid: MAP_WORLD_SIZES.get(mid, DEFAULT_MAP_WORLD_SIZE) for mid in map_ids}
    transit_hubs = {mid: ZONE_TRANSIT_HUBS.get(mid, (0.5, 0.5)) for mid in map_ids}

    # Precompute walk-to-transit-hub distance per node (yards)
    node_pos = [hub_centers[nd.hub_id] if nd.hub_id is not None else nd.pos for nd in nodes]
    walk_to_transit_yds = [
        yard_distance(node_pos[i], transit_hubs[nodes[i].map_id], world_sizes[nodes[i].map_id])
        for i in range(n)
    ]

    # Precompute yard distance & travel time matrices
    yard_dist = [[0.0] * n for _ in range(n)]
    travel_time = [[0.0] * n for _ in range(n)]
    for i in range(n):
        ni = nodes[i]
        mi = ni.map_id
        pi = node_pos[i]
        ws_i = world_sizes[mi]
        for j in range(i + 1, n):
            nj = nodes[j]
            mj = nj.map_id
            if mi == mj:
                if ni.hub_id is not None and ni.hub_id == nj.hub_id:
                    d_yds = 0.0
                else:
                    d_yds = yard_distance(pi, node_pos[j], ws_i)
                t_sec = d_yds / RUN_SPEED_YDS_PER_SEC
            else:
                d_yds = walk_to_transit_yds[i] + walk_to_transit_yds[j]
                t_base = (
                    transit_override_sec
                    if transit_override_sec is not None
                    else zone_transit_time(mi, mj)
                )
                t_sec = (d_yds / RUN_SPEED_YDS_PER_SEC) + t_base
            yard_dist[i][j] = d_yds
            yard_dist[j][i] = d_yds
            travel_time[i][j] = t_sec
            travel_time[j][i] = t_sec

    # Precompute camp overlap adjacency (strictly intra-zone)
    overlap_mut: list[set[int]] = [set() for _ in range(n)]
    shared_entity_max_dist = camp_merge_dist * SHARED_ENTITY_OVERLAP_MULT
    camp_idxs = [
        i for i, nd in enumerate(nodes)
        if nd.hub_id is None and nd.kind in ("camp", "item_accept", "helper_item", "helper_turnin")
    ]
    for a_pos in range(len(camp_idxs)):
        i = camp_idxs[a_pos]
        ni = nodes[i]
        for b_pos in range(a_pos + 1, len(camp_idxs)):
            j = camp_idxs[b_pos]
            nj = nodes[j]
            if ni.map_id != nj.map_id:
                continue
            overlaps = False
            d_ij = _norm_dist(ni.pos, nj.pos)
            if ni.kind == "helper_turnin" or nj.kind == "helper_turnin":
                other = nj if ni.kind == "helper_turnin" else ni
                if other.kind == "camp" and ni.quest_id == nj.quest_id and d_ij <= 0.025:
                    overlaps = True
            elif (ni.camp_npcs & nj.camp_npcs) and d_ij <= shared_entity_max_dist:
                overlaps = True
            elif (ni.camp_objs & nj.camp_objs) and d_ij <= shared_entity_max_dist:
                overlaps = True
            elif (
                not ni.multi_point_object
                and not nj.multi_point_object
                and d_ij <= camp_merge_dist
            ):
                overlaps = True
            if overlaps:
                overlap_mut[i].add(j)
                overlap_mut[j].add(i)
    camp_overlap = [frozenset(s) for s in overlap_mut]

    # Intra-zone death-skips (if zone_graveyards provided)
    gy_list: list[tuple[float, float]] = []
    gy_offset_by_map: dict[int, tuple[int, int]] = {}
    if zone_graveyards:
        for mid in map_ids:
            gys = zone_graveyards.get(mid) or []
            if gys:
                gy_offset_by_map[mid] = (len(gy_list), len(gys))
                gy_list.extend(gys)

    death_skip_gy = [-1] * n
    inf = float("inf")
    death_skip_time = [[inf] * n for _ in range(n)]
    death_skip_yards = [[inf] * n for _ in range(n)]

    if gy_list:
        for i, ni in enumerate(nodes):
            if ni.kind not in ("camp", "item_accept"):
                continue
            gy_span = gy_offset_by_map.get(ni.map_id)
            if not gy_span:
                continue
            g_start, g_count = gy_span
            ws = world_sizes[ni.map_id]
            best_gy = g_start
            best_gy_d = yard_distance(ni.pos, gy_list[g_start], ws)
            for g_idx in range(g_start + 1, g_start + g_count):
                d_g = yard_distance(ni.pos, gy_list[g_idx], ws)
                if d_g < best_gy_d:
                    best_gy_d = d_g
                    best_gy = g_idx
            death_skip_gy[i] = best_gy
            gy_pos = gy_list[best_gy]
            for j, nj in enumerate(nodes):
                if i == j or nj.map_id != ni.map_id:
                    continue
                d_after_res = yard_distance(gy_pos, node_pos[j], ws)
                death_skip_yards[i][j] = d_after_res
                death_skip_time[i][j] = DEATH_SKIP_OVERHEAD_SEC + (d_after_res / RUN_SPEED_YDS_PER_SEC)

    (
        has_timed_quests,
        has_stay_alive,
        num_timed_quests,
        node_timed_slot,
        node_time_limit,
        node_stay_alive_delta,
    ) = _build_timing_arrays(nodes)

    return QuestGraph(
        map_id=primary_map_id,
        world_size=primary_world_size,
        quests=active_quests,
        nodes=nodes,
        hub_centers=hub_centers,
        preds=preds,
        succs=succs,
        or_preds=or_preds,
        or_succs=or_succs,
        ancestors=ancestors,
        descendants=descendants,
        travel_time=travel_time,
        yard_dist=yard_dist,
        camp_overlap=camp_overlap,
        node_lookup=node_lookup,
        graveyards=gy_list,
        death_skip_gy=death_skip_gy,
        death_skip_time=death_skip_time,
        death_skip_yards=death_skip_yards,
        hub_names=hub_names,
        hub_overrides=hub_ov_list,
        has_timed_quests=has_timed_quests,
        has_stay_alive=has_stay_alive,
        num_timed_quests=num_timed_quests,
        node_timed_slot=node_timed_slot,
        node_time_limit=node_time_limit,
        node_stay_alive_delta=node_stay_alive_delta,
    )
