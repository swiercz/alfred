# llama-server from llama.cpp at a pinned version (LLAMA_REF), optionally with patches
# from the patches/<PATCH_SET>/ directory. The image is built on VM 107, so it uses the
# host CPU's instruction set (GGML_NATIVE: AVX2, FMA, F16C). No model downloads from the
# network (LLAMA_CURL and LLAMA_OPENSSL disabled) — the models are local.

FROM debian:trixie-slim AS build
ARG LLAMA_REPO=https://github.com/ggml-org/llama.cpp
ARG LLAMA_REF
ARG PATCH_SET=""
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git build-essential cmake \
 && rm -rf /var/lib/apt/lists/*
RUN test -n "${LLAMA_REF}" \
 && git clone --filter=blob:none "${LLAMA_REPO}" /src \
 && git -C /src checkout --detach "${LLAMA_REF}"
COPY patches/ /patches/
# Patches: prints their SHA-256 hashes, checks them against SHA256SUMS (if the directory
# has one) and applies them; the build fails when a patch is missing or does not apply
# to this version.
RUN set -e; cd /src; \
    if [ -n "${PATCH_SET}" ]; then \
      d="/patches/${PATCH_SET}"; \
      ls "$d"/*.patch >/dev/null 2>&1 || { echo "No patches in patches/${PATCH_SET}/ - see README.md"; exit 1; }; \
      sha256sum "$d"/*.patch; \
      if [ -f "$d/SHA256SUMS" ]; then (cd "$d" && sha256sum -c SHA256SUMS); fi; \
      for p in "$d"/*.patch; do git apply "$p"; done; \
    fi
RUN cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=ON \
      -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF \
 && cmake --build /build -j"$(nproc)" --target llama-server

FROM debian:trixie-slim
ARG LLAMA_REF
ARG PATCH_SET=""
LABEL org.opencontainers.image.title="llama-server (Alfred)" \
      org.opencontainers.image.revision="${LLAMA_REF}" \
      alfred.patch-set="${PATCH_SET}"
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl libgomp1 numactl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home llama
COPY --from=build /build/bin/llama-server /opt/llama/llama-server
COPY entrypoint.sh /opt/llama/entrypoint.sh
USER llama
ENTRYPOINT ["/bin/sh", "/opt/llama/entrypoint.sh"]
