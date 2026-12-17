#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
docker compose --project-directory "$repo_dir" build driver
docker compose --project-directory "$repo_dir" up -d dashboard
port="$(docker compose --project-directory "$repo_dir" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["dashboard"]["command"][-1])')"
url="http://127.0.0.1:$port"
printf 'Dashboard: %s\n' "$url"
if command -v xdg-open >/dev/null 2>&1; then
    for attempt in {1..30}; do
        if curl -fsS "$url/api/data" >/dev/null 2>&1; then
            exec xdg-open "$url"
        fi
        sleep 0.2
    done
    printf 'Dashboard has not started; inspect docker compose logs dashboard.\n' >&2
    exit 1
fi
