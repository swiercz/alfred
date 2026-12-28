---
name: wingman-hint
description: Ocenia kandydata na cichą podpowiedź na zegarek domownika (Silent Wingman) i redaguje ją w najwyżej 120 znakach. Używana przez model ciągły tylko dla kandydatów, którzy przeszli wcześniejsze etapy w kodzie.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [l2_summary, recipient_genitive, trigger, candidate]
  max_tokens: 150
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 2 przypadki × 3 przebiegi bez błędów (36/36 kontroli), tekst do ok. 80 znaków, bez ucinania (pełna forma imienia „Tomasz” zamiast „Tomek” uznana); pierwsza wersja ucięta w pół słowa przez maxLength w gramatyce
  design: DESIGN.md pkt 1.3 (Silent Wingman, U18), 3.3.M (broker powiadomień)
---

# Cicha podpowiedź na zegarek

## Kiedy

W trakcie rozmowy w domu, gdy kod znalazł kandydata: informację niedostępną na kanale publicznym, konflikt w kalendarzu, błędny fakt w sporze albo pilną wiadomość (DESIGN.md pkt 1.3). Wcześniejsze etapy (wyrażenia regularne, parser dat, kalendarz, L3) są w kodzie.

## Wejście

- `l2_summary` — streszczenie bieżącej rozmowy z L2.
- `recipient_genitive` — odbiorca w dopełniaczu, np. „Marty”. Odbiorcę wybiera kod według zakresu danych.
- `trigger` — powód po polsku, który kod wstawia zamiast nazwy wyzwalacza: „informacja niedostępna na kanale publicznym” (`bridge`), „konflikt w kalendarzu” (`conflict`), „błędny fakt w sporze” (`fact_check`) albo „pilna wiadomość” (`urgent_message`).
- `candidate` — informacja do podpowiedzenia, przefiltrowana dla kanału prywatnego odbiorcy.

## Prompt

```text
Trwa rozmowa w domu. Streszczenie: {{l2_summary}}
Kandydat na cichą podpowiedź na zegarek {{recipient_genitive}} (powód: {{trigger}}):
{{candidate}}

Oceń, czy podpowiedź jest teraz naprawdę przydatna: dotyczy tego, o czym mowa, i odbiorca może z niej skorzystać od razu. Jeśli nie, send to false.
Jeśli tak, napisz tekst na zegarek: krótki tytuł i jedno zdanie, razem najwyżej 100 znaków. Imiona, daty i godziny przepisz z kandydata.
Zwróć wyłącznie JSON: {"send": true albo false, "text": tekst albo null, "reason": powód w najwyżej 10 słowach}.
```

## Wynik

JSON według [schema.json](schema.json). Przy `send: true` tekst idzie przez broker powiadomień, z limitem 1 podpowiedzi na 3 minuty na osobę i tylko do osoby obecnej w domu. `reason` trafia do dziennika i pomaga stroić progi. Limit 120 znaków (DESIGN.md pkt 1.3) sprawdza kod, nie gramatyka: `maxLength` w schemacie ucinał tekst w pół słowa (test z 22.12). Za długi tekst kod odsyła modelowi z prośbą o skrócenie, a gdy dalej jest za długi, pomija podpowiedź.

## Uwagi

- Kanał prywatny: kandydat może pochodzić z sejfu odbiorcy, nigdy z sejfu drugiej osoby.
- Redakcję może przejąć Gemini, ale tylko na danych zsyntetyzowanych (DESIGN.md pkt 1.3).
