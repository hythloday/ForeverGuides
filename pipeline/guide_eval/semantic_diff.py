#!/usr/bin/env python3
"""Noise-free semantic diff engine for compiled Guide IR JSONs.

Ignores compile timestamps (`meta.compiledAt`) and positional step renumbering
(`s001`, `s002`, ...), diffs all fields generically so new IR fields surface
automatically, aligns steps by semantic content, and highlights camp merges/splits,
moved quests, task/onlyIf edits, and invariant deltas.
"""

from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
import re
from typing import Any

from .metrics import QuestDBContext, yard_distance
from .normalize import (
    IGNORED_META_KEYS,
    IGNORED_STEP_KEYS,
    NormalizedGuide,
    NormalizedStep,
    NormalizedTask,
    diff_ir_shapes,
    extract_ir_shape,
)

PART_ID_RE = re.compile(r"^(.+)_p(\d+)_([a-z0-9_]+)$")


def _waypoint_diff(
    b_wp: dict[str, Any] | None,
    a_wp: dict[str, Any] | None,
    *,
    yard_threshold: float = 1.0,
) -> dict[str, Any] | None:
    if b_wp == a_wp:
        return None
    if b_wp is None or a_wp is None:
        return {"kind": "added" if b_wp is None else "removed", "before": b_wp, "after": a_wp}

    changes: dict[str, Any] = {}
    b_map = b_wp.get("mapId")
    a_map = a_wp.get("mapId")
    if b_map != a_map:
        changes["mapId"] = {"before": b_map, "after": a_map}

    b_xy = (float(b_wp["x"]), float(b_wp["y"])) if ("x" in b_wp and "y" in b_wp) else None
    a_xy = (float(a_wp["x"]), float(a_wp["y"])) if ("x" in a_wp and "y" in a_wp) else None
    if b_xy and a_xy:
        if b_map == a_map:
            shift_yds = yard_distance(b_xy, a_xy, a_map if isinstance(a_map, int) else None)
            if shift_yds >= yard_threshold:
                changes["pos"] = {
                    "before": [round(b_xy[0], 4), round(b_xy[1], 4)],
                    "after": [round(a_xy[0], 4), round(a_xy[1], 4)],
                    "shift_yards": round(shift_yds, 1),
                }
        else:
            changes["pos"] = {
                "before": [round(b_xy[0], 4), round(b_xy[1], 4)],
                "after": [round(a_xy[0], 4), round(a_xy[1], 4)],
            }
    elif b_xy != a_xy:
        changes["pos"] = {"before": b_xy, "after": a_xy}

    # Check any remaining keys (radius, spots, or newly introduced waypoint keys)
    for k in sorted((set(b_wp) | set(a_wp)) - {"mapId", "x", "y"}):
        if b_wp.get(k) != a_wp.get(k):
            changes[k] = {"before": b_wp.get(k), "after": a_wp.get(k)}

    if not changes:
        return None
    return {"kind": "changed", "details": changes}


