#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python_command="${PYTHON:-python3}"
"$python_command" -m grpc_tools.protoc \
    -I "$repo_dir/proto" --python_out="$repo_dir/src/prism_jcs_gamma/proto" \
    "$repo_dir/proto/gamma_probe.proto"
