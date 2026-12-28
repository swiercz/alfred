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
  temperature: 0.1
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 23.12) — 6 przypadków × 3 przebiegi bez błędów (225/225 kontroli, 18/18 przebiegów; temp. 0,1, skrócony prompt)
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
Zaktualizuj stan rozmowy (L2) po polsku na podstawie poniższego stanu i nowego fragmentu transkrypcji. Zwróć wyłącznie JSON:
- zone, participants, topic — ze stanu; nowych uczestników dopisz;
- decisions — ustalenia (co, kiedy, gdzie, godziny cyframi np. 18:00, warunki); dotychczasowe zachowaj, zmienione zaktualizuj; nie myl godzin z liczbą osób;
- tasks — zadania {"who", "what", "when"} (także zadania gości); pomiń drobne czynności robione od razu (np. herbata);
- open_questions — tylko nierozstrzygnięte (rozstrzygnięte usuń);
- positions — tylko przy sporze: [{"who", "stance"}]; inaczej [].

Stan rozmowy (L2):
{{l2_state}}

Nowy fragment transkrypcji:
{{transcript}}
```

## Wynik

JSON według [schema.json](schema.json), wymuszany gramatyką serwera (`response_format` typu `json_schema`). Bez gramatyki model potrafi dopisać komentarz i drugi blok JSON (test z 21.12). Zapis w `memory_l2`: `topic` → `active_topic`, `positions` → `positions`, pozostałe pola → `rolling_summary`.

## Uwagi

- L1 nigdy nie opuszcza Newtona; L2 może trafić do Gemini (DESIGN.md pkt 3.3.B).
- Stan ma mieć ok. 400 tokenów. Gdy listy rosną, kod przenosi najstarsze ustalenia do streszczenia.
