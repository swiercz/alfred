---
name: l2-update
description: Aktualizuje bieżący stan rozmowy (L2) po nowym fragmencie transkrypcji — temat, ustalenia, zadania, otwarte kwestie i stanowiska stron. Używana na bieżąco przez model ciągły, osobno dla każdej strefy rozmowy.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [l2_state, transcript]
  max_tokens: 600
  temperature: 0.2
  status: tested
  tested: bench/llm, zadanie l2_delta (Bocian S Q4_K_M, 21.12) — z polskimi nazwami pól; wariant z angielskimi polami i schema.json jeszcze niesprawdzony
  design: DESIGN.md pkt 3.3.B (L2), 4.2 (memory_l2)
---

# Aktualizacja stanu rozmowy (L2)

## Kiedy

Po każdym nowym fragmencie transkrypcji w strefie rozmowy (L1 → L2, na bieżąco). Gdy rozmowa może zmieniać temat, najpierw `l2-topic-change`; nowy wątek zaczyna się od pustego stanu.

## Wejście

- `l2_state` — dotychczasowy stan w JSON, jak w wyniku. Dla nowej rozmowy listy są puste, a `zone` i `participants` pochodzą z HPS-u.
- `transcript` — nowy fragment L1, linie `[Imię] wypowiedź`; może zawierać błędy rozpoznawania mowy.

## Prompt

```text
Aktualny stan rozmowy (L2):
{{l2_state}}

Nowy fragment transkrypcji (może zawierać błędy rozpoznawania mowy):
{{transcript}}

Zaktualizuj stan rozmowy. Zwróć wyłącznie JSON o polach zone, participants, topic, decisions, tasks, open_questions i positions. Każde zadanie zapisz jako obiekt {"who": ..., "what": ..., "when": ...}. Usuń z open_questions kwestie, które zostały rozstrzygnięte. Pole positions wypełnij tylko wtedy, gdy uczestnicy się nie zgadzają: [{"who": ..., "stance": ...}]; w przeciwnym razie zostaw pustą listę. Treść pól pisz po polsku.
```

## Wynik

JSON według [schema.json](schema.json), wymuszany gramatyką serwera (`response_format` typu `json_schema`). Bez gramatyki model potrafi dopisać komentarz i drugi blok JSON (test z 21.12). Zapis w `memory_l2`: `topic` → `active_topic`, `positions` → `positions`, pozostałe pola → `rolling_summary`.

## Uwagi

- L1 nigdy nie opuszcza Newtona; L2 może trafić do Gemini (DESIGN.md pkt 3.3.B).
- Stan ma mieć ok. 400 tokenów. Gdy listy rosną, kod przenosi najstarsze ustalenia do streszczenia.
