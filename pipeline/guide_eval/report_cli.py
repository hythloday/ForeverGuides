#!/usr/bin/env python3
"""Terminal CLI formatter for guide comparison and invariant check reports."""

from __future__ import annotations

import json
from typing import Any


def _fmt_delta(val: int | float | None, *, invert_good: bool = False, suffix: str = "") -> str:
    if val is None or val == 0:
        return "0" + suffix
    if isinstance(val, float):
        return f"{val:+.1f}{suffix}"
    return f"{val:+d}{suffix}"


def _short_json(val: Any, max_len: int = 80) -> str:
    s = json.dumps(val, separators=(",", ":"), sort_keys=True)
    if len(s) > max_len:
        return s[: max_len - 3] + "..."
    return s


def format_field_diff_inline(fields: dict[str, Any]) -> list[str]:
    """Format a generic field diff dict into compact human-readable fragments."""
    parts: list[str] = []
    for k, info in fields.items():
        kind = info.get("kind")
        if kind == "added":
            parts.append(f"+{k}={_short_json(info.get('after'))}")
        elif kind == "removed":
            parts.append(f"-{k}={_short_json(info.get('before'))}")
        elif kind == "dict_changed":
            sub = format_field_diff_inline(info.get("changes") or {})
            parts.append(f"{k}{{{', '.join(sub)}}}")
        elif k == "waypoint" and kind == "changed":
            details = info.get("details") or {}
            wparts: list[str] = []
            if "mapId" in details:
                wparts.append(f"map {details['mapId']['before']}->{details['mapId']['after']}")
            if "pos" in details:
                p = details["pos"]
                if "shift_yards" in p:
                    wparts.append(f"moved {p['shift_yards']:.0f} yds")
                else:
                    wparts.append(f"{p['before']}->{p['after']}")
            for wk, wv in details.items():
                if wk not in ("mapId", "pos"):
                    wparts.append(f"{wk} changed")
            parts.append(f"waypoint({', '.join(wparts)})")
        else:
            parts.append(f"{k}: {_short_json(info.get('before'), 40)} -> {_short_json(info.get('after'), 40)}")
    return parts


def _format_meta_line(label: str, meta: dict[str, Any]) -> str:
    bits: list[str] = []
    if meta.get("label"):
        bits.append(str(meta["label"]))
    if meta.get("git_commit"):
        commit = str(meta["git_commit"])
        if meta.get("git_dirty"):
            commit += " (dirty)"
        bits.append(commit)
    if meta.get("git_ref") and meta.get("git_ref") != meta.get("label"):
        bits.append(f"ref={meta['git_ref']}")
    if meta.get("db_commit") and meta.get("db_commit") != "unknown":
        bits.append(f"db={meta['db_commit']}")
    if meta.get("created_at"):
        bits.append(str(meta["created_at"]))
    return f"{label:<7}: " + (" | ".join(bits) if bits else "unknown")


