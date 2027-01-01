#!/usr/bin/env python3
"""Build snapshot metadata and render GitHub Markdown release notes / CI diff summaries.

Usage:
    # Assemble a lightweight snapshot directory from already-compiled build/guides + metrics
    python3 pipeline/format_release_notes.py snapshot-meta \
        --guides-dir build/guides --metrics-dir build/metrics \
        --db build/forever.sqlite --label v0.2.2 --git-ref v0.2.2 \
        --out-dir build/current_snapshot

    # Render Markdown for GitHub Releases, Job Summaries, or PR comments
    python3 pipeline/format_release_notes.py render \
        --mode release --version 0.2.2 --previous-tag v0.2.1 \
        --diff-json build/dist/ForeverGuide-diff-v0.2.1-to-v0.2.2.json \
        --diff-cli build/diff_summary.txt \
        --db build/forever.sqlite \
        --zip-name ForeverGuide-0.2.2.zip \
        --html-name ForeverGuide-diff-v0.2.1-to-v0.2.2.html \
        --out build/release_notes.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = Path(__file__).resolve().parent
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from guide_eval.metrics import (  # noqa: E402
    QuestDBContext,
    check_guide_invariants,
    compute_guide_metrics,
)
from guide_eval.normalize import extract_ir_shape, normalize_guide  # noqa: E402

MAX_DETAIL_CHARS = 35_000


def _read_db_meta(db_path: Path | None) -> dict[str, str]:
    if db_path is None or not db_path.is_file():
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute("SELECT key, value FROM ingest_meta").fetchall()
        conn.close()
        return {str(k): str(v) for k, v in rows}
    except sqlite3.Error:
        return {}


def _git_short_head(repo_root: Path = REPO_ROOT) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except OSError:
        pass
    return "unknown"


def _git_changelog(previous_tag: str | None, repo_root: Path = REPO_ROOT) -> list[str]:
    if not previous_tag:
        return []
    try:
        res = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "log",
                f"{previous_tag}..HEAD",
                "--no-merges",
                "--pretty=format:%s (%h)",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return []
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        return lines
    except OSError:
        return []


def assemble_snapshot(
    *,
    guides_dir: Path,
    out_dir: Path,
    label: str,
    db_path: Path | None = None,
    metrics_dir: Path | None = None,
    git_ref: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """Package already-compiled guide JSONs into a diff_guides-compatible snapshot directory."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    target_guides = out_dir / "guides"
    target_guides.mkdir(parents=True, exist_ok=True)

    raw_guides: dict[str, dict[str, Any]] = {}
    for src in sorted(guides_dir.glob("*.json")):
        if src.name == "snapshot.json" or src.name.endswith(".metrics.json"):
            continue
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "steps" not in raw:
            continue
        shutil.copy2(src, target_guides / src.name)
        gid = str(raw.get("id") or src.stem)
        raw_guides[gid] = raw

    solver_metrics: dict[str, dict[str, Any]] = {}
    if metrics_dir is not None and metrics_dir.is_dir():
        target_metrics = out_dir / "metrics"
        target_metrics.mkdir(parents=True, exist_ok=True)
        for p in sorted(metrics_dir.glob("*.metrics.json")):
            shutil.copy2(p, target_metrics / p.name)
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for gid in data.get("guide_ids") or []:
                solver_metrics[str(gid)] = data

    db = QuestDBContext.from_sqlite(db_path if (db_path and db_path.is_file()) else None)
    norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
    computed_metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
    invariants = check_guide_invariants(norm_guides, db=db)

    meta = {
        "snapshot_format": 1,
        "label": label,
        "git_ref": git_ref,
        "git_commit": _git_short_head(repo_root),
        "git_branch": None,
        "git_dirty": False,
        "db_commit": db.db_commit,
        "db_path": str(db_path) if db_path else None,
        "only": None,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "guide_count": len(raw_guides),
        "ir_shape": extract_ir_shape(raw_guides),
        "metrics": computed_metrics,
        "solver_metrics": solver_metrics,
        "invariants": invariants,
    }
    (out_dir / "snapshot.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return out_dir


def _fmt_int_delta(val: int, delta: int) -> str:
    return f"{val} ({delta:+d})" if delta else str(val)


def render_diff_markdown(report: dict[str, Any]) -> list[str]:
    """Render a structured diff_guides JSON report into GitHub-Flavored Markdown lines."""
    lines: list[str] = []
    before_meta = report.get("before_meta") or {}
    after_meta = report.get("after_meta") or {}
    summary = report.get("summary") or {}

    before_label = before_meta.get("label") or before_meta.get("git_ref") or "previous"
    after_label = after_meta.get("label") or after_meta.get("git_ref") or "current"

    meta_bits = [f"**Baseline:** `{before_label}`"]
    if before_meta.get("db_commit") and before_meta.get("db_commit") != "unknown":
        meta_bits[-1] += f" (QuestieDB `{before_meta['db_commit']}`)"
    meta_bits.append(f"**Candidate:** `{after_label}`")
    if after_meta.get("db_commit") and after_meta.get("db_commit") != "unknown":
        meta_bits[-1] += f" (QuestieDB `{after_meta['db_commit']}`)"
    lines.append(" · ".join(meta_bits))
    lines.append("")

    changed = int(summary.get("changed_guides", 0))
    unchanged = int(summary.get("unchanged_guides", 0))
    added = int(summary.get("added_guides", 0))
    removed = int(summary.get("removed_guides", 0))
    new_inv = int(summary.get("new_invariant_errors", 0))
    res_inv = int(summary.get("resolved_invariant_errors", 0))

    lines.append(
        f"**Summary:** {changed} changed, {unchanged} unchanged, "
        f"+{added}/-{removed} guides · "
        f"**Invariant errors:** +{new_inv} new / -{res_inv} resolved"
    )
    lines.append("")

    ir_diff = report.get("ir_shape_diff") or {}
    if ir_diff:
        lines.append("**IR Format Changes:**")
        if "schema_versions" in ir_diff:
            sv = ir_diff["schema_versions"]
            lines.append(f"- `schemaVersion`: `{sv['before']}` -> `{sv['after']}`")
        for bucket, changes in ir_diff.items():
            if bucket == "schema_versions":
                continue
            pieces = []
            if changes.get("added"):
                pieces.append("+" + ", ".join(f"`{x}`" for x in changes["added"]))
            if changes.get("removed"):
                pieces.append("-" + ", ".join(f"`{x}`" for x in changes["removed"]))
            lines.append(f"- `{bucket}`: {' | '.join(pieces)}")
        lines.append("")

    added_guides = report.get("added_guides") or []
    removed_guides = report.get("removed_guides") or []
    if added_guides:
        lines.append("**Added Guides:** " + ", ".join(f"`{g}`" for g in added_guides))
    if removed_guides:
        lines.append("**Removed Guides:** " + ", ".join(f"`{g}`" for g in removed_guides))
    if added_guides or removed_guides:
        lines.append("")

    guides_map: dict[str, dict[str, Any]] = report.get("guides") or {}
    if guides_map:
        lines.append("| Guide | Steps | Hubs | Merged | Quests | Walk (yds) | Walk Δ | Invariants | Status |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")

        tot_steps_b = tot_steps_a = 0
        tot_hubs_b = tot_hubs_a = 0
        tot_merged_b = tot_merged_a = 0
        tot_q_b = tot_q_a = 0
        tot_yds_b = tot_yds_a = 0.0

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

            steps_col = _fmt_int_delta(am.get("steps", 0), d.get("steps", 0))
            hubs_col = _fmt_int_delta(am.get("hub_steps", 0), d.get("hub_steps", 0))
            merged_col = _fmt_int_delta(am.get("merged_camp_steps", 0), d.get("merged_camp_steps", 0))
            q_col = _fmt_int_delta(am.get("quests_turned_in", 0), d.get("quests_turned_in", 0))

            yds_a = am.get("walk_yards", 0.0)
            yds_d = d.get("walk_yards", 0.0)
            yds_pct = d.get("walk_yards_pct")
            if abs(yds_d) >= 0.5:
                pct_s = f" ({yds_pct:+.1f}%)" if yds_pct is not None else ""
                walk_delta_col = f"{yds_d:+.0f}{pct_s}"
            else:
                walk_delta_col = "0"

            inv_new = len(entry.get("invariants_added") or [])
            inv_res = len(entry.get("invariants_resolved") or [])
            inv_tot = entry.get("invariants_after_count", 0)
            inv_col = f"{inv_tot} (+{inv_new}/-{inv_res})" if (inv_new or inv_res) else str(inv_tot)

            if any(v.get("severity") == "error" for v in entry.get("invariants_added") or []):
                status = "REGRESS"
            elif entry.get("changed"):
                status = "CHANGED"
            else:
                status = "same"

            lines.append(
                f"| `{gid}` | {steps_col} | {hubs_col} | {merged_col} | "
                f"{q_col} | {yds_a:,.0f} | {walk_delta_col} | {inv_col} | {status} |"
            )

        if len(guides_map) > 1:
            ds = tot_steps_a - tot_steps_b
            dh = tot_hubs_a - tot_hubs_b
            dm = tot_merged_a - tot_merged_b
            dq = tot_q_a - tot_q_b
            dy = tot_yds_a - tot_yds_b
            dpct = ((dy / tot_yds_b) * 100.0) if tot_yds_b > 0 else 0.0
            tot_walk_delta = f"{dy:+.0f} ({dpct:+.1f}%)" if abs(dy) >= 0.5 else "0"
            lines.append(
                f"| **TOTAL** | **{_fmt_int_delta(tot_steps_a, ds)}** | "
                f"**{_fmt_int_delta(tot_hubs_a, dh)}** | "
                f"**{_fmt_int_delta(tot_merged_a, dm)}** | "
                f"**{_fmt_int_delta(tot_q_a, dq)}** | "
                f"**{tot_yds_a:,.0f}** | **{tot_walk_delta}** | | |"
            )
        lines.append("")

    return lines


def render_document(
    *,
    mode: str,
    version: str | None = None,
    previous_tag: str | None = None,
    diff_json_path: Path | None = None,
    diff_cli_path: Path | None = None,
    check_cli_path: Path | None = None,
    db_path: Path | None = None,
    zip_name: str | None = None,
    html_name: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> str:
    lines: list[str] = []
    db_meta = _read_db_meta(db_path)
    qdb_commit = db_meta.get("questiedb_commit", "unknown")

    if mode == "release":
        title = f"ForeverGuide v{version}" if version else "ForeverGuide Release"
        lines.append(f"## {title}")
        lines.append("")
        meta_parts = []
        if version:
            meta_parts.append(f"**Version:** `{version}`")
        if qdb_commit and qdb_commit != "unknown":
            meta_parts.append(f"**QuestieDB:** `{qdb_commit}`")
        if previous_tag:
            meta_parts.append(f"**Previous release:** `{previous_tag}`")
        if meta_parts:
            lines.append(" · ".join(meta_parts))
            lines.append("")
    elif mode == "pr":
        lines.append("<!-- foreverguide-diff-comment -->")
        lines.append("## ForeverGuide Build & Guide Diff")
        lines.append("")
        if qdb_commit and qdb_commit != "unknown":
            lines.append(f"**QuestieDB:** `{qdb_commit}`")
            lines.append("")
    else:
        lines.append("## ForeverGuide Build Summary")
        lines.append("")
        if version:
            lines.append(f"**Version:** `{version}` · **QuestieDB:** `{qdb_commit}`")
            lines.append("")

    if mode == "release":
        commits = _git_changelog(previous_tag, repo_root=repo_root)
        if commits:
            lines.append(f"### Changes since `{previous_tag}`")
            lines.append("")
            for c in commits[:100]:
                lines.append(f"- {c}")
            if len(commits) > 100:
                lines.append(f"- *(and {len(commits) - 100} more commits)*")
            lines.append("")

    if diff_json_path is not None and diff_json_path.is_file():
        report = json.loads(diff_json_path.read_text(encoding="utf-8"))
        heading = (
            f"### Guide Diff (`{previous_tag}` -> `v{version}`)"
            if (mode == "release" and previous_tag and version)
            else "### Guide Diff"
        )
        lines.append(heading)
        lines.append("")
        lines.extend(render_diff_markdown(report))
    elif mode == "release" and not previous_tag:
        lines.append("### Guide Diff")
        lines.append("")
        lines.append("_Initial release — no previous version tag available for comparison._")
        lines.append("")

    if diff_cli_path is not None and diff_cli_path.is_file():
        cli_text = diff_cli_path.read_text(encoding="utf-8").strip()
        if cli_text:
            truncated = False
            if len(cli_text) > MAX_DETAIL_CHARS:
                cli_text = cli_text[:MAX_DETAIL_CHARS].rstrip() + "\n... (truncated; download HTML report for full diff)"
                truncated = True
            lines.append("<details>")
            lines.append("<summary>Detailed CLI guide diff</summary>")
            lines.append("")
            lines.append("```text")
            lines.append(cli_text)
            lines.append("```")
            if truncated and html_name:
                lines.append(f"See attached `{html_name}` for the complete interactive report.")
            lines.append("</details>")
            lines.append("")

    if check_cli_path is not None and check_cli_path.is_file():
        check_text = check_cli_path.read_text(encoding="utf-8").strip()
        if check_text:
            lines.append("<details>")
            lines.append("<summary>Guide invariant check output</summary>")
            lines.append("")
            lines.append("```text")
            lines.append(check_text)
            lines.append("```")
            lines.append("</details>")
            lines.append("")

    if mode == "release":
        lines.append("### Install & Assets")
        lines.append("")
        if zip_name:
            lines.append(
                f"- **`{zip_name}`** — Extract into `Interface/AddOns/` so the folder is `Interface/AddOns/ForeverGuide/`."
            )
        if html_name:
            lines.append(f"- **`{html_name}`** — Interactive HTML + SVG guide comparison report.")
        if version:
            lines.append(
                f"- **`ForeverGuide-guides-{version}.tar.gz`** — Compiled Guide IR snapshot (used as baseline for future diffs)."
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Snapshot metadata and Markdown release notes helpers.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot-meta", help="Assemble a snapshot directory from compiled guides.")
    p_snap.add_argument("--guides-dir", type=Path, required=True)
    p_snap.add_argument("--metrics-dir", type=Path, default=None)
    p_snap.add_argument("--db", type=Path, default=None)
    p_snap.add_argument("--label", type=str, required=True)
    p_snap.add_argument("--git-ref", type=str, default=None)
    p_snap.add_argument("--out-dir", type=Path, required=True)

    p_ren = sub.add_parser("render", help="Render Markdown release notes, job summary, or PR comment.")
    p_ren.add_argument("--mode", choices=("release", "summary", "pr"), default="release")
    p_ren.add_argument("--version", type=str, default=None)
    p_ren.add_argument("--previous-tag", type=str, default=None)
    p_ren.add_argument("--diff-json", type=Path, default=None)
    p_ren.add_argument("--diff-cli", type=Path, default=None)
    p_ren.add_argument("--check-cli", type=Path, default=None)
    p_ren.add_argument("--db", type=Path, default=None)
    p_ren.add_argument("--zip-name", type=str, default=None)
    p_ren.add_argument("--html-name", type=str, default=None)
    p_ren.add_argument("--out", type=Path, default=None)

    args = parser.parse_args()
    if args.command == "snapshot-meta":
        out = assemble_snapshot(
            guides_dir=args.guides_dir,
            out_dir=args.out_dir,
            label=args.label,
            db_path=args.db,
            metrics_dir=args.metrics_dir,
            git_ref=args.git_ref,
        )
        print(f"Assembled snapshot metadata -> {out}")
        return

    md = render_document(
        mode=args.mode,
        version=args.version,
        previous_tag=args.previous_tag,
        diff_json_path=args.diff_json,
        diff_cli_path=args.diff_cli,
        check_cli_path=args.check_cli,
        db_path=args.db,
        zip_name=args.zip_name,
        html_name=args.html_name,
    )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
        print(f"Wrote Markdown report -> {args.out}")
    else:
        print(md, end="")


if __name__ == "__main__":
    main()
