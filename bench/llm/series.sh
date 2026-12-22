#!/bin/sh
# The whole model test series with one command, without repeating finished steps:
# 1) models (download, own quantizations) — only the missing ones; every file is checked (gguf_check.py),
#    truncated own quantizations are deleted and made again;
# 2) llama-bench — only files without a result in results/bench/;
# 3) speed on the server and quality evaluation — only configurations without a complete result (resumes interrupted ones);
# 4) report.
# After an interruption (hang, dropped SSH, restart) just run it again.
# Since the 21.12 test it covers only the models left on the VM (Bocian IQ3_S and Q4_K_M, Bielik-4.5B Q4_K_M);
# results of the others are in results/. Another model: download it first (README), then add it to the lists below.
#
# Usage (in the background, survives a dropped SSH session):
#   sh bench/llm/series.sh --plan                      # what is done, what is left (runs nothing)
#   nohup sh bench/llm/series.sh > /dev/null 2>&1 &   # the series; progress: tail -f bench/llm/results/series.log
#   --bocian-q4   also requantize Bocian from IQ3_S to Q4_K_M (approx. 21 GB of writes — README)
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
M=${MODELS_DIR:-/srv/models}
LB=${LLAMA:-/srv/llama.cpp/build/bin}
LBB=${LLAMA_BOCIAN:-/srv/llama.cpp-bocian/build/bin}
RES="$HERE/results"
PLAN=false
BQ4=false
for a in "$@"; do
  case "$a" in
    --plan) PLAN=true ;;
    --bocian-q4) BQ4=true ;;
    *) echo "Unknown option: $a" >&2; exit 2 ;;
  esac
done
mkdir -p "$RES/bench" "$RES/speed"
LOG="$RES/series.log"
OUT="$LOG"
$PLAN && OUT=/dev/null
LOWPRIO="nice -n 19 ionice -c3"   # heavy computation and writes with the lowest priority on the machine

log() { if $PLAN; then echo "$*"; else echo "$(date '+%H:%M:%S') $*" | tee -a "$LOG"; fi; }

if ! $PLAN; then
  exec 9>/tmp/llm-series.lock
  flock -n 9 || { echo "The series is already running - progress: tail -f $LOG" >&2; exit 1; }
  log "=== series start (Bocian requantization: $BQ4)"
  if pgrep -f 'llama-(quantize|imatrix|bench)' >/dev/null; then
    log "llama-quantize, llama-imatrix or llama-bench is still running (e.g. after a hang):"
    pgrep -a -f 'llama-(quantize|imatrix|bench)' | tee -a "$LOG"
    log "Wait or stop them (pkill -f llama-quantize) and run the series again."
    exit 1
  fi
  sh "$HERE/serve.sh" stop >> "$LOG" 2>&1 || true
  BOCIAN_DOCKER=false
  if command -v docker >/dev/null 2>&1 && [ -n "$(docker ps -q --filter name=alfred-bocian-1 --filter status=running 2>/dev/null)" ]; then
    log "Stopping Bocian in Docker for the series (same cores)"
    docker compose -f "$REPO/deploy/alfred-vm/compose.yaml" stop bocian >> "$LOG" 2>&1
    BOCIAN_DOCKER=true
  fi
  if pgrep -f llama-server >/dev/null; then
    log "Another llama-server is running - stop it and run the series again:"
    pgrep -a -f llama-server | tee -a "$LOG"
    exit 1
  fi
fi

model_dir() { [ "$1" = bocian ] && echo "$M/bocian" || echo "$M/bielik/$1"; }
model_file() { find "$(model_dir "$1")" -maxdepth 1 -name '*.gguf' -not -name '*-ple-*' 2>/dev/null | grep -i -- "$2" | sort | head -n 1; }
quant_of() { basename "$1" | grep -o -i -E 'I?Q[0-9]_[A-Z0-9_]*[A-Z0-9]' | head -n 1 | tr 'a-z' 'A-Z'; }
file_state() {  # 0 complete, 1 truncated, 2 cannot check
  python3 "$HERE/gguf_check.py" "$1" >> "$OUT" 2>&1 && return 0 || return $?
}