def format_compare_cli(
    report: dict[str, Any],
    *,
    detail: bool = False,
    show_unchanged: bool = False,
    max_items: int = 12,
) -> str:
    lines: list[str] = []
    lines.append(_format_meta_line("Before", report.get("before_meta") or {}))
    lines.append(_format_meta_line("After", report.get("after_meta") or {}))

    summary = report.get("summary") or {}
    lines.append(
        f"Summary: {summary.get('changed_guides', 0)} changed, "
        f"{summary.get('unchanged_guides', 0)} unchanged, "
        f"+{summary.get('added_guides', 0)}/-{summary.get('removed_guides', 0)} guides, "
        f"invariants: +{summary.get('new_invariant_errors', 0)} new / -{summary.get('resolved_invariant_errors', 0)} resolved errors"
    )
    lines.append("")

    # 1. IR surface diff (if any)
    ir_diff = report.get("ir_shape_diff") or {}
    if ir_diff:
        lines.append("IR Format Changes:")
        if "schema_versions" in ir_diff:
            sv = ir_diff["schema_versions"]
            lines.append(f"  schemaVersion: {sv['before']} -> {sv['after']}")
        for bucket, changes in ir_diff.items():
            if bucket == "schema_versions":
                continue
            added = changes.get("added") or []
            removed = changes.get("removed") or []
            pieces = []
            if added:
                pieces.append("+" + ", ".join(added))
            if removed:
                pieces.append("-" + ", ".join(removed))
            lines.append(f"  {bucket}: {' | '.join(pieces)}")
        lines.append("")

    # 2. Multi-zone part changes / added / removed guides
    mz_changes = report.get("multizone_part_changes") or {}
    if mz_changes:
        lines.append("Multi-Zone Part Split Changes:")
        for prefix, info in mz_changes.items():
            lines.append(f"  {prefix}: {' -> '.join(info['before_parts'])}  ==>  {' -> '.join(info['after_parts'])}")
        lines.append("")

    added_guides = report.get("added_guides") or []
    removed_guides = report.get("removed_guides") or []
    if added_guides:
        lines.append("Added Guides: " + ", ".join(added_guides))
    if removed_guides:
        lines.append("Removed Guides: " + ", ".join(removed_guides))
    if added_guides or removed_guides:
        lines.append("")

    # 3. Metrics delta table
    guides_map: dict[str, dict[str, Any]] = report.get("guides") or {}
    if guides_map:
        g_width = max(24, min(46, max(len(gid) for gid in guides_map)))
        header = (
            f"{'Guide':<{g_width}} | {'Steps':>9} | {'Hubs':>7} | {'Merged':>7} | "
            f"{'Quests':>8} | {'Task (yds)':>10} | {'Task Δ':>13} | {'Step Δ':>13} | "
            f"{'MaxIntra':>10} | {'Log':>5} | {'Lvl':>5} | {'Inv':>5} | {'Status'}"
        )
        lines.append(header)
        lines.append("-" * len(header))

        tot_steps_b = tot_steps_a = 0
        tot_hubs_b = tot_hubs_a = 0
        tot_merged_b = tot_merged_a = 0
        tot_q_b = tot_q_a = 0
        tot_yds_b = tot_yds_a = 0.0
        tot_tyds_b = tot_tyds_a = 0.0
        max_intra_b = max_intra_a = 0.0

        for gid, entry in guides_map.items():
            bm = entry["metrics_before"]
            am = entry["metrics_after"]
            d = entry["metrics_delta"]

            tot_steps_b += bm.get("steps", 0)
            tot_steps_a += am.get("steps", 0)
            tot_hubs_b += bm.get("hub_steps", 0)
            tot_hubs_a += am.get("hub_steps", 0)
            tot_merged_b += bm.get("merged_camp_steps", 0)
            tot_merged_a += am.get("merged_camp_steps", 0)
            tot_q_b += bm.get("quests_turned_in", 0)
            tot_q_a += am.get("quests_turned_in", 0)
            tot_yds_b += bm.get("walk_yards", 0.0)
            tot_yds_a += am.get("walk_yards", 0.0)
            tyds_b = bm.get("task_walk_yards", bm.get("walk_yards", 0.0))
            tyds_a = am.get("task_walk_yards", am.get("walk_yards", 0.0))
            tot_tyds_b += tyds_b
            tot_tyds_a += tyds_a
            intra_b = bm.get("max_intra_step_yards", 0.0)
            intra_a = am.get("max_intra_step_yards", 0.0)
            if intra_b > max_intra_b:
                max_intra_b = intra_b
            if intra_a > max_intra_a:
                max_intra_a = intra_a

            steps_col = f"{am.get('steps', 0)}({d.get('steps', 0):+d})" if d.get("steps", 0) else str(am.get("steps", 0))
            hubs_col = f"{am.get('hub_steps', 0)}({d.get('hub_steps', 0):+d})" if d.get("hub_steps", 0) else str(am.get("hub_steps", 0))
            merged_col = (
                f"{am.get('merged_camp_steps', 0)}({d.get('merged_camp_steps', 0):+d})"
                if d.get("merged_camp_steps", 0)
                else str(am.get("merged_camp_steps", 0))
            )
            q_col = (
                f"{am.get('quests_turned_in', 0)}({d.get('quests_turned_in', 0):+d})"
                if d.get("quests_turned_in", 0)
                else str(am.get("quests_turned_in", 0))
            )
            tyds_d = d.get("task_walk_yards", tyds_a - tyds_b)
            tyds_pct = d.get("task_walk_yards_pct")
            if abs(tyds_d) >= 0.5:
                tpct_s = f" {tyds_pct:+.1f}%" if tyds_pct is not None else ""
                task_delta_col = f"{tyds_d:+.0f}{tpct_s}"
            else:
                task_delta_col = "0"

            yds_d = d.get("walk_yards", 0.0)
            yds_pct = d.get("walk_yards_pct")
            if abs(yds_d) >= 0.5:
                pct_s = f" {yds_pct:+.1f}%" if yds_pct is not None else ""
                walk_delta_col = f"{yds_d:+.0f}{pct_s}"
            else:
                walk_delta_col = "0"

            intra_d = intra_a - intra_b
            intra_col = f"{intra_a:.0f}({intra_d:+.0f})" if abs(intra_d) >= 1.0 else f"{intra_a:.0f}"

            log_col = str(am.get("peak_active_quests", 0))
            if d.get("peak_active_quests", 0):
                log_col += f"({d['peak_active_quests']:+d})"
            lvl_col = str(am.get("final_sim_level", 0))
            if d.get("final_sim_level", 0):
                lvl_col += f"({d['final_sim_level']:+d})"

            inv_new = len(entry.get("invariants_added") or [])
            inv_res = len(entry.get("invariants_resolved") or [])
            inv_tot = entry.get("invariants_after_count", 0)
            inv_col = f"{inv_tot}"
            if inv_new or inv_res:
                inv_col = f"{inv_tot}(+{inv_new}/-{inv_res})"

            status = "CHANGED" if entry["changed"] else "same"
            if any(v.get("severity") == "error" for v in entry.get("invariants_added") or []):
                status = "REGRESS!"

            gid_disp = gid if len(gid) <= g_width else (gid[: g_width - 1] + "…")
            lines.append(
                f"{gid_disp:<{g_width}} | {steps_col:>9} | {hubs_col:>7} | {merged_col:>7} | "
                f"{q_col:>8} | {tyds_a:>10.0f} | {task_delta_col:>13} | {walk_delta_col:>13} | "
                f"{intra_col:>10} | {log_col:>5} | {lvl_col:>5} | {inv_col:>5} | {status}"
            )

        if len(guides_map) > 1:
            lines.append("-" * len(header))
            ds = tot_steps_a - tot_steps_b
            dh = tot_hubs_a - tot_hubs_b
            dm = tot_merged_a - tot_merged_b
            dq = tot_q_a - tot_q_b
            dty = tot_tyds_a - tot_tyds_b
            dtpct = ((dty / tot_tyds_b) * 100.0) if tot_tyds_b > 0 else 0.0
            tot_task_delta = f"{dty:+.0f} {dtpct:+.1f}%" if abs(dty) >= 0.5 else "0"
            dy = tot_yds_a - tot_yds_b
            dpct = ((dy / tot_yds_b) * 100.0) if tot_yds_b > 0 else 0.0
            tot_walk_delta = f"{dy:+.0f} {dpct:+.1f}%" if abs(dy) >= 0.5 else "0"
            dintra = max_intra_a - max_intra_b
            tot_intra = f"{max_intra_a:.0f}({dintra:+.0f})" if abs(dintra) >= 1.0 else f"{max_intra_a:.0f}"
            lines.append(
                f"{'TOTAL':<{g_width}} | {f'{tot_steps_a}({ds:+d})' if ds else str(tot_steps_a):>9} | "
                f"{f'{tot_hubs_a}({dh:+d})' if dh else str(tot_hubs_a):>7} | "
                f"{f'{tot_merged_a}({dm:+d})' if dm else str(tot_merged_a):>7} | "
                f"{f'{tot_q_a}({dq:+d})' if dq else str(tot_q_a):>8} | "
                f"{tot_tyds_a:>10.0f} | {tot_task_delta:>13} | {tot_walk_delta:>13} | "
                f"{tot_intra:>10} | {'':>5} | {'':>5} | {'':>5} |"
            )
        lines.append("")

    # 4. Per-guide semantic details
    for gid, entry in guides_map.items():
        has_inv_delta = bool(entry.get("invariants_added") or entry.get("invariants_resolved"))
        if not entry["changed"] and not has_inv_delta and not show_unchanged:
            continue

        gdiff = entry["diff"]
        lines.append(f"=== {gid} ({entry['title']}) ===")
        if not entry["changed"] and not has_inv_delta:
            lines.append("  No semantic changes.")
            lines.append("")
            continue

        # Task-level walk & intra-step spread summary
        bm_g = entry["metrics_before"]
        am_g = entry["metrics_after"]
        if "task_walk_yards" in bm_g and "task_walk_yards" in am_g:
            tw_b, tw_a = bm_g["task_walk_yards"], am_g["task_walk_yards"]
            mi_b, mi_a = bm_g.get("max_intra_step_yards", 0.0), am_g.get("max_intra_step_yards", 0.0)
            lines.append(
                f"  Real task-walk: {tw_b:.0f} -> {tw_a:.0f} yds ({tw_a - tw_b:+.0f}) | "
                f"max intra-step: {mi_b:.0f} -> {mi_a:.0f} yds ({mi_a - mi_b:+.0f})"
            )

        # Solver metrics delta if both available
        sb = (entry.get("solver_before") or {}).get("solver_metrics") or {}
        sa = (entry.get("solver_after") or {}).get("solver_metrics") or {}
        if sb and sa:
            cost_b, cost_a = sb.get("total_cost"), sa.get("total_cost")
            tsec_b, tsec_a = sb.get("travel_sec"), sa.get("travel_sec")
            wsec_b, wsec_a = sb.get("work_sec"), sa.get("work_sec")
            if all(isinstance(v, (int, float)) for v in (cost_b, cost_a, tsec_b, tsec_a, wsec_b, wsec_a)):
                lines.append(
                    f"  Solver cost: {cost_b:.1f}s -> {cost_a:.1f}s ({cost_a - cost_b:+.1f}s) | "
                    f"travel {tsec_b:.1f}s -> {tsec_a:.1f}s ({tsec_a - tsec_b:+.1f}s) | "
                    f"work {wsec_b:.1f}s -> {wsec_a:.1f}s ({wsec_a - wsec_b:+.1f}s)"
                )

        if gdiff["schema_version_before"] != gdiff["schema_version_after"]:
            lines.append(f"  Schema version: {gdiff['schema_version_before']} -> {gdiff['schema_version_after']}")

        if gdiff["top_changes"]:
            lines.append("  Guide metadata: " + "; ".join(format_field_diff_inline(gdiff["top_changes"])))

        # Invariants
        for v in entry.get("invariants_added") or []:
            lines.append(f"  [+INV {v['severity'].upper()}] {v['code']}: {v['message']}")
        for v in entry.get("invariants_resolved") or []:
            lines.append(f"  [-INV RESOLVED] {v['code']}: {v['message']}")

        # Quests added / removed
        if gdiff["added_quests"]:
            lines.append(f"  Quests added ({len(gdiff['added_quests'])}):")
            for q in gdiff["added_quests"]:
                opt = " (optional)" if q["optional"] else ""
                lines.append(f"    + {q['label']}{opt}")
        if gdiff["removed_quests"]:
            lines.append(f"  Quests removed ({len(gdiff['removed_quests'])}):")
            for q in gdiff["removed_quests"]:
                opt = " (optional)" if q["optional"] else ""
                lines.append(f"    - {q['label']}{opt}")

        # Camp / hub grouping changes
        if gdiff["camp_merges"]:
            lines.append(f"  Camp merges ({len(gdiff['camp_merges'])}):")
            for m in gdiff["camp_merges"][: (None if detail else max_items)]:
                lines.append(f"    MERGE [{' + '.join(m['before_steps'])}] -> [{m['after_step']}]")
        if gdiff["camp_splits"]:
            lines.append(f"  Camp splits ({len(gdiff['camp_splits'])}):")
            for sp in gdiff["camp_splits"][: (None if detail else max_items)]:
                lines.append(f"    SPLIT [{sp['before_step']}] -> [{' + '.join(sp['after_steps'])}]")
        if gdiff["hub_consolidations"]:
            lines.append(f"  Hub consolidations ({len(gdiff['hub_consolidations'])}):")
            for m in gdiff["hub_consolidations"][: (None if detail else max_items)]:
                lines.append(f"    CONSOLIDATE [{len(m['before_steps'])} hubs] -> [{m['after_step']}]")
        if gdiff["hub_splits"]:
            lines.append(f"  Hub splits ({len(gdiff['hub_splits'])}):")
            for sp in gdiff["hub_splits"][: (None if detail else max_items)]:
                lines.append(f"    SPLIT [{sp['before_step']}] -> [{len(sp['after_steps'])} hubs]")

        # Moved quests
        moved = gdiff["moved_quests"]
        if moved:
            limit = None if detail else max_items
            shown = moved[:limit]
            lines.append(f"  Moved quests ({len(moved)}):")
            for q in shown:
                ba = f"#{q['before_accept'] + 1}" if q["before_accept"] is not None else "-"
                aa = f"#{q['after_accept'] + 1}" if q["after_accept"] is not None else "-"
                bt = f"#{q['before_turnin'] + 1}" if q["before_turnin"] is not None else "-"
                at = f"#{q['after_turnin'] + 1}" if q["after_turnin"] is not None else "-"
                lines.append(f"    ~ {q['label']}: accept {ba}->{aa}, turnin {bt}->{at} ({q['step_delta']:+d} steps)")
            if limit and len(moved) > limit:
                lines.append(f"    ... and {len(moved) - limit} more (use --detail to show all)")

        # Task field changes (onlyIf, waypoints, labels, newly added IR fields)
        tfc = gdiff["task_field_changes"]
        if tfc:
            limit = None if detail else max_items
            shown = tfc[:limit]
            lines.append(f"  Task attribute changes ({len(tfc)}):")
            for tc in shown:
                ql = tc["quest_label"] or tc["label"]
                oi_s = f" obj#{tc['obj_index']}" if tc["obj_index"] else ""
                diffs_s = "; ".join(format_field_diff_inline(tc["fields"]))
                lines.append(f"    * [{tc['type']}{oi_s}] {ql}: {diffs_s}")
            if limit and len(tfc) > limit:
                lines.append(f"    ... and {len(tfc) - limit} more (use --detail to show all)")

        # Step alignment summary + detailed step diff
        sa_sum = gdiff["step_alignment_summary"]
        lines.append(
            f"  Step alignment: {sa_sum['equal']} equal, {sa_sum['modified']} modified, "
            f"+{sa_sum['added']} added, -{sa_sum['removed']} removed"
        )
        if detail:
            lines.append("  Aligned step diff:")
            for row in gdiff["aligned_steps"]:
                op = row["op"]
                if op == "equal":
                    continue
                bs = row["before"]
                as_ = row["after"]
                if op == "added":
                    lines.append(f"    + [after #{as_['index'] + 1} {as_['kind']}] {as_['title']} ({as_['task_count']} tasks)")
                elif op == "removed":
                    lines.append(f"    - [before #{bs['index'] + 1} {bs['kind']}] {bs['title']} ({bs['task_count']} tasks)")
                elif op == "modified":
                    lines.append(
                        f"    ~ [#{bs['index'] + 1}->{as_['index'] + 1}] {bs['title']} -> {as_['title']}"
                    )
                    ch = row.get("changes") or {}
                    if ch.get("step_fields"):
                        lines.append("        fields: " + "; ".join(format_field_diff_inline(ch["step_fields"])))
                    for at in ch.get("added_tasks") or []:
                        lines.append(f"        + {at}")
                    for rt in ch.get("removed_tasks") or []:
                        lines.append(f"        - {rt}")
                    for ct in ch.get("changed_tasks") or []:
                        lines.append(f"        * {ct['type']} {ct['label']}: " + "; ".join(format_field_diff_inline(ct["fields"])))

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def format_check_cli(
    invariants: dict[str, list[dict[str, Any]]],
    metrics: dict[str, dict[str, Any]],
    *,
    target_label: str,
) -> tuple[str, int]:
    """Format standalone invariant check output and return (text, error_count)."""
    lines: list[str] = [f"Invariant Check: {target_label}", ""]
    total_errors = 0
    total_warnings = 0

    for gid in sorted(invariants):
        vs = invariants[gid]
        errs = [v for v in vs if v.get("severity") == "error"]
        warns = [v for v in vs if v.get("severity") != "error"]
        total_errors += len(errs)
        total_warnings += len(warns)
        m = metrics.get(gid, {})
        status = "FAIL" if errs else ("WARN" if warns else "PASS")
        lines.append(
            f"  [{status:4}] {gid:<46} steps={m.get('steps', 0):>3} quests={m.get('quests_turned_in', 0):>3} "
            f"task_yds={m.get('task_walk_yards', m.get('walk_yards', 0)):>6.0f} "
            f"step_yds={m.get('walk_yards', 0):>6.0f} max_intra={m.get('max_intra_step_yards', 0):>4.0f} "
            f"peak_log={m.get('peak_active_quests', 0):>2} "
            f"(errors={len(errs)}, warnings={len(warns)})"
        )
        for v in vs:
            lines.append(f"         - [{v['severity'].upper()}] {v['code']}: {v['message']}")

    lines.append("")
    lines.append(f"Total: {len(invariants)} guides, {total_errors} errors, {total_warnings} warnings")
    return "\n".join(lines) + "\n", total_errors
