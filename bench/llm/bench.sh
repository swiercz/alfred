#!/bin/sh
# llama-bench dla pobranych Bielików na rdzeniach modeli (vCPU 24-37, pamięć węzła 1), jak Qwen 20.12.
# Bociana tu nie ma: llama-bench nie obsługuje osadzeń --ple; jego wyniki daje szybkosc.py na serwerze.
# Użycie: sh bench/llm/bench.sh [wzorzec, np. minitron]
set -eu
if pgrep -f llama-server >/dev/null; then
  echo "Działa llama-server (np. kontener bocian) - zatrzymaj go, bo używa tych samych rdzeni" >&2
  exit 1
fi
find /srv/models/bielik -mindepth 2 -name '*.gguf' -not -path '*/zrodla/*' -not -path '*/.cache/*' | grep -i -- "${1:-.}" | sort |
while read -r f; do
  echo "== $f"
  dd if="$f" iflag=nocache count=0 status=none
  numactl --physcpubind=24-37 --membind=1 /srv/llama.cpp/build/bin/llama-bench -m "$f" -t 14 -p 512,2048 -n 128 -r 2
done
