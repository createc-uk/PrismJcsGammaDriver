FROM python:3.11-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential gcc-11 g++-11 cmake git ninja-build pkg-config \
    libopencv-dev libsodium-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
# Initialize the pinned private submodules on the host before building. No Git
# credentials enter this build context or its layers.
COPY external/prism /build/prism
# This develop revision builds with GCC 11. GCC 12 exposes an upstream missing
# <algorithm> include; retain the pinned upstream source without local patches.
RUN --mount=type=cache,id=prism-jcs-gamma-native-py311-gcc11,target=/build/prism-build \
    python -m pip wheel --no-deps -w /wheels /build/prism \
    -Cbuild-dir=/build/prism-build \
    -Ccmake.define.CMAKE_C_COMPILER=gcc-11 \
    -Ccmake.define.CMAKE_CXX_COMPILER=g++-11 \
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
COPY pyproject.toml README.md /build/driver/
COPY src /build/driver/src
RUN python -m pip wheel -w /wheels --find-links=/wheels '/build/driver[serial,ads]'

FROM python:3.11-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    libopencv-core406 libopencv-imgcodecs406 libopencv-imgproc406 libsodium23 libssl3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /wheels /wheels
RUN python -m pip install --no-index --find-links=/wheels 'prism-jcs-gamma-driver[serial,ads]' \
    && rm -rf /wheels
WORKDIR /app
COPY config /app/config
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["prism-jcs-gamma"]
CMD ["--config", "/app/config/probes.yaml"]