# --- 1. models: only missing or truncated ones ---------------------------------------------------
PLANNED=""
prepare() {  # $1 model, $2 pattern, $3 command that creates the file (run via sh -c)
  f=$(model_file "$1" "$2")
  if [ -n "$f" ]; then
    s=0; file_state "$f" || s=$?
    if [ "$s" -ne 1 ]; then log "OK        model $1 $2: $(basename "$f")"; return 0; fi
    if $PLAN; then log "TRUNCATED model $1 $2: $f - will be deleted and made again"; else log "TRUNCATED model $1 $2: $f - deleting and making it again"; rm -f "$f"; fi
  fi
  if $PLAN; then log "TODO      model $1 $2"; PLANNED="$PLANNED $1:$2"; return 0; fi
  log "RUN       model $1 $2"
  if (cd "$REPO" && sh -c "$3") >> "$LOG" 2>&1 && [ -n "$(model_file "$1" "$2")" ]; then
    log "OK        model $1 $2: $(basename "$(model_file "$1" "$2")")"
  else
    log "ERROR     model $1 $2 - details above in $LOG; configurations with this file will be skipped"
  fi
}

# On-disk names on the VM (kept as they are): *-wlasna.gguf = own quantization, zrodla/ = source files.
BIELIK_Q4="$M/bielik/bielik45/Bielik-4.5B-v3.0-Instruct-Q4_K_M-wlasna.gguf"
BOCIAN_Q4="$M/bocian/Bocian-S-1.01-Q4_K_M.gguf"
# Minitron and own IQ3_S were removed after the 21.12 test (results in results/), so the series does not download them.
# Bielik-4.5B source (official Q8_0) only when its Q4_K_M has to be made again.
[ -n "$(model_file bielik45 Q4_K_M)" ] || prepare bielik45 Q8_0 "$LOWPRIO python3 bench/llm/download.py bielik45 --quant Q8_0"
prepare bielik45 Q4_K_M "imx=$M/bielik/zrodla/bielik45/imatrix.gguf; src=\$(find $M/bielik/bielik45 -maxdepth 1 -name '*Q8_0*.gguf' | head -n 1); \
  [ -n \"\$src\" ] && $LOWPRIO $LB/llama-quantize --allow-requantize \$([ -s \$imx ] && echo --imatrix \$imx) \"\$src\" $BIELIK_Q4.tmp Q4_K_M 14 && mv $BIELIK_Q4.tmp $BIELIK_Q4"
for f in "$M/bocian/Bocian-S-1.01-ple-Q4_0.gguf" "$M/bocian/Bocian-S-1.01-IQ3_S.gguf"; do
  s=0; [ -f "$f" ] && { file_state "$f" || s=$?; } || s=1
  if [ "$s" -ne 1 ]; then log "OK        model bocian: $(basename "$f")"
  else case "$f" in
    *-ple-*) log "ERROR     model bocian: $f missing or truncated - Bocian does not work without it; download it again (docs/cpu-numa.md, section 3)" ;;
    *) log "MISSING   model bocian: $(basename "$f") (needed only for the IQ3_S evaluation and for the requantization)" ;;
  esac; fi
done
if $BQ4; then
  prepare bocian Q4_K_M "[ -x $LBB/llama-quantize ] || (cd $(dirname "$(dirname "$LBB")") && cmake --build build -j 24 --target llama-quantize); \
    $LOWPRIO $LBB/llama-quantize --allow-requantize $M/bocian/Bocian-S-1.01-IQ3_S.gguf $BOCIAN_Q4.tmp Q4_K_M 14 && mv $BOCIAN_Q4.tmp $BOCIAN_Q4"
else
  log "SKIP      Bocian requantization to Q4_K_M (enable it with --bocian-q4)"
fi
$PLAN || rm -f "$BIELIK_Q4.tmp" "$BOCIAN_Q4.tmp"

# --- 2. llama-bench: only Bielik files without a result -------------------------------------------
for f in $(find "$M/bielik" -mindepth 2 -maxdepth 2 -name '*.gguf' -not -path '*/zrodla/*' 2>/dev/null | sort); do
  md="$RES/bench/$(basename "$f" .gguf).md"
  if [ -s "$md" ]; then log "OK        bench $(basename "$f")"; continue; fi
  s=0; file_state "$f" || s=$?
  if [ "$s" -eq 1 ]; then log "SKIP      bench $(basename "$f") - file truncated"; continue; fi
  if $PLAN; then log "TODO      bench $(basename "$f")"; continue; fi
  log "RUN       bench $(basename "$f")"
  dd if="$f" iflag=nocache count=0 status=none
  if numactl --physcpubind=24-37 --membind=1 "$LB/llama-bench" -m "$f" -t 14 -p 512,2048 -n 128 -r 2 > "$md.tmp" 2>> "$LOG"; then
    mv "$md.tmp" "$md"; cat "$md" >> "$LOG"
  else
    rm -f "$md.tmp"; log "ERROR     bench $(basename "$f")"
  fi
