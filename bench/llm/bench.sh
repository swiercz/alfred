#!/bin/sh
# llama-bench for the downloaded Bielik models on the model cores (vCPU 24-37, node 1 memory), like Qwen on 20.12.
# Bocian is not here: llama-bench does not support the --ple embeddings; its numbers come from speed.py on the server.
# Usage: sh bench/llm/bench.sh [pattern, e.g. minitron]
# zrodla/ (source files of own quantizations; directory name on the VM) is skipped.
set -eu
if pgrep -f llama-server >/dev/null; then
  echo "llama-server is running (e.g. the bocian container) - stop it, it uses the same cores" >&2
  exit 1
fi
find /srv/models/bielik -mindepth 2 -name '*.gguf' -not -path '*/zrodla/*' -not -path '*/.cache/*' | grep -i -- "${1:-.}" | sort |
while read -r f; do
  echo "== $f"
  dd if="$f" iflag=nocache count=0 status=none
  numactl --physcpubind=24-37 --membind=1 /srv/llama.cpp/build/bin/llama-bench -m "$f" -t 14 -p 512,2048 -n 128 -r 2
done
