#!/bin/sh
# Own IQ3_S quantization (like Bocian) from the official source file (Q8_0 or BF16/F16),
# with an importance matrix (imatrix) computed on Polish text. Needed only when
# download.py found no official 3-bit quantization. Takes est. 15–30 min per model.
# Every stage runs once: the finished IQ3_S file, the importance matrix and the calibration text are
# reused; --from-scratch computes the matrix and the quantization again.
# Usage: sh bench/llm/quantize.sh minitron|bielik45|pl-minitron [--from-scratch]
# On-disk names on the VM stay as they are: zrodla/ (source files), kalibracja-pl.txt, *-wlasna.gguf (own quantization).
set -eu
m="${1:?Usage: sh bench/llm/quantize.sh minitron|bielik45|pl-minitron [--from-scratch]}"
from_scratch=false
[ "${2:-}" = --from-scratch ] && from_scratch=true
L=/srv/llama.cpp/build/bin
D=/srv/models/bielik

ready=$(find "$D/$m" -maxdepth 1 -name '*IQ3_S-wlasna.gguf' 2>/dev/null | head -n 1)
if [ -n "$ready" ] && ! $from_scratch; then
  echo "Already exists: $ready (again: sh $0 $m --from-scratch)"
  exit 0
fi

# source file: from zrodla/<model>, and if it was moved — the official Q8_0 from the model directory
src=$(find "$D/zrodla/$m" -name '*.gguf' -not -name 'imatrix*' -not -path '*/.cache/*' 2>/dev/null | sort | head -n 1)
[ -n "$src" ] || src=$(find "$D/$m" -maxdepth 1 -name '*Q8_0*.gguf' -not -name '*wlasna*' 2>/dev/null | head -n 1)
[ -n "$src" ] || { echo "No source file (Q8_0) - first: python3 bench/llm/download.py $m" >&2; exit 1; }
if pgrep -f llama-server >/dev/null; then
  echo "llama-server is running (e.g. the bocian container) - stop it, it uses the same cores" >&2; exit 1
fi

# llama.cpp tools (once)
[ -x "$L/llama-imatrix" ] && [ -x "$L/llama-quantize" ] || (cd /srv/llama.cpp && cmake --build build -j 24 --target llama-imatrix llama-quantize)

# Polish calibration text (once, shared by the models); written via a temporary file so that an interrupted
# download does not leave incomplete text. Your own Polish text (>= 200 thousand characters) also works.
if [ ! -s "$D/kalibracja-pl.txt" ]; then
  python3 "$(dirname "$0")/calibration.py" > "$D/kalibracja-pl.txt.tmp"
  mv "$D/kalibracja-pl.txt.tmp" "$D/kalibracja-pl.txt"
fi
[ "$(wc -m < "$D/kalibracja-pl.txt")" -ge 200000 ] || { echo "Not enough text in $D/kalibracja-pl.txt" >&2; exit 1; }

# importance matrix (once) on the model cores, with node 1 memory (64 chunks of 512 tokens)
imx="$D/zrodla/$m/imatrix.gguf"
if [ ! -s "$imx" ] || $from_scratch; then
  mkdir -p "$D/zrodla/$m"
  dd if="$src" iflag=nocache count=0 status=none
  numactl --physcpubind=24-37 --membind=1 "$L/llama-imatrix" -m "$src" -f "$D/kalibracja-pl.txt" \
    -o "$D/zrodla/$m/imatrix.tmp.gguf" -t 14 --chunks 64
  mv "$D/zrodla/$m/imatrix.tmp.gguf" "$imx"
fi

# quantization to IQ3_S (via a temporary file — an interrupted one does not leave an incomplete model)
mkdir -p "$D/$m"
base=$(basename "$src" .gguf | sed -E 's/-0000[0-9]-of-0000[0-9]$//; s/[-._](Q8_0|BF16|F16)$//I')
out="$D/$m/$base-IQ3_S-wlasna.gguf"
"$L/llama-quantize" --allow-requantize --imatrix "$imx" "$src" "$out.tmp" IQ3_S 14
mv "$out.tmp" "$out"
ls -lh "$out"
