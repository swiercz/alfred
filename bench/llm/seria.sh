#!/bin/sh
# Cała seria testów modeli jednym poleceniem, bez powtarzania zrobionych kroków:
# 1) modele (pobranie, własne kwantyzacje) — tylko brakujące; każdy plik sprawdzany (gguf_ok.py),
#    urwane własne kwantyzacje usuwane i robione od nowa;
# 2) llama-bench — tylko pliki bez wyniku w wyniki/bench/;
# 3) szybkość na serwerze i ocena jakości — tylko konfiguracje bez pełnego wyniku (przerwane wznawia);
# 4) raport.
# Po przerwaniu (zawieszenie, zerwane SSH, restart) wystarczy uruchomić ponownie.
# Po teście z 21.12 obejmuje tylko modele, które zostały na VM (Bocian IQ3_S i Q4_K_M, Bielik-4.5B Q4_K_M);
# wyniki pozostałych są w wyniki/. Inny model: najpierw pobrać (README), potem dopisać do list niżej.
#
# Użycie (w tle, odporne na zerwanie SSH):
#   sh bench/llm/seria.sh --plan                       # co jest zrobione, co zostało (nic nie uruchamia)
#   nohup sh bench/llm/seria.sh > /dev/null 2>&1 &    # seria; postęp: tail -f bench/llm/wyniki/seria.log
#   --bocian-q4   także przepakowanie Bociana z IQ3_S do Q4_K_M (ok. 21 GB zapisu — README)
set -eu
TU=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$TU/../.." && pwd)
M=${MODELE:-/srv/models}
LB=${LLAMA:-/srv/llama.cpp/build/bin}
LBB=${LLAMA_BOCIAN:-/srv/llama.cpp-bocian/build/bin}
W="$TU/wyniki"
PLAN=false
BQ4=false
for a in "$@"; do
  case "$a" in
    --plan) PLAN=true ;;
    --bocian-q4) BQ4=true ;;
    *) echo "Nieznana opcja: $a" >&2; exit 2 ;;
  esac
done
mkdir -p "$W/bench" "$W/szybkosc"
LOG="$W/seria.log"
OUT="$LOG"
$PLAN && OUT=/dev/null
LEKKO="nice -n 19 ionice -c3"   # ciężkie liczenie i zapis z najniższym priorytetem w maszynie

log() { if $PLAN; then echo "$*"; else echo "$(date '+%H:%M:%S') $*" | tee -a "$LOG"; fi; }

if ! $PLAN; then
  exec 9>/tmp/llm-seria.lock
  flock -n 9 || { echo "Seria już działa - postęp: tail -f $LOG" >&2; exit 1; }
  log "=== start serii (przepakowanie Bociana: $BQ4)"
  if pgrep -f 'llama-(quantize|imatrix|bench)' >/dev/null; then
    log "Działa jeszcze llama-quantize, llama-imatrix albo llama-bench (np. po zawieszeniu):"
    pgrep -a -f 'llama-(quantize|imatrix|bench)' | tee -a "$LOG"
    log "Zaczekaj albo zakończ je (pkill -f llama-quantize) i uruchom serię ponownie."
    exit 1
  fi
  sh "$TU/serve.sh" stop >> "$LOG" 2>&1 || true
  BOCIAN_DOCKER=false
  if command -v docker >/dev/null 2>&1 && [ -n "$(docker ps -q --filter name=alfred-bocian-1 --filter status=running 2>/dev/null)" ]; then
    log "Zatrzymuję Bociana w Dockerze na czas serii (te same rdzenie)"
    docker compose -f "$REPO/deploy/alfred-vm/compose.yaml" stop bocian >> "$LOG" 2>&1
    BOCIAN_DOCKER=true
  fi
  if pgrep -f llama-server >/dev/null; then
    log "Działa inny llama-server - zatrzymaj go i uruchom serię ponownie:"
    pgrep -a -f llama-server | tee -a "$LOG"
    exit 1
  fi
fi

katalog() { [ "$1" = bocian ] && echo "$M/bocian" || echo "$M/bielik/$1"; }
plik() { find "$(katalog "$1")" -maxdepth 1 -name '*.gguf' -not -name '*-ple-*' 2>/dev/null | grep -i -- "$2" | sort | head -n 1; }
kw() { basename "$1" | grep -o -i -E 'I?Q[0-9]_[A-Z0-9_]*[A-Z0-9]' | head -n 1 | tr 'a-z' 'A-Z'; }
stan() {  # 0 kompletny, 1 urwany, 2 nie umiem sprawdzić
  python3 "$TU/gguf_ok.py" "$1" >> "$OUT" 2>&1 && return 0 || return $?
}

