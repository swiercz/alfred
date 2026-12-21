#!/usr/bin/env python3
"""Pobiera oficjalne pliki GGUF Bielików (konto speakleash na Hugging Face) w kwantyzacji
najbliższej Bocianowi (IQ3_S): IQ3_S, potem IQ3_M, IQ3_XS, Q3_K_M, Q3_K_S.

Gdy oficjalnej kwantyzacji 3-bitowej nie ma, pobiera plik źródłowy (Q8_0, potem BF16/F16)
do /srv/models/bielik/zrodla/<model>/ — IQ3_S robi z niego kwantyzuj.sh.

Użycie:
    python3 bench/llm/pobierz.py [minitron] [bielik45] [pl-minitron] [--lista] [--kwant Q4_K_M]
    --lista   tylko pokazuje znalezione pliki, nic nie pobiera
    --kwant   wymusza konkretną kwantyzację (np. Q4_K_M jako punkt odniesienia)
Pliki: /srv/models/bielik/<model>/ (bench.sh i serve.sh biorą je stamtąd).
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

MODELE = {
    "minitron": "Bielik-Minitron-7B-v3.0-Instruct",
    "bielik45": "Bielik-4.5B-v3.0-Instruct",
    "pl-minitron": "Bielik-PL-Minitron-7B-v3.0-Instruct",
}
PRIORYTET = ["IQ3_S", "IQ3_M", "IQ3_XS", "Q3_K_M", "Q3_K_S"]
ZRODLA = ["Q8_0", "BF16", "F16"]
KATALOG = "/srv/models/bielik"
API = "https://huggingface.co/api/models"


def api(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)


def kwant(nazwa_pliku, k):
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(k) + r"(?![A-Za-z0-9])", nazwa_pliku, re.I) is not None


def pliki_gguf(nazwa):
    """Wszystkie pliki .gguf z oficjalnych repozytoriów GGUF danego modelu: [(repo, plik, rozmiar)]."""
    q = urllib.parse.urlencode({"author": "speakleash", "search": nazwa, "limit": 100})
    repo = [m["id"] for m in api(f"{API}?{q}")
            if nazwa.lower() in m["id"].lower() and "gguf" in m["id"].lower()]
    wynik = []
    for r in sorted(repo, key=len):
        for s in api(f"{API}/{r}?blobs=true").get("siblings", []):
            if s["rfilename"].endswith(".gguf"):
                wynik.append((r, s["rfilename"], s.get("size") or 0))
    return repo, wynik


def wybierz(pliki, kolejnosc):
    for k in kolejnosc:
        trafione = [p for p in pliki if kwant(p[1], k) and "mmproj" not in p[1].lower()]
        if trafione:
            r = trafione[0][0]  # części jednego pliku (00001-of-0000N) są w tym samym repozytorium
            return k, [p for p in trafione if p[0] == r]
    return None, []


def pobierz(pliki, cel):
    hf = os.path.expanduser("~/.local/bin/hf")
    hf = hf if os.path.exists(hf) else "hf"
    os.makedirs(cel, exist_ok=True)
    subprocess.run([hf, "download", pliki[0][0], *[p[1] for p in pliki], "--local-dir", cel], check=True)


def main():
    arg = sys.argv[1:]
    tylko_lista = "--lista" in arg
    wymuszona = None
    if "--kwant" in arg:
        wymuszona = arg[arg.index("--kwant") + 1]
    modele = [a for a in arg if a in MODELE] or ["minitron", "bielik45"]
    for m in modele:
        nazwa = MODELE[m]
        repo, pliki = pliki_gguf(nazwa)
        print(f"\n== {m}: {nazwa}")
        print("   repozytoria: " + (", ".join(repo) or "brak oficjalnych repozytoriów GGUF"))
        for r, f, s in pliki:
            print(f"   {s / 1e9:6.2f} GB  {r}/{f}")
        k, wybrane = wybierz(pliki, [wymuszona] if wymuszona else PRIORYTET)
        cel = f"{KATALOG}/{m}"
        if not wybrane and not wymuszona:
            k, wybrane = wybierz(pliki, ZRODLA)
            cel = f"{KATALOG}/zrodla/{m}"
            if wybrane:
                print(f"   brak oficjalnej kwantyzacji 3-bitowej -> plik źródłowy {k} do {cel};"
                      f" potem: sh bench/llm/kwantyzuj.sh {m}")
        if not wybrane:
            print("   nie znaleziono pasującego pliku - wklej ten wynik do rozmowy")
            continue
        rozmiar = sum(p[2] for p in wybrane) / 1e9
        print(f"   wybrane: {k} ({rozmiar:.2f} GB) -> {cel}")
        if not tylko_lista:
            pobierz(wybrane, cel)


if __name__ == "__main__":
    main()
