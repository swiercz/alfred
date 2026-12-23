---
name: by-the-way
description: Redaguje taktowną dygresję (Tactful By-the-Way) — jedno krótkie zdanie „A tak przy okazji…”, które Alfred dopowiada po odpowiedzi na wywołanie. Warunki (wspólne audytorium, temat, stosowność) sprawdza kod; model ocenia, czy kandydat naturalnie łączy się z rozmową, i pisze zdanie. Używana w tle przez model ciągły, zanim ktoś wywoła Alfreda.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [l2_summary, audience, candidate]
  max_tokens: 120
  temperature: 0.3
  status: draft
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 23.12) — 5 przypadków × 3 przebiegi: 11 z 15 bez błędów (110/114 kontroli); usunięto formę „Państwo” (objazd tramwaju 3/3), raz 28 słów w zakupach, ale przy tej samej osobie w innym temacie (buty dla Romka vs bal za 3 tygodnie) model 3/3 naciągał związek — bramką pozostaje kod i próg podobieństwa
  design: DESIGN.md pkt 1.1 (Tactful By-the-Way, U7), sekcja 3 krok 5 pkt 8
---

# Taktowna dygresja

## Kiedy

W trakcie rozmowy w domu, gdy kod znalazł kandydata na dygresję: sprawę, o której warto przypomnieć przy okazji bieżącego tematu (np. wspólny termin z kalendarza). Kod najpierw sprawdza trzy warunki z DESIGN.md pkt 1.1:

1. **wspólne audytorium** — kandydat jest jawny dla wszystkich obecnych (`known_to` obejmuje każdą osobę z `present_people`);
2. **powiązanie z tematem** — kandydat jest podobny do streszczenia bieżącej rozmowy (osadzenia);
3. **stosowność (U7)** — najwyżej jedna dygresja na 30 minut, nie w trakcie emocjonalnej wymiany zdań, nie o zdrowiu, finansach ani relacjach konkretnych osób i nie po „Alfred, dziś bez dygresji”.

Zdanie powstaje w tle, zanim ktoś wywoła Alfreda, więc nie wydłuża odpowiedzi. Orkiestrator dopowiada je po najbliższej odpowiedzi na wywołanie Przemka albo Marty, jeśli warunki nadal są spełnione.

## Wejście

- `l2_summary` — streszczenie bieżącej rozmowy z L2.
- `audience` — kto jest w domu, np. „Przemek, Marta oraz goście: Tomek i Kasia”.
- `candidate` — sprawa do przypomnienia, już sprawdzona przez kod (jawna dla wszystkich obecnych, bez tematów wrażliwych), np. wpis z kalendarza.

## Prompt

```text
Trwa rozmowa w domu. Streszczenie: {{l2_summary}}
Obecni: {{audience}}.
Kandydat na dygresję, którą Alfred może dopowiedzieć po odpowiedzi na najbliższe pytanie:
{{candidate}}

Oceń, czy kandydat bezpośrednio łączy się z bieżącym tematem rozmowy i przyda się obecnym właśnie teraz. Sama zbieżność osoby (np. ta sama osoba w innym, odległym temacie) nie wystarcza — nie naciągaj związku; jeśli brak bezpośredniego powiązania, add to false.
Jeśli tak, napisz jedno krótkie zdanie (najwyżej 20 słów), które zaczyna się od „A tak przy okazji”: nawiąż do tematu rozmowy i podaj sprawę z kandydata, z imionami, datą i godziną z kandydata. Mówisz do obecnych bezpośrednio na „wy” (bez formy „Państwo”). Bez rad, ocen i niczego spoza kandydata.
Zwróć wyłącznie JSON: {"add": true albo false, "text": zdanie albo null, "reason": powód w najwyżej 10 słowach}.
```

## Wynik

JSON według [schema.json](schema.json). Przy `add: true` orkiestrator zapamiętuje zdanie (np. na 15 minut) i dopowiada je po najbliższej odpowiedzi na wywołanie, po krótkiej pauzie, jeśli warunki nadal są spełnione. Kod sprawdza początek „A tak przy okazji” i długość (najwyżej 25 słów); zdanie, które tego nie spełnia, zastępuje szablonem („A tak przy okazji: …” z treścią kandydata) albo pomija dygresję. `reason` trafia do dziennika.

## Uwagi

- **Warunki sprawdza kod, nie model:** model nie wie, kto zna jaki fakt (`known_to`), i nie pilnuje limitu. Ocena `add` to druga linia — odrzuca kandydatów, którzy nie łączą się z rozmową naturalnie.
- Zmiana składu obecnych (np. wszedł gość albo ktoś wyszedł) unieważnia przygotowane zdanie, bo zmienia się audytorium.
- Na ścieżce z Gemini dygresję dopowiada orkiestrator tak samo; Gemini sam jej nie dodaje ([gemini-voice](../../system/gemini-voice.md)).
