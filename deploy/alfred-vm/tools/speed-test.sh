#!/bin/sh
# Szybkość modelu w kontenerze, jak w testach z 20.12: prompt ok. 720 tokenów
# i 128 generowanych tokenów (trwa ok. 30 s). Bez pamięci podręcznej promptu.
# Użycie: sh tools/speed-test.sh [bocian|qwen]
set -eu
cd "$(dirname "$0")/.."
svc="${1:-bocian}"
python3 -c 'import json; print(json.dumps({"prompt": "Wrocław to miasto nad Odrą. " * 80, "n_predict": 128, "ignore_eos": True, "cache_prompt": False}))' |
  docker compose --profile night exec -T "$svc" curl -fsS http://127.0.0.1:8080/completion -H 'Content-Type: application/json' -d @- |
  python3 -c 'import json, sys
t = json.load(sys.stdin)["timings"]
print("%s: prompt %d tok, %.1f t/s; generowanie %d tok, %.1f t/s" % (sys.argv[1], t["prompt_n"], t["prompt_per_second"], t["predicted_n"], t["predicted_per_second"]))' "$svc"
