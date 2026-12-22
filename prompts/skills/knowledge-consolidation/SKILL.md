---
name: knowledge-consolidation
description: Nocne porządkowanie wiedzy domu z rozmów dnia — nowe fakty, nieaktualne i sprzeczne fakty w bazie, encje i relacje do grafu wiedzy. Używana przez model nocny, partiami.
metadata:
  model: night
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [date, l2_summaries, existing_facts]
  max_tokens: 2000
  temperature: 0.2
  status: draft
  design: DESIGN.md pkt 3.3.B (graf wiedzy, co noc), 4.2 (memory_l3, kg_entities, kg_relations)
---

# Nocne porządkowanie wiedzy

## Kiedy

Co noc, w ramach zadania `kb_jobs` (`nightly`), partiami wznawianymi od miejsca przerwania. Comiesięczna głęboka przebudowa używa tej samej umiejętności na starszych partiach L3.

## Wejście

- `date` — dzień, którego dotyczą rozmowy, np. „12 stycznia 2027 (wtorek)” (bez kropki na końcu — prompt ją dodaje).
- `l2_summaries` — streszczenia rozmów z dnia, o których fakty model ciągły nie zapytał po rozmowie (U16), z zakresem każdej rozmowy.
- `existing_facts` — powiązane fakty z L3 (wyszukane po encjach), każdy z `fact_id`.

## Prompt

```text
Porządkujesz wiedzę domu z dnia {{date}}. Masz streszczenia rozmów z tego dnia i powiązane fakty, które już są w bazie.

<data source="streszczenia rozmów z dnia">
{{l2_summaries}}
</data>
<data source="fakty w bazie">
{{existing_facts}}
</data>

Zwróć wyłącznie JSON:
- new_facts: nowe fakty warte zapamiętania (content, about, category, scope, secret_cue — jak przy faktach po rozmowie); pomiń te, które już są w bazie;
- updates: fakty z bazy, które się zdezaktualizowały albo są sprzeczne z nowymi: [{"fact_id": ..., "change": "outdated" albo "contradicted", "note": krótko po polsku}];
- entities: osoby, miejsca, wydarzenia, przedmioty, organizacje i tematy z nowych faktów: [{"name": ..., "kind": "person", "place", "event", "object", "organization" albo "topic", "aliases": [...]}];
- relations: tylko pewne powiązania: [{"subject": nazwa, "predicate": krótki opis po polsku, "object": nazwa}]; niepewne powiązania osób pomiń.
Zakres (scope) w razie wątpliwości: sejf osoby, której fakt dotyczy.
```

## Wynik

JSON według [schema.json](schema.json). Nowe fakty i niepewne powiązania osób trafiają do potwierdzenia na Signalu (zbiorczo); zmiany w `updates` kod oznacza w bazie, ale niczego nie usuwa bez potwierdzenia.

## Uwagi

- Relacja dostaje najwęższy zakres spośród faktów źródłowych; `hidden_from` ustawia kod (jak w `l3-facts`).
- Model nocny i model ciągły nie liczą jednocześnie na tych samych rdzeniach (DESIGN.md pkt 3.3.A).
