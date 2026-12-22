#!/usr/bin/env python3
"""Polish text for the importance matrix (imatrix) of the own IQ3_S quantization:
intros of random articles from the Polish Wikipedia, approx. 300 thousand characters.

Following the Wikimedia API etiquette: a descriptive User-Agent with contact, sequential requests with a pause,
and after a refusal (HTTP 429/503, maxlag) waiting as long as the server says (Retry-After header).
Progress on stderr. Exit code 1 when no text can be collected.

Usage: python3 bench/llm/calibration.py > /srv/models/bielik/kalibracja-pl.txt
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://pl.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "AlfredBench/1.1 (https://github.com/swiercz; language model quantization calibration) "
                         "Python-urllib/" + ".".join(map(str, sys.version_info[:2]))}
TARGET = 300_000
PAUSE = 1.0
ATTEMPTS = 8


def request():
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "maxlag": 5, "generator": "random", "grnnamespace": 0, "grnlimit": 20,
        "prop": "extracts", "exintro": 1, "explaintext": 1, "exlimit": 20,
    })
    req = urllib.request.Request(f"{API}?{q}", headers=HEADERS)
    for attempt in range(ATTEMPTS):
        wait = min(300, 10 * 2 ** attempt)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
                if "error" not in d:
                    return d.get("query", {}).get("pages", {})
                wait = int(r.headers.get("Retry-After") or 5)
                reason = d["error"].get("code", "API error")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503):
                raise
            wait = int(e.headers.get("Retry-After") or wait)
            reason = f"HTTP {e.code}"
        print(f"   Wikipedia refused ({reason}), waiting {wait} s (attempt {attempt + 1}/{ATTEMPTS})", file=sys.stderr, flush=True)
        time.sleep(wait)
    raise SystemExit("Wikipedia still refuses - try again later or provide your own Polish text (README.md)")


def main():
    chars, seen = 0, set()
    while chars < TARGET:
        for s in request().values():
            text = (s.get("extract") or "").strip()
            if s.get("pageid") in seen or len(text) < 300:
                continue
            seen.add(s.get("pageid"))
            sys.stdout.write(text + "\n\n")
            chars += len(text)
        print(f"   {len(seen)} articles, {chars} characters", file=sys.stderr, flush=True)
        time.sleep(PAUSE)


if __name__ == "__main__":
    main()
