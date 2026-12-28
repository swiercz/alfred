---
name: receipt-reading
description: Odczytuje zdjęcie paragonu do JSON — sklep, data, suma, sposób płatności i pozycje z cenami. Używana przez lokalny model z obsługą obrazu (Gemma-4-12B z mmproj na węźle 0 albo model nocny).
metadata:
  model: night
  system: local-tasks
  output: json
  schema: schema.json
  inputs: []
  max_tokens: 1500
  temperature: 0
  status: tested
  tested: bench/llm/skills_test.py (Gemma-4-12B Q4_K_M + mmproj-F16, 23.12) — 3 paragony × 3 przebiegi bez błędów (93/93 kontroli, 9/9 przebiegów): sklep spożywczy z wagą i rabatem, apteka gotówką, market budowlany kartą; pełna zgodność polskich znaków, dat, sum i pozycji
  design: DESIGN.md pkt 3.3.J (paragony i faktury), 4.2 (receipts, receipt_items), DESIGN-wydatki.md
---

# Odczyt paragonu

## Kiedy

Dla zdjęć paragonów z `expense_documents` w stanie `queued`, nocą albo gdy model jest wolny. Bocian nie ma pliku `mmproj`, więc obrazy czyta model nocny.

## Wejście

- Zdjęcie paragonu (obraz w wiadomości). Innych danych model nie dostaje.

## Prompt

```text
Na zdjęciu jest paragon. Odczytaj go dokładnie i zwróć wyłącznie JSON: {"merchant": nazwa sklepu, "purchased_at": "RRRR-MM-DDTGG:MM" albo null, "total": suma, "payment_method": "card", "cash" albo null, "items": [{"raw_name": nazwa jak na paragonie, "quantity": dokładna liczba sztuk lub waga/objętość (np. 2, 12, 0.664, 1.1), "unit": jednostka miary ("szt", "kg", "g", "l", "ml", "opak", "m" albo null), "unit_price": cena jednostkowa za 1 szt./kg albo null, "discount": kwota rabatu jako liczba dodatnia albo 0, "amount": kwota końcowa pozycji po rabacie, "vat_rate": litera stawki VAT albo null}]}.
WAŻNE:
- Zawsze odczytuj liczbę sztuk i wagę z linii typu "2 * 3,69", "12 x 3,99", "0,664 kg x 4,49", "1,100 x 6,99" — dla towarów na wagę zachowuj 3 miejsca po przecinku (np. 0.664, unit="kg"), dla sztuk liczbę całkowitą (np. 12, unit="szt").
- Jeśli linia pod produktem zawiera rabat / opust (np. "RABAT -24,00"), wpisz go w pole "discount" jako wartość dodatnią (24.0) i odejmij od "amount" (kwota końcowa po rabacie).
- Kwoty i ilości zapisuj jako liczby z kropką dziesiętną. Jeśli czegoś nie da się odczytać, wpisz null i niczego nie zgaduj.
```

## Wynik

JSON według [schema.json](schema.json) → `receipts` i `receipt_items`. Kod sprawdza, czy suma pozycji zgadza się z `total`; przy różnicy dokument dostaje stan `needs_review`.

## Uwagi

- Kategorie pozycji i zakres (wspólne albo sejf) nadaje kod według słownika produktów i zasad z DESIGN-wydatki.md, nie model.
- Oryginał zdjęcia zostaje lokalnie; do chmury nie trafia.
