# syntax=docker/dockerfile:1
FROM rust:1.100-slim-bookworm AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential ca-certificates git libportaudio2 libspeexdsp1 python3-venv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/xupon
COPY Cargo.toml Cargo.lock LICENSE ./
COPY backend/ backend/
COPY config/ config/
COPY contracts/ contracts/
COPY frontend/ frontend/
COPY locales/ locales/
COPY scripts/ scripts/
COPY web/dist/ web/dist/
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/root/.cache/pip \
    bash scripts/setup.sh

FROM debian:bookworm-slim AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates libgomp1 libportaudio2 libspeexdsp1 pulseaudio-utils python3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --user-group --create-home xupon \
    && install -d -o xupon -g xupon /opt/xupon /opt/xupon/data

ENV XUPON_ROOT=/opt/xupon TERM=xterm-256color
WORKDIR /opt/xupon
COPY --from=build /opt/xupon/target/release/xupon /usr/local/bin/xupon
COPY --from=build /opt/xupon/LICENSE ./
# Keep the original installation path so both virtual environments resolve their interpreters.
COPY --from=build /opt/xupon/.venv/ .venv/
COPY --from=build --chown=xupon:xupon /opt/xupon/.runtime/ .runtime/
COPY --from=build --chown=xupon:xupon /opt/xupon/config/ config/
COPY --from=build --chown=xupon:xupon /opt/xupon/models/ models/

USER xupon
RUN xupon --version && .venv/bin/python -c 'import onnxruntime, openwakeword, sherpa_onnx, sounddevice'
ENTRYPOINT ["xupon"]
CMD ["--demo"]
