#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
QUESTIEDB_DIR="${REPO_ROOT}/data/QuestieDB"
DB_PATH="${REPO_ROOT}/build/forever.sqlite"
DOCKER_IMAGE="${FOREVERGUIDES_DOCKER_IMAGE:-python:3-slim}"

DO_DB=1
DO_GUIDES=1
DO_PACKAGE=1
USE_DOCKER="auto"
REFRESH_FLAG=()
FORWARD_ARGS=()

usage() {
    cat <<'EOF'
Usage: ./build.sh [OPTIONS]

Unpacks QuestieDB into build/forever.sqlite, compiles all guides from guides.json,
and packages the ForeverGuide addon into build/dist/.

Options:
  --db-only       Only unpack QuestieDB into build/forever.sqlite
  --guides-only   Only compile guides using the existing SQLite database
  --no-package    Skip packaging the addon zip in build/dist/
  --refresh       Force re-export of QuestieDB combined Lua tables before ingesting
  --docker        Run the build inside a linux/amd64 Docker container (uses bundled Lua 5.1)
  --no-docker     Disable automatic Docker fallback and run natively
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --db-only)
            DO_DB=1
            DO_GUIDES=0
            DO_PACKAGE=0
            FORWARD_ARGS+=("$1")
            shift
            ;;
        --guides-only)
            DO_DB=0
            DO_GUIDES=1
            DO_PACKAGE=0
            FORWARD_ARGS+=("$1")
            shift
            ;;
        --no-package)
            DO_PACKAGE=0
            FORWARD_ARGS+=("$1")
            shift
            ;;
        --refresh)
            REFRESH_FLAG=(--refresh)
            FORWARD_ARGS+=("$1")
            shift
            ;;
        --docker)
            USE_DOCKER="always"
            shift
            ;;
        --no-docker)
            USE_DOCKER="never"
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

# Initialize submodule on the host (where git credentials/network are available)
if [[ ! -f "${QUESTIEDB_DIR}/tools/export-forever.lua" ]]; then
    echo "Initializing data/QuestieDB submodule..." >&2
    git -C "${REPO_ROOT}" submodule update --init --recursive data/QuestieDB
fi

has_native_lua51() {
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lua_env; sys.exit(0 if lua_env.find_lua51(allow_luajit=False) else 1)' \
        "${REPO_ROOT}/pipeline" >/dev/null 2>&1
}

run_in_docker() {
    if ! command -v docker >/dev/null 2>&1; then
        echo "Error: Docker is required for --docker / macOS fallback, but 'docker' was not found on PATH." >&2
        echo "Install Docker Desktop or PUC-Rio Lua 5.1.5 — see INSTALL.md." >&2
        exit 1
    fi
    if ! docker info >/dev/null 2>&1; then
        echo "Error: Docker daemon is not running. Start Docker Desktop and re-run ./build.sh." >&2
        echo "Alternatively, install PUC-Rio Lua 5.1.5 natively — see INSTALL.md." >&2
        exit 1
    fi

    local commit
    commit="$(git -C "${QUESTIEDB_DIR}" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    local docker_args=(
        run --rm
        --platform linux/amd64
        -v "${REPO_ROOT}:/work"
        -w /work
        -e IN_DOCKER=1
        -e "QUESTIEDB_COMMIT=${commit}"
    )
    if [[ "$(uname -s)" == "Linux" ]]; then
        docker_args+=(-u "$(id -u):$(id -g)")
    fi

    echo "Running build inside Docker (${DOCKER_IMAGE}, linux/amd64)..." >&2
    exec docker "${docker_args[@]}" "${DOCKER_IMAGE}" ./build.sh --no-docker ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
}

if [[ "${IN_DOCKER:-0}" != "1" && ! -f "/.dockerenv" ]]; then
    if [[ "${USE_DOCKER}" == "always" ]]; then
        run_in_docker
    elif [[ "${USE_DOCKER}" == "auto" ]] && ! has_native_lua51; then
        echo "No native PUC-Rio Lua 5.1 interpreter detected; falling back to Docker..." >&2
        run_in_docker
    fi
fi

if [[ "${DO_DB}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/ingest/ingest.py" ${REFRESH_FLAG[@]+"${REFRESH_FLAG[@]}"} --out "${DB_PATH}"
fi

if [[ "${DO_GUIDES}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/build_guides.py" --db "${DB_PATH}"
fi

if [[ "${DO_PACKAGE}" -eq 1 ]]; then
    python3 "${REPO_ROOT}/pipeline/package_addon.py"
fi
