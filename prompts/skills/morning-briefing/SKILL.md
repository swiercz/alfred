---
name: morning-briefing
description: Układa poranny briefing dla domownika z danych przygotowanych w nocy — terminy, sprawy przedszkola, pogoda, komunikacja, wywóz śmieci, rachunki. Używana przez model ciągły; tekst jest czytany na głos.
metadata:
  model: continuous
  system: local-tasks
  output: text
  inputs: [recipient_genitive, today, briefing_data]
  max_tokens: 300
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 23.12) — 4 przypadki × 3 przebiegi bez błędów (153/153 kontroli, 12/12 przebiegów; skrócony prompt, temp. 0,2, bez błędnego wołacza, rad i komentarzy o danych)
  design: DESIGN.md F6 (poranny briefing), pkt 1.1 (od ogółu do szczegółu), 3.3.M (broker powiadomień)
---

# Poranny briefing

## Kiedy

Rano, według harmonogramu albo na prośbę („Alfred, co dziś?”). Dane zbiera w nocy kod: kalendarze, streszczenia wiadomości, pogoda i jakość powietrza, MPK, wywóz śmieci, rachunki, sugestie zakupów.

## Wejście

- `recipient_genitive` — odbiorca w dopełniaczu, np. „Marty”.
- `today` — dzisiejsza data z dniem tygodnia, np. „wtorek, 12 stycznia 2027” (bez kropki na końcu — prompt ją dodaje).
- `briefing_data` — pozycje do powiedzenia, wybrane już przez kod: terminy na dziś, sprawy przedszkola, utrudnienia w komunikacji, wywóz śmieci, rachunki z terminem, pogoda przy opadach albo mrozie i jakość powietrza, gdy jest zła (zostaje też „brak wpisów w kalendarzu”, bo to informacja). Przefiltrowane dla kanału odbiorcy (sejf tylko na kanale prywatnym właściciela) i zapisane z jego perspektywy: jego własne sprawy jako zdania w drugiej osobie (np. „odbierasz Romka z basenu” zamiast „basen Romka, odbiera Marta”). Model nie wiąże sam imienia z odbiorcą — w teście z 22.12 trzy razy powtórzył „odbiera Marta” w briefingu dla Marty, a z danymi „odbierasz Ty” pisał niezgrabne „bo Ty go odbierasz”.

## Prompt

```text
Poranny briefing na głos dla {{recipient_genitive}} na {{today}}. Mówisz naturalną polszczyzną na „ty”, od razu od spraw na dziś (bez powitania po imieniu). Najwyżej 6 krótkich zdań, od najważniejszego, bez list i formatowania.
Ujmij każdą pozycję z danych z jej godziną, terminem i kwotą. Nie dodawaj rad, komentarzy o danych ani zdań podsumowujących.

<data source="dane na dziś">
{{briefing_data}}
</data>
```

## Wynik

Tekst do odczytania na głos. Na kanale publicznym tylko dane dozwolone w bieżącym trybie, a szczegóły (np. pełna lista terminów) idą na Signal.

## Uwagi

- Briefing liczy się wcześniej, w tle; rano jest tylko odtwarzany, więc długość nie wpływa na czas reakcji.
- **Wybór pozycji należy do kodu** (test z 22.12): z listą kategorii w prompcie model na spokojny dzień powtarzał wszystkie pozycje, także dobrą jakość powietrza, wyliczał sprawy, których w danych nie było, i komentował zasady („w powietrzu nie ma zła”). Prompt każe więc tylko powiedzieć o pozycjach z danych.
- Rady spoza danych (np. „ubierz Romka ciepło”, „przygotuj gotówkę”) model dodawał mimo zakazu, najczęściej przy pogodzie, którą prompt kazał podawać „gdy wpływa na plan dnia” (test z 22.12). Po zmianie promptu i danych — 3 z 3 przebiegów bez rad; gdyby wróciły, briefing może pisać model nocny (i tak liczy się w nocy).
