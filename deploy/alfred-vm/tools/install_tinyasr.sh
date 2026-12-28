#!/usr/bin/env bash
# Download TelegramMessenger/TinyASR (pl-cs-sk) INT4 runtime pack and build
# native libtinyasr.so (x86_64 SIMD, zero external runtime dependencies) inside
# a clean ephemeral Rust Docker container matching Alfred's Debian 13 (trixie) glibc.
set -euo pipefail

MODELS_DIR="${ALFRED_STT_MODELS_DIR:-/srv/models/stt}"
TARGET_DIR="${MODELS_DIR}/tinyasr-pl-cs-sk"
HF_BASE="https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models"
REPO_URL="https://github.com/dkaraush/tinyasr.git"
RUST_IMAGE="${TINYASR_RUST_IMAGE:-rust:1-slim-trixie}"
FORCE="${1:-}"

mkdir -p "${TARGET_DIR}"

download_gz() {
  local name="$1"
  local dest="${TARGET_DIR}/${name}"
  if [[ -f "${dest}" && "${FORCE}" != "--force" ]]; then
    echo "[tinyasr] ${dest} already present ($(du -h "${dest}" | cut -f1))"
    return
  fi
  echo "[tinyasr] Downloading ${name}.gz from TelegramMessenger/TinyASR..."
  curl -fSL "${HF_BASE}/${name}.gz" -o "${dest}.gz"
  gunzip -f "${dest}.gz"
  echo "[tinyasr] Saved ${dest} ($(du -h "${dest}" | cut -f1))"
}

download_gz "pl-cs-sk.tzf"
download_gz "silero_vad.onnx"
download_gz "tinypar.tpar"

if [[ -f "${TARGET_DIR}/libtinyasr.so" && "${FORCE}" != "--force" ]]; then
  echo "[tinyasr] ${TARGET_DIR}/libtinyasr.so already present ($(du -h "${TARGET_DIR}/libtinyasr.so" | cut -f1))"
  exit 0
fi

RUSTFLAGS_EXTRA=""
if grep -q -m1 'avx2' /proc/cpuinfo 2>/dev/null; then
  RUSTFLAGS_EXTRA="-C target-feature=+avx2,+fma,+f16c"
fi

echo "[tinyasr] Building libtinyasr.so using ${RUST_IMAGE} (RUSTFLAGS='${RUSTFLAGS_EXTRA}')..."
docker run --rm \
  -v "${TARGET_DIR}:/out" \
  -e "RUSTFLAGS=${RUSTFLAGS_EXTRA}" \
  "${RUST_IMAGE}" \
  bash -euo pipefail -c '
    apt-get update -qq && apt-get install -y -qq --no-install-recommends git ca-certificates >/dev/null
    git clone --depth 1 --filter=blob:none --sparse "'"${REPO_URL}"'" /tmp/tinyasr
    cd /tmp/tinyasr
    git sparse-checkout set Cargo.toml src include LICENSE README.md
    sed -i "s/crate-type = \[.*\]/crate-type = [\"cdylib\"]/" Cargo.toml
    cargo build --release --features c-api
    cp -f target/release/libtinyasr.so /out/libtinyasr.so
    chmod 755 /out/libtinyasr.so
    ls -lh /out/libtinyasr.so
  '

echo "[tinyasr] Ready in ${TARGET_DIR}:"
ls -lh "${TARGET_DIR}"
