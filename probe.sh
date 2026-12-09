#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-start}" in
    start) exec docker compose --project-directory "$repo_dir" up driver ;;
    rebuild) exec docker compose --project-directory "$repo_dir" up --build --force-recreate driver ;;
    -h|--help) printf 'Usage: %s [start|rebuild]\n' "$0" ;;
    *) printf 'Usage: %s [start|rebuild]\n' "$0" >&2; exit 2 ;;
esac
