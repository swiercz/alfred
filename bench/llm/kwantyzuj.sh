#!/bin/sh
# Własna kwantyzacja IQ3_S (jak Bocian) z oficjalnego pliku źródłowego (Q8_0 albo BF16/F16),
# z macierzą ważności (imatrix) liczoną na polskim tekście. Potrzebna tylko wtedy, gdy
# pobierz.py nie znalazł oficjalnej kwantyzacji 3-bitowej. Trwa szac. 15–30 min na model.
# Użycie: sh bench/llm/kwantyzuj.sh minitron|bielik45|pl-minitron
set -eu
m="${1:?Użycie: sh bench/llm/kwantyzuj.sh minitron|bielik45|pl-minitron}"
L=/srv/llama.cpp/build/bin
D=/srv/models/bielik
src=$(find "$D/zrodla/$m" -name '*.gguf' -not -name 'imatrix*' -not -path '*/.cache/*' 2>/dev/null | sort | head -n 1)
[ -n "$src" ] || { echo "Brak pliku źródłowego w $D/zrodla/$m - najpierw: python3 bench/llm/pobierz.py $m" >&2; exit 1; }
if pgrep -f llama-server >/dev/null; then
  echo "Działa llama-server (np. kontener bocian) - zatrzymaj go, bo używa tych samych rdzeni" >&2; exit 1
fi

# narzędzia llama.cpp (raz)
[ -x "$L/llama-imatrix" ] && [ -x "$L/llama-quantize" ] || (cd /srv/llama.cpp && cmake --build build -j 24 --target llama-imatrix llama-quantize)

# polski tekst kalibracyjny (raz, wspólny dla modeli); zapis przez plik tymczasowy, żeby przerwane
# pobieranie nie zostawiło niepełnego tekstu. Można też wstawić własny polski tekst (>= 200 tys. znaków).
if [ ! -s "$D/kalibracja-pl.txt" ]; then
  python3 "$(dirname "$0")/kalibracja.py" > "$D/kalibracja-pl.txt.tmp"
  mv "$D/kalibracja-pl.txt.tmp" "$D/kalibracja-pl.txt"
fi
[ "$(wc -m < "$D/kalibracja-pl.txt")" -ge 200000 ] || { echo "Za mało tekstu w $D/kalibracja-pl.txt" >&2; exit 1; }

# macierz ważności na rdzeniach modeli, z pamięcią węzła 1 (64 fragmenty po 512 tokenów)
dd if="$src" iflag=nocache count=0 status=none
numactl --physcpubind=24-37 --membind=1 "$L/llama-imatrix" -m "$src" -f "$D/kalibracja-pl.txt" \
  -o "$D/zrodla/$m/imatrix.gguf" -t 14 --chunks 64

# kwantyzacja do IQ3_S
mkdir -p "$D/$m"
base=$(basename "$src" .gguf | sed -E 's/-0000[0-9]-of-0000[0-9]$//; s/[-._](Q8_0|BF16|F16)$//I')
out="$D/$m/$base-IQ3_S-wlasna.gguf"
"$L/llama-quantize" --allow-requantize --imatrix "$D/zrodla/$m/imatrix.gguf" "$src" "$out" IQ3_S 14
ls -lh "$out"
