---
name: l2-topic-change
description: Rozpoznaje, czy nowy fragment rozmowy zaczyna nowy wątek, i krótko go streszcza. Używana przez model ciągły przed aktualizacją L2.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [summary, transcript]
  max_tokens: 200
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 2 przypadki × 3 przebiegi bez błędów (33/33 kontroli); wcześniej bench/llm w wariancie z odpowiedzią tekstem (6/6, 21.12)
  design: DESIGN.md pkt 3.3.B (L2)
---

# Zmiana tematu rozmowy

## Kiedy

Przed `l2-update`, gdy w strefie przybył nowy fragment, a dotychczasowy stan ma już temat.

## Wejście

- `summary` — streszczenie dotychczasowej rozmowy: temat i najważniejsze ustalenia z L2.
- `transcript` — nowy fragment L1, linie `[Imię] wypowiedź`.

## Prompt

```text
Streszczenie dotychczasowej rozmowy: {{summary}}

Nowy fragment:
{{transcript}}

Czy rozmowa zmieniła temat? Krótka wtrącona uwaga (np. o kawie albo do dziecka) nie jest zmianą tematu. Zwróć wyłącznie JSON: {"topic_changed": true albo false, "new_topic": streszczenie nowego wątku w najwyżej 30 słowach albo null}.
```

## Wynik

JSON według [schema.json](schema.json). Przy `topic_changed: true` kod zamyka bieżący wątek L2 i zaczyna nowy od `new_topic`; zamknięty wątek idzie do `l3-facts`.

## Uwagi

- Wątek zamknięty przez zmianę tematu może wrócić. Kod łączy go z poprzednim, gdy nowy temat zgadza się ze starym (porównanie streszczeń), a nie model.
