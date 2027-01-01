# Graph-Based SOP Routing Architecture

This document captures the theoretical formulation, compiler pipeline design, solver algorithm, and benchmark results for the deterministic **Sequential Ordering Problem (SOP)** routing backend in `pipeline/compile/`.

---

## 1. Theoretical Formulation

Modeling a WoW zone as a graph—where quest interactions are **nodes (vertices)** $V$, travel between them are **weighted edges** $E$, and zones are **subgraphs**—is a strong fit, but textbook Traveling Salesperson Problem (TSP) does not capture four core WoW mechanics. Each maps directly to a well-studied TSP generalization:

| WoW Mechanic | Why Plain TSP Fails | Formal Problem Extension |
| --- | --- | --- |
| **Quest lifecycles & hub revisits** | Physical NPCs/hubs are visited multiple times (e.g. Goldshire at lvl 5, 7, 9), and quests require `Accept -> Objective -> TurnIn` + prereq chains. | **Sequential Ordering Problem (SOP):** Nodes are *quest events*, not physical NPCs, with a precedence DAG $E_{\text{prec}}$. Co-located hub events have `0` travel cost between them. |
| **Mob spawn clouds & quest stacking** | An objective ("Kill 10 Kobolds") is a *set of spawn clusters*, and overlapping active quests can be completed simultaneously. | **Generalized TSP (GTSP) + Synergy:** Consecutive overlapping camp nodes incur `0` extra travel and a **65% combat work-time discount** (approximating $\max(t_a, t_b)$ instead of $t_a + t_b$). |
| **Quest log cap & level gating** | Accepting adds `+1` to the 20-quest log; turning in frees `-1` and awards XP that unlocks higher `required_level` quests. | **Resource-Constrained Pickup-and-Delivery (PDP):** State-dependent penalties along the tour prefix for quest-log overflow and level deficits. |
| **Timed & fail-on-death quests** | Timed quests expire if the solver detours after `Accept`, and `STAY_ALIVE` quests fail on Spirit Healer death-skips. | **Time-Window & Resource Constraints:** Cumulative wall-clock timer check between `Accept` and `TurnIn` (`timed_quests.json` + text fallback) and death-skip blocking while any `quest_flags & 1` quest is active. |
| **Death-skips, hearths, flight paths** | Dying at a far combat camp teleports you to a Spirit Healer, which is one-way and state-dependent (Rez Sickness). | **Asymmetric / Directed Shortcut Edges:** Directed edges $w_{\text{death}}(u \to v)$ valid only out of combat nodes when `level <= 10` or no combat follows. |

---

## 2. Compiler Pipeline

The SOP backend decomposes routing into four explicit passes while preserving the existing Guide IR contract ([compiled-guide-spec.md](../specs/compiled-guide-spec.md)) and requiring **zero changes** to the in-game Lua addon ([Engine.lua](../addon/Engine.lua)):

```mermaid
flowchart LR
    DB["forever.sqlite\n(Quests, Spawns, Spirit Healers)"]
    G["Pass 1: graph.py\nEvent DAG + Yard Matrix\n+ Death-Skip Edges"]
    S["Pass 2: solver.py\nMulti-Start + Local Search\n(Or-opt, 2-opt, 1-opt) + ILS"]
    L["Pass 3: lower.py\nHub Batching, Camp Merging,\nDeath-Skip & Trainer Injection"]
    E["Pass 4: emitter.py\nGuide IR JSON -> Lua 5.1"]

    DB --> G --> S --> L --> E
```

### Pass 1: Event Graph Builder ([graph.py](../pipeline/compile/graph.py))
* **Exclusion resolution:** Mutually exclusive quests (`exclusive_to`) are resolved deterministically by keeping the higher `chain_xp` quest (tie-breaking on `quest_level`, `id`).
* **Event nodes:** Each quest emits up to four event kinds:
  * `accept` (hub node, `+1` quest log) or `item_accept` (combat mob-drop starter, `+1` quest log)
  * `camp` (outdoor objective cluster)
  * `vendor` (hub vendor purchase, if applicable)
  * `turnin` (hub node, `-1` quest log, awards `xp`)
* **Hub clustering:** All hub coordinates (`accept`, `vendor`, `turnin`) within `HUB_MERGE_DIST` (`0.035` normalized units) are grouped via connected components into deterministic `hub_id` clusters. Events sharing a `hub_id` have `0.0s` travel cost between them.
* **Precedence DAG:**
  * Hard AND edges (`preds` / `succs`): intra-quest lifecycle (`Accept -> Camp/Vendor -> TurnIn`), `prereq_group`, single-element `prereq_single`, and breadcrumb ordering (`Accept(breadcrumb) -> Accept(target)`).
  * OR-precedence groups (`or_preds` / `or_succs`): multi-element `prereq_single` where *at least one* predecessor's `TurnIn` must precede `Accept`.
  * Cycle guard: DFS back-edge removal protects against malformed DB loops.
