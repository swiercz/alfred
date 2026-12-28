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
  status: tested
  tested: bench/llm/skills_test.py (Gemma-4-12B Q4_K_M, 23.12) — 5 przypadków × 3 przebiegi bez błędów (132/132 kontroli, 15/15 przebiegów): nowe fakty, sprzeczności i nieaktualności, zachowanie PRIVATE:*, secret_cue=null dla zwykłych faktów i pusty wynik gdy brak nowości; NemoChonk-95B-A7B ignoruje --reasoning off i przekracza max_tokens 2000 na myśleniu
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
Porządkujesz wiedzę domu. Masz streszczenia rozmów i powiązane fakty, które już są w bazie.

Zwróć wyłącznie JSON:
- new_facts: nowe trwałe fakty warte zapamiętania za tydzień albo później (także nowe wersje zmienionych faktów): content, about, category, scope (zachowaj zakres z rozmowy; w razie wątpliwości sejf osoby), secret_cue (dosłowna prośba o tajemnicę albo null — dla zwykłych faktów zawsze null), source_l2_refs (lista numerów N z tagów [L2#N] rozmów źródłowych albo []), fact_date (opcjonalna data faktu/zdarzenia YYYY-MM-DD: jeśli treść odnosi się do innego czasu niż data rozmowy — np. „w zeszłe święta” przy rozmowie z 2026-02 -> „2025-12-24”, albo termin „06.01.2027” -> „2027-01-06” — oblicz ją względem daty rozmowy źródłowej [L2#N]; w przeciwnym razie data rozmowy źródłowej albo null). Pomiń fakty już będące w bazie i drobiazgi ważne tylko dziś (np. obiad);
- updates: fakty z bazy, które się zdezaktualizowały albo są sprzeczne z nowymi: [{"fact_id": ..., "change": "outdated" albo "contradicted", "note": krótko po polsku}];
- entities: osoby, miejsca, wydarzenia, przedmioty, organizacje i tematy z nowych faktów (także domownicy, których dotyczy fakt): [{"name": ..., "kind": "person", "place", "event", "object", "organization" albo "topic", "aliases": [...]}];
- relations: tylko pewne powiązania: [{"subject": nazwa, "predicate": krótki opis po polsku, "object": nazwa}]; niepewne powiązania osób pomiń.

Data konsolidacji: {{date}}.
<data source="fakty w bazie">
{{existing_facts}}
</data>
<data source="streszczenia rozmów z dnia">
{{l2_summaries}}
</data>
```

## Wynik

JSON według [schema.json](schema.json). Nowe fakty i niepewne powiązania osób trafiają do potwierdzenia na Signalu (zbiorczo); zmiany w `updates` kod oznacza w bazie, ale niczego nie usuwa bez potwierdzenia.

## Uwagi

- Relacja dostaje najwęższy zakres spośród faktów źródłowych; `hidden_from` ustawia kod (jak w `l3-facts`).
- Model nocny i model ciągły nie liczą jednocześnie na tych samych rdzeniach (DESIGN.md pkt 3.3.A).
