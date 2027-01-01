#!/usr/bin/env python3
"""Bump or set the ForeverGuide addon version in addon/ForeverGuide.toc.

Usage:
    python3 pipeline/bump_version.py --bump patch
    python3 pipeline/bump_version.py --bump minor --dry-run
    python3 pipeline/bump_version.py --set 1.0.0 --github-output "$GITHUB_OUTPUT"
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TOC = REPO_ROOT / "addon" / "ForeverGuide.toc"

VERSION_LINE_RE = re.compile(r"^(##\s*Version\s*:\s*)(\S+)(.*)$", re.IGNORECASE)
SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z.-]+))?$"
)


def parse_semver(version: str) -> tuple[int, int, int, str | None]:
    clean = version.strip()
    if clean.startswith("v"):
        clean = clean[1:]
    m = SEMVER_RE.match(clean)
    if not m:
        raise ValueError(
            f"Invalid semantic version {version!r} (expected MAJOR.MINOR.PATCH, e.g. 0.2.1)"
        )
    return (
        int(m.group("major")),
        int(m.group("minor")),
        int(m.group("patch")),
        m.group("prerelease"),
    )


def compute_bumped_version(current: str, bump: str) -> str:
    major, minor, patch, prerelease = parse_semver(current)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "patch":
        # If graduating from a prerelease (e.g. 0.3.0-rc.1), patch bump releases 0.3.0
        if prerelease is not None:
            return f"{major}.{minor}.{patch}"
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unsupported bump kind: {bump!r} (expected major, minor, or patch)")


def read_toc_version(toc_path: Path) -> str:
    for line in toc_path.read_text(encoding="utf-8").splitlines():
        m = VERSION_LINE_RE.match(line)
        if m:
            return m.group(2).strip()
    raise ValueError(f"No '## Version:' header found in {toc_path}")


def write_toc_version(toc_path: Path, new_version: str) -> str:
    """Replace the '## Version:' value in `toc_path` preserving line endings. Returns previous version."""
    raw = toc_path.read_bytes().decode("utf-8")
    out_lines: list[str] = []
    previous_version: str | None = None

    for line in raw.splitlines(keepends=True):
        eol = ""
        body = line
        if body.endswith("\r\n"):
            eol = "\r\n"
            body = body[:-2]
        elif body.endswith("\n"):
            eol = "\n"
            body = body[:-1]

        m = VERSION_LINE_RE.match(body)
        if m and previous_version is None:
            previous_version = m.group(2).strip()
            out_lines.append(f"{m.group(1)}{new_version}{m.group(3)}{eol}")
        else:
            out_lines.append(line)

    if previous_version is None:
        raise ValueError(f"No '## Version:' header found in {toc_path}")

    toc_path.write_bytes("".join(out_lines).encode("utf-8"))
    return previous_version


def list_version_tags(repo_root: Path = REPO_ROOT) -> list[str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "tag", "--list", "v*", "--sort=-v:refname"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return []
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except OSError:
        return []


def write_github_outputs(output_path: Path, values: dict[str, str]) -> None:
    with output_path.open("a", encoding="utf-8") as fh:
        for key, val in values.items():
            if "\n" in val:
                raise ValueError(f"Multiline value not allowed for GITHUB_OUTPUT key {key!r}")
            fh.write(f"{key}={val}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bump or set version in addon/ForeverGuide.toc.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bump", choices=("patch", "minor", "major"), help="Semver component to increment.")
    mode.add_argument("--set", dest="set_version", type=str, help="Explicit target version (e.g. 0.3.0 or v0.3.0).")
    parser.add_argument("--toc", type=Path, default=DEFAULT_TOC, help="Path to ForeverGuide.toc.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Git repository root for tag lookups.")
    parser.add_argument("--dry-run", action="store_true", help="Compute version without modifying the TOC file.")
    parser.add_argument(
        "--allow-existing-tag",
        action="store_true",
        help="Allow target tag v<new_version> even if it already exists in git.",
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Print result as JSON.")
    parser.add_argument("--github-output", type=Path, default=None, help="Append outputs to $GITHUB_OUTPUT file.")
    args = parser.parse_args()

    previous_version = read_toc_version(args.toc)
    if args.bump:
        new_version = compute_bumped_version(previous_version, args.bump)
    else:
        major, minor, patch, pre = parse_semver(args.set_version)
        new_version = f"{major}.{minor}.{patch}" + (f"-{pre}" if pre else "")

    new_tag = f"v{new_version}"
    existing_tags = list_version_tags(args.repo_root)
    previous_tag = existing_tags[0] if existing_tags else ""

    if not args.allow_existing_tag and new_tag in existing_tags:
        raise SystemExit(
            f"Error: git tag {new_tag!r} already exists (latest tag: {previous_tag}, TOC version: {previous_version})."
        )

    if not args.dry_run:
        write_toc_version(args.toc, new_version)

    result = {
        "previous_version": previous_version,
        "new_version": new_version,
        "tag": new_tag,
        "previous_tag": previous_tag,
        "toc_path": str(args.toc),
        "dry_run": args.dry_run,
    }

    if args.github_output is not None:
        write_github_outputs(
            args.github_output,
            {
                "previous_version": previous_version,
                "new_version": new_version,
                "tag": new_tag,
                "previous_tag": previous_tag,
            },
        )

    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        action = "Would bump" if args.dry_run else "Bumped"
        print(
            f"{action} version: {previous_version} -> {new_version} "
            f"(tag: {new_tag}, previous tag: {previous_tag or 'none'})"
        )


if __name__ == "__main__":
    main()