* **Metric:** Normalized `(x, y)` coordinates are scaled to real yards using per-zone `MAP_WORLD_SIZES` (defaulting to a 3:2 aspect ratio, `2400 x 1600` yds) and divided by Classic base run speed (`7.0 yds/s`) to produce an $N \times N$ travel-time matrix in seconds.
* **Camp overlap adjacency:** Two `camp`/`item_accept` nodes overlap if they share target NPCs, share target objects, or their centroids are within `CAMP_MERGE_DIST` (`0.055`).

### Pass 2: Deterministic SOP Solver ([solver.py](../pipeline/compile/solver.py))

#### Objective Function
Every tour $\pi = [v_0, \dots, v_{n-1}]$ is evaluated in a single $O(n)$ forward pass, with all terms expressed in **seconds**:

$$\text{Cost}(\pi) = T_{\text{travel}}(\pi) + T_{\text{work}}(\pi) + H(\pi) \cdot c_{\text{hub}} + P_{\text{level}}(\pi) + P_{\text{log}}(\pi) + P_{\text{timed}}(\pi)$$

* $T_{\text{travel}}$: Sum of directed edge travel times between consecutive distinct hubs/camps (using death-skip shortcut time where valid and cheaper).
* $T_{\text{work}}$: Node execution time (`2s` NPC, `45s + 20s*(extra_objs)` camp, `25s` item-accept); consecutive overlapping camp nodes pay `0.35x` work time (65% synergy discount).
* $H(\pi) \cdot c_{\text{hub}}$: `10.0s` fixed overhead per distinct hub visit, incentivizing the solver to coalesce multiple turn-ins/accepts into fewer hub trips.
* $P_{\text{level}}$: Soft penalties simulating XP (`1.35 * quest_xp` on turn-in) and `sim_level` along $\pi$:
  * `400s` per level below `req_level - 1` on accept.
  * `55s` per level above `sim_level + 2` on camp (`27.5s` above `sim_level + 3` on accept).
* $P_{\text{log}}$: `500s` per active quest above the 20-quest log cap.
* $P_{\text{timed}}$: Wall-clock deadline penalty (`1000s + 5s/s` overflow) when projected elapsed time between `Accept` and `TurnIn` exceeds `0.85 * time_limit_sec` (resolved via [timed_quests.py](../pipeline/compile/timed_quests.py) / [timed_quests.json](../pipeline/compile/timed_quests.json)). Death-skip edges are also disabled while any `STAY_ALIVE` (`quest_flags & 1`) quest is active.

#### Search Strategy
1. **Multi-start topological construction:** Identifies up to 6 distinct lowest-level starting hubs (hubs with a precedence-free `accept`) and builds a greedy nearest-neighbor precedence-feasible tour from each.
2. **Multi-neighborhood local search** (exact AND/OR precedence bounds computed per move):
   * **Logical-Stop Or-opt:** Partitions $\pi$ into contiguous logical stops (same-hub runs and overlapping-camp runs) and relocates 1-stop and 2-stop blocks to any precedence-feasible stop boundary.
   * **Stop-Level 2-opt:** Reverses contiguous sequences of logical stops whenever no cross-stop precedence edge is inverted, untangling crossing loops.
   * **1-opt Relocate:** Relocates individual nodes—specifically pulling `accept`/`turnin` nodes into earlier/later visits of the same hub and moving `camp` nodes next to overlapping camps.
3. **Deterministic Iterated Local Search (ILS):** Applies 12 iterations of seeded (`seed=42`) precedence-feasible block perturbations followed by local search, keeping the lowest-cost feasible tour.

### Pass 3: Lowering to Guide IR ([lower.py](../pipeline/compile/lower.py))
* Consecutive events in the same `hub_id` lower into a single `Hub` step (preserving valid intra-hub `turnin -> follow-up accept` order) with opportunistic dungeon quest pickups and class trainer tasks attached.
* Consecutive overlapping `camp`/`item_accept` events lower into a merged camp step with `overlap_waypoint()`.
* Selected death-skip transitions emit a `Death-Skip to Graveyard` step (`type = "goto"`, radius `40` yds) at the Spirit Healer coordinates.

---

## 3. Death-Skip Shortcut Edges

Graveyards are loaded from `npc_spawns` for Spirit Healer (`npc_id = 6491`, 84 Classic spawns in `build/forever.sqlite`, deduplicated within `0.02`).

