#!/usr/bin/env python3
"""Schema-versioned Guide IR normalization and IR surface inspection.

Provides a thin adapter boundary keyed by `schemaVersion` so metrics, invariant
checks, semantic diffs, and HTML visualizations remain resilient when Guide IR
adds new fields, new task types, or bumps `schemaVersion`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Fields ignored during semantic diff because they change on every compile or
# shift purely due to positional renumbering.
IGNORED_META_KEYS = frozenset({"compiledAt"})
IGNORED_STEP_KEYS = frozenset({"id"})


@dataclass
class NormalizedTask:
    index: int
    type: str
    label: str
    quest_id: int | None
    obj_index: int | None
    optional: bool
    only_if: dict[str, Any]
    waypoint: dict[str, Any] | None
    npc_id: int | None
    npc_name: str | None
    item_id: int | None
    raw: dict[str, Any]

    @property
    def semantic_key(self) -> tuple[Any, ...]:
        """Stable identity key for matching tasks across before/after guides."""
        if self.quest_id is not None:
            return (self.type, self.quest_id, self.obj_index)
        if self.item_id is not None:
            return (self.type, "item", self.item_id)
        if self.npc_id is not None:
            return (self.type, "npc", self.npc_id, self.label)
        return (self.type, "label", self.label)


@dataclass
class NormalizedStep:
    index: int  # 0-based position in guide
    id: str
    title: str
    kind: str  # "hub", "camp", "merged_camp", "death_skip", "travel", "other"
    waypoint: dict[str, Any] | None
    only_if: dict[str, Any]
    tasks: list[NormalizedTask]
    raw: dict[str, Any]

    @property
    def map_id(self) -> int | None:
        if self.waypoint and isinstance(self.waypoint.get("mapId"), int):
            return int(self.waypoint["mapId"])
        for t in self.tasks:
            if t.waypoint and isinstance(t.waypoint.get("mapId"), int):
                return int(t.waypoint["mapId"])
        return None

    @property
    def pos(self) -> tuple[float, float] | None:
        if self.waypoint and "x" in self.waypoint and "y" in self.waypoint:
            return (float(self.waypoint["x"]), float(self.waypoint["y"]))
        for t in self.tasks:
            if t.waypoint and "x" in t.waypoint and "y" in t.waypoint:
                return (float(t.waypoint["x"]), float(t.waypoint["y"]))
        return None

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        """Content-based fingerprint independent of positional step IDs."""
        task_sig = tuple(sorted(repr(t.semantic_key) for t in self.tasks))
        return (self.kind, self.map_id, task_sig)


@dataclass
class NormalizedGuide:
    id: str
    title: str
    schema_version: int
    faction: str
    races: list[str] | None
    classes: list[str] | None
    min_level: int
    max_level: int
    next_guide: str | None
    meta: dict[str, Any]
    steps: list[NormalizedStep]
    raw: dict[str, Any] = field(repr=False)


def _classify_step(title: str, tasks: list[NormalizedTask]) -> str:
    if title == "Death-Skip to Graveyard":
        return "death_skip"
    if title.startswith("Travel to ") or title.startswith("Fly to ") or title.startswith("Hearth to "):
        return "travel"
    task_types = {t.type for t in tasks}
    if task_types and task_types.issubset({"goto", "fly", "hearth", "fp", "home"}):
        return "travel"
    if title.startswith("Hub:") or title == "Quest Hub":
        return "hub"
    if "(+" in title and "merged)" in title:
        return "merged_camp"
    if "complete" in task_types:
        return "camp"
    if task_types and task_types.issubset({"accept", "turnin", "train", "item", "home", "fp", "note"}):
        # Hub-like interaction step even if title wasn't prefixed with "Hub:"
        if any(t.type in ("accept", "turnin", "train") for t in tasks):
            return "hub"
    return "other"


def _normalize_v1(raw: dict[str, Any]) -> NormalizedGuide:
    if not isinstance(raw, dict):
        raise ValueError("Guide JSON root must be an object")
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list):
        raise ValueError(f"Guide {raw.get('id')!r} missing 'steps' list")

    steps: list[NormalizedStep] = []
    for idx, s in enumerate(steps_raw):
        if not isinstance(s, dict):
            raise ValueError(f"Guide {raw.get('id')!r} step #{idx} is not an object")
        tasks_raw = s.get("tasks") or []
        tasks: list[NormalizedTask] = []
        for tidx, t in enumerate(tasks_raw):
            if not isinstance(t, dict):
                continue
            qid = t.get("questId")
            obj_idx = t.get("objIndex")
            npc_id = t.get("npcId")
            item_id = t.get("itemId")
            tasks.append(
                NormalizedTask(
                    index=tidx,
                    type=str(t.get("type") or "unknown"),
                    label=str(t.get("label") or ""),
                    quest_id=int(qid) if isinstance(qid, int) else None,
                    obj_index=int(obj_idx) if isinstance(obj_idx, int) else None,
                    optional=bool(t.get("optional", False)),
                    only_if=dict(t.get("onlyIf") or {}) if isinstance(t.get("onlyIf"), dict) else {},
                    waypoint=dict(t["waypoint"]) if isinstance(t.get("waypoint"), dict) else None,
                    npc_id=int(npc_id) if isinstance(npc_id, int) else None,
                    npc_name=str(t["npcName"]) if t.get("npcName") is not None else None,
                    item_id=int(item_id) if isinstance(item_id, int) else None,
                    raw=t,
                )
            )
        title = str(s.get("title") or "")
        wp = dict(s["waypoint"]) if isinstance(s.get("waypoint"), dict) else None
        oi = dict(s.get("onlyIf") or {}) if isinstance(s.get("onlyIf"), dict) else {}
        steps.append(
            NormalizedStep(
                index=idx,
                id=str(s.get("id") or f"s{idx + 1:03d}"),
                title=title,
                kind=_classify_step(title, tasks),
                waypoint=wp,
                only_if=oi,
                tasks=tasks,
                raw=s,
            )
        )

    races = raw.get("races")
    classes = raw.get("classes")
    return NormalizedGuide(
        id=str(raw.get("id") or "unknown"),
        title=str(raw.get("title") or raw.get("id") or "Untitled"),
        schema_version=int(raw.get("schemaVersion", 1)),
        faction=str(raw.get("faction") or "Both"),
        races=list(races) if isinstance(races, list) else None,
        classes=list(classes) if isinstance(classes, list) else None,
        min_level=int(raw.get("minLevel") or 1),
        max_level=int(raw.get("maxLevel") or 60),
        next_guide=str(raw["nextGuide"]) if raw.get("nextGuide") else None,
        meta=dict(raw.get("meta") or {}) if isinstance(raw.get("meta"), dict) else {},
        steps=steps,
        raw=raw,
    )


_NORMALIZERS = {
    1: _normalize_v1,
}


def normalize_guide(raw: dict[str, Any]) -> NormalizedGuide:
    """Normalize a raw Guide IR JSON object using the adapter for its schemaVersion.

    Unknown future schema versions attempt the latest compatible normalizer if
    `steps` is still a list of step objects, otherwise raise a clear error.
    """
    version = raw.get("schemaVersion", 1)
    if not isinstance(version, int):
        raise ValueError(f"Invalid schemaVersion: {version!r}")
    fn = _NORMALIZERS.get(version)
    if fn is not None:
        return fn(raw)
    if isinstance(raw.get("steps"), list):
        return _normalize_v1(raw)
    raise ValueError(
        f"Unsupported Guide IR schemaVersion={version} (no normalizer registered and 'steps' missing)"
    )


def extract_ir_shape(guides: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Summarize the IR surface (schemaVersions, keys, task types) across a set of guides."""
    schema_versions: set[int] = set()
    guide_keys: set[str] = set()
    meta_keys: set[str] = set()
    step_keys: set[str] = set()
    task_keys: set[str] = set()
    task_types: set[str] = set()
    only_if_keys: set[str] = set()
    waypoint_keys: set[str] = set()

    def _scan_wp(wp: Any) -> None:
        if isinstance(wp, dict):
            waypoint_keys.update(wp.keys())

    def _scan_oi(oi: Any) -> None:
        if isinstance(oi, dict):
            only_if_keys.update(oi.keys())

    for g in guides.values():
        if not isinstance(g, dict):
            continue
        if isinstance(g.get("schemaVersion"), int):
            schema_versions.add(g["schemaVersion"])
        guide_keys.update(g.keys())
        meta = g.get("meta")
        if isinstance(meta, dict):
            meta_keys.update(meta.keys())
        for s in g.get("steps") or []:
            if not isinstance(s, dict):
                continue
            step_keys.update(s.keys())
            _scan_wp(s.get("waypoint"))
            _scan_oi(s.get("onlyIf"))
            for t in s.get("tasks") or []:
                if not isinstance(t, dict):
                    continue
                task_keys.update(t.keys())
                if t.get("type") is not None:
                    task_types.add(str(t["type"]))
                _scan_wp(t.get("waypoint"))
                for owp in t.get("objectiveWaypoints") or []:
                    _scan_wp(owp)
                _scan_oi(t.get("onlyIf"))

    return {
        "schema_versions": sorted(schema_versions),
        "guide_keys": sorted(guide_keys),
        "meta_keys": sorted(meta_keys),
        "step_keys": sorted(step_keys),
        "task_keys": sorted(task_keys),
        "task_types": sorted(task_types),
        "only_if_keys": sorted(only_if_keys),
        "waypoint_keys": sorted(waypoint_keys),
    }


def diff_ir_shapes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Return any IR schema/field/task-type changes between two extracted IR shapes."""
    out: dict[str, Any] = {}
    if before.get("schema_versions") != after.get("schema_versions"):
        out["schema_versions"] = {
            "before": before.get("schema_versions", []),
            "after": after.get("schema_versions", []),
        }
    for bucket in (
        "guide_keys",
        "meta_keys",
        "step_keys",
        "task_keys",
        "task_types",
        "only_if_keys",
        "waypoint_keys",
    ):
        bset = set(before.get(bucket) or [])
        aset = set(after.get(bucket) or [])
        added = sorted(aset - bset)
        removed = sorted(bset - aset)
        if added or removed:
            out[bucket] = {"added": added, "removed": removed}
    return out
