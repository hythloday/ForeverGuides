#!/usr/bin/env python3
"""Self-contained HTML + SVG interactive comparison report generator.

Produces a single standalone HTML file with zero external dependencies:
  - Filterable summary metrics table & IR shape diff banner
  - Interactive 2D SVG route plot (Before vs After overlaid per mapId)
  - Side-by-side content-aligned step diff with task & field diffs
  - Quest delta table, camp merge/split highlights, and invariant findings
"""

from __future__ import annotations

import html
import json
from typing import Any

from .metrics import DEFAULT_MAP_WORLD_SIZE, MAP_WORLD_SIZES, ZONE_NAMES
from .normalize import NormalizedGuide
from .report_cli import format_field_diff_inline


def _extract_route_points(guide: NormalizedGuide) -> dict[int, list[dict[str, Any]]]:
    """Extract ordered route points grouped by mapId for 2D SVG plotting."""
    by_map: dict[int, list[dict[str, Any]]] = {}
    for step in guide.steps:
        mid = step.map_id
        pos = step.pos
        if mid is None or pos is None:
            continue
        by_map.setdefault(mid, []).append(
            {
                "idx": step.index + 1,
                "id": step.id,
                "title": step.title,
                "kind": step.kind,
                "x": round(pos[0], 4),
                "y": round(pos[1], 4),
                "tasks": [f"[{t.type}] {t.label}" for t in step.tasks[:8]],
                "task_count": len(step.tasks),
            }
        )
    return by_map


def _build_client_payload(
    report: dict[str, Any],
    before_guides: dict[str, NormalizedGuide],
    after_guides: dict[str, NormalizedGuide],
) -> dict[str, Any]:
    routes: dict[str, dict[str, Any]] = {}
    for gid in report.get("guides") or {}:
        b_pts = _extract_route_points(before_guides[gid]) if gid in before_guides else {}
        a_pts = _extract_route_points(after_guides[gid]) if gid in after_guides else {}
        map_ids = sorted(set(b_pts) | set(a_pts))
        maps_info: list[dict[str, Any]] = []
        for mid in map_ids:
            w, h = MAP_WORLD_SIZES.get(mid, DEFAULT_MAP_WORLD_SIZE)
            maps_info.append(
                {
                    "mapId": mid,
                    "name": ZONE_NAMES.get(mid, f"Map {mid}"),
                    "aspect": round(w / h, 4) if h else 1.5,
                    "before": b_pts.get(mid, []),
                    "after": a_pts.get(mid, []),
                }
            )
        routes[gid] = {"maps": maps_info}

    # Pre-format compact field diff strings for easy rendering
    formatted_guides: dict[str, Any] = {}
    for gid, entry in (report.get("guides") or {}).items():
        gdiff = entry["diff"]
        aligned_ui = []
        for row in gdiff["aligned_steps"]:
            ch = row.get("changes") or {}
            step_field_strs = format_field_diff_inline(ch.get("step_fields") or {})
            changed_task_strs = [
                f"[{ct['type']}] {ct['label']}: " + "; ".join(format_field_diff_inline(ct.get("fields") or {}))
                for ct in (ch.get("changed_tasks") or [])
            ]
            aligned_ui.append(
                {
                    "op": row["op"],
                    "before": row["before"],
                    "after": row["after"],
                    "step_field_strs": step_field_strs,
                    "added_tasks": ch.get("added_tasks") or [],
                    "removed_tasks": ch.get("removed_tasks") or [],
                    "changed_task_strs": changed_task_strs,
                }
            )
        tfc_ui = [
            {
                "type": tc["type"],
                "quest_id": tc["quest_id"],
                "quest_label": tc["quest_label"] or tc["label"],
                "obj_index": tc["obj_index"],
                "before_step": tc["before_step"],
                "after_step": tc["after_step"],
                "summary": "; ".join(format_field_diff_inline(tc.get("fields") or {})),
            }
            for tc in gdiff["task_field_changes"]
        ]
        formatted_guides[gid] = {
            "id": gid,
            "title": entry["title"],
            "changed": entry["changed"],
            "metrics_before": entry["metrics_before"],
            "metrics_after": entry["metrics_after"],
            "metrics_delta": entry["metrics_delta"],
            "solver_before": entry.get("solver_before"),
            "solver_after": entry.get("solver_after"),
            "invariants_added": entry.get("invariants_added") or [],
            "invariants_resolved": entry.get("invariants_resolved") or [],
            "invariants_existing": entry.get("invariants_existing") or [],
            "invariants_after_count": entry.get("invariants_after_count", 0),
            "schema_version_before": gdiff["schema_version_before"],
            "schema_version_after": gdiff["schema_version_after"],
            "top_changes": format_field_diff_inline(gdiff.get("top_changes") or {}),
            "added_quests": gdiff["added_quests"],
            "removed_quests": gdiff["removed_quests"],
            "moved_quests": gdiff["moved_quests"],
            "camp_merges": gdiff["camp_merges"],
            "camp_splits": gdiff["camp_splits"],
            "hub_consolidations": gdiff["hub_consolidations"],
            "hub_splits": gdiff["hub_splits"],
            "task_field_changes": tfc_ui,
            "step_alignment_summary": gdiff["step_alignment_summary"],
            "aligned_steps": aligned_ui,
            "routes": routes[gid],
        }

    return {
        "before_meta": report.get("before_meta") or {},
        "after_meta": report.get("after_meta") or {},
        "summary": report.get("summary") or {},
        "ir_shape_diff": report.get("ir_shape_diff") or {},
        "added_guides": report.get("added_guides") or [],
        "removed_guides": report.get("removed_guides") or [],
        "multizone_part_changes": report.get("multizone_part_changes") or {},
        "guides": formatted_guides,
    }


