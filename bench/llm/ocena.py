#!/usr/bin/env python3
"""Ocena jakości modelu lokalnego na polskich zadaniach Alfreda (bench/llm/zadania.json, dane syntetyczne).

Najpierw: sh bench/llm/serve.sh <model>. Potem: python3 bench/llm/ocena.py [--wznow] [--gramatyka]
Każdy model dostaje te same zapytania i to samo próbkowanie (temperatura 0,2, min_p 0,1, seed 42),
bez pamięci podręcznej promptu (porównywalne czasy). Kontrole automatyczne sprawdzają fakty, format
i formy wyrazów; ocenę stylu daje raport-slepy.md (raport.py).
  --wznow      pomija zadania już zapisane bez błędu w wyniki/<alias>.json (po przerwaniu serii)
  --gramatyka  zadania JSON z gramatyką serwera (response_format) zamiast samej instrukcji w poleceniu;
               wynik osobno: wyniki/<alias>-gramatyka.json
Wynik zapisywany po każdym zadaniu: bench/llm/wyniki/<alias>.json, np. wyniki/bocian-IQ3_S.json.
Zapytanie bez odpowiedzi przez LLM_TIMEOUT sekund (domyślnie 600) przerywa serię — serwer jest wtedy
zajęty albo zawieszony, a kolejne zapytania czekałyby w kolejce. Błędy HTTP zapisują się z treścią
odpowiedzi serwera.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:18080")
LIMIT = int(os.environ.get("LLM_TIMEOUT", "600"))
TU = os.path.dirname(os.path.abspath(__file__))
PROBKOWANIE = {"temperature": 0.2, "top_p": 1.0, "top_k": 0, "min_p": 0.1, "seed": 42, "cache_prompt": False}


def post(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=LIMIT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}") from None


def jest(tekst, wzor):
    if wzor.startswith("re:"):
        return re.search(wzor[3:], tekst, re.I) is not None
    return wzor.lower() in tekst.lower()


def grupa(tekst, g):
    return any(jest(tekst, w) for w in (g if isinstance(g, list) else [g]))


def napis(v):
    return json.dumps(v, ensure_ascii=False) if v is not None else ""


def wyciagnij_json(tekst):
    t = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", tekst.strip())
    poczatki = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not poczatki:
        raise ValueError("brak JSON")
    return json.loads(t[min(poczatki):max(t.rfind("}"), t.rfind("]")) + 1])


def pole(obj, klucz):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == klucz.lower():
                return v
    return None


def kontrole(zadanie, tresc, narzedzia):
    k = zadanie.get("kontrole", {})
    w = []
    if "dokladnie" in k:
        norm = re.sub(r"[^\w]", "", tresc).upper()
        w.append((f"odpowiedź: {' albo '.join(k['dokladnie'])}", norm in [x.upper() for x in k["dokladnie"]]))
    for g in k.get("zawiera", []):
        w.append((f"zawiera {g}", grupa(tresc, g)))
    for z in k.get("nie_zawiera", []):
        w.append((f"nie zawiera „{z}”", not jest(tresc, z)))
    if "max_slow" in k:
        n = len(tresc.split())
        w.append((f"najwyżej {k['max_slow']} słów (jest {n})", n <= k["max_slow"]))
    if k.get("json"):
        try:
            obj = wyciagnij_json(tresc)
        except Exception:
            obj = None
        w.append(("poprawny JSON", obj is not None))
        for p in k.get("pola", []):
            w.append((f"pole {p}", pole(obj, p) is not None))
        for p, grupy in k.get("pole_zawiera", {}).items():
            for g in grupy:
                w.append((f"{p} zawiera {g}", grupa(napis(pole(obj, p)), g)))
        for p, zle in k.get("pole_nie_zawiera", {}).items():
            for z in zle:
                w.append((f"{p} nie zawiera „{z}”", obj is not None and not jest(napis(pole(obj, p)), z)))
        for e in k.get("element", []):
            lista = pole(obj, e["lista"])
            ok = isinstance(lista, list) and any(
                jest(napis(el), e["gdzie"]) and grupa(napis(pole(el, e["pole"])), e["dowolne"]) for el in lista)
            w.append((f"{e['lista']}: element z „{e['gdzie']}” ma {e['pole']} z {e['dowolne']}", ok))
    if "narzedzie" in k:
        n = k["narzedzie"]
        wyw = [t.get("function", {}) for t in narzedzia]
        pasujace = [f for f in wyw if f.get("name") == n["nazwa"]]
        w.append((f"wywołanie {n['nazwa']}", bool(pasujace)))
        try:
            arg = json.loads(pasujace[0].get("arguments") or "{}") if pasujace else {}
        except Exception:
            arg = {}
        for a, v in n.get("argumenty_rowne", {}).items():
            w.append((f"{a} = {v}", arg.get(a) == v))
        for g in n.get("argumenty_zawieraja", []):
            w.append((f"argumenty zawierają {g}", grupa(napis(arg), g)))
    return w


def zapisz(wynik, sciezka):
    with open(sciezka + ".tmp", "w", encoding="utf-8") as f:
        json.dump(wynik, f, ensure_ascii=False, indent=1)
    os.replace(sciezka + ".tmp", sciezka)


def main():
    wznow, gramatyka = "--wznow" in sys.argv, "--gramatyka" in sys.argv
    zestaw = json.load(open(os.path.join(TU, "zadania.json"), encoding="utf-8"))
    with urllib.request.urlopen(URL + "/v1/models", timeout=30) as r:
        alias = json.load(r)["data"][0]["id"]
    if gramatyka:
        alias += "-gramatyka"
    os.makedirs(os.path.join(TU, "wyniki"), exist_ok=True)
    sciezka = os.path.join(TU, "wyniki", f"{alias}.json")
    gotowe = {}
    if wznow and os.path.exists(sciezka):
        gotowe = {z["id"]: z for z in json.load(open(sciezka, encoding="utf-8"))["zadania"] if not z.get("blad")}
    wynik = {"model": alias, "data": time.strftime("%Y-%m-%d %H:%M"), "probkowanie": PROBKOWANIE,
             "gramatyka_json": gramatyka, "zadania": []}
    print(f"== {alias}")
    for z in zestaw["zadania"]:
        if z["id"] in gotowe:
            wynik["zadania"].append(gotowe[z["id"]])
            print(f"   {z['id']:<24} zapisane wcześniej", flush=True)
            continue
        cialo = {"messages": [{"role": "system", "content": zestaw["system"]}, {"role": "user", "content": z["prompt"]}],
                 "max_tokens": z.get("max_tokens", 300), **PROBKOWANIE}
        if z.get("narzedzia"):
            cialo["tools"] = zestaw["narzedzia"]
            cialo["tool_choice"] = "auto"
        if gramatyka and z.get("kontrole", {}).get("json"):
            cialo["response_format"] = {"type": "json_object"}
        t0 = time.time()
        try:
            odp, blad = post("/v1/chat/completions", cialo), None
        except Exception as e:  # zapis błędu zamiast przerwania całej serii
            odp, blad = {}, str(e) or type(e).__name__
        czas = time.time() - t0
        wiad = (odp.get("choices") or [{}])[0].get("message", {})
        tresc = wiad.get("content") or ""
        narz = wiad.get("tool_calls") or []
        kont = kontrole(z, tresc, narz) if blad is None else [("błąd zapytania: " + blad, False)]
        tm = odp.get("timings", {})
        wynik["zadania"].append({
            "id": z["id"], "kategoria": z["kategoria"], "odpowiedz": tresc, "narzedzia": narz,
            "kontrole": [{"opis": o, "ok": ok} for o, ok in kont], "czas_s": round(czas, 1),
            "prompt_tokeny": tm.get("prompt_n"), "prompt_ms": tm.get("prompt_ms"),
            "wyjscie_tokeny": tm.get("predicted_n"), "wyjscie_ms": tm.get("predicted_ms"), "blad": blad})
        zapisz(wynik, sciezka)
        ok = sum(1 for _, x in kont if x)
        print(f"   {z['id']:<24} {ok:>2}/{len(kont):<2} {czas:6.1f} s" + (f"  BŁĄD: {blad}" if blad else ""), flush=True)
        if blad and ("timed out" in blad.lower() or czas >= LIMIT - 1):
            print(f"   Brak odpowiedzi przez {LIMIT} s - przerywam serię. Dziennik serwera: /tmp/llm-{alias}.log.\n"
                  "   Po restarcie serwera: python3 bench/llm/ocena.py --wznow", flush=True)
            return 1
    ok = sum(k["ok"] for z in wynik["zadania"] for k in z["kontrole"])
    n = sum(len(z["kontrole"]) for z in wynik["zadania"])
    czas = sum(z["czas_s"] for z in wynik["zadania"])
    print(f"   razem: {ok}/{n} kontroli ({100 * ok / n:.0f}%), {czas / 60:.1f} min -> {sciezka}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
