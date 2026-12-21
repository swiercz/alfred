#!/bin/sh
# Uruchamia llama-server z jednym modelem na rdzeniach modeli (vCPU 24-37, pamięć węzła 1),
# tak jak w pomiarach Bociana z 20.12: 14 wątków, flash attention, kontekst 8192, jedno miejsce.
# Użycie:
#   sh bench/llm/serve.sh bocian [wzorzec, domyślnie IQ3_S; np. Q4_K_M dla wersji przepakowanej]
#   sh bench/llm/serve.sh minitron|bielik45|pl-minitron [wzorzec, np. Q4_K_M]
#   sh bench/llm/serve.sh stop      (po 15 s bez reakcji zabija proces)
set -eu
PORT=18080
PIDF=/tmp/llm-serve.pid

if [ "${1:-}" = stop ]; then
  [ -f "$PIDF" ] && kill "$(cat "$PIDF")" 2>/dev/null || true
  i=0
  while pgrep -f -- "--port $PORT" >/dev/null; do
    i=$((i + 1))
    if [ "$i" -eq 15 ]; then
      echo "serwer nie kończy pracy - zabijam (kill -9)" >&2
      pkill -9 -f -- "--port $PORT" || true
    fi
    sleep 1
  done
  rm -f "$PIDF"
  echo "serwer zatrzymany"
  exit 0
fi

wybierz() {  # dokładnie jeden plik .gguf w katalogu $1 pasujący do wzorca $2 (bez osadzeń ple)
  pliki=$(find "$1" -maxdepth 1 -name '*.gguf' -not -name '*-ple-*' 2>/dev/null | grep -i -- "$2" | sort || true)
  if [ "$(printf '%s\n' "$pliki" | grep -c .)" -ne 1 ]; then
    echo "Potrzebny dokładnie jeden plik modelu w $1 pasujący do „$2” (najpierw pobierz.py; przy kilku podaj wzorzec):" >&2
    printf '%s\n' "$pliki" >&2
    exit 1
  fi
  M=$pliki
}

case "${1:-}" in
  bocian)
    BIN=/srv/llama.cpp-bocian/build/bin/llama-server
    wybierz /srv/models/bocian "${2:-IQ3_S}"
    P=/srv/models/bocian/Bocian-S-1.01-ple-Q4_0.gguf
    set -- bocian --ple "$P" --reasoning off
    ;;
  minitron|bielik45|pl-minitron)
    BIN=/srv/llama.cpp/build/bin/llama-server
    wybierz "/srv/models/bielik/$1" "${2:-.}"
    P=""
    set -- "$1"
    ;;
  *)
    echo "Użycie: sh $0 bocian|minitron|bielik45|pl-minitron [wzorzec] | stop" >&2
    exit 1
    ;;
esac

if pgrep -f llama-server >/dev/null; then
  echo "Działa już llama-server (np. kontener bocian albo poprzedni test). Zatrzymaj go:" >&2
  echo "  docker compose -f ~/git/alfred/deploy/alfred-vm/compose.yaml stop bocian   albo   sh $0 stop" >&2
  exit 1
fi

nazwa=$1
shift
kw=$(basename "$M" | grep -o -i -E 'I?Q[0-9]_[A-Z0-9_]*[A-Z0-9]' | head -n 1 | tr 'a-z' 'A-Z' || true)
alias="$nazwa-${kw:-gguf}"
LOG="/tmp/llm-$alias.log"

# pliki modelu z pamięci podręcznej -> wczytają się na węzeł 1 (--membind=1)
for f in "$M" $P; do dd if="$f" iflag=nocache count=0 status=none; done

nohup numactl --physcpubind=24-37 --membind=1 "$BIN" -m "$M" "$@" --alias "$alias" \
  -t 14 -fa on -c 8192 -np 1 --jinja --host 127.0.0.1 --port $PORT > "$LOG" 2>&1 &
echo $! > "$PIDF"

if python3 - "$PORT" <<'EOF'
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
then
  echo "gotowy: $alias ($(du -h "$M" | cut -f1), $M; dziennik $LOG)"
  grep -h -E 'file (type|size)|model (ftype|size)' "$LOG" || true
else
  echo "serwer nie wstał w 20 min - zobacz $LOG" >&2
  exit 1
fi
