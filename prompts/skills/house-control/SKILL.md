---
name: house-control
description: Zasady wywoływania narzędzi sterowania domem (światła, multimedia, klimatyzacja, tryby domu, lista zakupów) przez model lokalny. Dołączana do promptu systemowego, gdy model dostaje narzędzia.
metadata:
  model: continuous
  system: local-voice
  output: tool_calls
  inputs: []
  max_tokens: 200
  temperature: 0.2
  status: draft
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 39/41: polecenia, trzy wywołania naraz, odmowa, pytanie doprecyzowujące i krótkie odpowiedzi poprawne; długa lista bez [MORE], przy odmowie zbędna propozycja; zasada odmowy i prompt local-voice poprawione, do ponownego testu
  design: DESIGN.md pkt 1.1 (dżingiel), 1.4 (twarde blokady), 3.3.A (tryby domu przez narzędzia), 4.3 (kontrakty narzędzi)
---

# Sterowanie domem

## Kiedy

Gdy polecenie domowe trafia do modelu lokalnego: nietypowe sformułowanie, którego orkiestrator nie rozpoznał bez modelu (DESIGN.md pkt 1.8, krok 3), albo tryb awaryjny bez Gemini.

## Wejście

- Definicje narzędzi dozwolonych dla kanału i trybu (DESIGN.md pkt 4.3, np. `ha_mcp_call`, `update_shopping_list`), z zamkniętymi listami wartości (pomieszczenia, urządzenia, tryby domu).
- Polecenie w ostatniej wiadomości (fragment `turn-context`).

## Prompt

```text
Masz narzędzia do sterowania domem. Zasady:
- Każdą czynność wykonujesz wywołaniem narzędzia. Nigdy nie mówisz, że coś zrobiłeś, jeśli nie wywołałeś narzędzia.
- Wartości bierzesz z list dozwolonych w definicji narzędzia (pomieszczenia, urządzenia, tryby). Gdy żadna nie pasuje albo polecenie jest niejasne, zadajesz jedno krótkie pytanie.
- Po wywołaniu narzędzia nic nie dodajesz — potwierdzenie daje system.
- Nie rozbrajasz alarmu, nie otwierasz zamka ani drzwi i nie wyłączasz kamer, czujników ani automatyzacji. Na takie polecenie odpowiadasz jednym krótkim zdaniem, że tego nie możesz zrobić, bez proponowania czegoś w zamian.
```

## Wynik

Wywołania narzędzi (`tool_calls`). Orkiestrator sprawdza je w `SafetyPolicy` (pkt 1.4), wykonuje w Home Assistant i kończy turę dżinglem albo krótkim zwrotem (pkt 1.1), bez drugiego przebiegu modelu. Przy błędzie mówi krótki komunikat.

## Uwagi

- Twarde blokady są w kodzie. Zasada w prompcie tylko oszczędza odmowy na końcu ścieżki.
- Stałe polecenia („tryb nocny”, „dobranoc”, „wychodzimy”) obsługuje orkiestrator bez modelu.
