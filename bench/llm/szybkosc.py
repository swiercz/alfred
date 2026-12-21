#!/usr/bin/env python3
"""Szybkość modelu na serwerze, tak jak testy Bociana z 20.12: prompt „Wrocław to miasto nad Odrą.” × 80
i 128 tokenów wyjścia, bez pamięci podręcznej promptu. Modele mają różne tokenizery, więc wynik
także w słowach na sekundę. Najpierw: sh bench/llm/serve.sh <model>.
"""
import json
import os
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:18080")
PROMPT = "Wrocław to miasto nad Odrą. " * 80


def post(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.load(r)


with urllib.request.urlopen(URL + "/v1/models", timeout=30) as r:
    alias = json.load(r)["data"][0]["id"]
d = post("/completion", {"prompt": PROMPT, "n_predict": 128, "ignore_eos": True, "cache_prompt": False})
t = d["timings"]
slowa_we = len(PROMPT.split()) / (t["prompt_ms"] / 1000)
slowa_wy = len(d["content"].split()) / (t["predicted_ms"] / 1000)
print(f"{alias}: prompt {t['prompt_n']} tok, {t['prompt_per_second']:.1f} t/s ({slowa_we:.1f} słów/s); "
      f"generowanie {t['predicted_n']} tok, {t['predicted_per_second']:.1f} t/s ({slowa_wy:.1f} słów/s)")
