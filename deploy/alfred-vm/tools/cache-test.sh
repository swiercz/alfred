#!/bin/sh
# Prompt cache test for the model in the container. The first question carries a system prompt
# of approx. 2,000 tokens (the stable start of the prompt); the next questions reuse it, also
# after two unrelated requests have taken both slots (the prompt cache in RAM).
# Per request it prints how many prompt tokens were processed and how many came from the cache.
# The first (cold) request also measures prompt speed for a long prompt, e.g. to compare -ub.
# Takes approx. 2 min. Usage: sh tools/cache-test.sh [bocian|qwen]
set -eu
cd "$(dirname "$0")/.."
python3 - "${1:-bocian}" <<'EOF'
import json, subprocess, sys, time

svc = sys.argv[1]
marker = "Test %d. " % time.time()  # unique, so nothing is cached from earlier runs
prefix = marker + "Wrocław to miasto nad Odrą. " * 230
other1 = "Kraków leży nad Wisłą. " * 120
other2 = "Gdańsk leży nad Bałtykiem. " * 120


def ask(label, system, question):
    body = {"messages": [{"role": "system", "content": system},
                         {"role": "user", "content": question}],
            "max_tokens": 8, "temperature": 0, "cache_prompt": True}
    out = subprocess.run(
        ["docker", "compose", "--profile", "night", "exec", "-T", svc, "curl", "-fsS",
         "http://127.0.0.1:8080/v1/chat/completions", "-H", "Content-Type: application/json", "-d", "@-"],
        input=json.dumps(body).encode(), capture_output=True, check=True)
    t = json.loads(out.stdout)["timings"]
    print("%-24s processed %5d  from cache %5d  prompt %6.1f s  (%5.1f t/s)" % (
        label, t["prompt_n"], t.get("cache_n", 0), t["prompt_ms"] / 1000, t["prompt_per_second"]))


ask("A cold", prefix, "Pytanie 1: nad jaką rzeką leży Wrocław?")
ask("B same start", prefix, "Pytanie 2: jak nazywa się to miasto?")
ask("C1 other prompt", other1, "Gdzie leży Kraków?")
ask("C2 other prompt", other2, "Gdzie leży Gdańsk?")
ask("D same start again", prefix, "Pytanie 3: wymień rzekę z tekstu.")
EOF
