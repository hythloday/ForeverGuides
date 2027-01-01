#!/usr/bin/env python3
"""Validate Guide IR JSON and emit deterministic Lua artifacts for WoW: Forever.

Implements specs/compiled-guide-spec.md and validates against specs/guide-schema.json.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_DIR = REPO_ROOT / "pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from lua_env import find_lua51  # noqa: E402

SCHEMA_PATH = REPO_ROOT / "specs" / "guide-schema.json"

LUA_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then",
    "true", "until", "while",
}

GUIDE_KEY_ORDER = [
    "schemaVersion", "id", "title", "faction", "races", "classes",
    "minLevel", "maxLevel", "nextGuide", "meta", "steps",
]
META_KEY_ORDER = ["gameBuild", "interfaceVersion", "questieDbCommit", "compiledAt"]
STEP_KEY_ORDER = ["id", "title", "onlyIf", "waypoint", "note", "noteOnComplete", "sticky", "unstickAt", "tasks"]
WAYPOINT_KEY_ORDER = ["mapId", "x", "y", "radius", "spots"]
ONLYIF_KEY_ORDER = ["races", "classes", "skills", "questsCompleted", "questsNotCompleted", "questsActive", "minLevel", "maxLevel"]
SKILL_KEY_ORDER = ["id", "name", "minRank"]
TASK_KEY_ORDER = [
    "type", "questId", "parentQuestId", "parentStage", "repeatable",
    "objIndex", "label", "arrowLabel", "objectives", "objectiveArrowLabels",
    "npcId", "npcName", "npcIds",
    "objectId", "itemId", "count", "vendorNpcId", "vendorName",
    "questLevel", "chainXp", "chainTimeSec",
    "level", "xp", "subzone", "destMapId", "destNode", "nodeName",
    "optional", "onlyIf", "waypoint", "objectiveWaypoints",
]

TASK_REQUIRED: dict[str, tuple[str, ...]] = {
    "accept": ("questId",),
    "complete": ("questId",),
    "turnin": ("questId",),
    "goto": (),
    "xp": ("level",),
    "item": ("itemId", "count"),
    "home": ("subzone",),
    "hearth": ("destMapId",),
    "fp": ("nodeName",),
    "fly": ("destMapId", "destNode"),
    "train": (),
    "note": (),
}


def validate_guide(guide: dict[str, Any]) -> None:
    """Validate guide IR structurally (uses jsonschema if installed, plus strict checks)."""
    try:
        import jsonschema  # type: ignore

        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=guide, schema=schema)
    except ImportError:
        pass

    for req in ("schemaVersion", "id", "title", "faction", "minLevel", "maxLevel", "meta", "steps"):
        if req not in guide:
            raise ValueError(f"Guide missing required field: {req}")
    if guide["schemaVersion"] != 1:
        raise ValueError(f"Unsupported schemaVersion: {guide['schemaVersion']}")
    if guide["faction"] not in ("Alliance", "Horde", "Both"):
        raise ValueError(f"Invalid faction: {guide['faction']}")

    seen_steps: set[str] = set()
    for i, step in enumerate(guide["steps"]):
        sid = step.get("id")
        if not sid or sid in seen_steps:
            raise ValueError(f"Step #{i} has missing or duplicate id: {sid!r}")
        seen_steps.add(sid)
        if "waypoint" in step and step["waypoint"] is not None:
            _validate_waypoint(step["waypoint"], f"step {sid}")
        tasks = step.get("tasks") or []
        if not tasks:
            raise ValueError(f"Step {sid} must have at least one task")
        for j, task in enumerate(tasks):
            ttype = task.get("type")
            if ttype not in TASK_REQUIRED:
                raise ValueError(f"Step {sid} task #{j} has unknown type: {ttype!r}")
            if not task.get("label"):
                raise ValueError(f"Step {sid} task #{j} missing label")
            for k in TASK_REQUIRED[ttype]:
                if k not in task or task[k] is None:
                    raise ValueError(f"Step {sid} task #{j} ({ttype}) missing required field: {k}")
            if "waypoint" in task and task["waypoint"] is not None:
                _validate_waypoint(task["waypoint"], f"step {sid} task #{j}")
            for k_idx, owp in enumerate(task.get("objectiveWaypoints") or []):
                _validate_waypoint(owp, f"step {sid} task #{j} objectiveWaypoint #{k_idx}")


def _validate_waypoint(wp: dict[str, Any], ctx: str) -> None:
    if not isinstance(wp.get("mapId"), int) or wp["mapId"] < 1:
        raise ValueError(f"{ctx}: invalid waypoint mapId {wp.get('mapId')!r}")
    for axis in ("x", "y"):
        v = wp.get(axis)
        if not isinstance(v, (int, float)) or not (0.0 <= v <= 1.0):
            raise ValueError(f"{ctx}: waypoint {axis} out of [0,1]: {v!r}")
    for spot in wp.get("spots") or []:
        if len(spot) != 2 or not (0.0 <= spot[0] <= 1.0 and 0.0 <= spot[1] <= 1.0):
            raise ValueError(f"{ctx}: invalid spot {spot!r}")


def _lua_string(s: str) -> str:
    escaped = (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _lua_number(n: int | float) -> str:
    if isinstance(n, bool):
        return "true" if n else "false"
    if isinstance(n, int):
        return str(n)
    formatted = f"{n:.4f}".rstrip("0").rstrip(".")
    return "0" if formatted in ("", "-0") else formatted


def _lua_key(k: str) -> str:
    if LUA_IDENT_RE.match(k) and k not in LUA_KEYWORDS:
        return k
    return f"[{_lua_string(k)}]"


def _ordered_items(d: dict[str, Any], key_order: list[str] | None) -> list[tuple[str, Any]]:
    items: list[tuple[str, Any]] = []
    seen: set[str] = set()
    if key_order:
        for k in key_order:
            if k in d:
                items.append((k, d[k]))
                seen.add(k)
    for k in sorted(d.keys()):
        if k not in seen:
            items.append((k, d[k]))
    return items


def _should_omit(k: str, v: Any) -> bool:
    if v is None:
        return True
    if k in ("optional", "sticky", "noteOnComplete") and v is False:
        return True
    if k == "radius" and v == 15:
        return True
    if k == "xp" and v == 0:
        return True
    return False


def _is_inline_list(lst: list[Any]) -> bool:
    if not lst:
        return True
    if all(isinstance(x, (int, float, str, bool)) for x in lst) and len(lst) <= 8:
        return True
    if all(isinstance(x, list) and len(x) == 2 and all(isinstance(c, (int, float)) for c in x) for x in lst) and len(lst) <= 4:
        return True
    return False


def _is_inline_dict(d: dict[str, Any], key_order: list[str] | None) -> bool:
    filtered = [(k, v) for k, v in _ordered_items(d, key_order) if not _should_omit(k, v)]
    if len(filtered) > 5:
        return False
    return all(isinstance(v, (int, float, str, bool)) for _, v in filtered)


def _format_value(v: Any, indent: int, context: str = "") -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _lua_number(v)
    if isinstance(v, str):
        return _lua_string(v)
    if isinstance(v, list):
        if not v:
            return "{}"
        if _is_inline_list(v):
            inner = ", ".join(_format_value(x, indent, context) for x in v)
            return "{ " + inner + " }"
        pad = "  " * (indent + 1)
        end_pad = "  " * indent
        child_ctx = (
            "step" if context == "steps"
            else "task" if context == "tasks"
            else "waypoint" if context == "objectiveWaypoints"
            else "skill" if context == "skills"
            else ""
        )
        lines = [f"{pad}{_format_value(x, indent + 1, child_ctx)}," for x in v]
        return "{\n" + "\n".join(lines) + f"\n{end_pad}}}"
    if isinstance(v, dict):
        key_order = {
            "guide": GUIDE_KEY_ORDER,
            "meta": META_KEY_ORDER,
            "step": STEP_KEY_ORDER,
            "waypoint": WAYPOINT_KEY_ORDER,
            "onlyIf": ONLYIF_KEY_ORDER,
            "skill": SKILL_KEY_ORDER,
            "task": TASK_KEY_ORDER,
        }.get(context)
        filtered = [(k, val) for k, val in _ordered_items(v, key_order) if not _should_omit(k, val)]
        if not filtered:
            return "{}"
        if context in ("waypoint", "onlyIf", "skill") and _is_inline_dict(v, key_order):
            inner = ", ".join(f"{_lua_key(k)} = {_format_value(val, indent, k)}" for k, val in filtered)
            return "{ " + inner + " }"
        pad = "  " * (indent + 1)
        end_pad = "  " * indent
        lines = [f"{pad}{_lua_key(k)} = {_format_value(val, indent + 1, k)}," for k, val in filtered]
        return "{\n" + "\n".join(lines) + f"\n{end_pad}}}"
    return "nil"


def emit_lua(guide: dict[str, Any]) -> str:
    validate_guide(guide)
    body = _format_value(guide, 0, "guide")
    return (
        "-- Auto-generated by guide-compiler. Do not edit by hand.\n"
        "local _, ns = ...\n\n"
        f"ns.RegisterGuide({body})\n"
    )


def verify_lua_syntax(lua_path: Path) -> None:
    """Verify the emitted Lua file loads cleanly under Lua 5.1."""
    lua_bin = find_lua51()
    if lua_bin is None:
        return
    path_lit = _lua_string(str(lua_path))
    script = (
        "local registered = nil\n"
        "local ns = { RegisterGuide = function(g) registered = g end }\n"
        f"local chunk = assert(loadfile({path_lit}))\n"
        "chunk('TestAddon', ns)\n"
        "assert(type(registered) == 'table' and type(registered.steps) == 'table' and #registered.steps > 0)\n"
    )
    subprocess.run([str(lua_bin), "-e", script], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Emit compiled Lua guide from JSON IR.")
    parser.add_argument("input_json", type=Path)
    parser.add_argument("output_lua", type=Path)
    args = parser.parse_args()

    guide = json.loads(args.input_json.read_text(encoding="utf-8"))
    lua_src = emit_lua(guide)
    args.output_lua.parent.mkdir(parents=True, exist_ok=True)
    args.output_lua.write_text(lua_src, encoding="utf-8")
    verify_lua_syntax(args.output_lua)
    print(f"Emitted & verified {args.output_lua} ({len(lua_src):,} bytes, {len(guide['steps'])} steps)")


if __name__ == "__main__":
    main()
