# Compiled Guide Specification (WoW: Forever)

This document defines the contract between the **offline guide compilation pipeline** and the **in-game WoW: Forever addon** (Interface `16001`).

The machine-readable schema for the intermediate JSON representation lives in [guide-schema.json](file:///home/james/Projects/wow-levelling-guide/specs/guide-schema.json).

---

## 1. Architecture Overview

```
QuestieDB (Forever) + Wago DB2s
        │
        ▼
  SQLite World DB          (normalized quests, NPCs, items, objects, spawns, XP, maps)
        │
        ▼
  Guide Compiler           (route builder / optimizer + task merger + waypoint resolver)
        │
        ▼
  Guide IR (.json)         (validated against specs/guide-schema.json)
        │
        ▼
  Lua Emitter              (deterministic serialization → addon/Guides/<id>.lua)
        │
        ▼
  In-Game Addon (16001)    (zero DB dependencies; displays next N steps + arrow)
```

**Design principle:** Resolve all static facts offline (quest names, NPC names, `uiMapID`, normalized coordinates, overlap centroids, prerequisite chains). The in-game addon only reads the compiled Lua table and evaluates live character state.

---

## 2. Core Data Model

### 2.1 Guide
A **Guide** represents one contiguous levelling segment (typically one zone or level bracket, e.g. `alliance_elwynn_01_12`), chained to the next segment via `nextGuide`.

* **Filtering:** `faction`, `races`, and `classes` determine which guides appear in the addon's guide picker for the current character.
* **Provenance (`meta`):** Records target `gameBuild`, `interfaceVersion`, `questieDbCommit`, and `compiledAt` for debugging and stale-guide warnings.

### 2.2 Step
A **Step** is one UI card in the "next few steps" list and one logical stop in the route (a quest hub, mob camp, travel hop, or grind checkpoint).

* Contains 1 or more **Tasks**.
* Has an optional primary `waypoint` driving the directional arrow.
* Supports an optional `note` displayed inline under the step's tasks, plus optional `noteOnComplete = true` to echo carry-forward reminders (e.g. deferred split-objective quests, timed/stay-alive warnings) to chat when the step completes and advances.
* Auto-advances when all **applicable, non-optional** tasks are complete (or when `onlyIf` evaluates to false).
* Supports `sticky = true` (+ optional `unstickAt = "<stepId>"`) for background/along-the-way objectives that pin in the UI across multiple normal steps until finished.

### 2.3 Task
A **Task** is an atomic, checkable objective inside a Step.

* Supports optional task-level `onlyIf` (so class/race/prereq-specific quests merged into a shared camp can be skipped without affecting sibling tasks).
* Supports optional task-level `waypoint` for arrow refinement in merged steps.

---

## 3. Coordinates & Arrow Resolution

### 3.1 Coordinate Conventions
* All waypoints use Blizzard **`uiMapID`** (integer) and normalized **`x`, `y` in `[0.0, 1.0]`** (4 decimal places in emitted Lua, matching `C_Map.GetPlayerMapPosition` with zero runtime scaling).
* QuestieDB's `0–100` percentages are divided by `100` during compilation, and `areaID`s are mapped to Forever `uiMapID`s via `support/Forever/Zones/areaIdToUiMapId.lua`.
* `radius` is expressed in **yards** (default `15`). Distance in yards is computed from map-size bounds (using `C_Map.GetMapWorldSize(mapId)` at runtime).

### 3.2 Arrow Target Selection & Effort Labels (Task Merging Support)
For the current active Step, the addon chooses the arrow target in this priority order:

1. **Multiple incomplete tasks remain:**
   * If all incomplete tasks are hub tasks (`accept` / `turnin` / `train` / vendor `item`), target the nearest incomplete hub task.
   * Otherwise (merged camp), use `step.waypoint` (precomputed by the compiler as the **overlap centroid** of the merged tasks' spawn clouds) and aggregate the remaining tasks' effort labels (`arrowLabel`).
   * If `step.waypoint.spots` is present, point to the spot nearest to the player.
2. **Exactly one incomplete task remains (and it defines `task.waypoint` or `task.objectiveWaypoints`):**
   * Switch the arrow to the nearest unfinished `objectiveWaypoints` entry (with its `objectiveArrowLabels` effort label) or `task.waypoint` (with `task.arrowLabel`).
3. **Fallback:**
   * Use `step.waypoint` (or the first incomplete task's `waypoint` if `step.waypoint` is nil).
   * If neither has a waypoint, hide the arrow for that step.

Arrow text and non-hub step summary titles (active header and `Next:` previews) are phrased by **effort** (what the player physically does at the waypoint, e.g. `"Kill Murlocs"`, `"Loot Milly's Harvest"`, `"Talk to Captain Danuvin"`, `"Turn in to Marshal McBride"`) rather than by outcome/quest name.

---

## 4. Predicates (`onlyIf`) & Out-of-Order Resilience

Both Steps and Tasks accept an optional `onlyIf` predicate. Every present clause is AND-ed; arrays inside `races` / `classes` are OR-ed:

| Field | Condition (must hold for step/task to apply) |
| --- | --- |
| `races` | Player's race token (`UnitRace("player")` 2nd return) is in list. |
| `classes` | Player's class token (`UnitClass("player")` 2nd return, TitleCase) is in list. |
| `questsCompleted` | Every `questId` satisfies `C_QuestLog.IsQuestFlaggedCompleted(questId)`. |
| `questsNotCompleted` | No `questId` satisfies `C_QuestLog.IsQuestFlaggedCompleted(questId)`. |
| `questsActive` | Every `questId` satisfies `C_QuestLog.IsOnQuest(questId)`. |
| `minLevel` | `UnitLevel("player") >= minLevel`. |
| `maxLevel` | `UnitLevel("player") <= maxLevel` (for `complete` / `turnin` tasks, or helper tasks with `parentQuestId`, bypassed if `C_QuestLog.IsOnQuest(questId or parentQuestId)` is true so quests already in the player's log are still finished). |
| `skills` | Every `{ id?, name, minRank? }` entry is satisfied by the player's current profession/skill rank (`>= minRank or 1`), checked via `GetProfessions`/`GetProfessionInfo` or `GetNumSkillLines`/`GetSkillLineInfo`. |

**Out-of-order safety rules:**
* If a Step's `onlyIf` is false → step is silently skipped.
* If all non-optional Tasks in a Step are skipped (via task `onlyIf`) or already complete → step auto-advances immediately.
* By default, the compiler emits `onlyIf.maxLevel` on quest tasks using the Classic WoW grey-quest threshold (`GetQuestGreenRange`) computed from the highest `quest_level` in the quest's downstream chain (so grey prereqs that unlock non-grey follow-ups are kept). Completionist / rep guides can disable this with `--include-grey`.
* For `type = "complete"` where the player is **neither on `questId` nor has completed it**:
  * Do **not** silently mark it done (the player may have forgotten to pick it up); instead display it dimmed as *"Not on quest"* with a manual click-to-skip button, **unless** the task's `onlyIf.questsCompleted` / `onlyIf.questsActive` already skips it.

---

## 5. Runtime Completion Contract (WoW: Forever Interface `16001`)

All checks use standard, non-restricted open-world APIs (no combat-state or "Secrets"-restricted calls):

| Task `type` | Live Completion Check | Relevant Events |
| --- | --- | --- |
| `accept` | `C_QuestLog.IsOnQuest(q)` or `C_QuestLog.IsQuestFlaggedCompleted(q)` | `QUEST_ACCEPTED`, `QUEST_LOG_UPDATE` |
| `complete` | `C_QuestLog.IsQuestFlaggedCompleted(q)` or (if `objIndex` nil: `C_QuestLog.IsComplete(q)`) or (`C_QuestLog.GetQuestObjectives(q)[objIndex].finished == true`) | `QUEST_LOG_UPDATE`, `UNIT_QUEST_LOG_CHANGED` |
| `turnin` | `C_QuestLog.IsQuestFlaggedCompleted(q)` (or for `repeatable = true` helper subquests: turned in this session via `QUEST_TURNED_IN`, or `parentQuestId` already satisfied) | `QUEST_TURNED_IN`, `QUEST_LOG_UPDATE` |
| `goto` | Player on `waypoint.mapId` and yard distance `<= waypoint.radius` | Throttled `OnUpdate` (~0.2s) |
| `xp` | `UnitLevel("player") > level` or (`UnitLevel("player") == level` and `UnitXP("player") >= (xp or 0)`) | `PLAYER_XP_UPDATE`, `PLAYER_LEVEL_UP` |
| `item` | `C_Item.GetItemCount(itemId) >= count` (or owning `questId` / `parentQuestId` already completed or satisfied) | `BAG_UPDATE_DELAYED`, `QUEST_TURNED_IN` |
| `home` | `GetBindLocation() == subzone` | `HEARTHSTONE_BOUND`, `PLAYER_ENTERING_WORLD` |
| `hearth` | `C_Map.GetBestMapForUnit("player") == destMapId` (and if `subzone` set, `GetSubZoneText() == subzone` or `GetZoneText() == subzone`) | `ZONE_CHANGED_NEW_AREA`, `ZONE_CHANGED` |
| `fp` | `UI_INFO_MESSAGE` matches new flight path while near `npcId` / `waypoint`, or manual check | `UI_INFO_MESSAGE`, `TAXIMAP_OPENED` |
| `fly` | `C_Map.GetBestMapForUnit("player") == destMapId` and `not UnitOnTaxi("player")` | `ZONE_CHANGED_NEW_AREA`, `PLAYER_CONTROL_GAINED` |
| `train` | Auto-complete when `lastTrainedLevel` (saved on `TRAINER_CLOSED`) is `>= max(onlyIf.minLevel or 0, floor(UnitLevel("player") / 2) * 2)`, or on `TRAINER_CLOSED` / manual click | `TRAINER_CLOSED`, `PLAYER_LEVEL_UP` |
| `note` | Manual click-to-check | User click |

**Manual override:** Every step and task can always be manually checked/skipped in the UI (persisted per-character in `SavedVariablesPerCharacter` keyed by `guideId` + `stepId`).

---

## 6. Compiler Task-Merging Rules

When compiling raw objectives into Steps, the offline compiler merges `complete` tasks into a shared Step when **both quests can be active simultaneously** and either:

1. **Exact Entity Overlap:** Target `npcId`s / `objectId`s (resolved via `quest.objectives` + `item.npcDrops` / `item.objectDrops`) intersect.
   * Merged expected kills = `max(expectedKills_A, expectedKills_B)` rather than sum.
2. **Spatial Overlap:** Spawn clusters on the same `uiMapID` overlap within a configurable merge radius (default `100` yards).
   * `step.waypoint` is set to the centroid of the overlapping spawn subset; each task retains its own `task.waypoint` for post-completion arrow handoff.
3. **Stretched / Corridor Overlap (`sticky`):** If a quest's target spawns span across 3+ consecutive steps (e.g. road mobs), emit it as a `sticky = true` step with `unstickAt` set to the step before turn-in rather than inflating a single step.

---

## 7. Lua Artifact Emitter Contract

Each validated JSON IR file compiles to one standalone Lua file:

* **Output path:** `addon/Guides/<guide.id>.lua`
* **Entry point:** Calls `local _, ns = ...; ns.RegisterGuide({ ... })` (no global namespace pollution).
* **Deterministic output:**
  * Keys emitted in canonical field order (`schemaVersion`, `id`, `title`, `faction`, `races`, `classes`, `minLevel`, `maxLevel`, `nextGuide`, `meta`, `steps`).
  * `null` / `false` default fields (`optional = false`, `sticky = false`, `races = nil`) are **omitted** to keep artifacts compact.
  * Coordinates formatted to 4 decimal places (`0.4210` → `0.421`).
  * Strings escaped cleanly for Lua double-quoted literals (`\`, `"`, `\n`).
* **TOC registration:** The build step updates (or generates) the guide file list in `addon/GuideAddon.toc`.

### Example Emitted Lua

```lua
-- Auto-generated by guide-compiler. Do not edit by hand.
local _, ns = ...

ns.RegisterGuide({
  schemaVersion = 1,
  id = "alliance_zephras_01_12",
  title = "Zephras Isle (1-12)",
  faction = "Alliance",
  minLevel = 1,
  maxLevel = 12,
  meta = {
    gameBuild = "1.60.1",
    interfaceVersion = 16001,
    compiledAt = "2026-12-28T10:00:00Z",
  },
  steps = {
    {
      id = "s014",
      title = "Fellwhisker Den",
      waypoint = {
        mapId = 2521,
        x = 0.421,
        y = 0.612,
        spots = { { 0.421, 0.612 }, { 0.438, 0.595 } },
      },
      tasks = {
        {
          type = "complete",
          questId = 90001,
          objIndex = 1,
          label = "Kill Fellwhisker Puppies",
          waypoint = { mapId = 2521, x = 0.421, y = 0.612 },
        },
        {
          type = "complete",
          questId = 90002,
          objIndex = 1,
          label = "Loot Puppy Tails",
          waypoint = { mapId = 2521, x = 0.438, y = 0.595 },
        },
      },
    },
  },
})
```
