#!/usr/bin/env python3
"""Model speed on the server, like the Bocian tests of 20.12: the prompt "Wrocław to miasto nad Odrą." × 80
and 128 output tokens, without the prompt cache. The models have different tokenizers, so the result
is also given in words per second. First: sh bench/llm/serve.sh <model>.
"""
import json
import os
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:18080")
PROMPT = "Wrocław to miasto nad Odrą. " * 80  # Polish test sentence ("Wrocław is a city on the Oder."), data


def post(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.load(r)


with urllib.request.urlopen(URL + "/v1/models", timeout=30) as r:
    alias = json.load(r)["data"][0]["id"]
d = post("/completion", {"prompt": PROMPT, "n_predict": 128, "ignore_eos": True, "cache_prompt": False})
t = d["timings"]
words_in = len(PROMPT.split()) / (t["prompt_ms"] / 1000)
words_out = len(d["content"].split()) / (t["predicted_ms"] / 1000)
print(f"{alias}: prompt {t['prompt_n']} tok, {t['prompt_per_second']:.1f} t/s ({words_in:.1f} words/s); "
      f"generation {t['predicted_n']} tok, {t['predicted_per_second']:.1f} t/s ({words_out:.1f} words/s)")
