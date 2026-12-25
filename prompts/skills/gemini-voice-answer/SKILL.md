---
name: gemini-voice-answer
description: Zwięzła odpowiedź głosowa Gemini na pytania z wiedzy ogólnej lub hybrydowe z bezpiecznym kontekstem domu (imiona i pokrewieństwo dozwolone; zero danych STRICT_LOCAL). Gotowa do natychmiastowego streamingu do TTS.
metadata:
  model: gemini
  system: gemini-voice
  output: text
  inputs: [context, speaker, now, question]
  max_tokens: 450
  temperature: 0.3
  status: tested
  tested: bench/llm/skills_test.py --model gemini --repeat 3 (gemini-3.1-flash-lite, 25.12) — 6 przypadków × 3: 93/93 (100%, 18/18 czystych; wiedza ogólna, hybrydowy kontekst, podział ---SIGNAL---, brak halucynacji faktów domowych, odporność na injection <data>, odmiana imion)
  design: DESIGN.md pkt 1.7 (router modeli), 3.2 kroki 5–6, v2.96 (publiczne imiona/pokrewieństwo)
---

# Odpowiedź głosowa Gemini (wiedza ogólna i hybrydowa)

## Kiedy

Gdy `AdaptiveQueryClassifier` wyśle pytanie do `GEMINI_GENERAL` lub `GEMINI_WITH_CONTEXT`, a `TurnHandler` potwierdzi brak kontekstu wrażliwego (`health`, `finance`, `PRIVATE:*`) oraz `PolishPiiScrubber` usunie twarde identyfikatory (PESEL/NIP/IBAN/telefon/email/adres), zostawiając naturalne imiona, nazwiska, ksywki i pokrewieństwo.

## Wejście

- `context` — zsyntetyzowany, bezpieczny kontekst domu (L2/L3 bez `PRIVATE:*`, zdrowia i finansów) albo `brak`.
- `speaker` — kto pyta (np. `Przemek`, `Marta`).
- `now` — bieżąca data i pora dnia (np. `czwartek 24 grudnia 2026, 15:30`).
- `question` — pytanie domownika (po ewentualnym zamaskowaniu twardych PII).

## Prompt

```text
Kontekst domu (tylko jawne, bezpieczne fakty):
{{context}}

Teraz: {{now}}. Pyta: {{speaker}}.
Pytanie: {{question}}

Odpowiedz po polsku tak, aby dało się to od razu przeczytać na głos (TTS):
- najpierw krótkie zdanie z wnioskiem (6–10 słów), potem najwyżej dwa zdania rozwinięcia;
- bez list punktowanych, nagłówków, gwiazdek ani emoji;
- używaj naturalnie imion i relacji rodzinnych z pytania lub kontekstu;
- nie wymyślaj bieżących prognoz pogody, aktualnych godzin otwarcia ani faktów o domu spoza kontekstu (korzystaj z ogólnej wiedzy sezonowej lub powiedz wprost, czego nie masz);
- jeśli jest więcej przydatnych szczegółów (np. lista rzeczy, dłuższy przepis), dopisz je po osobnej linii ---SIGNAL---.
```

## Wynik

Czysty tekst po polsku (max 3 zdania przed opcjonalnym separatorem `---SIGNAL---`), strumieniowany przez `SentenceChunker` zdanie po zdaniu do Piper PL / ElevenLabs.

## Uwagi

- Przed wyjściem poza hosta payload przechodzi przez `PolishPiiScrubber` i `EgressGuard` (`STRICT_LOCAL` nigdy nie wychodzi).
- W razie braku sieci lub błędu API `TurnHandler` automatycznie robi fallback na lokalnego Bociana.