done
$PLAN && [ -n "$PLANNED" ] && log "(new model files get llama-bench once they are prepared, if they have no result yet)"

# --- 3. speed and evaluation: only configurations without a complete result --------------------------
is_complete() {  # $1 result file, $2 1 = run with grammar; complete = current version, all tasks, no connection errors
  python3 - "$1" "$2" "$HERE/tasks.json" <<'EOF'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    n = len(json.load(open(sys.argv[3], encoding="utf-8"))["tasks"])
except Exception:
    sys.exit(1)
transient = ("timed out", "refused", "reset", "Remote end closed", "Errno")
ok = (d.get("json_grammar") == (sys.argv[2] == "1") and len(d["tasks"]) == n
      and not any(t.get("error") and any(p in t["error"] for p in transient) for t in d["tasks"]))
sys.exit(0 if ok else 1)
EOF
}

evaluate() {  # $1 model, $2 pattern, $3 "" or --grammar
  f=$(model_file "$1" "$2")
  s=0; [ -n "$f" ] && { file_state "$f" || s=$?; }
  if [ -z "$f" ] || [ "$s" -eq 1 ]; then
    case " $PLANNED " in
      *" $1:$2 "*) log "TODO      eval $1 $2${3:+ $3} (after the model is prepared)" ;;
      *) log "SKIP      eval $1 $2${3:+ $3} - $([ -z "$f" ] && echo 'no file' || echo "file truncated: $f")" ;;
    esac
    return 0
  fi
  alias="$1-$(quant_of "$f")"
  result="$RES/$alias${3:+-grammar}.json"
  if is_complete "$result" "$([ -n "$3" ] && echo 1 || echo 0)"; then log "OK        eval $alias${3:+ $3}"; return 0; fi
  if $PLAN; then log "TODO      eval $alias${3:+ $3}"; return 0; fi
  if [ -f "$result" ] && ! grep -q '"json_grammar"' "$result"; then
    mkdir -p "$RES/old"; mv "$result" "$RES/old/"
    log "Old result $alias (previous evaluation version) moved to results/old/"
  fi
  log "RUN       eval $alias${3:+ $3}"
  if sh "$HERE/serve.sh" "$1" "$2" >> "$LOG" 2>&1 < /dev/null; then
    if [ -z "$3" ] && [ ! -s "$RES/speed/$alias.txt" ]; then
      python3 "$HERE/speed.py" > "$RES/speed/$alias.txt.tmp" 2>> "$LOG" && mv "$RES/speed/$alias.txt.tmp" "$RES/speed/$alias.txt" \
        && tee -a "$LOG" < "$RES/speed/$alias.txt" || rm -f "$RES/speed/$alias.txt.tmp"
    fi
    python3 "$HERE/evaluate.py" --resume $3 >> "$LOG" 2>&1 < /dev/null || log "WARN      eval $alias${3:+ $3} interrupted - the next run will resume it"
  else
    log "ERROR     server $alias did not start - details in $LOG and /tmp/llm-$alias.log"
  fi
  sh "$HERE/serve.sh" stop >> "$LOG" 2>&1 || true
}

for k in bocian:IQ3_S bocian:Q4_K_M bielik45:Q4_K_M; do
  evaluate "${k%%:*}" "${k#*:}" ""
done
for k in bocian:IQ3_S bocian:Q4_K_M; do
  evaluate "${k%%:*}" "${k#*:}" --grammar
done

# --- 4. report ------------------------------------------------------------------------------------
if ! $PLAN; then
  python3 "$HERE/report.py" 2>&1 | tee -a "$LOG"
  if $BOCIAN_DOCKER; then
    log "Starting Bocian in Docker again"
    docker compose -f "$REPO/deploy/alfred-vm/compose.yaml" start bocian >> "$LOG" 2>&1 || true
  fi
  log "=== series end. Results for the repository: git add bench/llm/results && git commit -m 'Model test results' && git push"
fi
