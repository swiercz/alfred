---
name: voice-note
description: Porządkuje notatkę głosową domownika w listę zakupów i zadania, z uwzględnieniem poprawek wprowadzanych w trakcie mówienia. Używana przez model ciągły dla notatek głosowych z Signala i poleceń „zanotuj”.
metadata:
  model: continuous
  system: local-tasks
  output: json
  schema: schema.json
  inputs: [speaker_genitive, transcript]
  max_tokens: 500
  temperature: 0.2
  status: tested
  tested: bench/llm/skills_test.py (Bocian S Q4_K_M, 22.12) — 3 przebiegi bez błędów (45/45 kontroli), z angielskimi polami i zadaniami jako obiekty
  design: DESIGN.md F21 (lista zakupów), F24 (polecenia na Signalu)
---

# Notatka głosowa

## Kiedy

Gdy domownik nagra notatkę głosową na Signalu albo powie „zanotuj…”, po rozpoznaniu mowy.

## Wejście

- `speaker_genitive` — imię mówiącego w dopełniaczu, np. „Przemka” (z `persons.name_forms`).
- `transcript` — rozpoznany tekst notatki, z wahaniami i poprawkami.

## Prompt

```text
Uporządkuj notatkę głosową {{speaker_genitive}}. Uwzględnij poprawki, które mówiący wprowadza w trakcie (np. „nie, czekaj”, „to jednak nie”).
Zwróć wyłącznie JSON: {"shopping": [produkty, z ilością, jeśli padła], "tasks": [{"what": co zrobić, "when": termin tak, jak padł, albo null, "who": kogo dotyczy albo null}]}.

Transkrypcja: „{{transcript}}”
```

## Wynik

JSON według [schema.json](schema.json). `shopping` → `update_shopping_list` (`add`); `tasks` → przypomnienia, a termin zamienia na datę parser dat albo `relative-date`.

## Uwagi

- Pozycje prywatne (np. prezent) nie trafiają na wspólną listę, tylko do sejfu mówiącego. Rozpoznaje je kod według kategorii (DESIGN.md F21), nie model.
