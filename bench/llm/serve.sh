#!/bin/sh
# Starts llama-server with one model on the model cores (vCPU 24-37, node 1 memory),
# like the Bocian measurements of 20.12: 14 threads, flash attention, context 8192, one slot.
# Weights are read from disk only when needed: first a start with whatever is in the machine's
# page cache; when after the start more than 5% of the model file pages sit on node 0 (e.g. after a download or
# quantization), a restart with the page cache of that file dropped. Later starts of the same
# model therefore do not read the whole file from disk (the host's shared, slow NVMe).
# Usage:
#   sh bench/llm/serve.sh bocian [pattern, default IQ3_S; e.g. Q4_K_M for the requantized version]
#   sh bench/llm/serve.sh minitron|bielik45|pl-minitron [pattern, e.g. Q4_K_M]
#   sh bench/llm/serve.sh stop      (kills the process after 15 s without a reaction)
set -eu
PORT=18080
PIDF=/tmp/llm-serve.pid

stop_server() {
  [ -f "$PIDF" ] && kill "$(cat "$PIDF")" 2>/dev/null || true
  i=0
  while pgrep -f -- "--port $PORT" >/dev/null; do
    i=$((i + 1))
    if [ "$i" -eq 15 ]; then
      echo "server does not stop - killing it (kill -9)" >&2
      pkill -9 -f -- "--port $PORT" || true
    fi
    sleep 1
  done
  rm -f "$PIDF"
}

if [ "${1:-}" = stop ]; then
  stop_server
  echo "server stopped"
  exit 0
fi

pick_model() {  # exactly one .gguf file in directory $1 matching pattern $2 (without the ple embeddings)
  files=$(find "$1" -maxdepth 1 -name '*.gguf' -not -name '*-ple-*' 2>/dev/null | grep -i -- "$2" | sort || true)
  if [ "$(printf '%s\n' "$files" | grep -c .)" -ne 1 ]; then
    echo "Exactly one model file in $1 matching \"$2\" is needed (download.py first; if there are several, give a pattern):" >&2
    printf '%s\n' "$files" >&2
    exit 1
  fi
  M=$files
}

case "${1:-}" in
  bocian)
    BIN=/srv/llama.cpp-bocian/build/bin/llama-server
    pick_model /srv/models/bocian "${2:-IQ3_S}"
    P=/srv/models/bocian/Bocian-S-1.01-ple-Q4_0.gguf
    set -- bocian --ple "$P" --reasoning off
    ;;
  minitron|bielik45|pl-minitron)
    BIN=/srv/llama.cpp/build/bin/llama-server
    pick_model "/srv/models/bielik/$1" "${2:-.}"
    P=""
    set -- "$1"
    ;;
  *)
    echo "Usage: sh $0 bocian|minitron|bielik45|pl-minitron [pattern] | stop" >&2
    exit 1
    ;;
esac

if pgrep -f llama-server >/dev/null; then
  echo "llama-server is already running (e.g. the bocian container or a previous test). Stop it:" >&2
  echo "  docker compose -f ~/git/alfred/deploy/alfred-vm/compose.yaml stop bocian   or   sh $0 stop" >&2
  exit 1
fi

name=$1
shift
quant=$(basename "$M" | grep -o -i -E 'I?Q[0-9]_[A-Z0-9_]*[A-Z0-9]' | head -n 1 | tr 'a-z' 'A-Z' || true)
alias="$name-${quant:-gguf}"
LOG="/tmp/llm-$alias.log"

start_server() {
  nohup numactl --physcpubind=24-37 --membind=1 "$BIN" -m "$M" "$@" --alias "$alias" \
    -t 14 -fa on -c 8192 -np 1 --jinja --host 127.0.0.1 --port $PORT > "$LOG" 2>&1 &
  echo $! > "$PIDF"
  python3 - "$PORT" <<'EOF'
import sys, time, urllib.request
url = f"http://127.0.0.1:{sys.argv[1]}/health"
for _ in range(240):
    try:
        if urllib.request.urlopen(url, timeout=5).status == 200:
            sys.exit(0)
    except Exception:
        pass
    time.sleep(5)
sys.exit(1)
EOF
}

pct_on_node0() {  # percentage of the pages of file $1 (in the server's memory) on node 0; -1 when too few pages
  awk -v f="file=$1" 'index($0, f) { for (i = 1; i <= NF; i++) { if ($i ~ /^N0=/) n0 += substr($i, 4); if ($i ~ /^N1=/) n1 += substr($i, 4) } }
    END { t = n0 + n1; if (t < 1000) print -1; else printf "%d\n", 100 * n0 / t }' "/proc/$(cat "$PIDF")/numa_maps" 2>/dev/null || echo -1
}

if ! start_server "$@"; then
  echo "server did not come up within 20 min - see $LOG" >&2
  exit 1
fi
bad=""
for f in "$M" $P; do
  p=$(pct_on_node0 "$f")
  [ "$p" -gt 5 ] && bad="$bad $f" && echo "$p% of the pages of $(basename "$f") on node 0"
done
if [ -n "$bad" ]; then
  echo "restart with the page cache dropped - the weights will load onto node 1"
  stop_server
  for f in $bad; do dd if="$f" iflag=nocache count=0 status=none; done
  if ! start_server "$@"; then
    echo "server did not come up within 20 min - see $LOG" >&2
    exit 1
  fi
fi
echo "ready: $alias ($(du -h "$M" | cut -f1), $M; log $LOG)"
grep -h -E 'file (type|size)|model (ftype|size)' "$LOG" || true
