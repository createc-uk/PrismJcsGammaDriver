#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python_command="${PYTHON:-python3}"
prism_c_compiler="${PRISM_C_COMPILER:-gcc-11}"
prism_cxx_compiler="${PRISM_CXX_COMPILER:-g++-11}"
command -v "$prism_c_compiler" >/dev/null
command -v "$prism_cxx_compiler" >/dev/null
git -C "$repo_dir" submodule update --init external/prism
git -C "$repo_dir/external/prism" submodule update --init deps/NatsWrapper deps/cpp-httplib
"$python_command" -m pip install "$repo_dir/external/prism" \
    "-Ccmake.define.CMAKE_C_COMPILER=$prism_c_compiler" \
    "-Ccmake.define.CMAKE_CXX_COMPILER=$prism_cxx_compiler" \
    -Cbuild.targets=_prism_core -Cbuild.tool-args=-j2 \
    -Ccmake.define.PSM_BUILD_NATS=ON \
    -Ccmake.define.PSM_BUILD_ICE=OFF \
    -Ccmake.define.PSM_BUILD_DDS=OFF \
    -Ccmake.define.PSM_BUILD_ZEROMQ=OFF \
    -Ccmake.define.PSM_BUILD_APPS=OFF \
    -Ccmake.define.PSM_BUILD_COMPAT=OFF \
    -Ccmake.define.PSM_BUILD_CSHARP_BINDINGS=OFF \
    -Ccmake.define.NATSMESSAGING_BUILD_TESTS=OFF \
    -Ccmake.define.BUILD_PSM_TOOLS=OFF
