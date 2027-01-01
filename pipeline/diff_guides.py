#!/usr/bin/env python3
"""Before-and-after comparison, snapshot, and invariant harness for ForeverGuides.

Usage examples:
    # Save a baseline from your current (possibly dirty) working tree
    python3 pipeline/diff_guides.py snapshot before --jobs 4

    # Edit compiler, then compare against saved baseline
    python3 pipeline/diff_guides.py compare before now --jobs 4 --html build/diff.html

    # Compare committed git ref against current dirty working tree
    python3 pipeline/diff_guides.py compare ref:main now --only alliance_elwynn_01_12 --detail

    # Compare guides from another worktree directory directly
    python3 pipeline/diff_guides.py compare ../other-wt/build/guides now

    # Run post-lowering invariant checks on compiled guides
    python3 pipeline/diff_guides.py check build/guides
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = Path(__file__).resolve().parent
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from build_guides import resolve_default_db  # noqa: E402
from guide_eval.metrics import (  # noqa: E402
    QuestDBContext,
    check_guide_invariants,
    compute_guide_metrics,
)
from guide_eval.normalize import (  # noqa: E402
    NormalizedGuide,
    extract_ir_shape,
    normalize_guide,
)
from guide_eval.report_cli import format_check_cli, format_compare_cli  # noqa: E402
from guide_eval.report_html import render_compare_html  # noqa: E402
from guide_eval.semantic_diff import compare_guide_sets  # noqa: E402

SNAPSHOTS_ROOT = REPO_ROOT / "build" / "snapshots"


def _git_info(repo_dir: Path) -> dict[str, Any]:
    commit = "unknown"
    branch = None
    dirty = False
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            commit = res.stdout.strip()
        bres = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if bres.returncode == 0 and bres.stdout.strip():
            branch = bres.stdout.strip()
        sres = subprocess.run(
            ["git", "-C", str(repo_dir), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if sres.returncode == 0:
            dirty = bool(sres.stdout.strip())
    except OSError:
        pass
    return {"git_commit": commit, "git_branch": branch, "git_dirty": dirty}


def _resolve_git_ref(repo_dir: Path, ref: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise SystemExit(f"Could not resolve git ref {ref!r}: {res.stderr.strip()}")
    return res.stdout.strip()


def _build_guides_supports_extended_flags(repo_dir: Path) -> bool:
    script = repo_dir / "pipeline" / "build_guides.py"
    if not script.is_file():
        return False
    res = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    out = res.stdout + res.stderr
    return "--out-json-dir" in out and "--no-lua" in out and "--metrics-dir" in out


def _validate_with_repo_schema(repo_dir: Path, guide_paths: list[Path]) -> dict[str, dict[str, Any]]:
    """Validate compiled guide JSONs against the target repo's own emitter/schema."""
    if not guide_paths:
        return {}
    compile_dir = repo_dir / "pipeline" / "compile"
    validator_code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from emitter import validate_guide\n"
        "out = {}\n"
        "for p_str in sys.argv[2:]:\n"
        "    p = Path(p_str)\n"
        "    try:\n"
        "        g = json.loads(p.read_text(encoding='utf-8'))\n"
        "        validate_guide(g)\n"
        "        out[g.get('id', p.stem)] = {'valid': True, 'schemaVersion': g.get('schemaVersion', 1)}\n"
        "    except Exception as exc:\n"
        "        out[p.stem] = {'valid': False, 'error': str(exc)}\n"
        "print(json.dumps(out))\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", validator_code, str(compile_dir), *(str(p) for p in guide_paths)],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        try:
            return json.loads(res.stdout)
        except json.JSONDecodeError:
            pass
    return {}


def _load_guide_jsons(guides_dir: Path, only: list[str] | None = None) -> dict[str, dict[str, Any]]:
    if not guides_dir.is_dir():
        raise SystemExit(f"Guides directory does not exist: {guides_dir}")
    guides: dict[str, dict[str, Any]] = {}
    for p in sorted(guides_dir.glob("*.json")):
        if p.name == "snapshot.json" or p.name.endswith(".metrics.json"):
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "steps" not in raw:
            continue
        gid = str(raw.get("id") or p.stem)
        guides[gid] = raw

    if only:
        # Match either exact guide ID or multi-zone prefix (e.g. alliance_gnome_warlock_01_15)
        filtered: dict[str, dict[str, Any]] = {}
        for gid, raw in guides.items():
            if any(gid == tok or gid.startswith(f"{tok}_p") for tok in only):
                filtered[gid] = raw
        guides = filtered

    return guides


