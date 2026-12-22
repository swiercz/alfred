---
name: needs-action-today
description: Ocenia jednym słowem (TAK albo NIE), czy wiadomość wymaga reakcji domowników jeszcze dziś. Używana przez model ciągły w brokerze powiadomień i przy streszczeniach wiadomości.
metadata:
  model: continuous
  system: local-tasks
  output: text
  grammar: grammar.gbnf
  inputs: [today, source, message]
  max_tokens: 4
  temperature: 0
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 3 przypadki × 3 przebiegi bez błędów, z datą i blokiem data, także z poleceniem wstrzykniętym w wiadomość; wcześniej bench/llm (wszystkie modele, 21.12)
  design: DESIGN.md pkt 3.3.M (broker powiadomień), U20
---

# Czy trzeba zareagować dziś

## Kiedy

Dla każdej nowej wiadomości albo streszczenia, zanim broker powiadomień wybierze kanał i pilność.

## Wejście

- `today` — dzisiejsza data i dzień tygodnia, np. „środa, 13 stycznia 2027” (bez kropki na końcu — prompt ją dodaje).
- `source` — skąd wiadomość, np. „e-mail: spółdzielnia”.
- `message` — treść wiadomości albo jej streszczenie; kod usuwa z niej znaczniki `<data>` i `</data>`.

## Prompt

```text
Dziś jest {{today}}. Czy ta wiadomość wymaga reakcji domowników jeszcze dziś? Odpowiedz jednym słowem: TAK albo NIE.

<data source="{{source}}">
{{message}}
</data>
```

## Wynik

Jedno słowo `TAK` albo `NIE`, wymuszone gramatyką [grammar.gbnf](grammar.gbnf) (parametr `grammar` w `llama-server`).

## Uwagi

- Odpowiedź tylko ustawia priorytet. Poziom „pilny” zostaje dla bezpieczeństwa, które obsługuje Home Assistant (DESIGN.md pkt 3.3.M).
