#!/usr/bin/env python3
"""Zestawienie wyników ocena.py:
- wyniki/raport.md — podsumowanie, wyniki według kategorii i odpowiedzi wszystkich modeli przy każdym zadaniu;
- wyniki/raport-slepy.md — te same odpowiedzi bez nazw modeli (A, B, C… w losowej kolejności), do oceny
  stylu i poprawności na ślepo; klucz w wyniki/klucz.json (otworzyć dopiero po ocenie).
Podsumowanie także na ekranie. Użycie: python3 bench/llm/raport.py
"""
import glob
import json
import os
import random

TU = os.path.dirname(os.path.abspath(__file__))
W = os.path.join(TU, "wyniki")
zadania = {z["id"]: z for z in json.load(open(os.path.join(TU, "zadania.json"), encoding="utf-8"))["zadania"]}
serie = [json.load(open(f, encoding="utf-8")) for f in sorted(glob.glob(os.path.join(W, "*.json")))
         if os.path.basename(f) != "klucz.json"]
if not serie:
    raise SystemExit("Brak wyników w bench/llm/wyniki - najpierw ocena.py")


def podsumowanie(s):
    z = s["zadania"]
    ok = sum(k["ok"] for t in z for k in t["kontrole"])
    n = sum(len(t["kontrole"]) for t in z)
    pt, pms = sum(t["prompt_tokeny"] or 0 for t in z), sum(t["prompt_ms"] or 0 for t in z)
    wt, wms = sum(t["wyjscie_tokeny"] or 0 for t in z), sum(t["wyjscie_ms"] or 0 for t in z)
    tekst = [t for t in z if not t["narzedzia"] and t["wyjscie_ms"]]
    slowa, sms = sum(len(t["odpowiedz"].split()) for t in tekst), sum(t["wyjscie_ms"] for t in tekst)
    return {"ok": ok, "n": n, "czas": sum(t["czas_s"] for t in z), "bledy": sum(1 for t in z if t["blad"]),
            "pps": pt / pms * 1000 if pms else 0, "wps": wt / wms * 1000 if wms else 0,
            "sps": slowa / sms * 1000 if sms else 0}


def tabela_podsumowania():
    w = ["| Model | Kontrole | Wynik | Błędy zapytań | Czas łącznie | Prompt (tokeny/s) | Wyjście (tokeny/s) | Wyjście (słowa/s) |",
         "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |"]
    for s in serie:
        p = podsumowanie(s)
        w.append(f"| {s['model']} | {p['ok']}/{p['n']} | {100 * p['ok'] / p['n']:.0f}% | {p['bledy']} | {p['czas'] / 60:.1f} min | "
                 f"{p['pps']:.1f} | {p['wps']:.1f} | {p['sps']:.1f} |")
    return w


def tabela_kategorii():
    kategorie = list(dict.fromkeys(z["kategoria"] for z in zadania.values()))
    w = ["| Kategoria | " + " | ".join(s["model"] for s in serie) + " |", "| :--- |" + " :--- |" * len(serie)]
    for k in kategorie:
        komorki = []
        for s in serie:
            t = [x for x in s["zadania"] if x["kategoria"] == k]
            komorki.append(f"{sum(c['ok'] for x in t for c in x['kontrole'])}/{sum(len(x['kontrole']) for x in t)}")
        w.append(f"| {k} | " + " | ".join(komorki) + " |")
    return w


def odpowiedz(t):
    tekst = t["odpowiedz"] or ""
    if t["narzedzia"]:
        tekst += ("\n" if tekst else "") + "\n".join(
            f"[narzędzie] {c.get('function', {}).get('name')}({c.get('function', {}).get('arguments')})" for c in t["narzedzia"])
    if t["blad"]:
        tekst += f"\n[błąd] {t['blad']}"
    return tekst.strip() or "(pusta odpowiedź)"


def sekcje(nazwy, slepy):
    w = []
    kolejnosc = sorted((s for s in serie if s["model"] in nazwy), key=lambda s: nazwy[s["model"]]) if slepy else serie
    for i, (zid, z) in enumerate(zadania.items(), 1):
        w += [f"### {i}. {zid} ({z['kategoria']})", "", "<details><summary>Polecenie</summary>", "", "~~~text",
              z["prompt"], "~~~", "", "</details>", ""]
        for s in kolejnosc:
            t = next((x for x in s["zadania"] if x["id"] == zid), None)
            if t is None:
                continue
            if slepy:
                w.append(f"**{nazwy[s['model']]}**")
            else:
                ok = sum(c["ok"] for c in t["kontrole"])
                w.append(f"**{s['model']}** — kontrole {ok}/{len(t['kontrole'])}, {t['czas_s']} s")
            w += ["", "~~~text", odpowiedz(t), "~~~", ""]
            zle = [c["opis"] for c in t["kontrole"] if not c["ok"]]
            if zle and not slepy:
                w += ["Niezaliczone: " + "; ".join(zle), ""]
    return w


naglowek = ["# Porównanie modeli lokalnych — wyniki", "",
            f"Modele: {', '.join(s['model'] for s in serie)}. Zadania: [zadania.json](../zadania.json). "
            "Czas łącznie obejmuje wczytanie promptu i generowanie wszystkich zadań (bez pamięci podręcznej promptu). "
            "Zadanie z błędem zapytania liczy się jako jedna niezaliczona kontrola — wyniki modeli z błędami nie są "
            "porównywalne z pozostałymi.", ""]
raport = naglowek + ["## Podsumowanie", ""] + tabela_podsumowania() + ["", "## Według kategorii", ""] + \
    tabela_kategorii() + ["", "## Odpowiedzi", ""] + sekcje({}, False)
with open(os.path.join(W, "raport.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(raport) + "\n")

slepe = [s for s in serie if not s["model"].endswith("-gramatyka")]
litery = [chr(ord("A") + i) for i in range(len(slepe))]
random.shuffle(litery)
nazwy = {s["model"]: f"Model {l}" for s, l in zip(slepe, litery)}
ocena = ["## Ocena (1–5)", "", "| Zadanie | " + " | ".join(sorted(nazwy.values())) + " |",
         "| :--- |" + " :--- |" * len(slepe)] + [f"| {zid} |" + " |" * len(slepe) for zid in zadania]
slepy = ["# Porównanie modeli lokalnych — ocena na ślepo", "",
         "Oceń poprawność, polszczyznę i zwięzłość każdej odpowiedzi w skali 1–5 (tabela na końcu). "
         "Nazwy modeli są w klucz.json — otwórz go dopiero po ocenie. Serie z gramatyką JSON są tylko w raport.md.", ""] + \
    sekcje(nazwy, True) + ocena
with open(os.path.join(W, "raport-slepy.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(slepy) + "\n")
with open(os.path.join(W, "klucz.json"), "w", encoding="utf-8") as f:
    json.dump({v: k for k, v in nazwy.items()}, f, ensure_ascii=False, indent=1)

print("\n".join(tabela_podsumowania()) + "\n\n" + "\n".join(tabela_kategorii()))
print(f"\nRaporty: {W}/raport.md, {W}/raport-slepy.md (klucz: {W}/klucz.json)")
