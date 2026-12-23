---
name: weekly-dreaming
description: Cotygodniowe głębokie porządkowanie pamięci (zakres 90 dni wstecz) — wyłapuje powtarzające się nawyki, sprzeczności i duplikaty w L3 oraz łączy aliasy encji w grafie wiedzy. Używana przez Gemmę-4-12B.
metadata:
  model: night
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [window, l2_history, existing_facts, existing_entities]
  max_tokens: 2000
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Gemma-4-12B Q4_K_M, 23.12) — 4 przypadki × 3 przebiegi bez błędów (93/93 kontroli, 12/12 przebiegów): scalanie aliasów encji, sprzeczności wielotygodniowe, nawyki PRIVATE:*, zdrowie + tajemnica, duplikaty faktów oraz czyste 90 dni bez zmian
  design: DESIGN.md pkt 3.3.B (głęboka przebudowa grafu), v2.95 (cotygodniowe dreaming 90 dni)
---

# Cotygodniowe głębokie porządkowanie wiedzy (90 dni)

## Kiedy

Raz w tygodniu (zadanie `kb_jobs` z `kind = 'weekly'`, `lookback_days = 90`), na Gemmie-4-12B. Łączy fakty i encje z ostatnich 90 dni, których nie widać z perspektywy jednego dnia.

## Wejście

- `window` — opis okna czasowego, np. „ostatnie 90 dni (do 2027-03-31)”.
- `l2_history` — streszczenia rozmów L2 z ostatnich 90 dni z datami i zakresami.
- `existing_facts` — obecne fakty L3 z `fact_id` i zakresem.
- `existing_entities` — znane encje grafu wiedzy (do wykrywania duplikatów i aliasów).

## Prompt

```text
Przeglądasz pamięć domu za okres: {{window}}. Połącz fakty z wielu tygodni, znajdź sprzeczności, duplikaty i aliasy tych samych osób/miejsc.

<data source="historia rozmów L2">
{{l2_history}}
</data>
<data source="obecne fakty L3">
{{existing_facts}}
</data>
<data source="znane encje grafu">
{{existing_entities}}
</data>

Zwróć wyłącznie JSON:
- new_facts: wyłącznie nowe trwałe wzorce, nawyki albo zmiany wynikające z rozmów (także nowe wersje zmienionych lub sprzecznych faktów z L3), których jeszcze nie ma w L3 (content, about, category, scope — zachowaj zakres z rozmowy, secret_cue — dosłowna prośba o tajemnicę albo null dla zwykłych faktów); jeśli nic nowego nie ma, pusta lista [];
- updates: fakty z L3, które stały się nieaktualne, sprzeczne albo są duplikatem innego faktu: [{"fact_id": ..., "change": "outdated"|"contradicted"|"duplicate", "note": krótko po polsku}]; nietkniętych i aktualnych faktów nie wpisuj;
- entity_merges: pary encji oznaczające tę samą osobę, miejsce lub organizację: [{"canonical": pełna nazwa, "alias": krótsza/inna nazwa, "kind": "person"|"place"|"event"|"object"|"organization"|"topic"}];
- relations: nowe pewne relacje między encjami: [{"subject": nazwa, "predicate": krótki opis po polsku, "object": nazwa}].
```

## Wynik

JSON według [schema.json](schema.json). Nowe fakty i proponowane scalenia encji trafiają do potwierdzenia na Signalu; zmiany w `updates` kod oznacza w bazie bez trwałego usuwania.

## Uwagi

- Uruchamiana w partiach na Gemmie-4-12B (węzeł 0) w nocy, gdy system nie jest obciążony.
