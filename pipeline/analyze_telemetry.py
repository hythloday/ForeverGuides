#!/usr/bin/env python3
"""Analyze WoW ForeverGuide SavedVariables telemetry to calibrate compiler heuristics
and extract implicit terrain features (cliff jump-downs, cave entrances, obstacles).

Usage:
    python3 pipeline/analyze_telemetry.py /path/to/WTF/Account/<ACCT>/SavedVariables/ForeverGuide.lua
    python3 pipeline/analyze_telemetry.py run1.lua run2.lua --export-json build/telemetry_summary.json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# Minimum schema version accepted by default (v2 fixes arrival, step kind,
# boundary XP, combat kill, and idle-backfill bugs from v1).
MIN_SCHEMA_VERSION = 2

# Minimum unbiased airborne duration (seconds) to classify an IsFalling span as a
# genuine cliff drop rather than a normal flat-ground jump (~0.8s -> 0.5-1.0s at 0.5s poll).
CLIFF_DROP_MIN_DUR_SEC = 1.5

# Minimum hub step samples required before emitting an OLS regression fit
HUB_OLS_MIN_SAMPLES = 4

# Track flag bits (must match addon/Telemetry.lua)
FLAG_FALLING = 1
FLAG_INDOORS = 2
FLAG_SWIMMING = 4
FLAG_COMBAT = 8
FLAG_GHOST = 16
FLAG_MOUNTED = 32
FLAG_STATE_FLIP = 64
FLAG_TURN = 128

# Current hand-set compiler defaults for side-by-side comparison
COMPILER_DEFAULTS = {
    "RUN_SPEED_YDS_PER_SEC": 7.0,
    "TIMED_TRAVEL_CLOCK_MULT": 1.30,
    "WORK_TIME_NPC": 2.0,
    "HUB_VISIT_OVERHEAD_SEC": 10.0,
    "WORK_TIME_CAMP_BASE": 45.0,
    "WORK_TIME_CAMP_PER_EXTRA_OBJ": 20.0,
    "TIMED_CAMP_CLOCK_MULT": 3.5,
    "CAMP_OVERLAP_WORK_MULT": 0.35,
    "XP_MULT": 1.35,
    "CAMP_DIFFICULTY_PENALTY_SEC": 55.0,
    "DEATH_SKIP_OVERHEAD_SEC": 25.0,
    "DROP_KILL_SEC": 30.0,
}


# ---------------------------------------------------------------------------
# Safe pure-Python WoW SavedVariables Lua literal parser
# ---------------------------------------------------------------------------

class LuaParseError(ValueError):
    pass


class _LuaParser:
    def __init__(self, text: str) -> None:
        self.s = text
        self.n = len(text)
        self.i = 0

    def _skip_ws(self) -> None:
        s, n = self.s, self.n
        while self.i < n:
            ch = s[self.i]
            if ch in " \t\r\n":
                self.i += 1
            elif ch == "-" and self.i + 1 < n and s[self.i + 1] == "-":
                # Line comment (or block comment --[[ ... ]])
                self.i += 2
                if self.i + 1 < n and s[self.i : self.i + 2] == "[[":
                    end = s.find("]]", self.i + 2)
                    self.i = n if end == -1 else end + 2
                else:
                    nl = s.find("\n", self.i)
                    self.i = n if nl == -1 else nl + 1
            else:
                break

    def _peek(self) -> str:
        self._skip_ws()
        return self.s[self.i] if self.i < self.n else ""

    def parse_assignments(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        while True:
            self._skip_ws()
            if self.i >= self.n:
                break
            name = self._parse_ident()
            self._skip_ws()
            if self.i >= self.n or self.s[self.i] != "=":
                raise LuaParseError(f"Expected '=' after {name!r} at pos {self.i}")
            self.i += 1
            out[name] = self._parse_value()
            self._skip_ws()
            if self.i < self.n and self.s[self.i] == ";":
                self.i += 1
        return out

    def _parse_ident(self) -> str:
        self._skip_ws()
        start = self.i
        while self.i < self.n and (self.s[self.i].isalnum() or self.s[self.i] == "_"):
            self.i += 1
        if self.i == start:
            raise LuaParseError(f"Expected identifier at pos {self.i}: {self.s[self.i : self.i + 20]!r}")
        return self.s[start : self.i]

    def _parse_string(self) -> str:
        quote = self.s[self.i]
        self.i += 1
        chars: list[str] = []
        while self.i < self.n:
            ch = self.s[self.i]
            self.i += 1
            if ch == quote:
                return "".join(chars)
            if ch == "\\" and self.i < self.n:
                esc = self.s[self.i]
                self.i += 1
                if esc == "n":
                    chars.append("\n")
                elif esc == "r":
                    chars.append("\r")
                elif esc == "t":
                    chars.append("\t")
                elif esc in ("\\", '"', "'"):
                    chars.append(esc)
                elif esc.isdigit():
                    digits = esc
                    for _ in range(2):
                        if self.i < self.n and self.s[self.i].isdigit():
                            digits += self.s[self.i]
                            self.i += 1
                        else:
                            break
                    chars.append(chr(int(digits)))
                else:
                    chars.append(esc)
            else:
                chars.append(ch)
        raise LuaParseError("Unterminated string literal")

    def _parse_number(self) -> int | float:
        start = self.i
        if self.s[self.i] in "+-":
            self.i += 1
        is_float = False
        while self.i < self.n and self.s[self.i].isdigit():
            self.i += 1
        if self.i < self.n and self.s[self.i] == ".":
            is_float = True
            self.i += 1
            while self.i < self.n and self.s[self.i].isdigit():
                self.i += 1
        if self.i < self.n and self.s[self.i] in "eE":
            is_float = True
            self.i += 1
            if self.i < self.n and self.s[self.i] in "+-":
                self.i += 1
            while self.i < self.n and self.s[self.i].isdigit():
                self.i += 1
        tok = self.s[start : self.i]
        return float(tok) if is_float else int(tok)

    def _parse_table(self) -> list[Any] | dict[Any, Any]:
        assert self.s[self.i] == "{"
        self.i += 1
        entries: list[tuple[Any, Any, bool]] = []
        seq_idx = 1
        while True:
            ch = self._peek()
            if ch == "}":
                self.i += 1
                break
            if not ch:
                raise LuaParseError("Unterminated table")

            if ch == "[":
                self.i += 1
                key = self._parse_value()
                if self._peek() != "]":
                    raise LuaParseError(f"Expected ']' at pos {self.i}")
                self.i += 1
                if self._peek() != "=":
                    raise LuaParseError(f"Expected '=' after table key at pos {self.i}")
                self.i += 1
                val = self._parse_value()
                entries.append((key, val, True))
            else:
                # Could be `ident = value` or positional `value`
                saved = self.i
                if ch.isalpha() or ch == "_":
                    ident = self._parse_ident()
                    if self._peek() == "=":
                        self.i += 1
                        val = self._parse_value()
                        entries.append((ident, val, True))
                    else:
                        self.i = saved
                        val = self._parse_value()
                        entries.append((seq_idx, val, False))
                        seq_idx += 1
                else:
                    val = self._parse_value()
                    entries.append((seq_idx, val, False))
                    seq_idx += 1

            sep = self._peek()
            if sep in (",", ";"):
                self.i += 1

        if not entries:
            return []
        # Convert pure 1..K integer-keyed tables into Python lists
        keys = [k for k, _, _ in entries]
        if all(isinstance(k, int) for k in keys) and keys == list(range(1, len(keys) + 1)):
            return [v for _, v, _ in entries]
        return {k: v for k, v in ((k, v) for k, v, _ in entries)}

    def _parse_value(self) -> Any:
        ch = self._peek()
        if not ch:
            raise LuaParseError("Unexpected EOF")
        if ch == "{":
            return self._parse_table()
        if ch in ('"', "'"):
            return self._parse_string()
        if ch in "+-" or ch.isdigit():
            return self._parse_number()
        ident = self._parse_ident()
        if ident == "true":
            return True
        if ident == "false":
            return False
        if ident == "nil":
            return None
        raise LuaParseError(f"Unexpected identifier {ident!r} at pos {self.i}")


def load_saved_variables(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    parsed = _LuaParser(text).parse_assignments()
    tdb = parsed.get("ForeverGuideTelemetryDB")
    if not isinstance(tdb, dict):
        raise ValueError(f"No ForeverGuideTelemetryDB table found in {path}")
    return tdb


# ---------------------------------------------------------------------------
# Track point decoding & terrain feature extraction
# ---------------------------------------------------------------------------

def parse_track_point(raw: str) -> dict[str, Any] | None:
    parts = raw.split(",")
    if len(parts) < 7:
        return None
    try:
        return {
            "t": float(parts[0]),
            "x": int(parts[1]) / 10000.0,
            "y": int(parts[2]) / 10000.0,
            "wx": float(parts[3]) if parts[3] != "" else None,
            "wy": float(parts[4]) if parts[4] != "" else None,
            "spd": float(parts[5]),
            "flags": int(parts[6]),
        }
    except ValueError:
        return None


def _pt_dist(a: dict[str, Any], b: dict[str, Any], world_w: float, world_h: float) -> float:
    if a["wx"] is not None and b["wx"] is not None and a["wy"] is not None and b["wy"] is not None:
        return math.hypot(b["wx"] - a["wx"], b["wy"] - a["wy"])
    return math.hypot((b["x"] - a["x"]) * world_w, (b["y"] - a["y"]) * world_h)


def extract_terrain_features(
    sessions: list[dict[str, Any]],
    map_meta: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    cliff_drops: list[dict[str, Any]] = []
    cave_entrances: list[dict[str, Any]] = []
    water_edges: list[dict[str, Any]] = []
    total_pts = 0
    total_segments = 0

    for sess in sessions:
        for seg in sess.get("tracks") or []:
            if not isinstance(seg, dict):
                continue
            pts_raw = seg.get("pts") or []
            if not pts_raw:
                continue
            total_segments += 1
            map_id = seg.get("m")
            mm = map_meta.get(map_id, {})
            w = float(mm.get("worldW") or 2400.0)
            h = float(mm.get("worldH") or 1600.0)

            pts = [p for raw in pts_raw if (p := parse_track_point(raw)) is not None]
            total_pts += len(pts)

            fall_anchor: dict[str, Any] | None = None
            fall_start_t: float | None = None
            for i, p in enumerate(pts):
                prev = pts[i - 1] if i > 0 else None
                f = p["flags"]
                pf = prev["flags"] if prev else f

                # 1. One-way cliff jump-downs (FLAG_FALLING start -> end)
                is_fall = bool(f & FLAG_FALLING)
                was_fall = bool(pf & FLAG_FALLING)
                if is_fall and not was_fall:
                    fall_anchor = prev or p
                    fall_start_t = p["t"]
                elif not is_fall and was_fall and fall_anchor is not None and fall_start_t is not None:
                    dur = round(p["t"] - fall_start_t, 2)
                    horiz = round(_pt_dist(fall_anchor, p, w, h), 1)
                    if dur >= CLIFF_DROP_MIN_DUR_SEC:
                        cliff_drops.append({
                            "mapId": map_id,
                            "from": [round(fall_anchor["x"], 4), round(fall_anchor["y"], 4)],
                            "to": [round(p["x"], 4), round(p["y"], 4)],
                            "durSec": dur,
                            "horizYds": horiz,
                        })
                    fall_anchor = None
                    fall_start_t = None

                # 2. Cave / building entrances (FLAG_INDOORS flip)
                if prev and bool(f & FLAG_INDOORS) != bool(pf & FLAG_INDOORS):
                    cave_entrances.append({
                        "mapId": map_id,
                        "dir": "enter" if (f & FLAG_INDOORS) else "exit",
                        "pos": [round(p["x"], 4), round(p["y"], 4)],
                    })

                # 3. Water entries/exits (FLAG_SWIMMING flip)
                if prev and bool(f & FLAG_SWIMMING) != bool(pf & FLAG_SWIMMING):
                    water_edges.append({
                        "mapId": map_id,
                        "dir": "enter" if (f & FLAG_SWIMMING) else "exit",
                        "pos": [round(p["x"], 4), round(p["y"], 4)],
                    })

    return {
        "segments": total_segments,
        "points": total_pts,
        "cliff_drops": cliff_drops,
        "cave_entrances": cave_entrances,
        "water_edges": water_edges,
    }


# ---------------------------------------------------------------------------
# Heuristic fitting
# ---------------------------------------------------------------------------

def _ols_slope_intercept(xs: list[float], ys: list[float]) -> tuple[float, float] | None:
    if len(xs) < 2:
        return None
    mx = statistics.mean(xs)
    my = statistics.mean(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 1e-9:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    intercept = my - slope * mx
    return intercept, slope


def _summary(vals: list[float]) -> dict[str, Any] | None:
    if not vals:
        return None
    s = sorted(vals)
    p90_idx = min(len(s) - 1, int(0.9 * len(s)))
    return {
        "n": len(s),
        "mean": round(statistics.mean(s), 2),
        "median": round(statistics.median(s), 2),
        "p90": round(s[p90_idx], 2),
    }


def analyze_telemetry(
    databases: list[dict[str, Any]],
    *,
    min_schema_version: int = MIN_SCHEMA_VERSION,
) -> dict[str, Any]:
    map_meta: dict[int, dict[str, Any]] = {}
    quest_meta: dict[int, dict[str, Any]] = {}
    sessions: list[dict[str, Any]] = []
    accepted_dbs = 0
    skipped_legacy_dbs = 0

    for tdb in databases:
        ver = tdb.get("schemaVersion")
        ver_num = int(ver) if isinstance(ver, (int, float)) else 0
        if ver_num < min_schema_version:
            skipped_legacy_dbs += 1
            continue
        accepted_dbs += 1
        for k, v in (tdb.get("mapMeta") or {}).items():
            if isinstance(v, dict):
                map_meta[int(k)] = v
        for k, v in (tdb.get("questMeta") or {}).items():
            if isinstance(v, dict):
                qid = int(k)
                merged = dict(quest_meta.get(qid) or {})
                merged.update(v)
                quest_meta[qid] = merged
        for s in tdb.get("sessions") or []:
            if isinstance(s, dict):
                sessions.append(s)

    # Accumulators
    tortuosity_all: list[float] = []
    tortuosity_by_map: dict[int, list[float]] = defaultdict(list)
    moving_speed_unmounted: list[float] = []
    eff_speed_unmounted: list[float] = []
    high_tortuosity_legs: list[dict[str, Any]] = []

    hub_x_tasks: list[float] = []
    hub_y_work: list[float] = []
    hub_work_all: list[float] = []

    camp_single_work: list[float] = []
    camp_merged_work: list[float] = []
    camp_merged_per_quest: list[float] = []

    unrested_total_xp = 0
    unrested_quest_xp = 0

    combat_dur_by_delta: dict[int, list[float]] = defaultdict(list)
    combat_deaths_by_delta: dict[int, int] = defaultdict(int)
    combat_counts_by_delta: dict[int, int] = defaultdict(int)

    ds_overheads: list[float] = []
    graveyard_obs: list[dict[str, Any]] = []
    transits_by_pair: dict[tuple[int, int, bool], list[float]] = defaultdict(list)

    drop_stats: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])  # (item, npc) -> [hits, attempts]
    arrow_errors: list[float] = []
    skipped_steps: list[dict[str, Any]] = []

    for sess in sessions:
        for st in sess.get("steps") or []:
            if not isinstance(st, dict) or st.get("partial"):
                continue
            if st.get("manualSkipped"):
                skipped_steps.append({
                    "guideId": sess.get("guideId"),
                    "stepId": st.get("stepId"),
                    "title": st.get("title"),
                })
                continue

            kind = st.get("kind")
            in_group = bool(st.get("inGroup"))
            wp = st.get("wp") or {}
            mid = wp.get("mapId")

            # Travel speed & tortuosity (skip voluntary cross-zone detours)
            euclid = st.get("travelEuclidYds")
            path_yds = st.get("travelPathYds") or 0.0
            travel_sec = st.get("travelSec") or 0.0
            avg_spd = st.get("avgMoveSpeed")
            detoured = bool(st.get("detouredMap"))
            if not detoured and euclid and euclid >= 30.0 and path_yds >= 20.0 and travel_sec >= 2.0:
                ratio = path_yds / euclid
                if 0.8 <= ratio <= 6.0:
                    tortuosity_all.append(ratio)
                    if mid is not None:
                        tortuosity_by_map[int(mid)].append(ratio)
                    if ratio >= 1.35:
                        high_tortuosity_legs.append({
                            "guideId": sess.get("guideId"),
                            "stepId": st.get("stepId"),
                            "title": st.get("title"),
                            "mapId": mid,
                            "euclidYds": euclid,
                            "pathYds": path_yds,
                            "ratio": round(ratio, 2),
                            "travelSec": travel_sec,
                        })
                if avg_spd and avg_spd <= 8.5:
                    moving_speed_unmounted.append(float(avg_spd))
                    if (st.get("travelCombatSec") or 0) == 0:
                        eff_speed_unmounted.append(euclid / travel_sec)

            # Work times (exclude group play and mixed hub+camp steps for solo baseline)
            work_sec = st.get("workSec")
            tc = st.get("taskCounts") or {}
            if not in_group and isinstance(work_sec, (int, float)) and work_sec > 0:
                if kind == "hub":
                    n_tasks = (
                        (tc.get("accept") or 0)
                        + (tc.get("turnin") or 0)
                        + (tc.get("vendor") or 0)
                        + (tc.get("train") or 0)
                    )
                    if n_tasks > 0:
                        hub_x_tasks.append(float(n_tasks))
                        hub_y_work.append(float(work_sec))
                        hub_work_all.append(float(work_sec))
                elif kind == "camp":
                    camp_single_work.append(float(work_sec))
                elif kind == "merged_camp":
                    camp_merged_work.append(float(work_sec))
                    n_comp = max(2, int(tc.get("distinctCampQuests") or tc.get("complete") or 2))
                    camp_merged_per_quest.append(float(work_sec) / n_comp)

            # Unrested solo XP ratio
            if not in_group:
                s_rest = st.get("startRested") or 0
                e_rest = st.get("endRested") or 0
                if s_rest == 0 and e_rest == 0:
                    s_lvl = st.get("startLevel")
                    e_lvl = st.get("endLevel")
                    s_xp = st.get("startXp") or 0
                    e_xp = st.get("endXp") or 0
                    s_max = st.get("startXpMax") or 0
                    if s_lvl is not None and e_lvl is not None:
                        if e_lvl == s_lvl:
                            gained = max(0, e_xp - s_xp)
                        elif e_lvl == s_lvl + 1 and s_max > 0:
                            gained = max(0, (s_max - s_xp) + e_xp)
                        else:
                            gained = 0
                        unrested_total_xp += gained
                        unrested_quest_xp += int(st.get("questXpAwarded") or 0)

        for c in sess.get("combats") or []:
            if not isinstance(c, dict) or c.get("inGroup"):
                continue
            lvl = c.get("lvl")
            tlvl = c.get("tLvl")
            dur = c.get("dur")
            if isinstance(lvl, int) and isinstance(tlvl, int) and tlvl > 0 and isinstance(dur, (int, float)):
                delta = tlvl - lvl
                combat_dur_by_delta[delta].append(float(dur))
                combat_counts_by_delta[delta] += 1
                if c.get("died"):
                    combat_deaths_by_delta[delta] += 1

        for d in sess.get("deaths") or []:
            if not isinstance(d, dict):
                continue
            if d.get("isDs") and d.get("pullSec") is not None and d.get("resSec") is not None:
                ds_overheads.append(float(d["pullSec"]) + float(d["resSec"]))
            if d.get("dm") is not None and d.get("gm") is not None:
                graveyard_obs.append({
                    "deathMap": d["dm"],
                    "deathSubzone": d.get("dsz"),
                    "deathPos": [d.get("dx"), d.get("dy")],
                    "gyMap": d["gm"],
                    "gySubzone": d.get("gsz"),
                    "gyPos": [d.get("gx"), d.get("gy")],
                    "level": d.get("lvl"),
                    "rezSick": bool(d.get("rezSick")),
                })

        for tr in sess.get("transits") or []:
            if not isinstance(tr, dict):
                continue
            fm, tm, dur = tr.get("fm"), tr.get("tm"), tr.get("dur")
            if fm is not None and tm is not None and isinstance(dur, (int, float)):
                key = (min(int(fm), int(tm)), max(int(fm), int(tm)), bool(tr.get("taxi")))
                transits_by_pair[key].append(float(dur))

        for q in sess.get("quests") or []:
            if not isinstance(q, dict):
                continue
            ev = q.get("ev")
            if ev in ("drop_hit", "drop_miss") and q.get("item") and q.get("npc"):
                key = (int(q["item"]), int(q["npc"]))
                drop_stats[key][1] += 1
                if ev == "drop_hit":
                    drop_stats[key][0] += 1
            if ev == "obj" and isinstance(q.get("ad"), (int, float)):
                arrow_errors.append(float(q["ad"]))

    # Fit hub overhead + per-NPC work time (require sufficient sample size)
    hub_fit = (
        _ols_slope_intercept(hub_x_tasks, hub_y_work)
        if len(hub_x_tasks) >= HUB_OLS_MIN_SAMPLES
        else None
    )

    # Estimate empirical camp overlap multiplier:
    # For a 2-quest merged camp: total = base * (1 + mult) => mult = (merged / single) - 1
    est_overlap_mult = None
    if camp_single_work and camp_merged_work:
        s_med = statistics.median(camp_single_work)
        m_med = statistics.median(camp_merged_work)
        if s_med > 0:
            est_overlap_mult = round(max(0.0, (m_med / s_med) - 1.0), 3)

    terrain = extract_terrain_features(sessions, map_meta)

    return {
        "schema_version_min": min_schema_version,
        "accepted_dbs": accepted_dbs,
        "skipped_legacy_dbs": skipped_legacy_dbs,
        "sessions": len(sessions),
        "map_meta": map_meta,
        "quest_meta": quest_meta,
        "travel": {
            "tortuosity_all": _summary(tortuosity_all),
            "tortuosity_by_map": {str(m): _summary(v) for m, v in sorted(tortuosity_by_map.items())},
            "moving_unmounted_yds_per_sec": _summary(moving_speed_unmounted),
            "effective_unmounted_yds_per_sec": _summary(eff_speed_unmounted),
            "high_tortuosity_legs": sorted(high_tortuosity_legs, key=lambda x: -x["ratio"])[:20],
        },
        "work": {
            "hub_work_sec": _summary(hub_work_all),
            "hub_ols_fit": (
                {
                    "n": len(hub_x_tasks),
                    "HUB_VISIT_OVERHEAD_SEC": round(max(0.0, hub_fit[0]), 2),
                    "WORK_TIME_NPC": round(max(0.0, hub_fit[1]), 2),
                }
                if hub_fit
                else None
            ),
            "camp_single_work_sec": _summary(camp_single_work),
            "camp_merged_work_sec": _summary(camp_merged_work),
            "camp_merged_per_quest_sec": _summary(camp_merged_per_quest),
            "estimated_CAMP_OVERLAP_WORK_MULT": est_overlap_mult,
        },
        "xp": {
            "unrested_total_xp": unrested_total_xp,
            "unrested_quest_xp": unrested_quest_xp,
            "estimated_XP_MULT": (
                round(unrested_total_xp / unrested_quest_xp, 3) if unrested_quest_xp > 0 else None
            ),
        },
        "combat_by_level_delta": {
            str(delta): {
                "dur_sec": _summary(durs),
                "deaths": combat_deaths_by_delta[delta],
                "death_rate": round(combat_deaths_by_delta[delta] / combat_counts_by_delta[delta], 3),
            }
            for delta, durs in sorted(combat_dur_by_delta.items())
        },
        "death_skips": {
            "overhead_sec": _summary(ds_overheads),
            "graveyard_observations": graveyard_obs,
        },
        "transits": {
            f"{a}<->{b} ({'taxi' if tx else 'walk'})": _summary(vals)
            for (a, b, tx), vals in sorted(transits_by_pair.items())
        },
        "drops": {
            f"item={item}:npc={npc}": {
                "hits": hits,
                "attempts": att,
                "rate_pct": round(100.0 * hits / att, 2) if att > 0 else 0.0,
            }
            for (item, npc), (hits, att) in sorted(drop_stats.items())
        },
        "arrow_obj_dist_yds": _summary(arrow_errors),
        "skipped_steps": skipped_steps,
        "terrain": terrain,
    }


def print_report(result: dict[str, Any]) -> None:
    print(f"=== ForeverGuide Telemetry Calibration Report ({result['sessions']} session(s)) ===\n")
    skipped_legacy = result.get("skipped_legacy_dbs") or 0
    if skipped_legacy > 0:
        print(
            f"  [Note] Skipped {skipped_legacy} legacy SavedVariables file(s) with "
            f"schemaVersion < {result.get('schema_version_min', MIN_SCHEMA_VERSION)} "
            f"(pass --include-legacy to inspect pre-migration data).\n"
        )

    print("-- Travel & Terrain --")
    tr = result["travel"]
    t_all = tr["tortuosity_all"]
    mspd = tr.get("moving_unmounted_yds_per_sec")
    spd = tr["effective_unmounted_yds_per_sec"]
    print(
        f"  Tortuosity (path/euclid): {t_all['median']}x median / {t_all['p90']}x p90 (n={t_all['n']}) "
        f"[current TIMED_TRAVEL_CLOCK_MULT={COMPILER_DEFAULTS['TIMED_TRAVEL_CLOCK_MULT']}]"
        if t_all
        else "  Tortuosity: no samples yet"
    )
    print(
        f"  Moving unmounted speed (GetUnitSpeed): {mspd['median']} yd/s median (n={mspd['n']}) "
        f"[current RUN_SPEED_YDS_PER_SEC={COMPILER_DEFAULTS['RUN_SPEED_YDS_PER_SEC']}]"
        if mspd
        else "  Moving unmounted speed: no samples yet"
    )
    print(
        f"  Effective Euclidean speed (combat-free): {spd['median']} yd/s median (n={spd['n']})"
        if spd
        else "  Effective Euclidean speed: no samples yet"
    )
    if tr["high_tortuosity_legs"]:
        print("  Top obstacle/detour legs (ratio >= 1.35x):")
        for leg in tr["high_tortuosity_legs"][:5]:
            print(f"    {leg['guideId']}:{leg['stepId']} \"{leg['title']}\" -> {leg['ratio']}x ({leg['pathYds']:.0f}/{leg['euclidYds']:.0f} yd, {leg['travelSec']}s)")

    print("\n-- Work Times & Synergy --")
    wk = result["work"]
    if wk["hub_ols_fit"]:
        fit = wk["hub_ols_fit"]
        print(
            f"  Hub fit (n={fit['n']}): overhead={fit['HUB_VISIT_OVERHEAD_SEC']}s [cur {COMPILER_DEFAULTS['HUB_VISIT_OVERHEAD_SEC']}s], "
            f"per-task={fit['WORK_TIME_NPC']}s [cur {COMPILER_DEFAULTS['WORK_TIME_NPC']}s]"
        )
    elif wk["hub_work_sec"]:
        h = wk["hub_work_sec"]
        print(f"  Hub work: median={h['median']}s, mean={h['mean']}s (n={h['n']}; need n>={HUB_OLS_MIN_SAMPLES} for OLS fit)")
    cs = wk["camp_single_work_sec"]
    cm = wk["camp_merged_work_sec"]
    if cs:
        print(f"  Single camp work: median={cs['median']}s, p90={cs['p90']}s (n={cs['n']}) [cur {COMPILER_DEFAULTS['WORK_TIME_CAMP_BASE']}s / timed x{COMPILER_DEFAULTS['TIMED_CAMP_CLOCK_MULT']}]")
    if cm:
        print(f"  Merged camp work: median={cm['median']}s, p90={cm['p90']}s (n={cm['n']})")
    if wk["estimated_CAMP_OVERLAP_WORK_MULT"] is not None:
        print(f"  Estimated CAMP_OVERLAP_WORK_MULT: {wk['estimated_CAMP_OVERLAP_WORK_MULT']} [cur {COMPILER_DEFAULTS['CAMP_OVERLAP_WORK_MULT']}]")

    print("\n-- Progression & Combat --")
    xp = result["xp"]
    if xp["estimated_XP_MULT"] is not None:
        print(f"  Unrested XP multiplier: {xp['estimated_XP_MULT']}x ({xp['unrested_total_xp']}/{xp['unrested_quest_xp']}) [cur {COMPILER_DEFAULTS['XP_MULT']}x]")
    else:
        print("  Unrested XP multiplier: no unrested quest turn-ins yet")
    if result["combat_by_level_delta"]:
        print("  Combat duration by (mobLevel - playerLevel):")
        for delta, info in result["combat_by_level_delta"].items():
            d = info["dur_sec"]
            print(f"    delta={delta:>3}: median={d['median']}s, mean={d['mean']}s (n={d['n']}, deaths={info['deaths']})")

    print("\n-- Death-Skips & Graveyards --")
    ds = result["death_skips"]
    if ds["overhead_sec"]:
        o = ds["overhead_sec"]
        print(f"  Death-skip overhead: median={o['median']}s, p90={o['p90']}s (n={o['n']}) [cur {COMPILER_DEFAULTS['DEATH_SKIP_OVERHEAD_SEC']}s]")
    print(f"  Graveyard mappings observed: {len(ds['graveyard_observations'])}")

    print("\n-- Map Metadata, Timed Quests & Transits --")
    print(f"  Maps captured: {len(result['map_meta'])}")
    for mid, mm in sorted(result["map_meta"].items()):
        print(f"    mapId={mid} ({mm.get('name', '?')}): {mm.get('worldW')} x {mm.get('worldH')} yds (cont={mm.get('cont')})")
    timed = {q: m for q, m in result["quest_meta"].items() if m.get("limitSec")}
    if timed:
        print(f"  Timed quests discovered: {len(timed)}")
        for qid, m in sorted(timed.items()):
            print(f"    questId={qid}: limitSec={m['limitSec']}")
    if result["transits"]:
        print("  Inter-zone transits:")
        for k, s in result["transits"].items():
            print(f"    {k}: median={s['median']}s (n={s['n']})")

    print("\n-- Trajectory & Implicit Terrain Features --")
    tf = result["terrain"]
    print(f"  Tracks: {tf['segments']} segments, {tf['points']} adaptive points")
    print(f"  Cliff jump-downs (IsFalling): {len(tf['cliff_drops'])}")
    print(f"  Cave/building entrances (IsIndoors): {len(tf['cave_entrances'])}")
    print(f"  Water crossings (IsSwimming): {len(tf['water_edges'])}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze ForeverGuide SavedVariables telemetry.")
    parser.add_argument("files", nargs="+", type=Path, help="Path(s) to ForeverGuide.lua SavedVariables file(s).")
    parser.add_argument("--export-json", type=Path, default=None, help="Optional path to write full JSON summary.")
    parser.add_argument(
        "--include-legacy",
        action="store_true",
        help=f"Include legacy telemetry with schemaVersion < {MIN_SCHEMA_VERSION}.",
    )
    args = parser.parse_args()

    dbs = [load_saved_variables(p) for p in args.files]
    min_ver = 0 if args.include_legacy else MIN_SCHEMA_VERSION
    result = analyze_telemetry(dbs, min_schema_version=min_ver)
    print_report(result)

    if args.export_json is not None:
        args.export_json.parent.mkdir(parents=True, exist_ok=True)
        args.export_json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote JSON summary to {args.export_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
