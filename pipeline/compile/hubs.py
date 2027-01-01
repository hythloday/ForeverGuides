#!/usr/bin/env python3
"""Declarative per-zone hub overrides loaded from hub_overrides.json.

Allows special-casing towns, buildings, or split terrain hubs without tuning
global HUB_MERGE_DIST across all zones.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_HUB_OVERRIDES_PATH = Path(__file__).resolve().parent / "hub_overrides.json"


@dataclass(frozen=True)
class HubOverride:
    name: str
    bbox: tuple[float, float, float, float] | None = None
    circle: tuple[float, float, float] | None = None
    npc_ids: frozenset[int] = frozenset()
    sealed: bool = True

    def matches(self, pos: tuple[float, float], npc_id: int | None = None) -> bool:
        if npc_id is not None and npc_id in self.npc_ids:
            return True
        if self.bbox is not None:
            x1, y1, x2, y2 = self.bbox
            if x1 <= pos[0] <= x2 and y1 <= pos[1] <= y2:
                return True
        if self.circle is not None:
            cx, cy, r = self.circle
            if math.hypot(pos[0] - cx, pos[1] - cy) <= r:
                return True
        return False


def _parse_override(raw: dict[str, Any]) -> HubOverride:
    name = str(raw["name"])
    bbox_raw = raw.get("bbox")
    bbox: tuple[float, float, float, float] | None = None
    if bbox_raw is not None:
        if len(bbox_raw) != 4:
            raise ValueError(f"HubOverride '{name}': bbox must have 4 numbers [x1, y1, x2, y2]")
        x1, y1, x2, y2 = (float(v) for v in bbox_raw)
        bbox = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))

    circle_raw = raw.get("circle")
    circle: tuple[float, float, float] | None = None
    if circle_raw is not None:
        if len(circle_raw) != 3:
            raise ValueError(f"HubOverride '{name}': circle must have 3 numbers [cx, cy, r]")
        circle = (float(circle_raw[0]), float(circle_raw[1]), float(circle_raw[2]))

    npc_ids = frozenset(int(nid) for nid in raw.get("npcIds", raw.get("npc_ids", ())))
    sealed = bool(raw.get("sealed", True))
    return HubOverride(
        name=name,
        bbox=bbox,
        circle=circle,
        npc_ids=npc_ids,
        sealed=sealed,
    )


@lru_cache(maxsize=8)
def _load_cached(resolved_path: str) -> dict[int, tuple[HubOverride, ...]]:
    p = Path(resolved_path)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"hub_overrides JSON must be an object keyed by mapId: {p}")
    result: dict[int, tuple[HubOverride, ...]] = {}
    for map_key, entries in data.items():
        if str(map_key).startswith("_"):
            continue
        mid = int(map_key)
        result[mid] = tuple(_parse_override(entry) for entry in entries)
    return result


def load_hub_overrides(path: Path | None = None) -> dict[int, tuple[HubOverride, ...]]:
    p = (path or DEFAULT_HUB_OVERRIDES_PATH).resolve()
    return _load_cached(str(p))


def get_hub_overrides(
    map_id: int,
    overrides: dict[int, tuple[HubOverride, ...]] | None = None,
) -> tuple[HubOverride, ...]:
    table = load_hub_overrides() if overrides is None else overrides
    return table.get(map_id, ())


def find_hub_override(
    map_id: int,
    pos: tuple[float, float],
    npc_id: int | None = None,
    overrides: dict[int, tuple[HubOverride, ...]] | None = None,
) -> HubOverride | None:
    for ov in get_hub_overrides(map_id, overrides):
        if ov.matches(pos, npc_id):
            return ov
    return None


def hub_matches_point(
    map_id: int,
    hub_pos: tuple[float, float],
    pt: tuple[float, float],
    merge_dist: float,
    *,
    hub_override: HubOverride | None = None,
    pt_npc_id: int | None = None,
    overrides: dict[int, tuple[HubOverride, ...]] | None = None,
) -> bool:
    """Return True if `pt` belongs to the hub at `hub_pos` (respecting hub overrides)."""
    if hub_override is None:
        hub_override = find_hub_override(map_id, hub_pos, overrides=overrides)

    if hub_override is not None:
        if hub_override.matches(pt, pt_npc_id):
            return True
        if hub_override.sealed:
            return False

    pt_override = find_hub_override(map_id, pt, pt_npc_id, overrides=overrides)
    if pt_override is not None and pt_override.sealed and pt_override != hub_override:
        return False

    return math.hypot(hub_pos[0] - pt[0], hub_pos[1] - pt[1]) <= merge_dist