def _load_solver_metrics_dir(metrics_dir: Path) -> dict[str, dict[str, Any]]:
    """Expand per-manifest-entry metrics sidecars onto each produced guide_id."""
    by_guide: dict[str, dict[str, Any]] = {}
    if not metrics_dir.is_dir():
        return by_guide
    for p in sorted(metrics_dir.glob("*.metrics.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        gids = data.get("guide_ids") or []
        for gid in gids:
            by_guide[str(gid)] = data
    return by_guide


def _resolve_db_path(db_arg: Path | None) -> Path:
    """Resolve an explicit --db path (which may be relative to caller CWD) or the default DB."""
    if db_arg is not None:
        return db_arg.resolve()
    return resolve_default_db(REPO_ROOT).resolve()


def _compile_legacy_repo(
    repo_dir: Path,
    db_path: Path,
    out_guides_dir: Path,
    *,
    only: list[str] | None,
    jobs: int,
    manifest_path: Path | None,
) -> float:
    """Compile guides in an older commit that lacks --out-json-dir / --jobs flags."""
    repo_dir = repo_dir.resolve()
    db_path = db_path.resolve()
    out_guides_dir = out_guides_dir.resolve()
    manifest_file = (manifest_path if manifest_path is not None else (repo_dir / "guides.json")).resolve()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    entries = manifest.get("guides", [])
    if only:
        wanted = set(only)
        entries = [e for e in entries if e.get("id") in wanted]
        if not entries:
            raise SystemExit(f"No guides in {manifest_file} matched --only {sorted(wanted)}")

    legacy_build_dir = repo_dir / "build" / "guides"
    if legacy_build_dir.exists():
        shutil.rmtree(legacy_build_dir)
    legacy_build_dir.mkdir(parents=True, exist_ok=True)

    script = repo_dir / "pipeline" / "build_guides.py"
    t0 = time.perf_counter()

    def _run_one(entry_id: str) -> None:
        cmd = [
            sys.executable,
            str(script),
            "--manifest",
            str(manifest_file),
            "--db",
            str(db_path),
            "--only",
            entry_id,
        ]
        res = subprocess.run(cmd, cwd=repo_dir, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Legacy build failed for {entry_id}:\n{res.stdout}\n{res.stderr}")

    entry_ids = [str(e["id"]) for e in entries if e.get("id")]
    if jobs > 1 and len(entry_ids) > 1:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = [pool.submit(_run_one, eid) for eid in entry_ids]
            for fut in as_completed(futs):
                fut.result()
    else:
        for eid in entry_ids:
            _run_one(eid)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    out_guides_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(legacy_build_dir.glob("*.json")):
        shutil.copy2(src, out_guides_dir / src.name)
    return elapsed_ms


def compile_snapshot(
    snapshot_dir: Path,
    *,
    repo_dir: Path,
    db_path: Path,
    label: str,
    git_ref: str | None = None,
    only: list[str] | None = None,
    jobs: int = 1,
    manifest_path: Path | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Compile guides from `repo_dir` into `snapshot_dir` and write snapshot.json."""
    snapshot_dir = snapshot_dir.resolve()
    repo_dir = repo_dir.resolve()
    db_path = db_path.resolve()
    if manifest_path is not None:
        manifest_path = manifest_path.resolve()

    if not db_path.exists():
        raise SystemExit(f"SQLite database not found: {db_path} (pass --db or run ./build.sh --db-only)")

    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)
    guides_dir = snapshot_dir / "guides"
    metrics_dir = snapshot_dir / "metrics"
    guides_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    if _build_guides_supports_extended_flags(repo_dir):
        metrics_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            str(repo_dir / "pipeline" / "build_guides.py"),
            "--db",
            str(db_path),
            "--out-json-dir",
            str(guides_dir),
            "--no-lua",
            "--metrics-dir",
            str(metrics_dir),
            "--jobs",
            str(max(1, jobs)),
        ]
        if manifest_path is not None:
            cmd += ["--manifest", str(manifest_path)]
        if only:
            cmd += ["--only", *only]
        if quiet:
            res = subprocess.run(cmd, cwd=repo_dir, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Snapshot compilation failed:\n{res.stdout}\n{res.stderr}")
        else:
            subprocess.run(cmd, cwd=repo_dir, check=True)
        total_compile_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    else:
        if not quiet:
            print(f"Compiling legacy revision in {repo_dir}...", flush=True)
        total_compile_ms = _compile_legacy_repo(
            repo_dir,
            db_path,
            guides_dir,
            only=only,
            jobs=jobs,
            manifest_path=manifest_path,
        )

    guide_paths = sorted(guides_dir.glob("*.json"))
    schema_checks = _validate_with_repo_schema(repo_dir, guide_paths)
    raw_guides = _load_guide_jsons(guides_dir)
    norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
    db = QuestDBContext.from_sqlite(db_path)

    computed_metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
    invariants = check_guide_invariants(norm_guides, db=db)
    solver_metrics = _load_solver_metrics_dir(metrics_dir)
    git_meta = _git_info(repo_dir)

    meta = {
        "snapshot_format": 1,
        "label": label,
        "git_ref": git_ref,
        **git_meta,
        "db_commit": db.db_commit,
        "db_path": str(db_path),
        "only": sorted(only) if only else None,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "total_compile_ms": total_compile_ms,
        "guide_count": len(raw_guides),
        "ir_shape": extract_ir_shape(raw_guides),
        "schema_checks": schema_checks,
        "metrics": computed_metrics,
        "solver_metrics": solver_metrics,
        "invariants": invariants,
    }
    (snapshot_dir / "snapshot.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def compile_git_ref_snapshot(
    ref: str,
    snapshot_dir: Path,
    *,
    db_path: Path,
    label: str,
    only: list[str] | None = None,
    jobs: int = 1,
    quiet: bool = False,
) -> dict[str, Any]:
    """Create a temporary detached git worktree at `ref`, compile into `snapshot_dir`, and clean up."""
    sha = _resolve_git_ref(REPO_ROOT, ref)
    tmp_parent = SNAPSHOTS_ROOT / ".tmp_worktrees"
    tmp_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = Path(tempfile.mkdtemp(prefix=f"wt_{sha[:8]}_", dir=str(tmp_parent)))
    # git worktree add expects a non-existent target directory
    wt_dir.rmdir()
    try:
        add_res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "worktree", "add", "--detach", str(wt_dir), sha],
            capture_output=True,
            text=True,
            check=False,
        )
        if add_res.returncode != 0:
            raise RuntimeError(
                f"Failed to create temporary git worktree for {ref!r} ({sha[:8]}):\n{add_res.stderr.strip()}"
            )
        return compile_snapshot(
            snapshot_dir,
            repo_dir=wt_dir,
            db_path=db_path,
            label=label,
            git_ref=ref,
            only=only,
            jobs=jobs,
            quiet=quiet,
        )
    finally:
        subprocess.run(
            ["git", "-C", str(REPO_ROOT), "worktree", "remove", "--force", str(wt_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if wt_dir.exists():
            shutil.rmtree(wt_dir, ignore_errors=True)


def load_target(
    spec: str,
    *,
    db: QuestDBContext,
    db_path: Path,
    only: list[str] | None = None,
    jobs: int = 1,
    no_cache: bool = False,
    quiet: bool = False,
) -> tuple[dict[str, NormalizedGuide], dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, Any], dict[str, dict[str, Any]]]:
    """Resolve a target spec (snapshot name, 'now', 'ref:<git-ref>', or directory path)."""
    # 1. 'now' / 'worktree' -> compile current working tree on the fly
    if spec in ("now", "worktree"):
        snap_dir = SNAPSHOTS_ROOT / "_now"
        meta = compile_snapshot(
            snap_dir,
            repo_dir=REPO_ROOT,
            db_path=db_path,
            label="now (worktree)",
            only=only,
            jobs=jobs,
            quiet=quiet,
        )
        raw_guides = _load_guide_jsons(snap_dir / "guides", only=only)
        norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
        metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
        invariants = check_guide_invariants(norm_guides, db=db)
        return norm_guides, metrics, invariants, meta, meta.get("solver_metrics") or {}

    # 2. 'ref:<git-ref>' -> cached temp-worktree build keyed by commit SHA + --only subset
    if spec.startswith("ref:"):
        ref = spec[4:]
        sha = _resolve_git_ref(REPO_ROOT, ref)
        key_suffix = ""
        if only:
            h = hashlib.sha1(",".join(sorted(only)).encode("utf-8")).hexdigest()[:8]
            key_suffix = f"_{h}"
        snap_dir = SNAPSHOTS_ROOT / f"_ref_{sha[:10]}{key_suffix}"
        snap_json = snap_dir / "snapshot.json"
        if no_cache or not snap_json.is_file():
            meta = compile_git_ref_snapshot(
                ref,
                snap_dir,
                db_path=db_path,
                label=f"ref:{ref}",
                only=only,
                jobs=jobs,
                quiet=quiet,
            )
        else:
            meta = json.loads(snap_json.read_text(encoding="utf-8"))
        raw_guides = _load_guide_jsons(snap_dir / "guides", only=only)
        norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
        metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
        invariants = check_guide_invariants(norm_guides, db=db)
        return norm_guides, metrics, invariants, meta, meta.get("solver_metrics") or {}

    # 3. Named snapshot under build/snapshots/<name>
    named_dir = SNAPSHOTS_ROOT / spec
    if (named_dir / "guides").is_dir():
        snap_json = named_dir / "snapshot.json"
        meta = json.loads(snap_json.read_text(encoding="utf-8")) if snap_json.is_file() else {"label": spec}
        raw_guides = _load_guide_jsons(named_dir / "guides", only=only)
        norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
        metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
        invariants = check_guide_invariants(norm_guides, db=db)
        return norm_guides, metrics, invariants, meta, meta.get("solver_metrics") or {}

    # 4. Direct filesystem path (either a snapshot dir or a raw guide JSON dir like build/guides)
    p = Path(spec)
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    if p.is_dir():
        if (p / "guides").is_dir() and (p / "snapshot.json").is_file():
            meta = json.loads((p / "snapshot.json").read_text(encoding="utf-8"))
            raw_guides = _load_guide_jsons(p / "guides", only=only)
            solver_m = meta.get("solver_metrics") or {}
        else:
            raw_guides = _load_guide_jsons(p, only=only)
            meta = {"label": str(spec), "db_commit": db.db_commit}
            solver_m = {}
        norm_guides = {gid: normalize_guide(raw) for gid, raw in raw_guides.items()}
        metrics = {gid: compute_guide_metrics(ng, db=db) for gid, ng in norm_guides.items()}
        invariants = check_guide_invariants(norm_guides, db=db)
        return norm_guides, metrics, invariants, meta, solver_m

    raise SystemExit(
        f"Target {spec!r} not found. Use a saved snapshot name, 'now', 'ref:<git-ref>', "
        f"or a directory path containing guide JSON files."
    )


def cmd_snapshot(args: argparse.Namespace) -> None:
    db_path = _resolve_db_path(args.db)
    snap_dir = SNAPSHOTS_ROOT / args.name
    if args.ref:
        meta = compile_git_ref_snapshot(
            args.ref,
            snap_dir,
            db_path=db_path,
            label=args.name,
            only=args.only,
            jobs=args.jobs,
        )
    else:
        meta = compile_snapshot(
            snap_dir,
            repo_dir=REPO_ROOT,
            db_path=db_path,
            label=args.name,
            only=args.only,
            jobs=args.jobs,
            manifest_path=args.manifest.resolve() if args.manifest is not None else None,
        )

    tot_yds = sum(m.get("walk_yards", 0.0) for m in (meta.get("metrics") or {}).values())
    inv_errs = sum(
        1
        for vs in (meta.get("invariants") or {}).values()
        for v in vs
        if v.get("severity") == "error"
    )
    print(
        f"Saved snapshot '{args.name}' -> {snap_dir} "
        f"({meta['guide_count']} guides, {tot_yds:.0f} total yds, {inv_errs} invariant errors, {meta['total_compile_ms']:.0f}ms)"
    )


def cmd_compare(args: argparse.Namespace) -> None:
    db_path = _resolve_db_path(args.db)
    db = QuestDBContext.from_sqlite(db_path if db_path.exists() else None)

    b_guides, b_metrics, b_inv, b_meta, b_solver = load_target(
        args.before,
        db=db,
        db_path=db_path,
        only=args.only,
        jobs=args.jobs,
        no_cache=args.no_cache,
        quiet=args.quiet,
    )
    a_guides, a_metrics, a_inv, a_meta, a_solver = load_target(
        args.after,
        db=db,
        db_path=db_path,
        only=args.only,
        jobs=args.jobs,
        no_cache=args.no_cache,
        quiet=args.quiet,
    )

    report = compare_guide_sets(
        b_guides,
        a_guides,
        b_metrics,
        a_metrics,
        b_inv,
        a_inv,
        before_meta=b_meta,
        after_meta=a_meta,
        before_solver_metrics=b_solver,
        after_solver_metrics=a_solver,
        db=db,
    )

    print(format_compare_cli(report, detail=args.detail, show_unchanged=args.show_unchanged), end="")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote JSON report -> {args.json_out}", file=sys.stderr)

    if args.html_out is not None:
        html_src = render_compare_html(report, b_guides, a_guides)
        args.html_out.parent.mkdir(parents=True, exist_ok=True)
        args.html_out.write_text(html_src, encoding="utf-8")
        print(f"Wrote HTML report -> {args.html_out}", file=sys.stderr)

    if args.fail_on_error and (report.get("summary") or {}).get("new_invariant_errors", 0) > 0:
        raise SystemExit(1)


def cmd_check(args: argparse.Namespace) -> None:
    db_path = _resolve_db_path(args.db)
    db = QuestDBContext.from_sqlite(db_path if db_path.exists() else None)

    target = args.target
    if target is None:
        default_guides = REPO_ROOT / "build" / "guides"
        target = str(default_guides) if (default_guides.is_dir() and any(default_guides.glob("*.json"))) else "now"

    _guides, metrics, invariants, meta, _solver = load_target(
        target,
        db=db,
        db_path=db_path,
        only=args.only,
        jobs=args.jobs,
    )
    text, err_count = format_check_cli(invariants, metrics, target_label=str(meta.get("label") or target))
    print(text, end="")
    if err_count > 0:
        raise SystemExit(1)


def cmd_list(_args: argparse.Namespace) -> None:
    if not SNAPSHOTS_ROOT.is_dir():
        print("No snapshots found.")
        return
    rows: list[tuple[str, dict[str, Any]]] = []
    for d in sorted(SNAPSHOTS_ROOT.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        sj = d / "snapshot.json"
        if sj.is_file():
            try:
                rows.append((d.name, json.loads(sj.read_text(encoding="utf-8"))))
            except json.JSONDecodeError:
                rows.append((d.name, {}))
    if not rows:
        print("No snapshots found.")
        return

    header = f"{'Snapshot':<26} | {'Commit':<14} | {'Guides':>6} | {'Total Yds':>10} | {'Created'}"
    print(header)
    print("-" * len(header))
    for name, meta in rows:
        commit = str(meta.get("git_commit") or "?") + ("*" if meta.get("git_dirty") else "")
        gcnt = int(meta.get("guide_count") or 0)
        tot_yds = sum(m.get("walk_yards", 0.0) for m in (meta.get("metrics") or {}).values())
        created = str(meta.get("created_at") or "")
        print(f"{name:<26} | {commit:<14} | {gcnt:>6} | {tot_yds:>10.0f} | {created}")


def cmd_delete(args: argparse.Namespace) -> None:
    if args.all_cache:
        removed = 0
        if SNAPSHOTS_ROOT.is_dir():
            for d in list(SNAPSHOTS_ROOT.iterdir()):
                if d.is_dir() and (d.name == "_now" or d.name.startswith("_ref_")):
                    shutil.rmtree(d)
                    removed += 1
        print(f"Removed {removed} cached snapshot(s).")
        return

    if not args.name:
        raise SystemExit("Provide a snapshot name or --all-cache.")
    target = SNAPSHOTS_ROOT / args.name
    if not target.is_dir():
        raise SystemExit(f"Snapshot not found: {args.name}")
    shutil.rmtree(target)
    print(f"Deleted snapshot '{args.name}'.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Snapshot, diff, visualize, and verify compiled ForeverGuides."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="Compile guides into a named local snapshot.")
    p_snap.add_argument("name", help="Snapshot name (stored under build/snapshots/<name>).")
    p_snap.add_argument("--ref", type=str, default=None, help="Optional git ref to build in a temporary worktree.")
    p_snap.add_argument("--only", nargs="*", help="Optional guide IDs from guides.json to compile.")
    p_snap.add_argument("--jobs", type=int, default=4, help="Parallel compile workers (default: 4).")
    p_snap.add_argument("--db", type=Path, default=None, help="Path to forever.sqlite.")
    p_snap.add_argument("--manifest", type=Path, default=None, help="Optional alternate guides.json manifest.")
    p_snap.set_defaults(func=cmd_snapshot)

    p_cmp = sub.add_parser("compare", help="Compare two snapshots, git refs, worktree ('now'), or guide directories.")
    p_cmp.add_argument("before", help="Baseline target: snapshot name, 'ref:<git-ref>', 'now', or directory path.")
    p_cmp.add_argument("after", help="Candidate target: snapshot name, 'ref:<git-ref>', 'now', or directory path.")
    p_cmp.add_argument("--only", nargs="*", help="Optional guide IDs (or multi-zone prefixes) to compare.")
    p_cmp.add_argument("--jobs", type=int, default=4, help="Parallel compile workers when building targets (default: 4).")
    p_cmp.add_argument("--detail", action="store_true", help="Show full aligned step-by-step diff and all moved/changed tasks.")
    p_cmp.add_argument("--show-unchanged", action="store_true", help="Include unchanged guides in the per-guide section.")
    p_cmp.add_argument("--html", dest="html_out", type=Path, default=None, help="Write self-contained HTML + SVG report.")
    p_cmp.add_argument("--json", dest="json_out", type=Path, default=None, help="Write structured diff JSON report.")
    p_cmp.add_argument("--fail-on-error", action="store_true", help="Exit non-zero if new invariant errors are introduced.")
    p_cmp.add_argument("--no-cache", action="store_true", help="Force rebuild of ref:<git-ref> snapshots.")
    p_cmp.add_argument("--quiet", action="store_true", help="Suppress compiler stdout while building targets.")
    p_cmp.add_argument("--db", type=Path, default=None, help="Path to forever.sqlite.")
    p_cmp.set_defaults(func=cmd_compare)

    p_chk = sub.add_parser("check", help="Run post-lowering invariant checks on compiled guides.")
    p_chk.add_argument("target", nargs="?", default=None, help="Snapshot name, 'now', 'ref:<git-ref>', or guide dir (default: build/guides).")
    p_chk.add_argument("--only", nargs="*", help="Optional guide IDs to check.")
    p_chk.add_argument("--jobs", type=int, default=4, help="Parallel compile workers if building a target.")
    p_chk.add_argument("--db", type=Path, default=None, help="Path to forever.sqlite.")
    p_chk.set_defaults(func=cmd_check)

    p_ls = sub.add_parser("list", help="List saved local snapshots.")
    p_ls.set_defaults(func=cmd_list)

    p_rm = sub.add_parser("delete", help="Delete a saved snapshot or cached ref snapshots.")
    p_rm.add_argument("name", nargs="?", default=None, help="Snapshot name to delete.")
    p_rm.add_argument("--all-cache", action="store_true", help="Delete cached _ref_* and _now snapshots.")
    p_rm.set_defaults(func=cmd_delete)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