def diff_dicts_generic(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    ignore_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Generically diff two JSON-like dicts across all keys (resilient to new IR fields)."""
    out: dict[str, Any] = {}
    all_keys = sorted((set(before) | set(after)) - ignore_keys)
    for k in all_keys:
        in_b = k in before
        in_a = k in after
        bv = before.get(k)
        av = after.get(k)
        if in_b and not in_a:
            out[k] = {"kind": "removed", "before": bv}
        elif in_a and not in_b:
            out[k] = {"kind": "added", "after": av}
        elif bv != av:
            if k == "waypoint" and (isinstance(bv, dict) or bv is None) and (isinstance(av, dict) or av is None):
                wdiff = _waypoint_diff(bv, av)
                if wdiff is not None:
                    out[k] = wdiff
            elif isinstance(bv, dict) and isinstance(av, dict):
                sub = diff_dicts_generic(bv, av)
                if sub:
                    out[k] = {"kind": "dict_changed", "changes": sub}
            else:
                out[k] = {"kind": "changed", "before": bv, "after": av}
    return out


def _step_quest_ids(step: NormalizedStep) -> set[int]:
    return {t.quest_id for t in step.tasks if t.quest_id is not None}


def _step_task_keys(step: NormalizedStep) -> set[tuple[Any, ...]]:
    return {t.semantic_key for t in step.tasks}


def _summarize_step(step: NormalizedStep) -> dict[str, Any]:
    return {
        "index": step.index,
        "id": step.id,
        "title": step.title,
        "kind": step.kind,
        "map_id": step.map_id,
        "pos": [round(step.pos[0], 4), round(step.pos[1], 4)] if step.pos else None,
        "task_count": len(step.tasks),
        "tasks": [
            {
                "type": t.type,
                "quest_id": t.quest_id,
                "obj_index": t.obj_index,
                "label": t.label,
                "optional": t.optional,
                "only_if": t.only_if or None,
            }
            for t in step.tasks
        ],
    }


def _align_steps(
    before_steps: list[NormalizedStep],
    after_steps: list[NormalizedStep],
) -> list[dict[str, Any]]:
    """Align steps by content fingerprint, then pair overlapping steps inside replace blocks."""
    b_fps = [s.fingerprint for s in before_steps]
    a_fps = [s.fingerprint for s in after_steps]
    sm = SequenceMatcher(None, b_fps, a_fps, autojunk=False)

    aligned: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for bi, aj in zip(range(i1, i2), range(j1, j2)):
                bs = before_steps[bi]
                as_ = after_steps[aj]
                field_changes = _diff_step_details(bs, as_)
                aligned.append(
                    {
                        "op": "modified" if field_changes else "equal",
                        "before": _summarize_step(bs),
                        "after": _summarize_step(as_),
                        "changes": field_changes,
                    }
                )
        elif tag == "delete":
            for bi in range(i1, i2):
                aligned.append({"op": "removed", "before": _summarize_step(before_steps[bi]), "after": None, "changes": {}})
        elif tag == "insert":
            for aj in range(j1, j2):
                aligned.append({"op": "added", "before": None, "after": _summarize_step(after_steps[aj]), "changes": {}})
        elif tag == "replace":
            # Greedily pair steps with highest semantic task-key overlap so minor edits
            # (e.g., 1 task added/removed from a hub or camp) show as 'modified'.
            b_slice = list(range(i1, i2))
            a_slice = list(range(j1, j2))
            candidates: list[tuple[float, int, int]] = []
            for bi in b_slice:
                bk = _step_task_keys(before_steps[bi])
                bq = _step_quest_ids(before_steps[bi])
                for aj in a_slice:
                    ak = _step_task_keys(after_steps[aj])
                    aq = _step_quest_ids(after_steps[aj])
                    union_k = bk | ak
                    score = (len(bk & ak) / len(union_k)) if union_k else 0.0
                    if score == 0.0 and bq and aq:
                        score = 0.5 * len(bq & aq) / len(bq | aq)
                    if before_steps[bi].kind == after_steps[aj].kind and score > 0.0:
                        score += 0.1
                    if score >= 0.35:
                        candidates.append((score, bi, aj))
            candidates.sort(key=lambda x: (-x[0], x[1], x[2]))
            matched_b: dict[int, int] = {}
            used_a: set[int] = set()
            for _score, bi, aj in candidates:
                if bi not in matched_b and aj not in used_a:
                    matched_b[bi] = aj
                    used_a.add(aj)

            # Emit paired/unpaired steps in order
            emitted_a: set[int] = set()
            for bi in b_slice:
                if bi in matched_b:
                    aj = matched_b[bi]
                    # Emit any unmatched after steps preceding aj
                    for ak_idx in a_slice:
                        if ak_idx < aj and ak_idx not in used_a and ak_idx not in emitted_a:
                            emitted_a.add(ak_idx)
                            aligned.append(
                                {"op": "added", "before": None, "after": _summarize_step(after_steps[ak_idx]), "changes": {}}
                            )
                    emitted_a.add(aj)
                    bs = before_steps[bi]
                    as_ = after_steps[aj]
                    aligned.append(
                        {
                            "op": "modified",
                            "before": _summarize_step(bs),
                            "after": _summarize_step(as_),
                            "changes": _diff_step_details(bs, as_),
                        }
                    )
                else:
                    aligned.append(
                        {"op": "removed", "before": _summarize_step(before_steps[bi]), "after": None, "changes": {}}
                    )
            for aj in a_slice:
                if aj not in emitted_a:
                    aligned.append(
                        {"op": "added", "before": None, "after": _summarize_step(after_steps[aj]), "changes": {}}
                    )

    return aligned


def _diff_step_details(bs: NormalizedStep, as_: NormalizedStep) -> dict[str, Any]:
    """Compare step-level attributes (excluding positional id & tasks) and task membership."""
    step_fields = diff_dicts_generic(
        bs.raw,
        as_.raw,
        ignore_keys=IGNORED_STEP_KEYS | frozenset({"tasks"}),
    )

    b_by_key: dict[tuple[Any, ...], list[NormalizedTask]] = defaultdict(list)
    a_by_key: dict[tuple[Any, ...], list[NormalizedTask]] = defaultdict(list)
    for t in bs.tasks:
        b_by_key[t.semantic_key].append(t)
    for t in as_.tasks:
        a_by_key[t.semantic_key].append(t)

    added_tasks: list[str] = []
    removed_tasks: list[str] = []
    changed_tasks: list[dict[str, Any]] = []

    all_keys = list(dict.fromkeys([t.semantic_key for t in bs.tasks] + [t.semantic_key for t in as_.tasks]))
    for key in all_keys:
        bl = b_by_key.get(key, [])
        al = a_by_key.get(key, [])
        common = min(len(bl), len(al))
        for i in range(common):
            tdiff = diff_dicts_generic(bl[i].raw, al[i].raw)
            if tdiff:
                changed_tasks.append(
                    {
                        "type": al[i].type,
                        "quest_id": al[i].quest_id,
                        "obj_index": al[i].obj_index,
                        "label": al[i].label,
                        "fields": tdiff,
                    }
                )
        for t in bl[common:]:
            removed_tasks.append(f"{t.type}: {t.label}" + (f" (#{t.quest_id})" if t.quest_id else ""))
        for t in al[common:]:
            added_tasks.append(f"{t.type}: {t.label}" + (f" (#{t.quest_id})" if t.quest_id else ""))

    out: dict[str, Any] = {}
    if step_fields:
        out["step_fields"] = step_fields
    if added_tasks:
        out["added_tasks"] = added_tasks
    if removed_tasks:
        out["removed_tasks"] = removed_tasks
    if changed_tasks:
        out["changed_tasks"] = changed_tasks
    return out


def _detect_grouping_changes(
    before: NormalizedGuide,
    after: NormalizedGuide,
    target_kinds: set[str],
    task_types: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Detect merges (N steps -> 1 step) and splits (1 step -> N steps) for camps or hubs."""
    b_task_step: dict[tuple[Any, ...], int] = {}
    a_task_step: dict[tuple[Any, ...], int] = {}

    for step in before.steps:
        if step.kind in target_kinds:
            for t in step.tasks:
                if t.type in task_types and t.quest_id is not None:
                    b_task_step.setdefault(t.semantic_key, step.index)

    for step in after.steps:
        if step.kind in target_kinds:
            for t in step.tasks:
                if t.type in task_types and t.quest_id is not None:
                    a_task_step.setdefault(t.semantic_key, step.index)

    common = set(b_task_step) & set(a_task_step)
    if not common:
        return [], []

    # Group common tasks by after-step -> if they came from >1 before-steps, that's a merge
    by_after: dict[int, set[int]] = defaultdict(set)
    by_before: dict[int, set[int]] = defaultdict(set)
    after_quests: dict[int, set[int]] = defaultdict(set)
    before_quests: dict[int, set[int]] = defaultdict(set)

    for key in common:
        bs_idx = b_task_step[key]
        as_idx = a_task_step[key]
        by_after[as_idx].add(bs_idx)
        by_before[bs_idx].add(as_idx)
        qid = key[1]
        if isinstance(qid, int):
            after_quests[as_idx].add(qid)
            before_quests[bs_idx].add(qid)

    merges: list[dict[str, Any]] = []
    for as_idx, b_indices in sorted(by_after.items()):
        if len(b_indices) >= 2:
            merges.append(
                {
                    "before_steps": [before.steps[i].title or before.steps[i].id for i in sorted(b_indices)],
                    "after_step": after.steps[as_idx].title or after.steps[as_idx].id,
                    "quest_ids": sorted(after_quests[as_idx]),
                }
            )

    splits: list[dict[str, Any]] = []
    for bs_idx, a_indices in sorted(by_before.items()):
        if len(a_indices) >= 2:
            splits.append(
                {
                    "before_step": before.steps[bs_idx].title or before.steps[bs_idx].id,
                    "after_steps": [after.steps[i].title or after.steps[i].id for i in sorted(a_indices)],
                    "quest_ids": sorted(before_quests[bs_idx]),
                }
            )

    return merges, splits


def diff_guide(
    before: NormalizedGuide,
    after: NormalizedGuide,
    db: QuestDBContext | None = None,
) -> dict[str, Any]:
    """Produce a complete semantic diff between two versions of the same guide."""
    qlabel = db.quest_label if db else (lambda q: f"#{q}")

    # 1. Top-level metadata diff (excluding steps & compiledAt)
    b_top = {k: v for k, v in before.raw.items() if k not in ("steps", "meta")}
    a_top = {k: v for k, v in after.raw.items() if k not in ("steps", "meta")}
    top_changes = diff_dicts_generic(b_top, a_top)
    meta_changes = diff_dicts_generic(before.meta, after.meta, ignore_keys=IGNORED_META_KEYS)
    if meta_changes:
        top_changes["meta"] = {"kind": "dict_changed", "changes": meta_changes}

    # 2. Quest-level lifecycle & task attribute diff
    def _index_quests(g: NormalizedGuide) -> tuple[dict[int, dict[str, Any]], dict[tuple[Any, ...], tuple[int, NormalizedTask]]]:
        qmap: dict[int, dict[str, Any]] = {}
        tmap: dict[tuple[Any, ...], tuple[int, NormalizedTask]] = {}
        for step in g.steps:
            for t in step.tasks:
                tmap.setdefault(t.semantic_key, (step.index, t))
                if t.quest_id is None:
                    continue
                rec = qmap.setdefault(
                    t.quest_id,
                    {"accept": None, "complete": [], "turnin": None, "other": [], "optional": True},
                )
                if not t.optional:
                    rec["optional"] = False
                if t.type == "accept" and rec["accept"] is None:
                    rec["accept"] = step.index
                elif t.type == "complete":
                    rec["complete"].append(step.index)
                elif t.type == "turnin" and rec["turnin"] is None:
                    rec["turnin"] = step.index
                else:
                    rec["other"].append((t.type, step.index))
        return qmap, tmap

    b_quests, b_tasks = _index_quests(before)
    a_quests, a_tasks = _index_quests(after)

    added_quests = [
        {
            "quest_id": qid,
            "label": qlabel(qid),
            "accept_step": a_quests[qid]["accept"],
            "turnin_step": a_quests[qid]["turnin"],
            "optional": a_quests[qid]["optional"],
        }
        for qid in sorted(set(a_quests) - set(b_quests))
    ]
    removed_quests = [
        {
            "quest_id": qid,
            "label": qlabel(qid),
            "accept_step": b_quests[qid]["accept"],
            "turnin_step": b_quests[qid]["turnin"],
            "optional": b_quests[qid]["optional"],
        }
        for qid in sorted(set(b_quests) - set(a_quests))
    ]

    # Moved quests: rank by normalized relative position shift across the guide
    n_b = max(1, len(before.steps))
    n_a = max(1, len(after.steps))
    moved_quests: list[dict[str, Any]] = []
    for qid in sorted(set(b_quests) & set(a_quests)):
        bq = b_quests[qid]
        aq = a_quests[qid]
        # Anchor on first lifecycle step (accept, else first complete, else turnin)
        b_anchor = bq["accept"] if bq["accept"] is not None else (bq["complete"][0] if bq["complete"] else bq["turnin"])
        a_anchor = aq["accept"] if aq["accept"] is not None else (aq["complete"][0] if aq["complete"] else aq["turnin"])
        if b_anchor is None or a_anchor is None:
            continue
        b_rel = b_anchor / n_b
        a_rel = a_anchor / n_a
        rel_delta = a_rel - b_rel
        step_delta = a_anchor - b_anchor
        # Also check turnin shift if accept didn't move much
        bt = bq["turnin"]
        at = aq["turnin"]
        t_rel_delta = ((at / n_a) - (bt / n_b)) if (bt is not None and at is not None) else 0.0
        max_rel = max(abs(rel_delta), abs(t_rel_delta))
        if max_rel >= 0.06 or abs(step_delta) >= 4:
            moved_quests.append(
                {
                    "quest_id": qid,
                    "label": qlabel(qid),
                    "before_accept": bq["accept"],
                    "after_accept": aq["accept"],
                    "before_turnin": bt,
                    "after_turnin": at,
                    "step_delta": step_delta,
                    "relative_delta": round(rel_delta, 3),
                }
            )
    moved_quests.sort(key=lambda x: (-abs(x["relative_delta"]), -abs(x["step_delta"]), x["quest_id"]))

    # Per-task generic field changes across matched tasks (catches onlyIf, waypoints, new IR fields)
    task_field_changes: list[dict[str, Any]] = []
    for key in sorted(set(b_tasks) & set(a_tasks), key=repr):
        b_idx, bt_obj = b_tasks[key]
        a_idx, at_obj = a_tasks[key]
        tdiff = diff_dicts_generic(bt_obj.raw, at_obj.raw)
        if tdiff:
            task_field_changes.append(
                {
                    "type": at_obj.type,
                    "quest_id": at_obj.quest_id,
                    "quest_label": qlabel(at_obj.quest_id) if at_obj.quest_id is not None else None,
                    "obj_index": at_obj.obj_index,
                    "label": at_obj.label,
                    "before_step": b_idx,
                    "after_step": a_idx,
                    "fields": tdiff,
                }
            )

    # 3. Structural grouping changes (camp merges/splits, hub consolidations/splits)
    camp_merges, camp_splits = _detect_grouping_changes(
        before, after, {"camp", "merged_camp"}, {"complete", "accept"}
    )
    hub_consolidations, hub_splits = _detect_grouping_changes(
        before, after, {"hub"}, {"accept", "turnin"}
    )

    # 4. Content-aligned step diff
    aligned_steps = _align_steps(before.steps, after.steps)
    steps_added = sum(1 for s in aligned_steps if s["op"] == "added")
    steps_removed = sum(1 for s in aligned_steps if s["op"] == "removed")
    steps_modified = sum(1 for s in aligned_steps if s["op"] == "modified")
    steps_equal = sum(1 for s in aligned_steps if s["op"] == "equal")

    changed = bool(
        top_changes
        or added_quests
        or removed_quests
        or task_field_changes
        or steps_added
        or steps_removed
        or steps_modified
    )

    return {
        "changed": changed,
        "schema_version_before": before.schema_version,
        "schema_version_after": after.schema_version,
        "top_changes": top_changes,
        "added_quests": added_quests,
        "removed_quests": removed_quests,
        "moved_quests": moved_quests,
        "task_field_changes": task_field_changes,
        "camp_merges": camp_merges,
        "camp_splits": camp_splits,
        "hub_consolidations": hub_consolidations,
        "hub_splits": hub_splits,
        "step_alignment_summary": {
            "equal": steps_equal,
            "modified": steps_modified,
            "added": steps_added,
            "removed": steps_removed,
        },
        "aligned_steps": aligned_steps,
    }


def _group_multizone_parts(guide_ids: list[str]) -> dict[str, list[tuple[int, str, str]]]:
    groups: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for gid in guide_ids:
        m = PART_ID_RE.match(gid)
        if m:
            groups[m.group(1)].append((int(m.group(2)), m.group(3), gid))
    for prefix in groups:
        groups[prefix].sort()
    return dict(groups)


def _violation_key(v: dict[str, Any]) -> tuple[Any, ...]:
    """Stable key for matching invariant violations independent of positional step_id."""
    return (v.get("code"), v.get("severity"), v.get("quest_id"))


def compare_guide_sets(
    before_guides: dict[str, NormalizedGuide],
    after_guides: dict[str, NormalizedGuide],
    before_metrics: dict[str, dict[str, Any]],
    after_metrics: dict[str, dict[str, Any]],
    before_invariants: dict[str, list[dict[str, Any]]],
    after_invariants: dict[str, list[dict[str, Any]]],
    *,
    before_meta: dict[str, Any] | None = None,
    after_meta: dict[str, Any] | None = None,
    before_solver_metrics: dict[str, dict[str, Any]] | None = None,
    after_solver_metrics: dict[str, dict[str, Any]] | None = None,
    db: QuestDBContext | None = None,
) -> dict[str, Any]:
    """Compare two full sets of compiled guides, returning a structured diff report."""
    b_shape = extract_ir_shape({gid: g.raw for gid, g in before_guides.items()})
    a_shape = extract_ir_shape({gid: g.raw for gid, g in after_guides.items()})
    ir_shape_diff = diff_ir_shapes(b_shape, a_shape)

    b_ids = set(before_guides)
    a_ids = set(after_guides)
    added_guides = sorted(a_ids - b_ids)
    removed_guides = sorted(b_ids - a_ids)
    common_guides = sorted(b_ids & a_ids)

    # Detect multi-zone part split changes (e.g. p1..p4 -> p1..p3)
    b_parts = _group_multizone_parts(sorted(b_ids))
    a_parts = _group_multizone_parts(sorted(a_ids))
    multizone_part_changes: dict[str, dict[str, Any]] = {}
    for prefix in sorted(set(b_parts) | set(a_parts)):
        bp = [z for _, z, _ in b_parts.get(prefix, [])]
        ap = [z for _, z, _ in a_parts.get(prefix, [])]
        if bp != ap:
            multizone_part_changes[prefix] = {"before_parts": bp, "after_parts": ap}

    b_solver = before_solver_metrics or {}
    a_solver = after_solver_metrics or {}

    per_guide: dict[str, dict[str, Any]] = {}
    for gid in common_guides:
        bm = before_metrics.get(gid, {})
        am = after_metrics.get(gid, {})
        delta: dict[str, Any] = {}
        for k in (
            "steps",
            "tasks",
            "hub_steps",
            "camp_steps",
            "merged_camp_steps",
            "death_skips",
            "quests_accepted",
            "quests_turned_in",
            "walk_yards",
            "max_leg_yards",
            "task_walk_yards",
            "intra_step_yards",
            "max_intra_step_yards",
            "peak_active_quests",
            "log_overflow_steps",
            "final_sim_level",
        ):
            if k in bm and k in am and isinstance(bm[k], (int, float)) and isinstance(am[k], (int, float)):
                diff_val = round(am[k] - bm[k], 1) if isinstance(am[k], float) or isinstance(bm[k], float) else (am[k] - bm[k])
                delta[k] = diff_val
        if bm.get("walk_yards", 0) > 0 and "walk_yards" in am:
            delta["walk_yards_pct"] = round(((am["walk_yards"] - bm["walk_yards"]) / bm["walk_yards"]) * 100.0, 1)
        if bm.get("task_walk_yards", 0) > 0 and "task_walk_yards" in am:
            delta["task_walk_yards_pct"] = round(
                ((am["task_walk_yards"] - bm["task_walk_yards"]) / bm["task_walk_yards"]) * 100.0, 1
            )

        b_inv = before_invariants.get(gid, [])
        a_inv = after_invariants.get(gid, [])
        b_inv_keys = {_violation_key(v) for v in b_inv}
        a_inv_keys = {_violation_key(v) for v in a_inv}
        inv_added = [v for v in a_inv if _violation_key(v) not in b_inv_keys]
        inv_resolved = [v for v in b_inv if _violation_key(v) not in a_inv_keys]
        inv_existing = [v for v in a_inv if _violation_key(v) in b_inv_keys]

        gdiff = diff_guide(before_guides[gid], after_guides[gid], db=db)

        per_guide[gid] = {
            "id": gid,
            "title": after_guides[gid].title,
            "changed": gdiff["changed"],
            "metrics_before": bm,
            "metrics_after": am,
            "metrics_delta": delta,
            "solver_before": b_solver.get(gid),
            "solver_after": a_solver.get(gid),
            "invariants_before_count": len(b_inv),
            "invariants_after_count": len(a_inv),
            "invariants_added": inv_added,
            "invariants_resolved": inv_resolved,
            "invariants_existing": inv_existing,
            "diff": gdiff,
        }

    # Include added/removed guides in summary metadata too
    added_guide_summaries = {
        gid: {
            "id": gid,
            "title": after_guides[gid].title,
            "metrics": after_metrics.get(gid, {}),
            "invariants": after_invariants.get(gid, []),
        }
        for gid in added_guides
    }
    removed_guide_summaries = {
        gid: {
            "id": gid,
            "title": before_guides[gid].title,
            "metrics": before_metrics.get(gid, {}),
            "invariants": before_invariants.get(gid, []),
        }
        for gid in removed_guides
    }

    changed_count = sum(1 for g in per_guide.values() if g["changed"])
    total_new_errors = sum(
        1 for g in per_guide.values() for v in g["invariants_added"] if v.get("severity") == "error"
    )
    total_resolved_errors = sum(
        1 for g in per_guide.values() for v in g["invariants_resolved"] if v.get("severity") == "error"
    )

    return {
        "before_meta": before_meta or {},
        "after_meta": after_meta or {},
        "ir_shape_diff": ir_shape_diff,
        "added_guides": added_guides,
        "removed_guides": removed_guides,
        "added_guide_summaries": added_guide_summaries,
        "removed_guide_summaries": removed_guide_summaries,
        "multizone_part_changes": multizone_part_changes,
        "guides": per_guide,
        "summary": {
            "total_compared": len(common_guides),
            "changed_guides": changed_count,
            "unchanged_guides": len(common_guides) - changed_count,
            "added_guides": len(added_guides),
            "removed_guides": len(removed_guides),
            "new_invariant_errors": total_new_errors,
            "resolved_invariant_errors": total_resolved_errors,
        },
    }
