---
name: l3-facts
description: Wyciąga z zakończonej rozmowy kandydatów na fakty długoterminowe (L3) z kategorią i zakresem widoczności. Używana przez model ciągły po rozmowie; domownik potwierdza fakty na Signalu.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [participants, transcript]
  max_tokens: 700
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — ze źródłem przed treścią i cytatami bez tłumaczenia 3/3 przebiegi bez błędów: osoby poprawne, cytaty dosłowne; przyjazd mamy i bilety model łączy w jeden fakt (pod tajemnicą — nieszkodliwe). Wcześniej bez źródła osoby pomylone w 2 z 3 przebiegów, a w jednym przebiegu cytaty przetłumaczone na angielski
  design: DESIGN.md pkt 3.3.A (prywatność), 3.3.B (L3, U16), 4.2 (memory_l3)
---

# Kandydaci faktów do L3

## Kiedy

Po zakończeniu rozmowy (L2 → L3, U16). Wynik trafia do pytania na Signalu („Zapisać: …?”), a do L3 dopiero po potwierdzeniu. Nocą resztę dnia porządkuje `knowledge-consolidation`.

## Wejście

- `participants` — uczestnicy rozmowy, np. „Przemek, Marta”.
- `transcript` — przebieg rozmowy (L1 tuż po jej końcu albo L2), linie `[Imię] wypowiedź`.

## Prompt

```text
Wyciągnij z rozmowy fakty, które będą przydatne za tydzień albo później: terminy, zdrowie, preferencje, ustalenia i trwałe sprawy domu. Pomiń drobiazgi, sprawy, które ktoś od razu załatwia, i to, co ważne tylko dziś.
Rozmawiają: {{participants}}.

{{transcript}}

Zwróć wyłącznie JSON: {"facts": [...]}. Każdy fakt dotyczy jednej sprawy i jest obiektem:
- source: wypowiedź, z której pochodzi fakt, przepisana dosłownie i bez tłumaczenia, z imieniem mówiącego, np. „[Imię] dosłowny fragment”;
- content: jedno zdanie po polsku, z imionami zamiast zaimków; „ja” i formy pierwszej osoby (np. „kupiłam”) to mówiący z source, a „ty” i „twój” — jego rozmówca;
- about: osoba albo rzecz, której fakt dotyczy;
- category: health, family, events, home, preferences, finance, work albo other;
- scope: "HOUSEHOLD" dla spraw wspólnych domu; "PRIVATE:przemek" albo "PRIVATE:marta", gdy fakt dotyczy tylko tej osoby albo nie masz pewności (wtedy osoby, która to powiedziała);
- secret_cue: dosłowny fragment wypowiedzi, bez tłumaczenia, w którym ktoś prosi o zachowanie czegoś w tajemnicy (np. „nic jej nie mów”), albo null.
```

## Wynik

JSON według [schema.json](schema.json). Kod sprawdza, czy `source` jest dosłownym fragmentem wypowiedzi tej osoby w transkrypcji, a `secret_cue` — fragmentem transkrypcji; fakt bez takiego źródła oznacza do sprawdzenia, a przy niedosłownym `secret_cue` (w teście z 22.12 raz przetłumaczonym na angielski) traktuje go do tego czasu jak tajemnicę — sejf mówiącego (*Fail-Safe Private*). Kandydatów zapisuje w `memory_l3` z `confirmed = false` i pyta o nich na Signalu, pokazując źródło — domownik widzi, co potwierdza.

## Uwagi

- **`hidden_from` ustawia kod, nie model** (DESIGN.md pkt 3.3.A): na podstawie `secret_cue`, słownika zwrotów („nie mów”, „niespodzianka”) i klasyfikatora; przy niepewności fakt trafia do sejfu. W teście z 21.12 żaden model nie ustawił tego pola poprawnie.
- Zakres `HOUSEHOLD` tylko dla spraw wspólnych; w razie wątpliwości sejf (*Fail-Safe Private*).
- **Źródło przed treścią** (test z 22.12): bez niego Bocian w 2 z 3 przebiegów mylił, kto co powiedział albo zrobił; z nim osoby były poprawne w każdym przebiegu. Pole `source` jest w schemacie pierwsze, więc model najpierw przepisuje wypowiedź z imieniem, a potem streszcza ją w `content`. Drobiazgi, których model nie pomija, odsiewa potwierdzenie na Signalu.
