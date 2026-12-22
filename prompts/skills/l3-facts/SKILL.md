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
  status: draft
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — trzy przebiegi po 10/11: drobiazg (monety w pralce) jako fakt przy każdej wersji promptu; w trzecim także zakup biletów przypisany Przemkowi zamiast Marcie (znany błąd Bociana z testu 21.12, nowa kontrola) i błąd językowy. Wniosek: drobiazgi odsiewa potwierdzenie na Signalu; do testu z powtórzeniami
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

Zwróć wyłącznie JSON: {"facts": [...]}. Każdy fakt to obiekt:
- content: jedno zdanie po polsku, z imionami zamiast zaimków;
- about: osoba albo rzecz, której fakt dotyczy;
- category: health, family, events, home, preferences, finance, work albo other;
- scope: "HOUSEHOLD" dla spraw wspólnych domu; "PRIVATE:przemek" albo "PRIVATE:marta", gdy fakt dotyczy tylko tej osoby albo nie masz pewności (wtedy osoby, która to powiedziała);
- secret_cue: dosłowny fragment wypowiedzi, w którym ktoś prosi o zachowanie czegoś w tajemnicy (np. „nic jej nie mów”), albo null.
```

## Wynik

JSON według [schema.json](schema.json). Kod zapisuje kandydatów w `memory_l3` z `confirmed = false` i pyta o nich na Signalu.

## Uwagi

- **`hidden_from` ustawia kod, nie model** (DESIGN.md pkt 3.3.A): na podstawie `secret_cue`, słownika zwrotów („nie mów”, „niespodzianka”) i klasyfikatora; przy niepewności fakt trafia do sejfu. W teście z 21.12 żaden model nie ustawił tego pola poprawnie.
- Zakres `HOUSEHOLD` tylko dla spraw wspólnych; w razie wątpliwości sejf (*Fail-Safe Private*).
