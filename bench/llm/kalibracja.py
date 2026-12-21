#!/usr/bin/env python3
"""Polski tekst do macierzy ważności (imatrix) przy własnej kwantyzacji IQ3_S:
wstępy losowych artykułów z polskiej Wikipedii, ok. 300 tys. znaków.

Zgodnie z zasadami API Wikimedia: opisowy User-Agent z kontaktem, zapytania po kolei z przerwą,
a po odmowie (HTTP 429/503, maxlag) czekanie tyle, ile każe serwer (nagłówek Retry-After).
Postęp na stderr. Kod wyjścia 1, gdy nie uda się zebrać tekstu.

Użycie: python3 bench/llm/kalibracja.py > /srv/models/bielik/kalibracja-pl.txt
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://pl.wikipedia.org/w/api.php"
NAGLOWKI = {"User-Agent": "AlfredBench/1.1 (https://github.com/swiercz; kalibracja kwantyzacji modeli jezykowych) "
                          "Python-urllib/" + ".".join(map(str, sys.version_info[:2]))}
CEL = 300_000
PRZERWA = 1.0
PROBY = 8


def zapytanie():
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "maxlag": 5, "generator": "random", "grnnamespace": 0, "grnlimit": 20,
        "prop": "extracts", "exintro": 1, "explaintext": 1, "exlimit": 20,
    })
    req = urllib.request.Request(f"{API}?{q}", headers=NAGLOWKI)
    for proba in range(PROBY):
        czekaj = min(300, 10 * 2 ** proba)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
                if "error" not in d:
                    return d.get("query", {}).get("pages", {})
                czekaj = int(r.headers.get("Retry-After") or 5)
                powod = d["error"].get("code", "błąd API")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503):
                raise
            czekaj = int(e.headers.get("Retry-After") or czekaj)
            powod = f"HTTP {e.code}"
        print(f"   Wikipedia odmówiła ({powod}), czekam {czekaj} s (próba {proba + 1}/{PROBY})", file=sys.stderr, flush=True)
        time.sleep(czekaj)
    raise SystemExit("Wikipedia nadal odmawia - spróbuj później albo wstaw własny polski tekst (README.md)")


def main():
    znaki, widziane = 0, set()
    while znaki < CEL:
        for s in zapytanie().values():
            tekst = (s.get("extract") or "").strip()
            if s.get("pageid") in widziane or len(tekst) < 300:
                continue
            widziane.add(s.get("pageid"))
            sys.stdout.write(tekst + "\n\n")
            znaki += len(tekst)
        print(f"   {len(widziane)} artykułów, {znaki} znaków", file=sys.stderr, flush=True)
        time.sleep(PRZERWA)


if __name__ == "__main__":
    main()
