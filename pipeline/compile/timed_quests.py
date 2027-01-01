#!/usr/bin/env python3
"""Timed-quest and fail-on-death (STAY_ALIVE) metadata resolution.

Combines three sources of truth in priority order:
  1. Declarative per-quest overrides in timed_quests.json (covering Classic/Forever
     quests whose LimitTime is not stored in QuestieDB).
  2. Optional database limit_time column if present in forever.sqlite.
  3. Conservative fallback parsing of explicit duration phrases in objectives_text_json
     (e.g. "within 15 minutes", "before it gets cold in five minutes").

Fail-on-death (stay_alive) is derived from QuestFlags bit 0 (QUEST_FLAG_STAY_ALIVE = 1)
or an explicit stayAlive override.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_TIMED_QUESTS_PATH = Path(__file__).resolve().parent / "timed_quests.json"

# CMaNGOS / QuestieDB QuestFlags bit 0: quest fails if the player dies/releases.
QUEST_FLAG_STAY_ALIVE = 1

_WORD_TO_NUM: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "sixty": 60,
}

_NUM_PAT = r"(?P<num>\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty-five|forty|sixty)"
_UNIT_PAT = r"(?P<unit>hours?|hrs?|minutes?|mins?|seconds?|secs?)"

# Strict context patterns to avoid matching unrelated phrases (e.g. "gold for his time").
_TIMED_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"\b(?:within|in\s+under|in\s+less\s+than)\s+{_NUM_PAT}\s+{_UNIT_PAT}\b", re.IGNORECASE),
    re.compile(rf"\byou\s+(?:only\s+)?have\s+{_NUM_PAT}\s+{_UNIT_PAT}\b", re.IGNORECASE),
    re.compile(rf"\bbefore\s+[^.!?\n]{{1,60}}?\bin\s+{_NUM_PAT}\s+{_UNIT_PAT}\b", re.IGNORECASE),
    re.compile(rf"\b{_NUM_PAT}\s+{_UNIT_PAT}\s+(?:time\s+limit|remaining|to\s+complete|before)\b", re.IGNORECASE),
)


@dataclass(frozen=True)
class TimedQuestSpec:
    limit_sec: int | None = None
    stay_alive: bool = False
    name: str | None = None


def _parse_spec(raw: dict[str, Any]) -> TimedQuestSpec:
    limit_raw = raw.get("limitSec", raw.get("limit_sec"))
    limit_sec: int | None = None
    if limit_raw is not None:
        val = int(limit_raw)
        if val <= 0:
            raise ValueError(f"Timed quest limitSec must be positive (or null), got {val}")
        limit_sec = val
    stay_alive = bool(raw.get("stayAlive", raw.get("stay_alive", False)))
    name = str(raw["name"]) if raw.get("name") is not None else None
    return TimedQuestSpec(limit_sec=limit_sec, stay_alive=stay_alive, name=name)


@lru_cache(maxsize=8)
def _load_cached(resolved_path: str) -> dict[int, TimedQuestSpec]:
    p = Path(resolved_path)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"timed_quests JSON must be an object keyed by questId: {p}")
    result: dict[int, TimedQuestSpec] = {}
    for key, entry in data.items():
        if str(key).startswith("_"):
            continue
        qid = int(key)
        result[qid] = _parse_spec(entry)
    return result


def load_timed_quest_overrides(path: Path | None = None) -> dict[int, TimedQuestSpec]:
    p = (path or DEFAULT_TIMED_QUESTS_PATH).resolve()
    return _load_cached(str(p))


def _unit_to_seconds(unit: str) -> int:
    u = unit.lower()
    if u.startswith("h"):
        return 3600
    if u.startswith("m"):
        return 60
    return 1


def parse_time_limit_from_text(obj_text_json: str | None) -> int | None:
    """Extract an explicit quest time limit in seconds from objectives_text_json, if present."""
    if not obj_text_json:
        return None
    try:
        parsed = json.loads(obj_text_json)
        if isinstance(parsed, list):
            text = " ".join(part for part in parsed if isinstance(part, str))
        else:
            text = str(parsed)
    except Exception:
        text = str(obj_text_json)

    for pat in _TIMED_TEXT_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        num_tok = m.group("num").lower()
        val = int(num_tok) if num_tok.isdigit() else _WORD_TO_NUM.get(num_tok)
        if val is None or val <= 0:
            continue
        sec = val * _unit_to_seconds(m.group("unit"))
        # Sanity bounds: between 30 seconds and 12 hours
        if 30 <= sec <= 43200:
            return sec
    return None


def resolve_quest_timing(
    quest_id: int,
    quest_flags: int | None,
    obj_text_json: str | None,
    *,
    db_limit_time: int | None = None,
    overrides: dict[int, TimedQuestSpec] | None = None,
) -> tuple[int | None, bool]:
    """Resolve (time_limit_sec, stay_alive) for a quest."""
    table = load_timed_quest_overrides() if overrides is None else overrides
    spec = table.get(quest_id)
    stay_alive = bool((quest_flags or 0) & QUEST_FLAG_STAY_ALIVE)

    if spec is not None:
        return spec.limit_sec, (stay_alive or spec.stay_alive)

    if db_limit_time is not None and db_limit_time > 0:
        return int(db_limit_time), stay_alive

    return parse_time_limit_from_text(obj_text_json), stay_alive


def format_duration(seconds: int) -> str:
    """Format a timer duration concisely for player-facing step notes (e.g. '5 min', '1 hr')."""
    if seconds >= 3600 and seconds % 3600 == 0:
        hrs = seconds // 3600
        return f"{hrs} hr" if hrs == 1 else f"{hrs} hrs"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} min"
    if seconds >= 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds}s"
