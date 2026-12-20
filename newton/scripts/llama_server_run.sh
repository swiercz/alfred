#!/usr/bin/env bash
numactl --cpunodebind=0 --membind=0 ./llama-server \
  -m /models/bocian-s-1.0-Q4_K_M.gguf --host 127.0.0.1 --port 8081 \
  -c 32768 --cache-reuse 256 --slot-save-path /mnt/tmpfs/kv_cache -np 4