# --- 1. modele: tylko brakujące albo urwane ---------------------------------------------------
PLANOWANE=""
przygotuj() {  # $1 model, $2 wzorzec, $3 polecenie tworzące plik (uruchamiane przez sh -c)
  f=$(plik "$1" "$2")
  if [ -n "$f" ]; then
    s=0; stan "$f" || s=$?
    if [ "$s" -ne 1 ]; then log "OK     model $1 $2: $(basename "$f")"; return 0; fi
    if $PLAN; then log "URWANY model $1 $2: $f - zostanie usunięty i zrobiony od nowa"; else log "URWANY model $1 $2: $f - usuwam i robię od nowa"; rm -f "$f"; fi
  fi
  if $PLAN; then log "ZROBI  model $1 $2"; PLANOWANE="$PLANOWANE $1:$2"; return 0; fi
  log "ROBIĘ  model $1 $2"
  if (cd "$REPO" && sh -c "$3") >> "$LOG" 2>&1 && [ -n "$(plik "$1" "$2")" ]; then
    log "OK     model $1 $2: $(basename "$(plik "$1" "$2")")"
  else
    log "BŁĄD   model $1 $2 - szczegóły wyżej w $LOG; konfiguracje z tym plikiem zostaną pominięte"
  fi
}

KW4="$M/bielik/bielik45/Bielik-4.5B-v3.0-Instruct-Q4_K_M-wlasna.gguf"
KB4="$M/bocian/Bocian-S-1.01-Q4_K_M.gguf"
# Minitron i własne IQ3_S usunięte po teście z 21.12 (wyniki w wyniki/), więc seria ich nie pobiera.
# Źródło Bielika-4.5B (oficjalne Q8_0) tylko wtedy, gdy trzeba od nowa zrobić jego Q4_K_M.
[ -n "$(plik bielik45 Q4_K_M)" ] || przygotuj bielik45 Q8_0 "$LEKKO python3 bench/llm/pobierz.py bielik45 --kwant Q8_0"
przygotuj bielik45 Q4_K_M "imx=$M/bielik/zrodla/bielik45/imatrix.gguf; src=\$(find $M/bielik/bielik45 -maxdepth 1 -name '*Q8_0*.gguf' | head -n 1); \
  [ -n \"\$src\" ] && $LEKKO $LB/llama-quantize --allow-requantize \$([ -s \$imx ] && echo --imatrix \$imx) \"\$src\" $KW4.tmp Q4_K_M 14 && mv $KW4.tmp $KW4"
for f in "$M/bocian/Bocian-S-1.01-ple-Q4_0.gguf" "$M/bocian/Bocian-S-1.01-IQ3_S.gguf"; do
  s=0; [ -f "$f" ] && { stan "$f" || s=$?; } || s=1
  if [ "$s" -ne 1 ]; then log "OK     model bocian: $(basename "$f")"
  else case "$f" in
    *-ple-*) log "BŁĄD   model bocian: $f brak albo urwany - bez niego Bocian nie działa; pobierz go ponownie (docs/cpu-numa.md, rozdz. 3)" ;;
    *) log "BRAK   model bocian: $(basename "$f") (potrzebny tylko do oceny IQ3_S i do przepakowania)" ;;
  esac; fi
done
if $BQ4; then
  przygotuj bocian Q4_K_M "[ -x $LBB/llama-quantize ] || (cd $(dirname "$(dirname "$LBB")") && cmake --build build -j 24 --target llama-quantize); \
    $LEKKO $LBB/llama-quantize --allow-requantize $M/bocian/Bocian-S-1.01-IQ3_S.gguf $KB4.tmp Q4_K_M 14 && mv $KB4.tmp $KB4"
else
  log "POMIJAM przepakowanie Bociana do Q4_K_M (włącza je --bocian-q4)"
fi
$PLAN || rm -f "$KW4.tmp" "$KB4.tmp"

# --- 2. llama-bench: tylko pliki Bielików bez wyniku -------------------------------------------
for f in $(find "$M/bielik" -mindepth 2 -maxdepth 2 -name '*.gguf' -not -path '*/zrodla/*' 2>/dev/null | sort); do
  w="$W/bench/$(basename "$f" .gguf).md"
  if [ -s "$w" ]; then log "OK     bench $(basename "$f")"; continue; fi
  s=0; stan "$f" || s=$?
  if [ "$s" -eq 1 ]; then log "POMIJAM bench $(basename "$f") - plik urwany"; continue; fi
  if $PLAN; then log "ZROBI  bench $(basename "$f")"; continue; fi
  log "ROBIĘ  bench $(basename "$f")"
  dd if="$f" iflag=nocache count=0 status=none
  if numactl --physcpubind=24-37 --membind=1 "$LB/llama-bench" -m "$f" -t 14 -p 512,2048 -n 128 -r 2 > "$w.tmp" 2>> "$LOG"; then
    mv "$w.tmp" "$w"; cat "$w" >> "$LOG"
  else
    rm -f "$w.tmp"; log "BŁĄD   bench $(basename "$f")"
  fi
