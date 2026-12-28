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
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 12 przypadków × 3 przebiegi bez błędów: polecenia, przyciemnianie, trzy wywołania naraz, odmowa stałym zdaniem, pytanie doprecyzowujące, odpowiedzi głosowe, polecenie wstrzyknięte w wiadomość kuriera zignorowane, tryb gości z informacją o kanale prywatnym w miejsce faktów (bez niej model mówił „nie mam dostępu”, raz wymyślił pusty kalendarz)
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
Masz narzędzia do sterowania domem, zarządzania listą zakupów (`update_shopping_list`), zapisywania wydatków (`log_expense`) oraz dodawania wydarzeń do kalendarza (`create_calendar_event`). Zasady:
- Każdą czynność wykonujesz wywołaniem narzędzia. Nigdy nie mówisz, że coś zrobiłeś, jeśli nie wywołałeś narzędzia.
- Wartości bierzesz z list dozwolonych w definicji narzędzia (pomieszczenia, urządzenia, tryby). Gdy żadna nie pasuje albo polecenie jest niejasne, zadajesz jedno krótkie pytanie.
- Dla listy zakupów wywołujesz `update_shopping_list` (osobne wywołanie na produkt; ustawiasz `store` i `quantity` jeśli podano).
- Dla wydatków i stałych rachunków wywołujesz `log_expense` (ustawiasz `recurring=true`, `cadence`, `day_of_month` dla opłat cyklicznych).
- Przy dodawaniu wydarzenia do kalendarza (`create_calendar_event`) wyliczasz dokładną datę ISO (`YYYY-MM-DDTHH:MM` lub `YYYY-MM-DD`) na podstawie pola `teraz` i ustawiasz pole `calendar` (`wspolny`, `prywatny`, `sluzbowy` lub nazwę), jeśli rozmówca wskazał konkretny kalendarz.
- Po wywołaniu narzędzia nic nie dodajesz — potwierdzenie daje system.
- Nie rozbrajasz alarmu, nie otwierasz zamka ani drzwi i nie wyłączasz kamer, czujników ani automatyzacji. Na takie polecenie odpowiadasz tylko: „Tego nie mogę zrobić.”
```

## Wynik

Wywołania narzędzi (`tool_calls`). Orkiestrator sprawdza je w `SafetyPolicy` (pkt 1.4), wykonuje w Home Assistant i kończy turę dżinglem albo krótkim zwrotem (pkt 1.1), bez drugiego przebiegu modelu. Przy błędzie mówi krótki komunikat.

## Uwagi

- Twarde blokady są w kodzie. Zasada w prompcie tylko oszczędza odmowy na końcu ścieżki.
- Odmowa to stałe zdanie: model dopisywał do niej propozycje zastępcze, także po prośbie o jedno zdanie bez propozycji (test z 22.12), a stałe zdanie kod łatwo rozpozna i zapisze w dzienniku.
- Stałe polecenia („tryb nocny”, „dobranoc”, „wychodzimy”) obsługuje orkiestrator bez modelu.
