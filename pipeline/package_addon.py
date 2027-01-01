#!/usr/bin/env python3
"""Package the ForeverGuide WoW addon into a distributable zip archive.

Reads addon/ForeverGuide.toc as the manifest so dev/test files (like test_addon.lua)
are excluded, verifies every referenced file exists and compiles cleanly under Lua 5.1,
and writes a zip rooted at `ForeverGuide/` ready to extract into `Interface/AddOns/`.

Usage:
    python3 pipeline/package_addon.py
    python3 pipeline/package_addon.py --out build/dist/ForeverGuide-0.1.0.zip
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = REPO_ROOT / "pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from lua_env import find_lua51  # noqa: E402

ADDON_DIR = REPO_ROOT / "addon"
TOC_NAME = "ForeverGuide.toc"
ADDON_NAME = "ForeverGuide"


def parse_toc(toc_path: Path) -> tuple[str, list[Path]]:
    """Parse version and ordered relative file paths from a WoW .toc file."""
    version = "dev"
    files: list[Path] = []
    seen: set[Path] = set()

    for raw_line in toc_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            m = re.match(r"^##\s*Version\s*:\s*(.+)$", line, re.IGNORECASE)
            if m:
                version = m.group(1).strip()
            continue
        rel = Path(*line.replace("\\", "/").split("/"))
        if rel not in seen:
            seen.add(rel)
            files.append(rel)

    return version, files


def verify_lua_files(addon_dir: Path, rel_files: list[Path]) -> None:
    """Verify Lua 5.1 syntax via loadfile() for every packaged .lua file."""
    lua_bin = find_lua51()
    if lua_bin is None:
        return
    lua_files = [addon_dir / rel for rel in rel_files if rel.suffix.lower() == ".lua"]
    if not lua_files:
        return
    check_expr = (
        "for path in io.lines() do "
        "local fn, err = loadfile(path); "
        "if not fn then io.stderr:write(err .. '\\n'); os.exit(1) end "
        "end"
    )
    res = subprocess.run(
        [str(lua_bin), "-e", check_expr],
        input="\n".join(str(p) for p in lua_files) + "\n",
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Lua 5.1 syntax check failed:\n{res.stderr.strip()}")


def package_addon(
    addon_dir: Path = ADDON_DIR,
    out_path: Path | None = None,
    version_override: str | None = None,
    check_lua: bool = True,
    strict_toc: bool = False,
) -> Path:
    toc_path = addon_dir / TOC_NAME
    if not toc_path.exists():
        raise FileNotFoundError(f"TOC file not found: {toc_path}")

    toc_version, rel_files = parse_toc(toc_path)
    version = version_override or toc_version

    missing = [rel for rel in rel_files if not (addon_dir / rel).is_file()]
    if missing:
        missing_str = ", ".join(str(p) for p in missing)
        raise FileNotFoundError(f"Files listed in {TOC_NAME} are missing: {missing_str}")

    if check_lua:
        verify_lua_files(addon_dir, rel_files)

    # Warn if any guide in addon/Guides/ is not registered in the TOC
    guides_dir = addon_dir / "Guides"
    if guides_dir.is_dir():
        registered = {rel.as_posix() for rel in rel_files}
        unregistered = sorted(
            p.relative_to(addon_dir).as_posix()
            for p in guides_dir.glob("*.lua")
            if p.relative_to(addon_dir).as_posix() not in registered
        )
        if unregistered:
            msg = (
                f"{len(unregistered)} guide(s) in addon/Guides/ not listed in {TOC_NAME}: "
                + ", ".join(unregistered)
            )
            if strict_toc:
                raise RuntimeError(msg)
            print(f"Warning: {msg}", file=sys.stderr)

    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "-", version).strip("-") or "dev"
    zip_path = out_path or (REPO_ROOT / "build" / "dist" / f"{ADDON_NAME}-{safe_ver}.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    all_rel = [Path(TOC_NAME), *rel_files]
    dirs_seen: set[str] = set()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        # Write explicit directory entries so all archive tools recognize the top-level ForeverGuide/ folder
        root_dir = f"{ADDON_NAME}/"
        zf.writestr(root_dir, b"")
        dirs_seen.add(root_dir)
        for rel in all_rel:
            for parent in reversed(rel.parents):
                if parent != Path("."):
                    d = f"{ADDON_NAME}/{parent.as_posix()}/"
                    if d not in dirs_seen:
                        zf.writestr(d, b"")
                        dirs_seen.add(d)
            arcname = f"{ADDON_NAME}/{rel.as_posix()}"
            zf.write(addon_dir / rel, arcname=arcname)

    size_kb = zip_path.stat().st_size / 1024.0
    print(f"Packaged {len(all_rel)} files into {zip_path} ({size_kb:.1f} KiB)")
    return zip_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Zip the ForeverGuide WoW addon into a distributable.")
    parser.add_argument("--addon-dir", type=Path, default=ADDON_DIR, help="Path to addon source directory.")
    parser.add_argument("--out", type=Path, default=None, help="Output zip path (default: build/dist/ForeverGuide-<version>.zip).")
    parser.add_argument("--version", type=str, default=None, help="Override version string used in default filename.")
    parser.add_argument("--skip-lua-check", action="store_true", help="Skip Lua 5.1 syntax verification.")
    parser.add_argument(
        "--strict-toc",
        action="store_true",
        help="Fail if any compiled guide in addon/Guides/ is missing from ForeverGuide.toc.",
    )
    args = parser.parse_args()

    package_addon(
        addon_dir=args.addon_dir,
        out_path=args.out,
        version_override=args.version,
        check_lua=not args.skip_lua_check,
        strict_toc=args.strict_toc,
    )


if __name__ == "__main__":
    main()
