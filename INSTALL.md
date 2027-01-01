# Install

## Prerequisites

- **Git**
- **Python 3** (standard library only)
- **Lua 5.1 (PUC-Rio)** — handled automatically per platform:
  - **Linux x86_64 / Windows x64:** Uses the Lua 5.1.5 binary bundled in `data/QuestieDB/tools/lua-binary/`.
  - **macOS / non-x64 Linux:** `data/QuestieDB` does not bundle a macOS or ARM64 Lua binary. **Docker Desktop** (recommended) is used automatically by `./build.sh` to run the build in a `linux/amd64` container with the bundled Lua 5.1.5 binary. Alternatively, install PUC-Rio Lua 5.1.5 natively (see [Troubleshooting / macOS](#macos--non-x64-troubleshooting)).

## 1. Clone the repository

```bash
git clone --recurse-submodules <repo-url>
cd ForeverGuides
```

If you already cloned without `--recurse-submodules`, initialize the QuestieDB submodule:

```bash
git submodule update --init --recursive
```

## 2. Build the database, guides, and addon

```bash
./build.sh
```

This will:
1. Unpack `data/QuestieDB` into `build/forever.sqlite`
2. Compile all guides declared in `guides.json` into `build/guides/*.json` and `addon/Guides/*.lua`
3. Package the addon into `build/dist/ForeverGuide-<version>.zip`

On macOS (or any host without a native PUC-Rio Lua 5.1 interpreter), `./build.sh` automatically delegates to a `linux/amd64` Docker container (`python:3-slim`) using the bundled Linux Lua 5.1.5 binary. Make sure Docker Desktop is running before invoking `./build.sh`.

Useful flags:
- `./build.sh --db-only` — only rebuild `build/forever.sqlite`
- `./build.sh --guides-only` — recompile guides using the existing SQLite database
- `./build.sh --refresh` — force re-export of QuestieDB's merged Lua tables before ingesting
- `./build.sh --docker` — force running the build inside Docker (`linux/amd64`)
- `./build.sh --no-docker` — disable automatic Docker fallback and run natively

Environment overrides:
- `LUA=/path/to/lua5.1` — point the pipeline at a specific native PUC-Rio Lua 5.1 binary
- `FOREVERGUIDES_DOCKER_IMAGE=<image>` — override the Docker image (default: `python:3-slim`)

## 3. Install in World of Warcraft

Extract `build/dist/ForeverGuide-<version>.zip` into your WoW client's `Interface/AddOns/` folder so the resulting path is `Interface/AddOns/ForeverGuide/ForeverGuide.toc`.

For local development, you can symlink `addon/` directly instead:

```bash
ln -s "$(pwd)/addon" "/path/to/WoW/Interface/AddOns/ForeverGuide"
```

## 4. Collect & analyze in-game telemetry (optional)

Telemetry recording is enabled by default in the addon and writes to the account-wide `ForeverGuideTelemetryDB` SavedVariable to empirically calibrate compiler heuristics (travel speed, tortuosity, hub/camp work times, XP ratios, combat difficulty, death-skip overhead, graveyards, timed quests, and adaptive movement tracks).

In-game slash commands:
- `/fg telemetry` (or `/fg tel`) — print recorded session/step/track counts and the SavedVariables path
- `/fg telemetry on` / `/fg telemetry off` — enable or disable recording
- `/fg telemetry clear` — clear all recorded telemetry data

To analyze recorded runs:
1. Play normally with ForeverGuide active, then `/reload` or log out so WoW flushes SavedVariables to disk.
2. Copy `WTF/Account/<ACCOUNT>/SavedVariables/ForeverGuide.lua` from your WoW directory (or pass its path directly).
3. Run the calibration analyzer (accepts one or more SavedVariables files):

```bash
python3 pipeline/analyze_telemetry.py /path/to/ForeverGuide.lua --export-json build/telemetry_summary.json
```

## macOS / non-x64 Troubleshooting

- **Why Docker (or PUC-Rio Lua 5.1.5) is needed:**
  - `data/QuestieDB/tools/lua-binary/` only ships Linux x64 (`linux-x64/lua`) and Windows x64 (`lua.exe`) binaries; running the Linux binary directly on macOS fails with `OSError: [Errno 8] Exec format error`.
  - QuestieDB's export tooling strictly requires `_VERSION == "Lua 5.1"`, so Homebrew's default `lua` (5.4/5.5+) will not work.
  - **Do not use LuaJIT (`brew install luajit`)** for ingestion: although LuaJIT reports `Lua 5.1`, it enforces a 65,536-constant limit per chunk and fails on `data/Forever/foreverNpcDB.lua` (`main function has more than 65536 constants`).
- **Docker daemon not running:**
  Start Docker Desktop (`open -a Docker` on macOS), wait for it to finish starting, then re-run `./build.sh`.
- **Running natively without Docker (optional):**
  Build PUC-Rio Lua 5.1.5 from source and place `lua5.1` on your `PATH` (or set `LUA=/path/to/lua5.1`):
  ```bash
  curl -fsSL https://www.lua.org/ftp/lua-5.1.5.tar.gz -o /tmp/lua-5.1.5.tar.gz
  tar -xzf /tmp/lua-5.1.5.tar.gz -C /tmp
  make -C /tmp/lua-5.1.5 macosx
  mkdir -p ~/.local/bin
  cp /tmp/lua-5.1.5/src/lua ~/.local/bin/lua5.1
  ```
  Then `./build.sh` will auto-detect `~/.local/bin/lua5.1` and run natively.
