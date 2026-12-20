# llama-server z llama.cpp w przypiętej wersji (LLAMA_REF), opcjonalnie z poprawkami
# z katalogu patches/<PATCH_SET>/. Obraz budujemy na VM 107, więc z instrukcjami
# procesora hosta (GGML_NATIVE: AVX2, FMA, F16C). Bez pobierania modeli z sieci
# (LLAMA_CURL i LLAMA_OPENSSL wyłączone) — modele są lokalne.

FROM debian:trixie-slim AS build
ARG LLAMA_REF
ARG PATCH_SET=""
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git build-essential cmake \
 && rm -rf /var/lib/apt/lists/*
RUN test -n "${LLAMA_REF}" \
 && git clone --filter=blob:none https://github.com/ggml-org/llama.cpp /src \
 && git -C /src checkout --detach "${LLAMA_REF}"
COPY patches/ /patches/
# Poprawki: wypisuje ich skróty SHA-256, sprawdza je z SHA256SUMS (jeśli jest w katalogu)
# i nakłada; budowa przerywa się, gdy poprawki brakuje albo nie pasuje do wersji.
RUN set -e; cd /src; \
    if [ -n "${PATCH_SET}" ]; then \
      d="/patches/${PATCH_SET}"; \
      ls "$d"/*.patch >/dev/null 2>&1 || { echo "Brak poprawek w patches/${PATCH_SET}/ - patrz README.md"; exit 1; }; \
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
