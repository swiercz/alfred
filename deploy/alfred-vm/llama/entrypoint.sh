#!/bin/sh
# Start llama-server z pamięcią na jednym węźle NUMA (NUMA_NODE; pusty = bez numactl).
# Najpierw usuwa pliki modelu (-m, --ple, --mmproj) z pamięci podręcznej stron, żeby
# wczytały się na ten węzeł. Strony zostawione przez inny proces (kopiowanie, suma
# kontrolna, pobieranie) mogłyby leżeć na drugim węźle, a model czytałby wagi przez
# łącze między procesorami — nawet ok. 2 razy wolniej (docs/cpu-numa.md, rozdz. 3).
set -eu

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

if [ -n "${NUMA_NODE:-}" ]; then
  echo "entrypoint: pamięć na węźle NUMA $NUMA_NODE" >&2
  exec numactl --membind="$NUMA_NODE" /opt/llama/llama-server "$@"
fi
exec /opt/llama/llama-server "$@"
