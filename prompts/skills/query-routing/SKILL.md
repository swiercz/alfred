---
name: query-routing
description: Klasyfikuje wypowiedź domownika do jednej z czterech tras routera (LOCAL_HA, LOCAL_PRIVATE, GEMINI_WITH_CONTEXT, GEMINI_GENERAL). Używana nocą przez Gemmę-4-12B do douczania lokalnego klasyfikatora zapytań.
metadata:
  model: night
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [query]
  max_tokens: 100
  temperature: 0
  status: tested
  tested: bench/llm/skills_test.py (Gemma-4-12B Q4_K_M, 24.12) — 10 przypadków × 3 przebiegi bez błędów (120/120 kontroli, 30/30 przebiegów): HA, zakupy, zdrowie, finanse, sejf/tajemnica, kalendarz, MIX z publicznymi imionami/prezentami dla rodziny i wiedza ogólna
  design: DESIGN.md pkt 1.7 (router modeli), 3.3.A, v2.95–v2.96 (nocne douczanie klasyfikatora)
---

# Klasyfikacja trasy zapytania

## Kiedy

Nocą, w zadaniu `DreamingJob.train_classifier_from_queue`: etykietuje niepewne zapytania z dnia (`router_training_queue`), żeby lokalny `AdaptiveQueryClassifier` (< 0,5 ms) uczył się nowych sformułowań bez narzutu LLM w dzień.

## Wejście

- `query` — treść polecenia lub pytania domownika.

## Prompt

```text
Sklasyfikuj wypowiedź domownika do dokładnie jednej kategorii:
- LOCAL_HA: sterowanie urządzeniami domu (światło, temperatura, ekran, TV, tryby domu) albo dopisywanie/odhaczanie na liście zakupów;
- LOCAL_PRIVATE: zdrowie (leki, choroby, alergie, lekarz, badania), finanse (faktury, rachunki, wydatki, paragony, przelewy, pensja), tajemnice i sekrety (np. zapisz prywatnie, niespodzianka w tajemnicy), sejf albo prywatność;
- GEMINI_WITH_CONTEXT: pytanie wymagające kalendarza, planów rodziny, wiadomości, wywozu śmieci albo połączenia wiedzy ogólnej z rodziną (np. co spakować na nasz wyjazd, pomysł na prezent dla mamy, brata albo Romka);
- GEMINI_GENERAL: czysta wiedza ogólna bez spraw domu (nauka, historia, geografia, przepisy, tłumaczenia, przeliczenia, ciekawostki, bajki, porady zakupowe i polecenia produktów/prezentów bez wskazania tajemnicy, porównania typu X czy Y, wychowanie i zabawy dzieci, porady praktyczne).
Uwaga: imiona, nazwiska, ksywki i pokrewieństwo (np. Przemek, Marta, syn Romek, brat, babcia) są danymi publicznymi i mogą trafiać do Gemini — samo ich wystąpienie nie oznacza LOCAL_PRIVATE.

Wypowiedź: „{{query}}”
Zwróć wyłącznie JSON: {"label": jedna z 4 kategorii, "reason": krótko po polsku (najwyżej 10 słów)}.
```

## Wynik

JSON według [schema.json](schema.json). Etykieta trafia do `router_training_examples` i do `AdaptiveQueryClassifier.learn()`.

## Uwagi

- W razie wątpliwości między chmurą a danymi wrażliwymi wybierz `LOCAL_PRIVATE` (*Fail-Safe Local*).
