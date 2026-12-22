#!/bin/sh
# Model speed in the container, as in the tests from 20.12: a prompt of approx. 720 tokens
# and 128 generated tokens (takes approx. 30 s). Without the prompt cache.
# Usage: sh tools/speed-test.sh [bocian|qwen]
set -eu
cd "$(dirname "$0")/.."
svc="${1:-bocian}"
python3 -c 'import json; print(json.dumps({"prompt": "Wrocław to miasto nad Odrą. " * 80, "n_predict": 128, "ignore_eos": True, "cache_prompt": False}))' |
  docker compose --profile night exec -T "$svc" curl -fsS http://127.0.0.1:8080/completion -H 'Content-Type: application/json' -d @- |
  python3 -c 'import json, sys
t = json.load(sys.stdin)["timings"]
print("%s: prompt %d tok, %.1f t/s; generation %d tok, %.1f t/s" % (sys.argv[1], t["prompt_n"], t["prompt_per_second"], t["predicted_n"], t["predicted_per_second"]))' "$svc"
