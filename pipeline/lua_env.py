#!/usr/bin/env python3
"""Cross-platform Lua 5.1 interpreter discovery for the ForeverGuides pipeline.

Resolution order:
  1. Explicit `LUA` environment variable override.
  2. Bundled QuestieDB interpreter for the current platform:
     - Linux x86_64/amd64: data/QuestieDB/tools/lua-binary/linux-x64/lua
     - Windows:            data/QuestieDB/tools/lua-binary/lua.exe
  3. Installed PUC-Rio Lua 5.1 interpreter on PATH (and `~/.local/bin`):
     `lua5.1`, `lua51`, `lua`.

Note: LuaJIT reports `_VERSION == "Lua 5.1"` but has a hard 65,536-constant limit per
function and fails to parse QuestieDB's `foreverNpcDB.lua` (`main function has more than
65536 constants`). PUC-Rio Lua 5.1 (e.g. 5.1.5) is therefore required for ingestion, and
preferred everywhere.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LUA_BINARY_DIR = REPO_ROOT / "data" / "QuestieDB" / "tools" / "lua-binary"
SYSTEM_CANDIDATES = ("lua5.1", "lua51", "lua", "luajit")


def _probe_lua(exe: Path) -> str | None:
    """Return 'puc51', 'luajit', or None depending on whether `exe` is a Lua 5.1 runtime."""
    if not exe.is_file():
        return None
    try:
        res = subprocess.run(
            [str(exe), "-e", "io.write(_VERSION .. '|' .. (jit and 'luajit' or 'puc'))"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except OSError:
        return None
    if res.returncode != 0:
        return None
    out = res.stdout.strip()
    if out == "Lua 5.1|puc":
        return "puc51"
    if out == "Lua 5.1|luajit":
        return "luajit"
    return None


def _bundled_candidates() -> list[Path]:
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return [LUA_BINARY_DIR / "linux-x64" / "lua"]
    if system == "Windows":
        return [LUA_BINARY_DIR / "lua.exe"]
    return []


def _system_candidates() -> list[Path]:
    candidates: list[Path] = []
    seen: set[Path] = set()

    for name in SYSTEM_CANDIDATES:
        found = shutil.which(name)
        if found:
            exe = Path(found).resolve()
            if exe not in seen:
                seen.add(exe)
                candidates.append(exe)

    # Also check common user-local install paths (e.g. ~/.local/bin/lua5.1)
    for extra_dir in (Path.home() / ".local" / "bin", Path("/usr/local/bin"), Path("/opt/homebrew/bin")):
        for name in ("lua5.1", "lua51"):
            p = extra_dir / name
            if p.is_file():
                exe = p.resolve()
                if exe not in seen:
                    seen.add(exe)
                    candidates.append(exe)

    return candidates


@lru_cache(maxsize=16)
def _resolve_lua51(env_lua: str, allow_luajit: bool) -> tuple[Path | None, Path | None]:
    """Return (resolved_path, rejected_luajit_path)."""
    if env_lua:
        candidate = Path(env_lua)
        if not candidate.is_file():
            found = shutil.which(env_lua)
            candidate = Path(found) if found else candidate
        kind = _probe_lua(candidate)
        if kind == "puc51" or (kind == "luajit" and allow_luajit):
            return candidate.resolve(), None
        if kind == "luajit":
            raise RuntimeError(
                f"LUA={env_lua!r} is LuaJIT, which fails on QuestieDB's foreverNpcDB.lua due to its "
                "65,536-constant limit. Install PUC-Rio Lua 5.1.5 (lua5.1) instead — see INSTALL.md."
            )
        raise RuntimeError(
            f"LUA={env_lua!r} is not a runnable Lua 5.1 interpreter. "
            "Set LUA to a PUC-Rio Lua 5.1 binary (or unset LUA to auto-detect)."
        )

    for bundled in _bundled_candidates():
        if _probe_lua(bundled) == "puc51":
            return bundled.resolve(), None

    luajit_fallback: Path | None = None
    for exe in _system_candidates():
        kind = _probe_lua(exe)
        if kind == "puc51":
            return exe, None
        if kind == "luajit" and luajit_fallback is None:
            luajit_fallback = exe

    if allow_luajit and luajit_fallback is not None:
        return luajit_fallback, None

    return None, luajit_fallback


def find_lua51(*, allow_luajit: bool = True) -> Path | None:
    """Return a runnable Lua 5.1 interpreter Path (preferring PUC-Rio Lua 5.1), or None."""
    exe, _ = _resolve_lua51(os.environ.get("LUA", "").strip(), allow_luajit)
    return exe


def require_lua51(*, allow_luajit: bool = False) -> Path:
    """Return a runnable Lua 5.1 interpreter Path, or raise a clear platform-specific error."""
    exe, rejected_luajit = _resolve_lua51(os.environ.get("LUA", "").strip(), allow_luajit)
    if exe is not None:
        return exe

    if rejected_luajit is not None:
        raise RuntimeError(
            f"Found LuaJIT at {rejected_luajit}, but QuestieDB's foreverNpcDB.lua exceeds LuaJIT's "
            "65,536-constant limit. Install PUC-Rio Lua 5.1.5 (`lua5.1`) — see INSTALL.md — "
            "or set LUA=/path/to/lua5.1."
        )

    system = platform.system()
    if system == "Darwin":
        raise RuntimeError(
            "PUC-Rio Lua 5.1 is required on macOS (data/QuestieDB only bundles Linux x64 and Windows x64 "
            "binaries, and LuaJIT hits a 65,536-constant limit on foreverNpcDB.lua). "
            "Install Lua 5.1.5 as `lua5.1` (see INSTALL.md) or set LUA=/path/to/lua5.1."
        )
    raise RuntimeError(
        f"No runnable PUC-Rio Lua 5.1 interpreter found on {system} ({platform.machine()}). "
        "Ensure data/QuestieDB is initialized, install lua5.1, or set LUA=/path/to/lua5.1."
    )