def render_compare_html(
    report: dict[str, Any],
    before_guides: dict[str, NormalizedGuide],
    after_guides: dict[str, NormalizedGuide],
) -> str:
    payload = _build_client_payload(report, before_guides, after_guides)
    # Safely escape closing script tags inside embedded JSON
    payload_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    b_label = html.escape(str((report.get("before_meta") or {}).get("label") or "Before"))
    a_label = html.escape(str((report.get("after_meta") or {}).get("label") or "After"))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>ForeverGuides Diff: {b_label} vs {a_label}</title>
<style>
  :root {{
    --bg: #0f1419;
    --panel: #171e26;
    --panel-alt: #1d2630;
    --border: #2a3644;
    --text: #e6edf3;
    --muted: #8b9bb0;
    --good: #3fb950;
    --bad: #f85149;
    --warn: #d29922;
    --accent: #58a6ff;
    --before: #7aa2f7;
    --after: #f59e0b;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  header {{
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    padding: 16px 24px;
  }}
  h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
  .meta-grid {{
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    font-size: 13px;
    color: var(--muted);
  }}
  .meta-grid strong {{ color: var(--text); }}
  .container {{ padding: 20px 24px; max-width: 1560px; margin: 0 auto; }}
  .cards {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 18px;
  }}
  .card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 14px;
  }}
  .card .label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .value {{ font-size: 22px; font-weight: 600; margin-top: 2px; }}
  .banner {{
    background: #221d12;
    border: 1px solid #6b5218;
    color: #f6d58e;
    border-radius: 8px;
    padding: 12px 16px;
    margin-bottom: 16px;
    font-size: 13px;
  }}
  .toolbar {{
    display: flex;
    gap: 12px;
    align-items: center;
    margin-bottom: 12px;
    flex-wrap: wrap;
  }}
  input[type="search"] {{
    background: var(--panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 7px 10px;
    min-width: 260px;
    font-size: 13px;
  }}
  label.toggle {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: var(--muted);
    cursor: pointer;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    font-size: 13px;
  }}
  th, td {{
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
    vertical-align: top;
  }}
  th {{
    background: var(--panel-alt);
    color: var(--muted);
    font-weight: 600;
    font-size: 12px;
    white-space: nowrap;
  }}
  td.num, th.num {{ text-align: right; font-family: var(--mono); }}
  tr.guide-row {{ cursor: pointer; }}
  tr.guide-row:hover {{ background: #1f2a37; }}
  tr.guide-row.selected {{ background: #1f334a; }}
  .pill {{
    display: inline-block;
    padding: 2px 7px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
  }}
  .pill.same {{ background: #222c37; color: var(--muted); }}
  .pill.changed {{ background: #1c324a; color: var(--accent); }}
  .pill.regress {{ background: #3e191c; color: var(--bad); }}
  .pill.good {{ background: #163320; color: var(--good); }}
  .good {{ color: var(--good); }}
  .bad {{ color: var(--bad); }}
  .warn {{ color: var(--warn); }}
  .muted {{ color: var(--muted); }}
  .mono {{ font-family: var(--mono); }}
  .detail-panel {{
    margin-top: 20px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 18px;
  }}
  .tabs {{
    display: flex;
    gap: 8px;
    border-bottom: 1px solid var(--border);
    margin: 12px 0 16px 0;
    padding-bottom: 8px;
  }}
  .tab-btn {{
    background: transparent;
    color: var(--muted);
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 12px;
    cursor: pointer;
    font-size: 13px;
    font-weight: 600;
  }}
  .tab-btn.active {{
    background: var(--panel-alt);
    color: var(--text);
    border-color: var(--border);
  }}
  .svg-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(480px, 1fr));
    gap: 16px;
  }}
  .svg-card {{
    background: #0c1015;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
  }}
  .svg-card h4 {{ margin: 0 0 8px 0; font-size: 14px; display: flex; justify-content: space-between; }}
  svg.route-svg {{ width: 100%; height: auto; display: block; background: #111821; border-radius: 6px; }}
  .step-op-equal {{ opacity: 0.72; }}
  .step-op-added {{ background: rgba(63, 185, 80, 0.12); }}
  .step-op-removed {{ background: rgba(248, 81, 73, 0.12); }}
  .step-op-modified {{ background: rgba(210, 153, 34, 0.12); }}
  .task-list {{ margin: 4px 0 0 0; padding-left: 16px; font-size: 12px; }}
  .task-list li {{ margin: 2px 0; }}
  .diff-badge {{ font-size: 11px; font-family: var(--mono); padding: 1px 5px; border-radius: 4px; }}
  .diff-badge.add {{ background: #163320; color: var(--good); }}
  .diff-badge.rem {{ background: #3e191c; color: var(--bad); }}
  .diff-badge.mod {{ background: #3a2d12; color: var(--warn); }}
  .tooltip {{
    position: fixed;
    pointer-events: none;
    background: #0b0f14;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 12px;
    max-width: 340px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.5);
    display: none;
    z-index: 1000;
  }}
</style>
</head>
<body>
<header>
  <h1>ForeverGuides Compiler Diff Report</h1>
  <div class="meta-grid" id="meta-bar"></div>
</header>
<div class="container">
  <div class="cards" id="summary-cards"></div>
  <div id="banners"></div>

  <div class="toolbar">
    <input type="search" id="search-box" placeholder="Filter guides or quest names..." />
    <label class="toggle"><input type="checkbox" id="changed-only" /> Changed guides only</label>
  </div>

  <table>
    <thead>
      <tr>
        <th>Guide</th>
        <th class="num">Steps</th>
        <th class="num">Hubs</th>
        <th class="num">Merged</th>
        <th class="num">Quests</th>
        <th class="num">Task Walk (yds)</th>
        <th class="num">Task Walk Δ</th>
        <th class="num">Step Walk Δ</th>
        <th class="num">Max Intra</th>
        <th class="num">Peak Log</th>
        <th class="num">Sim Lvl</th>
        <th class="num">Invariants</th>
        <th>Status</th>
      </tr>
    </thead>
    <tbody id="overview-body"></tbody>
  </table>

  <div class="detail-panel" id="detail-panel" style="display:none;"></div>
</div>
<div class="tooltip" id="tooltip"></div>

<script>
const DATA = {payload_json};

let selectedGuideId = null;
let activeTab = "route";
let showBeforeRoute = true;
let showAfterRoute = true;
let showStepNums = false;
let diffStepsOnly = true;

function esc(s) {{
  return String(s ?? "").replace(/[&<>"']/g, c => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }})[c]);
}}

function fmtDelta(val, lowerIsBetter = false, suffix = "") {{
  if (!val) return `<span class="muted">0${{suffix}}</span>`;
  const sign = val > 0 ? "+" : "";
  const cls = lowerIsBetter ? (val < 0 ? "good" : "bad") : (val > 0 ? "good" : "bad");
  const txt = Number.isInteger(val) ? `${{sign}}${{val}}${{suffix}}` : `${{sign}}${{val.toFixed(1)}}${{suffix}}`;
  return `<span class="${{cls}}">${{txt}}</span>`;
}}

function renderHeader() {{
  const bm = DATA.before_meta || {{}};
  const am = DATA.after_meta || {{}};
  document.getElementById("meta-bar").innerHTML = `
    <div><strong>Before:</strong> ${{esc(bm.label || "before")}} <span class="mono">${{esc(bm.git_commit || "")}}${{bm.git_dirty ? " (dirty)" : ""}}</span></div>
    <div><strong>After:</strong> ${{esc(am.label || "after")}} <span class="mono">${{esc(am.git_commit || "")}}${{am.git_dirty ? " (dirty)" : ""}}</span></div>
    <div><strong>DB:</strong> <span class="mono">${{esc(am.db_commit || bm.db_commit || "unknown")}}</span></div>
  `;

  const s = DATA.summary || {{}};
  const guides = Object.values(DATA.guides || {{}});
  const bYds = guides.reduce((acc, g) => acc + (g.metrics_before.walk_yards || 0), 0);
  const aYds = guides.reduce((acc, g) => acc + (g.metrics_after.walk_yards || 0), 0);
  const dYds = aYds - bYds;
  const pct = bYds > 0 ? (dYds / bYds * 100) : 0;
  const bTYds = guides.reduce((acc, g) => acc + (g.metrics_before.task_walk_yards ?? g.metrics_before.walk_yards ?? 0), 0);
  const aTYds = guides.reduce((acc, g) => acc + (g.metrics_after.task_walk_yards ?? g.metrics_after.walk_yards ?? 0), 0);
  const dTYds = aTYds - bTYds;
  const tPct = bTYds > 0 ? (dTYds / bTYds * 100) : 0;

  document.getElementById("summary-cards").innerHTML = `
    <div class="card"><div class="label">Guides Compared</div><div class="value">${{s.total_compared || 0}}</div></div>
    <div class="card"><div class="label">Changed</div><div class="value">${{s.changed_guides || 0}}</div></div>
    <div class="card"><div class="label">Total Task Walk Δ</div><div class="value">${{Math.abs(dTYds) < 0.5 ? "0 yds" : fmtDelta(Math.round(dTYds), true, " yds")}} <span style="font-size:13px">${{Math.abs(dTYds) >= 0.5 ? "(" + (tPct > 0 ? "+" : "") + tPct.toFixed(1) + "%)" : ""}}</span></div></div>
    <div class="card"><div class="label">Step-Centroid Δ</div><div class="value">${{Math.abs(dYds) < 0.5 ? "0 yds" : fmtDelta(Math.round(dYds), true, " yds")}} <span style="font-size:13px">${{Math.abs(dYds) >= 0.5 ? "(" + (pct > 0 ? "+" : "") + pct.toFixed(1) + "%)" : ""}}</span></div></div>
    <div class="card"><div class="label">New Inv Errors</div><div class="value ${{s.new_invariant_errors ? "bad" : "good"}}">${{s.new_invariant_errors || 0}}</div></div>
  `;

  const banners = [];
  if (Object.keys(DATA.ir_shape_diff || {{}}).length) {{
    const items = Object.entries(DATA.ir_shape_diff).map(([k, v]) => {{
      if (k === "schema_versions") return `schemaVersion: ${{JSON.stringify(v.before)}} &rarr; ${{JSON.stringify(v.after)}}`;
      const parts = [];
      if (v.added && v.added.length) parts.push("+" + v.added.join(", "));
      if (v.removed && v.removed.length) parts.push("-" + v.removed.join(", "));
      return `<strong>${{esc(k)}}</strong>: ${{esc(parts.join(" | "))}}`;
    }}).join("<br/>");
    banners.push(`<div class="banner"><strong>IR Format Changes Detected</strong><br/>${{items}}</div>`);
  }}
  if (Object.keys(DATA.multizone_part_changes || {{}}).length) {{
    const items = Object.entries(DATA.multizone_part_changes).map(([k, v]) =>
      `<strong>${{esc(k)}}</strong>: ${{esc(v.before_parts.join(" -> "))}} &rArr; ${{esc(v.after_parts.join(" -> "))}}`
    ).join("<br/>");
    banners.push(`<div class="banner"><strong>Multi-Zone Part Split Changes</strong><br/>${{items}}</div>`);
  }}
  if ((DATA.added_guides || []).length || (DATA.removed_guides || []).length) {{
    banners.push(`<div class="banner"><strong>Guide Set Changed</strong> &mdash; Added: ${{esc((DATA.added_guides || []).join(", ") || "none")}} | Removed: ${{esc((DATA.removed_guides || []).join(", ") || "none")}}</div>`);
  }}
  document.getElementById("banners").innerHTML = banners.join("");
}}

function renderOverview() {{
  const query = (document.getElementById("search-box").value || "").toLowerCase().trim();
  const changedOnly = document.getElementById("changed-only").checked;
  const tbody = document.getElementById("overview-body");
  const rows = [];

  for (const g of Object.values(DATA.guides || {{}})) {{
    if (changedOnly && !g.changed && !g.invariants_added.length && !g.invariants_resolved.length) continue;
    if (query) {{
      const hay = (g.id + " " + g.title + " " +
        g.added_quests.map(q => q.label).join(" ") + " " +
        g.removed_quests.map(q => q.label).join(" ") + " " +
        g.moved_quests.map(q => q.label).join(" ")).toLowerCase();
      if (!hay.includes(query)) continue;
    }}
    const am = g.metrics_after;
    const d = g.metrics_delta;
    const hasRegress = g.invariants_added.some(v => v.severity === "error");
    const statusPill = hasRegress
      ? `<span class="pill regress">REGRESS</span>`
      : g.changed
        ? `<span class="pill changed">CHANGED</span>`
        : `<span class="pill same">same</span>`;
    const walkPct = d.walk_yards_pct !== undefined && Math.abs(d.walk_yards || 0) >= 0.5
      ? ` (${{d.walk_yards_pct > 0 ? "+" : ""}}${{d.walk_yards_pct.toFixed(1)}}%)`
      : "";
    const tWalkA = am.task_walk_yards ?? am.walk_yards ?? 0;
    const tWalkD = d.task_walk_yards ?? (tWalkA - (g.metrics_before.task_walk_yards ?? g.metrics_before.walk_yards ?? 0));
    const tWalkPct = d.task_walk_yards_pct !== undefined && Math.abs(tWalkD) >= 0.5
      ? ` (${{d.task_walk_yards_pct > 0 ? "+" : ""}}${{d.task_walk_yards_pct.toFixed(1)}}%)`
      : "";
    const maxIntraA = am.max_intra_step_yards ?? 0;
    const maxIntraD = d.max_intra_step_yards ?? (maxIntraA - (g.metrics_before.max_intra_step_yards ?? 0));
    const invTxt = `${{g.invariants_after_count}}${{(g.invariants_added.length || g.invariants_resolved.length) ? ` (+${{g.invariants_added.length}}/-${{g.invariants_resolved.length}})` : ""}}`;

    rows.push(`
      <tr class="guide-row ${{selectedGuideId === g.id ? "selected" : ""}}" onclick="selectGuide('${{esc(g.id)}}')">
        <td><strong>${{esc(g.id)}}</strong><div class="muted" style="font-size:12px">${{esc(g.title)}}</div></td>
        <td class="num">${{am.steps}} ${{d.steps ? fmtDelta(d.steps, true) : ""}}</td>
        <td class="num">${{am.hub_steps}} ${{d.hub_steps ? fmtDelta(d.hub_steps, true) : ""}}</td>
        <td class="num">${{am.merged_camp_steps}} ${{d.merged_camp_steps ? fmtDelta(d.merged_camp_steps, false) : ""}}</td>
        <td class="num">${{am.quests_turned_in}} ${{d.quests_turned_in ? fmtDelta(d.quests_turned_in, false) : ""}}</td>
        <td class="num">${{Math.round(tWalkA)}}</td>
        <td class="num">${{Math.abs(tWalkD) >= 0.5 ? fmtDelta(Math.round(tWalkD), true) + tWalkPct : '<span class="muted">0</span>'}}</td>
        <td class="num">${{Math.abs(d.walk_yards || 0) >= 0.5 ? fmtDelta(Math.round(d.walk_yards), true) + walkPct : '<span class="muted">0</span>'}}</td>
        <td class="num">${{Math.round(maxIntraA)}} ${{Math.abs(maxIntraD) >= 1 ? fmtDelta(Math.round(maxIntraD), true) : ""}}</td>
        <td class="num">${{am.peak_active_quests}} ${{d.peak_active_quests ? fmtDelta(d.peak_active_quests, true) : ""}}</td>
        <td class="num">${{am.final_sim_level}} ${{d.final_sim_level ? fmtDelta(d.final_sim_level, false) : ""}}</td>
        <td class="num">${{invTxt}}</td>
        <td>${{statusPill}}</td>
      </tr>
    `);
  }}
  tbody.innerHTML = rows.join("") || `<tr><td colspan="13" class="muted">No matching guides.</td></tr>`;
}}

function selectGuide(gid) {{
  selectedGuideId = gid;
  renderOverview();
  renderDetail();
}}

function buildSvgPlot(mapInfo) {{
  const W = 600;
  const H = Math.round(W / (mapInfo.aspect || 1.5));
  const pad = 28;
  const allPts = [...(mapInfo.before || []), ...(mapInfo.after || [])];
  if (!allPts.length) return `<div class="muted">No coordinates on this map.</div>`;

  let minX = Math.min(...allPts.map(p => p.x)), maxX = Math.max(...allPts.map(p => p.x));
  let minY = Math.min(...allPts.map(p => p.y)), maxY = Math.max(...allPts.map(p => p.y));
  const spanX = Math.max(0.08, maxX - minX);
  const spanY = Math.max(0.08, maxY - minY);
  minX = Math.max(0, minX - spanX * 0.08);
  maxX = Math.min(1, maxX + spanX * 0.08);
  minY = Math.max(0, minY - spanY * 0.08);
  maxY = Math.min(1, maxY + spanY * 0.08);

  const sx = x => pad + ((x - minX) / Math.max(1e-6, maxX - minX)) * (W - 2 * pad);
  const sy = y => pad + ((y - minY) / Math.max(1e-6, maxY - minY)) * (H - 2 * pad);

  function renderPath(pts, color, dashed, seriesName) {{
    if (!pts.length) return "";
    let segs = [];
    for (let i = 1; i < pts.length; i++) {{
      const p0 = pts[i - 1], p1 = pts[i];
      const isDs = p1.kind === "death_skip";
      segs.push(`<line x1="${{sx(p0.x).toFixed(1)}}" y1="${{sy(p0.y).toFixed(1)}}" x2="${{sx(p1.x).toFixed(1)}}" y2="${{sy(p1.y).toFixed(1)}}" stroke="${{isDs ? '#f85149' : color}}" stroke-width="${{isDs ? 1.5 : 2}}" stroke-opacity="0.72" ${{dashed || isDs ? 'stroke-dasharray="5,4"' : ''}} />`);
    }}
    let nodes = [];
    for (const p of pts) {{
      const cx = sx(p.x).toFixed(1), cy = sy(p.y).toFixed(1);
      const tip = esc(JSON.stringify({{ series: seriesName, idx: p.idx, title: p.title, kind: p.kind, x: p.x, y: p.y, tasks: p.tasks, task_count: p.task_count }}));
      if (p.kind === "hub") {{
        nodes.push(`<rect x="${{(sx(p.x)-4).toFixed(1)}}" y="${{(sy(p.y)-4).toFixed(1)}}" width="8" height="8" fill="${{color}}" stroke="#0b0f14" stroke-width="1" data-tip="${{tip}}" class="pt-node" />`);
      }} else if (p.kind === "death_skip") {{
        nodes.push(`<circle cx="${{cx}}" cy="${{cy}}" r="5" fill="#f85149" stroke="#fff" stroke-width="1" data-tip="${{tip}}" class="pt-node" />`);
      }} else {{
        const r = p.kind === "merged_camp" ? 5 : 3.5;
        nodes.push(`<circle cx="${{cx}}" cy="${{cy}}" r="${{r}}" fill="${{color}}" stroke="#0b0f14" stroke-width="1" data-tip="${{tip}}" class="pt-node" />`);
      }}
      if (showStepNums) {{
        nodes.push(`<text x="${{(sx(p.x)+5).toFixed(1)}}" y="${{(sy(p.y)-4).toFixed(1)}}" font-size="9" fill="${{color}}">${{p.idx}}</text>`);
      }}
    }}
    return segs.join("") + nodes.join("");
  }}

  const gridLines = [];
  for (let g = 0; g <= 4; g++) {{
    const gx = pad + (W - 2 * pad) * g / 4;
    const gy = pad + (H - 2 * pad) * g / 4;
    gridLines.push(`<line x1="${{gx}}" y1="${{pad}}" x2="${{gx}}" y2="${{H-pad}}" stroke="#1d2835" stroke-width="1" />`);
    gridLines.push(`<line x1="${{pad}}" y1="${{gy}}" x2="${{W-pad}}" y2="${{gy}}" stroke="#1d2835" stroke-width="1" />`);
  }}

  return `
    <div class="svg-card">
      <h4><span>${{esc(mapInfo.name)}} (map ${{mapInfo.mapId}})</span><span class="muted" style="font-size:12px">Before: ${{mapInfo.before.length}} pts &middot; After: ${{mapInfo.after.length}} pts</span></h4>
      <svg class="route-svg" viewBox="0 0 ${{W}} ${{H}}">
        ${{gridLines.join("")}}
        ${{showBeforeRoute ? renderPath(mapInfo.before, "#7aa2f7", true, "Before") : ""}}
        ${{showAfterRoute ? renderPath(mapInfo.after, "#f59e0b", false, "After") : ""}}
      </svg>
    </div>
  `;
}}

function renderRouteTab(g) {{
  const maps = (g.routes && g.routes.maps) || [];
  return `
    <div class="toolbar">
      <label class="toggle"><input type="checkbox" ${{showBeforeRoute ? "checked" : ""}} onchange="showBeforeRoute=this.checked; renderDetail();" /> <span style="color:#7aa2f7">Before (dashed blue)</span></label>
      <label class="toggle"><input type="checkbox" ${{showAfterRoute ? "checked" : ""}} onchange="showAfterRoute=this.checked; renderDetail();" /> <span style="color:#f59e0b">After (solid amber)</span></label>
      <label class="toggle"><input type="checkbox" ${{showStepNums ? "checked" : ""}} onchange="showStepNums=this.checked; renderDetail();" /> Step numbers</label>
      <span class="muted" style="font-size:12px">Squares = Hubs &middot; Circles = Camps &middot; Red = Death-Skip</span>
    </div>
    <div class="svg-grid">${{maps.map(buildSvgPlot).join("")}}</div>
  `;
}}

function renderStepCell(step) {{
  if (!step) return `<span class="muted">&mdash;</span>`;
  const pos = step.pos ? `(${{(step.pos[0]*100).toFixed(1)}}, ${{(step.pos[1]*100).toFixed(1)}})` : "";
  const tasksHtml = (step.tasks || []).map(t => `<li><span class="mono">[${{esc(t.type)}}]</span> ${{esc(t.label)}}${{t.optional ? ' <span class="muted">(opt)</span>' : ''}}</li>`).join("");
  return `
    <div><strong>#${{step.index + 1}}</strong> ${{esc(step.title)}} <span class="muted mono" style="font-size:11px">[${{esc(step.kind)}}] ${{esc(pos)}}</span></div>
    <ul class="task-list">${{tasksHtml}}</ul>
  `;
}}

function renderStepsTab(g) {{
  const rows = (g.aligned_steps || []).filter(r => !diffStepsOnly || r.op !== "equal");
  const trs = rows.map(r => {{
    const notes = [];
    for (const s of r.step_field_strs || []) notes.push(`<div><span class="diff-badge mod">FIELD</span> ${{esc(s)}}</div>`);
    for (const s of r.added_tasks || []) notes.push(`<div><span class="diff-badge add">+TASK</span> ${{esc(s)}}</div>`);
    for (const s of r.removed_tasks || []) notes.push(`<div><span class="diff-badge rem">-TASK</span> ${{esc(s)}}</div>`);
    for (const s of r.changed_task_strs || []) notes.push(`<div><span class="diff-badge mod">~TASK</span> ${{esc(s)}}</div>`);
    return `
      <tr class="step-op-${{r.op}}">
        <td class="mono" style="width:84px">${{esc(r.op.toUpperCase())}}</td>
        <td style="width:42%">${{renderStepCell(r.before)}}</td>
        <td style="width:42%">${{renderStepCell(r.after)}}</td>
        <td>${{notes.join("") || '<span class="muted">&mdash;</span>'}}</td>
      </tr>
    `;
  }}).join("");
  const sum = g.step_alignment_summary || {{}};
  return `
    <div class="toolbar">
      <label class="toggle"><input type="checkbox" ${{diffStepsOnly ? "checked" : ""}} onchange="diffStepsOnly=this.checked; renderDetail();" /> Show changed steps only</label>
      <span class="muted" style="font-size:12px">${{sum.equal || 0}} equal &middot; ${{sum.modified || 0}} modified &middot; +${{sum.added || 0}} added &middot; -${{sum.removed || 0}} removed</span>
    </div>
    <table>
      <thead><tr><th>Op</th><th>Before</th><th>After</th><th>Changes</th></tr></thead>
      <tbody>${{trs || '<tr><td colspan="4" class="muted">No step differences.</td></tr>'}}</tbody>
    </table>
  `;
}}

function renderQuestsTab(g) {{
  const sections = [];
  if (g.invariants_added.length || g.invariants_resolved.length || g.invariants_existing.length) {{
    const invRows = [
      ...g.invariants_added.map(v => `<tr><td><span class="diff-badge rem">NEW ${{esc(v.severity.toUpperCase())}}</span></td><td class="mono">${{esc(v.code)}}</td><td>${{esc(v.message)}}</td></tr>`),
      ...g.invariants_resolved.map(v => `<tr><td><span class="diff-badge add">RESOLVED</span></td><td class="mono">${{esc(v.code)}}</td><td>${{esc(v.message)}}</td></tr>`),
      ...g.invariants_existing.map(v => `<tr><td><span class="diff-badge mod">EXISTING</span></td><td class="mono">${{esc(v.code)}}</td><td>${{esc(v.message)}}</td></tr>`),
    ].join("");
    sections.push(`<h3>Invariants</h3><table><thead><tr><th>Status</th><th>Code</th><th>Message</th></tr></thead><tbody>${{invRows}}</tbody></table>`);
  }}
  if (g.added_quests.length || g.removed_quests.length) {{
    const qRows = [
      ...g.added_quests.map(q => `<tr><td><span class="diff-badge add">ADDED</span></td><td>${{esc(q.label)}}</td><td class="mono">${{q.accept_step !== null ? '#' + (q.accept_step + 1) : '-'}}</td><td class="mono">${{q.turnin_step !== null ? '#' + (q.turnin_step + 1) : '-'}}</td></tr>`),
      ...g.removed_quests.map(q => `<tr><td><span class="diff-badge rem">REMOVED</span></td><td>${{esc(q.label)}}</td><td class="mono">${{q.accept_step !== null ? '#' + (q.accept_step + 1) : '-'}}</td><td class="mono">${{q.turnin_step !== null ? '#' + (q.turnin_step + 1) : '-'}}</td></tr>`),
    ].join("");
    sections.push(`<h3>Added / Removed Quests</h3><table><thead><tr><th>Change</th><th>Quest</th><th>Accept Step</th><th>Turnin Step</th></tr></thead><tbody>${{qRows}}</tbody></table>`);
  }}
  if (g.camp_merges.length || g.camp_splits.length || g.hub_consolidations.length || g.hub_splits.length) {{
    const gRows = [
      ...g.camp_merges.map(m => `<tr><td><span class="diff-badge add">CAMP MERGE</span></td><td>${{esc(m.before_steps.join(" + "))}}</td><td>${{esc(m.after_step)}}</td></tr>`),
      ...g.camp_splits.map(s => `<tr><td><span class="diff-badge rem">CAMP SPLIT</span></td><td>${{esc(s.before_step)}}</td><td>${{esc(s.after_steps.join(" + "))}}</td></tr>`),
      ...g.hub_consolidations.map(m => `<tr><td><span class="diff-badge add">HUB MERGE</span></td><td>${{esc(m.before_steps.join(" + "))}}</td><td>${{esc(m.after_step)}}</td></tr>`),
      ...g.hub_splits.map(s => `<tr><td><span class="diff-badge rem">HUB SPLIT</span></td><td>${{esc(s.before_step)}}</td><td>${{esc(s.after_steps.join(" + "))}}</td></tr>`),
    ].join("");
    sections.push(`<h3>Camp &amp; Hub Grouping Changes</h3><table><thead><tr><th>Type</th><th>Before</th><th>After</th></tr></thead><tbody>${{gRows}}</tbody></table>`);
  }}
  if (g.moved_quests.length) {{
    const mRows = g.moved_quests.map(q => `
      <tr>
        <td>${{esc(q.label)}}</td>
        <td class="mono">${{q.before_accept !== null ? '#' + (q.before_accept + 1) : '-'}} &rarr; ${{q.after_accept !== null ? '#' + (q.after_accept + 1) : '-'}}</td>
        <td class="mono">${{q.before_turnin !== null ? '#' + (q.before_turnin + 1) : '-'}} &rarr; ${{q.after_turnin !== null ? '#' + (q.after_turnin + 1) : '-'}}</td>
        <td class="num">${{q.step_delta > 0 ? '+' : ''}}${{q.step_delta}}</td>
      </tr>
    `).join("");
    sections.push(`<h3>Moved Quests (${{g.moved_quests.length}})</h3><table><thead><tr><th>Quest</th><th>Accept</th><th>Turn-in</th><th class="num">Step Δ</th></tr></thead><tbody>${{mRows}}</tbody></table>`);
  }}
  if (g.task_field_changes.length) {{
    const tRows = g.task_field_changes.map(t => `
      <tr>
        <td class="mono">${{esc(t.type)}}${{t.obj_index ? ' #' + t.obj_index : ''}}</td>
        <td>${{esc(t.quest_label)}}</td>
        <td class="mono" style="font-size:12px">${{esc(t.summary)}}</td>
      </tr>
    `).join("");
    sections.push(`<h3>Task Field &amp; IR Attribute Changes (${{g.task_field_changes.length}})</h3><table><thead><tr><th>Task</th><th>Quest / Label</th><th>Changes</th></tr></thead><tbody>${{tRows}}</tbody></table>`);
  }}
  return sections.join("") || `<div class="muted">No quest, grouping, or invariant differences.</div>`;
}}

function renderDetail() {{
  const panel = document.getElementById("detail-panel");
  if (!selectedGuideId || !DATA.guides[selectedGuideId]) {{
    panel.style.display = "none";
    return;
  }}
  const g = DATA.guides[selectedGuideId];
  panel.style.display = "block";
  const body = activeTab === "route" ? renderRouteTab(g) : activeTab === "steps" ? renderStepsTab(g) : renderQuestsTab(g);
  panel.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
      <div>
        <h2 style="margin:0; font-size:18px">${{esc(g.title)}} <span class="muted mono" style="font-size:13px">${{esc(g.id)}}</span></h2>
        ${{g.top_changes.length ? `<div class="muted" style="font-size:12px">Meta changes: ${{esc(g.top_changes.join("; "))}}</div>` : ""}}
      </div>
      <div class="mono" style="font-size:12px; color:var(--muted)">
        Steps: ${{g.metrics_before.steps}} &rarr; ${{g.metrics_after.steps}} |
        Walk: ${{Math.round(g.metrics_before.walk_yards)}} &rarr; ${{Math.round(g.metrics_after.walk_yards)}} yds
      </div>
    </div>
    <div class="tabs">
      <button class="tab-btn ${{activeTab === 'route' ? 'active' : ''}}" onclick="activeTab='route'; renderDetail();">2D Route Plot</button>
      <button class="tab-btn ${{activeTab === 'steps' ? 'active' : ''}}" onclick="activeTab='steps'; renderDetail();">Side-by-Side Steps</button>
      <button class="tab-btn ${{activeTab === 'quests' ? 'active' : ''}}" onclick="activeTab='quests'; renderDetail();">Quests, Merges &amp; Invariants</button>
    </div>
    ${{body}}
  `;
  attachTooltips();
}}

function attachTooltips() {{
  const tip = document.getElementById("tooltip");
  document.querySelectorAll(".pt-node").forEach(el => {{
    el.addEventListener("mouseenter", ev => {{
      const d = JSON.parse(el.getAttribute("data-tip"));
      const tHtml = (d.tasks || []).map(t => `<div>${{esc(t)}}</div>`).join("");
      const more = d.task_count > d.tasks.length ? `<div class="muted">+${{d.task_count - d.tasks.length}} more...</div>` : "";
      tip.innerHTML = `<strong>[${{esc(d.series)}} #${{d.idx}}]</strong> ${{esc(d.title)}}<div class="muted mono">(${{(d.x*100).toFixed(1)}}, ${{(d.y*100).toFixed(1)}}) &middot; ${{esc(d.kind)}}</div><div style="margin-top:4px">${{tHtml}}${{more}}</div>`;
      tip.style.display = "block";
    }});
    el.addEventListener("mousemove", ev => {{
      tip.style.left = Math.min(window.innerWidth - 360, ev.clientX + 14) + "px";
      tip.style.top = Math.min(window.innerHeight - 160, ev.clientY + 14) + "px";
    }});
    el.addEventListener("mouseleave", () => {{ tip.style.display = "none"; }});
  }});
}}

document.getElementById("search-box").addEventListener("input", renderOverview);
document.getElementById("changed-only").addEventListener("change", renderOverview);

renderHeader();
// Auto-select first changed guide (or first guide)
const allGuides = Object.values(DATA.guides || {{}});
const firstChanged = allGuides.find(g => g.changed) || allGuides[0];
if (firstChanged) selectedGuideId = firstChanged.id;
renderOverview();
renderDetail();
</script>
</body>
</html>
"""
