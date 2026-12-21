#!/bin/sh
# Start llama-server z pamięcią na jednym węźle NUMA (NUMA_NODE; pusty = bez numactl).
# Tryb wczytywania (--load-mode albo LLAMA_ARG_LOAD_MODE):
# - mlock, none, dio: wagi trafiają do pamięci samego procesu, przydzielanej przez numactl
#   na węźle NUMA_NODE, więc pamięć podręczna plików nie ma znaczenia i zostaje (kolejny start
#   czyta pliki z niej zamiast z dysku);
# - auto, mmap, mmap+mlock: wagi to strony pamięci podręcznej plików, więc najpierw usuwamy
#   z niej pliki modelu (-m, --ple, --mmproj), żeby wczytały się na ten węzeł. Strony
#   zostawione przez inny proces mogłyby leżeć na drugim węźle, a model czytałby wagi przez
#   łącze między procesorami (docs/cpu-numa.md, rozdz. 3).
set -eu

tryb="${LLAMA_ARG_LOAD_MODE:-auto}"
prev=""
for a in "$@"; do
  case "$prev" in -lm|--load-mode) tryb="$a" ;; esac
  prev="$a"
done

case "$tryb" in
  mlock|none|dio)
    echo "entrypoint: tryb wczytywania $tryb - wagi w pamięci procesu, pamięć podręczna plików bez zmian" >&2
    ;;
  *)
    prev=""
    for a in "$@"; do
      case "$prev" in
        -m|--model|--ple|-mm|--mmproj)
          if dd if="$a" iflag=nocache count=0 status=none 2>/dev/null; then
            echo "entrypoint: $a usunięty z pamięci podręcznej" >&2
          else
            echo "entrypoint: nie udało się usunąć $a z pamięci podręcznej" >&2
          fi
          ;;
      esac
      prev="$a"
    done
    ;;
esac

if [ -n "${NUMA_NODE:-}" ]; then
  echo "entrypoint: pamięć na węźle NUMA $NUMA_NODE" >&2
  exec numactl --membind="$NUMA_NODE" /opt/llama/llama-server "$@"
fi
exec /opt/llama/llama-server "$@"
