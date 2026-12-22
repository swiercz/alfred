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
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — dane z perspektywy odbiorcy działają („odbierasz Romka z basenu”), ale rady przy pogodzie we wszystkich trzech przebiegach mimo zakazu („warto zabrać ubiór na deszcz”), w dwóch składka „do zapłacenia już dziś” zamiast do jutra, raz „wypadasz szkło”; teraz pogoda bez „wpływu na plan dnia” (to zachęcało do rad), terminy przepisywane z danych i w danych z datą, do testu
  design: DESIGN.md F6 (poranny briefing), pkt 1.1 (od ogółu do szczegółu), 3.3.M (broker powiadomień)
---

# Poranny briefing

## Kiedy

Rano, według harmonogramu albo na prośbę („Alfred, co dziś?”). Dane zbiera w nocy kod: kalendarze, streszczenia wiadomości, pogoda i jakość powietrza, MPK, wywóz śmieci, rachunki, sugestie zakupów.

## Wejście

- `recipient_genitive` — odbiorca w dopełniaczu, np. „Marty”.
- `today` — dzisiejsza data z dniem tygodnia, np. „wtorek, 12 stycznia 2027” (bez kropki na końcu — prompt ją dodaje).
- `briefing_data` — dane na dziś, już przefiltrowane dla kanału odbiorcy (sejf tylko na kanale prywatnym właściciela) i zapisane z jego perspektywy: jego własne sprawy jako zdania w drugiej osobie (np. „odbierasz Romka z basenu” zamiast „basen Romka, odbiera Marta”). Model nie wiąże sam imienia z odbiorcą — w teście z 22.12 trzy razy powtórzył „odbiera Marta” w briefingu dla Marty, a z danymi „odbierasz Ty” pisał niezgrabne „bo Ty go odbierasz”.

## Prompt

```text
Przygotuj poranny briefing dla {{recipient_genitive}} na {{today}}. Będzie czytany na głos odbiorcy, więc mówisz do niego na „ty”. Najwyżej 6 krótkich zdań, od najważniejszego, bez list i formatowania.
Uwzględnij tylko to, co ma znaczenie dziś: terminy, sprawy przedszkola, komunikację, wywóz śmieci i rachunki z terminem. Pogodę podaj krótko tylko przy opadach albo mrozie, a jakość powietrza tylko wtedy, gdy jest zła. Pomiń pozycje bez znaczenia na dziś. Każde zdanie podaje tylko fakty z danych (co, o której, ile, do kiedy), bez rad i komentarzy; terminy i kwoty przepisuj z danych.

<data source="dane na dziś">
{{briefing_data}}
</data>
```

## Wynik

Tekst do odczytania na głos. Na kanale publicznym tylko dane dozwolone w bieżącym trybie, a szczegóły (np. pełna lista terminów) idą na Signal.

## Uwagi

- Briefing liczy się wcześniej, w tle; rano jest tylko odtwarzany, więc długość nie wpływa na czas reakcji.
- Pozycje bez znaczenia kod może pomijać już przy zbieraniu danych (np. dobrą jakość powietrza) — w teście z 22.12 model wspomniał o niej mimo zasady w prompcie.
- Rady spoza danych (np. „ubierz Romka ciepło”, „przygotuj gotówkę”) model dodawał we wszystkich przebiegach mimo zakazu (test z 22.12) — najczęściej przy pogodzie, którą prompt kazał podawać „gdy wpływa na plan dnia”. Jeśli Bocian dalej będzie dodawał rady albo zmieniał terminy, briefing może pisać model nocny (briefing i tak liczy się w nocy) — do decyzji.
