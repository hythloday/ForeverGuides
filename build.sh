#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
QUESTIEDB_DIR="${REPO_ROOT}/data/QuestieDB"
DB_PATH="${REPO_ROOT}/build/forever.sqlite"

DO_DB=1
DO_GUIDES=1
DO_PACKAGE=1
REFRESH_FLAG=()

usage() {
    cat <<'EOF'
Usage: ./build.sh [OPTIONS]

Unpacks QuestieDB into build/forever.sqlite, compiles all guides from guides.json,
and packages the ForeverGuide addon into build/dist/.

Options:
  --db-only       Only unpack QuestieDB into build/forever.sqlite
  --guides-only   Only compile guides from guides.json (requires existing SQLite DB)
  --no-package    Skip packaging the addon zip in build/dist/
  --refresh       Force re-export of QuestieDB combined Lua tables before ingesting
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --db-only)
            DO_GUIDES=0
            DO_PACKAGE=0
            shift
            ;;
        --guides-only)
            DO_DB=0
            DO_PACKAGE=0
            shift
            ;;
        --no-package)
            DO_PACKAGE=0
            shift
            ;;
        --refresh)
            REFRESH_FLAG=(--refresh)
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ ! -f "${QUESTIEDB_DIR}/tools/export-forever.lua" ]]; then
    echo "Initializing data/QuestieDB submodule..." >&2
    git -C "${REPO_ROOT}" submodule update --init --recursive data/QuestieDB
fi

if [[ "${DO_DB}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/ingest/ingest.py" "${REFRESH_FLAG[@]}" --out "${DB_PATH}"
fi

if [[ "${DO_GUIDES}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/build_guides.py" --db "${DB_PATH}"
fi

if [[ "${DO_PACKAGE}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/package_addon.py"
fi
