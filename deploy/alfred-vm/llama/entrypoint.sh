#!/bin/sh
# Starts llama-server with its memory on one NUMA node (NUMA_NODE; empty = no numactl).
# Load mode (--load-mode or LLAMA_ARG_LOAD_MODE):
# - mlock, none, dio: the weights go into the process's own memory, which numactl allocates
#   on node NUMA_NODE, so the page cache does not matter and is kept (the next start
#   reads the files from it instead of from disk);
# - auto, mmap, mmap+mlock: the weights are page cache pages, so first we drop the model
#   files (-m, --ple, --mmproj) from it, so that they get loaded onto this node. Pages
#   left behind by another process could sit on the other node, and the model would read
#   its weights over the link between the CPUs (docs/cpu-numa.md, section 3).
set -eu

load_mode="${LLAMA_ARG_LOAD_MODE:-auto}"
prev=""
for a in "$@"; do
  case "$a" in -nmm|--no-mmap) load_mode="none" ;; esac
  case "$prev" in -lm|--load-mode) load_mode="$a" ;; esac
  prev="$a"
done

case "$load_mode" in
  mlock|none|dio)
    echo "entrypoint: load mode $load_mode - weights in process memory, page cache left unchanged" >&2
    ;;
  *)
    prev=""
    for a in "$@"; do
      case "$prev" in
        -m|--model|--ple|-mm|--mmproj)
          if dd if="$a" iflag=nocache count=0 status=none 2>/dev/null; then
            echo "entrypoint: $a dropped from the page cache" >&2
          else
            echo "entrypoint: could not drop $a from the page cache" >&2
          fi
          ;;
      esac
      prev="$a"
    done
    ;;
esac

if [ -n "${NUMA_NODE:-}" ]; then
  echo "entrypoint: memory on NUMA node $NUMA_NODE" >&2
  exec numactl --membind="$NUMA_NODE" /opt/llama/llama-server "$@"
fi
exec /opt/llama/llama-server "$@"
