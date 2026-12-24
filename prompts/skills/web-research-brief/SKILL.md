---
name: web-research-brief
description: Zwięzłe porównanie lub rekomendacja z wiedzy ogólnej / wyszukiwania (np. plan wycieczki z dzieckiem, porównanie sprzętu, pomysł na prezent dla bliskich) z krótkim wnioskiem na głos i szczegółami na Signal.
metadata:
  model: gemini
  system: gemini-voice
  output: json
  schema: schema.json
  inputs: [requester, context, query]
  max_tokens: 700
  temperature: 0.3
  status: draft
  design: DESIGN.md pkt 1.7 (Gemini z wyszukiwaniem), 3.2 krok 6 (krótko na głos, szczegóły na Signal)
---

# Zestawienie i rekomendacja (głos + Signal)

## Kiedy

Gdy Przemek lub Marta prosi o porównanie, plan wyjazdu, listę propozycji albo rekomendację zakupową/prezentową (np. *„Porównaj trzy foteliki dla trzyletniego Romka”*, *„Zaplanuj weekend w górach dla Przemka, Marty i Romka”*, *„Co kupić mamie Marty na imieniny?”*).

## Wejście

- `requester` — kto pyta (np. `Przemek`, `Marta`).
- `context` — bezpieczny kontekst preferencji/planu (bez zdrowia, finansów i `PRIVATE:*`), albo `brak`.
- `query` — prośba domownika.

## Prompt

```text
Pyta: {{requester}}.
Bezpieczny kontekst rodziny:
{{context}}

Prośba: {{query}}

Przygotuj konkretną, praktyczną rekomendację po polsku w dwóch wersjach:
- spoken: 2–3 zwięzłe zdania na głos z głównym wnioskiem i informacją, że szczegóły czekają na Signalu (bez markdownu, list ani nawiasów z linkami);
- signal_details: uporządkowane, zwięzłe zestawienie 2–4 konkretnych opcji (plusy, minusy, orientacyjne wskazówki) gotowe do wysłania na Signal.

Zwróć wyłącznie JSON: {"spoken": "...", "signal_details": "..."}.
```

## Wynik

JSON według [schema.json](schema.json). `spoken` leci od razu przez TTS, a `signal_details` jest wysyłane przez `SignalConnector` do pytającego.

## Uwagi

- Przed wyjściem do Gemini zapytanie przechodzi przez `PolishPiiScrubber` (imiona i pokrewieństwo zostają, twarde identyfikatory są maskowane) i `EgressGuard`.
