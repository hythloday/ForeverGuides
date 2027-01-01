# Install

## Prerequisites

- **Git**
- **Python 3** (standard library only; the Lua 5.1 binary for Linux x64 is bundled in `data/QuestieDB`)

## 1. Clone the repository

```bash
git clone --recurse-submodules <repo-url>
cd wow-levelling-guide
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

Useful flags:
- `./build.sh --db-only` — only rebuild `build/forever.sqlite`
- `./build.sh --guides-only` — recompile guides using the existing SQLite database
- `./build.sh --refresh` — force re-export of QuestieDB's merged Lua tables before ingesting

## 3. Install in World of Warcraft

Extract `build/dist/ForeverGuide-<version>.zip` into your WoW client's `Interface/AddOns/` folder so the resulting path is `Interface/AddOns/ForeverGuide/ForeverGuide.toc`.

For local development, you can symlink `addon/` directly instead:

```bash
ln -s "$(pwd)/addon" "/path/to/WoW/Interface/AddOns/ForeverGuide"
```
