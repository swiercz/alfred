#!/usr/bin/env python3
"""Polski tekst do macierzy ważności (imatrix) przy własnej kwantyzacji IQ3_S:
wstępy losowych artykułów z polskiej Wikipedii, ok. 300 tys. znaków.

Użycie: python3 bench/llm/kalibracja.py > /srv/models/bielik/kalibracja-pl.txt
"""
import json
import sys
import urllib.parse
import urllib.request

API = "https://pl.wikipedia.org/w/api.php"
NAGLOWKI = {"User-Agent": "alfred-bench/1.0 (prywatny test modeli jezykowych)"}
CEL = 300_000

znaki, widziane = 0, set()
while znaki < CEL:
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "random", "grnnamespace": 0, "grnlimit": 20,
        "prop": "extracts", "exintro": 1, "explaintext": 1, "exlimit": 20,
    })
    req = urllib.request.Request(f"{API}?{q}", headers=NAGLOWKI)
    with urllib.request.urlopen(req, timeout=60) as r:
        strony = json.load(r).get("query", {}).get("pages", {})
    for s in strony.values():
        tekst = (s.get("extract") or "").strip()
        if s.get("pageid") in widziane or len(tekst) < 300:
            continue
        widziane.add(s.get("pageid"))
        sys.stdout.write(tekst + "\n\n")
        znaki += len(tekst)
print(f"{len(widziane)} artykułów, {znaki} znaków", file=sys.stderr)
