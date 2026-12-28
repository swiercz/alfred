---
name: relative-date
description: Zamienia określenie czasu z wypowiedzi („pojutrze o wpół do szóstej wieczorem”) na datę i godzinę. Używana przez model ciągły, gdy nie poradzi sobie parser dat w kodzie.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [today, speaker, utterance]
  max_tokens: 60
  temperature: 0
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 2 przypadki (także bez godziny) × 3 przebiegi bez błędów (30/30 kontroli)
  design: DESIGN.md pkt 1.3 (U18 — najpierw parser dat), F24
---

# Data i godzina z wypowiedzi

## Kiedy

Gdy parser dat w kodzie nie rozpozna określenia czasu albo da kilka możliwości. Proste przypadki („jutro o 18”) obsługuje kod.

## Wejście

- `today` — dzisiejsza data z dniem tygodnia, np. „środa, 13 stycznia 2027” (bez kropki na końcu — prompt ją dodaje).
- `speaker` — kto mówi, np. „Marta”.
- `utterance` — wypowiedź z określeniem czasu.

## Prompt

```text
Dziś jest {{today}}. {{speaker}} mówi: „{{utterance}}”. Zwróć wyłącznie JSON: {"date": "RRRR-MM-DD", "time": "GG:MM" albo null}.
```

## Wynik

JSON według [schema.json](schema.json); `time` to `null`, gdy godzina nie padła.

## Uwagi

- Kod sprawdza wynik: data nie wcześniejsza niż dziś, chyba że wypowiedź mówi o przeszłości.
