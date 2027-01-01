#!/usr/bin/env python3
"""Compile all guides declared in guides.json from build/forever.sqlite.

Usage:
    python3 pipeline/build_guides.py [--manifest guides.json] [--db build/forever.sqlite] [--only ID ...]
    python3 pipeline/build_guides.py --jobs 4 --out-json-dir /tmp/guides --no-lua
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPILER_PY = REPO_ROOT / "pipeline" / "compile" / "compiler.py"
DUNGEON_COMPILER_PY = REPO_ROOT / "pipeline" / "compile" / "dungeon_compiler.py"


def resolve_default_db(repo_root: Path = REPO_ROOT) -> Path:
    """Resolve build/forever.sqlite, falling back to the primary git worktree if needed."""
    local_db = repo_root / "build" / "forever.sqlite"
    if local_db.exists():
        return local_db
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            common_dir = Path(res.stdout.strip())
            if not common_dir.is_absolute():
                common_dir = (repo_root / common_dir).resolve()
            primary_db = common_dir.parent / "build" / "forever.sqlite"
            if primary_db.exists():
                return primary_db
    except OSError:
        pass
    return local_db


def build_command(
    entry: dict[str, Any],
    db_path: Path,
    *,
    out_json_dir: Path | None = None,
    out_lua_dir: Path | None = None,
    no_lua: bool = False,
    metrics_dir: Path | None = None,
) -> list[str]:
    kind = entry.get("kind", "zone")
    gid = str(entry.get("id") or entry.get("dungeon"))
    if kind == "dungeon":
        cmd = [
            sys.executable,
            str(DUNGEON_COMPILER_PY),
            "--db",
            str(db_path),
            "--dungeon",
            str(entry["dungeon"]),
            "--faction",
            str(entry["faction"]),
        ]
        if entry.get("race"):
            cmd += ["--race", str(entry["race"])]
        if entry.get("class"):
            cmd += ["--class", str(entry["class"])]
        if entry.get("id"):
            cmd += ["--id", str(entry["id"])]
        if entry.get("title"):
            cmd += ["--title", str(entry["title"])]
        if out_json_dir is not None:
            cmd += ["--out-json", str(out_json_dir / f"{gid}.json")]
        if out_lua_dir is not None and not no_lua:
            cmd += ["--out-lua", str(out_lua_dir / f"{gid}.lua")]
        if no_lua:
            cmd.append("--no-lua")
        if metrics_dir is not None:
            cmd += ["--metrics-out", str(metrics_dir / f"{gid}.metrics.json")]
        return cmd

    if kind == "zone":
        cmd = [
            sys.executable,
            str(COMPILER_PY),
            "--db",
            str(db_path),
            "--faction",
            str(entry["faction"]),
            "--id",
            str(entry["id"]),
        ]
        is_multi_zone = bool(entry.get("map_ids"))
        if is_multi_zone:
            cmd += ["--map-ids", ",".join(str(m) for m in entry["map_ids"])]
        elif entry.get("map_id") is not None:
            cmd += ["--map-id", str(entry["map_id"])]
        else:
            raise ValueError(f"Guide {entry.get('id')!r} must specify map_id or map_ids")

        if entry.get("title"):
            cmd += ["--title", str(entry["title"])]
        if entry.get("race"):
            cmd += ["--race", str(entry["race"])]
        if entry.get("class"):
            cmd += ["--class", str(entry["class"])]
        if entry.get("min_level") is not None:
            cmd += ["--min-level", str(entry["min_level"])]
        if entry.get("max_level") is not None:
            cmd += ["--max-level", str(entry["max_level"])]
        if entry.get("next_guide"):
            cmd += ["--next-guide", str(entry["next_guide"])]
        if entry.get("solver"):
            cmd += ["--solver", str(entry["solver"])]
        for key, flag in (
            ("any_start_zone", "--any-start-zone"),
            ("no_dungeon_pickups", "--no-dungeon-pickups"),
            ("no_cross_zone_pickups", "--no-cross-zone-pickups"),
            ("no_foreign_zone_objectives", "--no-foreign-zone-objectives"),
            ("allow_ah", "--allow-ah"),
            ("include_grey", "--include-grey"),
            ("allow_death_skips", "--allow-death-skips"),
        ):
            if entry.get(key):
                cmd.append(flag)
        if out_json_dir is not None:
            target_json = out_json_dir if is_multi_zone else (out_json_dir / f"{gid}.json")
            cmd += ["--out-json", str(target_json)]
        if out_lua_dir is not None and not no_lua:
            target_lua = out_lua_dir if is_multi_zone else (out_lua_dir / f"{gid}.lua")
            cmd += ["--out-lua", str(target_lua)]
        if no_lua:
            cmd.append("--no-lua")
        if metrics_dir is not None:
            cmd += ["--metrics-out", str(metrics_dir / f"{gid}.metrics.json")]
        return cmd

    raise ValueError(f"Unknown guide kind: {kind!r}")


def _run_entry(
    idx: int,
    total: int,
    entry: dict[str, Any],
    db_path: Path,
    *,
    out_json_dir: Path | None,
    out_lua_dir: Path | None,
    no_lua: bool,
    metrics_dir: Path | None,
    capture: bool,
) -> tuple[str, str]:
    gid = str(entry.get("id") or entry.get("dungeon"))
    cmd = build_command(
        entry,
        db_path,
        out_json_dir=out_json_dir,
        out_lua_dir=out_lua_dir,
        no_lua=no_lua,
        metrics_dir=metrics_dir,
    )
    if not capture:
        print(f"[{idx}/{total}] Compiling {gid}...", flush=True)
        subprocess.run(cmd, cwd=REPO_ROOT, check=True)
        return gid, ""
    res = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"Guide compilation failed for {gid} (exit {res.returncode}):\n{res.stdout}\n{res.stderr}"
        )
    return gid, res.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile all guides declared in guides.json.")
    parser.add_argument("--manifest", type=Path, default=REPO_ROOT / "guides.json")
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--only", nargs="*", help="Optional guide IDs from the manifest to compile.")
    parser.add_argument("--out-json-dir", type=Path, default=None, help="Directory for output Guide IR JSON files.")
    parser.add_argument("--out-lua-dir", type=Path, default=None, help="Directory for output Lua guide files.")
    parser.add_argument("--no-lua", action="store_true", help="Skip Lua emission and syntax verification.")
    parser.add_argument("--metrics-dir", type=Path, default=None, help="Optional directory to write per-entry metrics JSON sidecars.")
    parser.add_argument("--jobs", type=int, default=1, help="Number of guides to compile in parallel (default: 1).")
    args = parser.parse_args()

    db_path = args.db.resolve() if args.db is not None else resolve_default_db(REPO_ROOT).resolve()
    manifest_path = args.manifest.resolve()
    out_json_dir = args.out_json_dir.resolve() if args.out_json_dir is not None else None
    out_lua_dir = args.out_lua_dir.resolve() if args.out_lua_dir is not None else None
    metrics_dir = args.metrics_dir.resolve() if args.metrics_dir is not None else None

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("guides", [])
    if args.only:
        wanted = set(args.only)
        entries = [e for e in entries if e.get("id") in wanted]
        if not entries:
            raise SystemExit(f"No guides in {manifest_path} matched --only {sorted(wanted)}")

    if out_json_dir is not None:
        out_json_dir.mkdir(parents=True, exist_ok=True)
    if out_lua_dir is not None and not args.no_lua:
        out_lua_dir.mkdir(parents=True, exist_ok=True)
    if metrics_dir is not None:
        metrics_dir.mkdir(parents=True, exist_ok=True)

    jobs = max(1, int(args.jobs))
    if jobs == 1 or len(entries) <= 1:
        for i, entry in enumerate(entries, 1):
            _run_entry(
                i,
                len(entries),
                entry,
                db_path,
                out_json_dir=out_json_dir,
                out_lua_dir=out_lua_dir,
                no_lua=args.no_lua,
                metrics_dir=metrics_dir,
                capture=False,
            )
        return

    print(f"Compiling {len(entries)} manifest entries with {jobs} parallel workers...", flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(
                _run_entry,
                i,
                len(entries),
                entry,
                db_path,
                out_json_dir=out_json_dir,
                out_lua_dir=out_lua_dir,
                no_lua=args.no_lua,
                metrics_dir=metrics_dir,
                capture=True,
            ): entry
            for i, entry in enumerate(entries, 1)
        }
        for fut in as_completed(futures):
            done += 1
            gid, stdout = fut.result()
            print(f"[{done}/{len(entries)}] Finished {gid}", flush=True)
            if stdout.strip():
                for line in stdout.strip().splitlines():
                    print(f"  {line}", flush=True)


if __name__ == "__main__":
    main()
