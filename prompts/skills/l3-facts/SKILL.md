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
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 3 przypadki × 3 przebiegi: osoby, dosłowne cytaty i sygnały tajemnicy poprawne we wszystkich; zakres niespodzianki model podaje źle (sejf osoby, przed którą jest tajemnica, w 5 z 6 przebiegów, także po doprecyzowaniu zakresu), więc o sejfie faktu z tajemnicą decyduje kod według source, a test sprawdza source. Wcześniej: bez źródła osoby pomylone w 2 z 3 przebiegów, raz cytaty po angielsku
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
- source: wypowiedź, z której pochodzi fakt, przepisana dosłownie znak po znaku bez zmian i bez tłumaczenia, z imieniem mówiącego, np. „[Imię] dosłowny fragment”;
- content: jedno zdanie po polsku, z imionami zamiast zaimków; „ja” i formy pierwszej osoby (np. „kupiłam”) to mówiący z source, a „ty” i „twój” — jego rozmówca;
- about: osoba albo rzecz, której fakt dotyczy;
- category: health, family, events, home, preferences, finance, work albo other;
- scope: kto może o tym wiedzieć — "HOUSEHOLD", gdy wszyscy domownicy; "PRIVATE:przemek" albo "PRIVATE:marta", gdy tylko ta osoba: jej prywatne sprawy, a także niespodzianka albo tajemnica, którą szykuje (nigdy sejf osoby, przed którą jest tajemnica); gdy nie masz pewności — osoba, która to powiedziała;
- secret_cue: dosłowny fragment wypowiedzi, bez tłumaczenia, w którym ktoś prosi o zachowanie czegoś w tajemnicy (np. „nic jej nie mów”), albo null.
```

## Wynik

JSON według [schema.json](schema.json). Kod sprawdza, czy `source` jest dosłownym fragmentem wypowiedzi tej osoby w transkrypcji, a `secret_cue` — fragmentem transkrypcji; fakt bez takiego źródła oznacza do sprawdzenia, a przy niedosłownym `secret_cue` (w teście z 22.12 raz przetłumaczonym na angielski) traktuje go do tego czasu jak tajemnicę — sejf mówiącego (*Fail-Safe Private*). Fakt z `secret_cue` zawsze trafia do sejfu osoby z `source`, czyli tej, która prosi o tajemnicę, niezależnie od `scope` (w teście z 22.12 model dał niespodziankę Przemka dla Marty do sejfu Marty w 5 z 6 przebiegów, także po doprecyzowaniu zakresu w prompcie). Kandydatów zapisuje w `memory_l3` z `confirmed = false` i pyta o nich na Signalu, pokazując źródło — domownik widzi, co potwierdza.

## Uwagi

- **`hidden_from` ustawia kod, nie model** (DESIGN.md pkt 3.3.A): na podstawie `secret_cue`, słownika zwrotów („nie mów”, „niespodzianka”) i klasyfikatora; przy niepewności fakt trafia do sejfu. W teście z 21.12 żaden model nie ustawił tego pola poprawnie.
- Zakres `HOUSEHOLD` tylko dla spraw wspólnych; w razie wątpliwości sejf (*Fail-Safe Private*).
- **Źródło przed treścią** (test z 22.12): bez niego Bocian w 2 z 3 przebiegów mylił, kto co powiedział albo zrobił; z nim osoby były poprawne w każdym przebiegu. Pole `source` jest w schemacie pierwsze, więc model najpierw przepisuje wypowiedź z imieniem, a potem streszcza ją w `content`. Drobiazgi, których model nie pomija, odsiewa potwierdzenie na Signalu.
