---
name: morning-briefing
description: Układa poranny briefing dla domownika z danych przygotowanych w nocy — terminy, sprawy przedszkola, pogoda, komunikacja, wywóz śmieci, rachunki. Używana przez model ciągły; tekst jest czytany na głos.
metadata:
  model: continuous
  system: local-tasks
  output: text
  inputs: [recipient_genitive, today, briefing_data]
  max_tokens: 300
  temperature: 0.4
  status: draft
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — po pierwszej poprawce 11/12: dobra jakość powietrza już pominięta, ale odbiorczyni nadal w trzeciej osobie („odbiera Marta”, przepisane z danych) i rada o ubraniu; teraz druga osoba także dla spraw przypisanych odbiorcy po imieniu, do ponownego testu
  design: DESIGN.md F6 (poranny briefing), pkt 1.1 (od ogółu do szczegółu), 3.3.M (broker powiadomień)
---

# Poranny briefing

## Kiedy

Rano, według harmonogramu albo na prośbę („Alfred, co dziś?”). Dane zbiera w nocy kod: kalendarze, streszczenia wiadomości, pogoda i jakość powietrza, MPK, wywóz śmieci, rachunki, sugestie zakupów.

## Wejście

- `recipient_genitive` — odbiorca w dopełniaczu, np. „Marty”.
- `today` — dzisiejsza data z dniem tygodnia, np. „wtorek, 12 stycznia 2027” (bez kropki na końcu — prompt ją dodaje).
- `briefing_data` — dane na dziś, już przefiltrowane dla kanału odbiorcy (sejf tylko na kanale prywatnym właściciela).

## Prompt

```text
Przygotuj poranny briefing dla {{recipient_genitive}} na {{today}}. Będzie czytany na głos odbiorcy, więc mówisz do niego na „ty” — także o sprawach, które dane przypisują mu po imieniu (np. „odbierasz”, a nie imię w trzeciej osobie). Najwyżej 6 krótkich zdań, od najważniejszego, bez list i formatowania.
Uwzględnij tylko to, co ma znaczenie dziś: terminy, sprawy przedszkola, komunikację, wywóz śmieci i rachunki z terminem. Pogodę podaj tylko wtedy, gdy wpływa na plan dnia (np. opady), a jakość powietrza tylko wtedy, gdy jest zła. Pomiń pozycje bez znaczenia na dziś. Nie dodawaj rad ani niczego spoza danych.

<data source="dane na dziś">
{{briefing_data}}
</data>
```

## Wynik

Tekst do odczytania na głos. Na kanale publicznym tylko dane dozwolone w bieżącym trybie, a szczegóły (np. pełna lista terminów) idą na Signal.

## Uwagi

- Briefing liczy się wcześniej, w tle; rano jest tylko odtwarzany, więc długość nie wpływa na czas reakcji.
- Pozycje bez znaczenia kod może pomijać już przy zbieraniu danych (np. dobrą jakość powietrza) — w teście z 22.12 model wspomniał o niej mimo zasady w prompcie.
- Jeśli model dalej będzie mówił o odbiorcy w trzeciej osobie, kod może zapisywać dane z jego perspektywy (np. „odbierasz Ty” zamiast „odbiera Marta”).
