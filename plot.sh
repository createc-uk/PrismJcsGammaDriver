#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
docker compose --project-directory "$repo_dir" up -d dashboard
printf 'Dashboard: http://127.0.0.1:8080\n'
if command -v xdg-open >/dev/null 2>&1; then
    for attempt in {1..30}; do
        if curl -fsS http://127.0.0.1:8080/api/data >/dev/null 2>&1; then
            exec xdg-open http://127.0.0.1:8080
        fi
        sleep 0.2
    done
    printf 'Dashboard has not started; inspect docker compose logs dashboard.\n' >&2
    exit 1
fi