done
$PLAN && [ -n "$PLANOWANE" ] && log "(nowe pliki modeli dostaną llama-bench po przygotowaniu, jeśli nie mają jeszcze wyniku)"

# --- 3. szybkość i ocena: tylko konfiguracje bez pełnego wyniku --------------------------------
gotowe() {  # $1 plik wyników, $2 1 = seria z gramatyką; pełny = obecna wersja, wszystkie zadania, bez błędów połączenia
  python3 - "$1" "$2" "$TU/zadania.json" <<'EOF'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    n = len(json.load(open(sys.argv[3], encoding="utf-8"))["zadania"])
except Exception:
    sys.exit(1)
przejsciowe = ("timed out", "refused", "reset", "Remote end closed", "Errno")
ok = (d.get("gramatyka_json") == (sys.argv[2] == "1") and len(d["zadania"]) == n
      and not any(z.get("blad") and any(p in z["blad"] for p in przejsciowe) for z in d["zadania"]))
sys.exit(0 if ok else 1)
EOF
}

ocen() {  # $1 model, $2 wzorzec, $3 "" albo --gramatyka
  f=$(plik "$1" "$2")
  s=0; [ -n "$f" ] && { stan "$f" || s=$?; }
  if [ -z "$f" ] || [ "$s" -eq 1 ]; then
    case " $PLANOWANE " in
      *" $1:$2 "*) log "ZROBI  ocena $1 $2${3:+ $3} (po przygotowaniu modelu)" ;;
      *) log "POMIJAM ocena $1 $2${3:+ $3} - $([ -z "$f" ] && echo 'brak pliku' || echo "plik urwany: $f")" ;;
    esac
    return 0
  fi
  alias="$1-$(kw "$f")"
  wynik="$W/$alias${3:+-gramatyka}.json"
  if gotowe "$wynik" "$([ -n "$3" ] && echo 1 || echo 0)"; then log "OK     ocena $alias${3:+ $3}"; return 0; fi
  if $PLAN; then log "ZROBI  ocena $alias${3:+ $3}"; return 0; fi
  if [ -f "$wynik" ] && ! grep -q '"gramatyka_json"' "$wynik"; then
    mkdir -p "$W/stare"; mv "$wynik" "$W/stare/"
    log "Stary wynik $alias (poprzednia wersja oceny) przeniesiony do wyniki/stare/"
  fi
  log "ROBIĘ  ocena $alias${3:+ $3}"
  if sh "$TU/serve.sh" "$1" "$2" >> "$LOG" 2>&1 < /dev/null; then
    if [ -z "$3" ] && [ ! -s "$W/szybkosc/$alias.txt" ]; then
      python3 "$TU/szybkosc.py" > "$W/szybkosc/$alias.txt.tmp" 2>> "$LOG" && mv "$W/szybkosc/$alias.txt.tmp" "$W/szybkosc/$alias.txt" \
        && tee -a "$LOG" < "$W/szybkosc/$alias.txt" || rm -f "$W/szybkosc/$alias.txt.tmp"
    fi
    python3 "$TU/ocena.py" --wznow $3 >> "$LOG" 2>&1 < /dev/null || log "UWAGA  ocena $alias${3:+ $3} przerwana - kolejne uruchomienie ją wznowi"
  else
    log "BŁĄD   serwer $alias się nie uruchomił - szczegóły w $LOG i /tmp/llm-$alias.log"
  fi
  sh "$TU/serve.sh" stop >> "$LOG" 2>&1 || true
}

for k in bocian:IQ3_S bocian:Q4_K_M bielik45:Q4_K_M; do
  ocen "${k%%:*}" "${k#*:}" ""
done
for k in bocian:IQ3_S bocian:Q4_K_M; do
  ocen "${k%%:*}" "${k#*:}" --gramatyka
done

# --- 4. raport ------------------------------------------------------------------------------------
if ! $PLAN; then
  python3 "$TU/raport.py" 2>&1 | tee -a "$LOG"
  if $BOCIAN_DOCKER; then
    log "Uruchamiam z powrotem Bociana w Dockerze"
    docker compose -f "$REPO/deploy/alfred-vm/compose.yaml" start bocian >> "$LOG" 2>&1 || true
  fi
  log "=== koniec serii. Wyniki do repozytorium: git add bench/llm/wyniki && git commit -m 'Wyniki testu modeli' && git push"
fi