* **Directed & combat-origin only:** Death-skip edges exist only *out of* `camp` and `item_accept` nodes (where hostile mobs can kill the player), never out of friendly hubs.
* **Edge cost:**
  $$w_{\text{death}}(u \to v) = 25\text{s (die + release + res)} + \frac{\text{dist}_{\text{yds}}(\text{GY}(u), v)}{7.0}$$
  Taken only when $w_{\text{death}}(u \to v) + 15\text{s} < w_{\text{walk}}(u \to v)$.
* **Resurrection Sickness rules:**
  * **Level $\le 10$:** Zero Rez Sickness in Classic/Forever—allowed anywhere. If combat follows later in the tour, the lowered step carries `onlyIf = { maxLevel = 10 }` so level 11+ players automatically skip it in [Engine.lua](../addon/Engine.lua).
  * **Level $> 10$:** Allowed **only when no combat follows** in the tour (`idx > last_combat_pos`, i.e., only non-combat hub turn-ins/accepts/vendors remain). No `maxLevel` guard is emitted since Rez Sickness has no combat impact.

### Known Data Gaps for Death-Skips
1. **Custom Forever zones:** Zones not yet populated with `npc_id = 6491` in QuestieDB (e.g. Zephras Isle `2521`) currently have 0 graveyards and cleanly emit 0 death-skips.
2. **Contested-zone faction ownership:** All `6491` spawns share `friendly_to_faction = 'AH'`. Contested zones (Barrens, Ashenvale, STV, etc.) need faction-to-graveyard ownership from `WorldSafeLocs` / `game_graveyard_zone` before enabling death-skips there.
3. **Subzone overrides & border skips:** Nearest-GY Voronoi is exact for 1-GY zones and approximate near Voronoi boundaries in multi-GY zones; cross-zone border skips require subzone-to-graveyard tables.

---

## 4. Usage & Benchmark Results

### CLI Usage
```bash
# Run SOP solver on a zone
python3 pipeline/compile/compiler.py \
    --map-id 1429 --faction Alliance --race Human \
    --min-level 1 --max-level 12 \
    --id alliance_elwynn_01_12 --title "Elwynn Forest (1-12)" \
    --solver sop [--allow-death-skips]

# Run 3-way benchmark across all zones
python3 pipeline/compile/benchmark_solvers.py
```

### Benchmark (`greedy` vs `sop` vs `sop+ds`)
Measured on `build/forever.sqlite` (all modes complete identical quest counts and pass schema + Lua 5.1 verification):

| Zone | Mode | Steps | Hubs | Death-Skips | Quests | Walk (yds) | Delta vs Greedy | Compile Time |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Elwynn (1–12)** | greedy | 76 | 53 | 0 | 66 | 28,742 | — | 837ms |
| | sop | 60 | 39 | 0 | 66 | 18,248 | -36.5% | 3.4s |
| | sop+ds | 67 | 38 | 7 | 66 | 17,404 | **-39.4%** | 3.8s |
| **Tirisfal (1–12)** | greedy | 65 | 40 | 0 | 55 | 35,699 | — | 1.0s |
| | sop | 52 | 25 | 0 | 55 | 27,347 | -23.4% | 3.9s |
| | sop+ds | 56 | 25 | 7 | 55 | 22,887 | **-35.9%** | 4.9s |
| **Westfall (10–20)** | greedy | 44 | 34 | 0 | 32 | 20,821 | — | 1.2s |
| | sop | 42 | 31 | 0 | 32 | 20,370 | -2.2% | 3.4s |
| | sop+ds | 41 | 30 | 0 | 32 | 19,119 | **-8.2%** | 2.7s |
| **Zephras (1–12)** | greedy | 99 | 60 | 0 | 85 | 16,531 | — | 1.8s |
| | sop | 84 | 47 | 0 | 85 | 11,707 | **-29.2%** | 7.0s |
| **Duskwood (18–30)** | greedy | 71 | 48 | 0 | 55 | 51,522 | — | 548ms |
| | sop | 53 | 32 | 0 | 55 | 38,580 | **-25.1%** | 3.1s |

---

## 5. Future Extensions
* **Orienteering / Prize-Collecting:** Add quest add/drop moves to maximize `XP / total_time`, automatically skipping isolated low-XP detour quests when speed-levelling.
* **Hierarchical Multi-Zone Subgraphs:** Treat each zone (or level bracket) as a subgraph parameterized by `(entry_pos, exit_pos, start_level)` connected by border, flight path, boat, and hearthstone edges for end-to-end 1–60 routing.
* **Hearthstone Cooldown Edges:** Model Hearthstone as a state-dependent teleport edge (`bind_location`) with a 3600s simulated cooldown tracker in `evaluate_tour`.
* **Nav-Mesh / Road Distance Matrix:** Swap Euclidean `yard_dist` in `graph.py` for shortest-path distances over a coarse terrain/road graph without changing `solver.py` or `lower.py`.
