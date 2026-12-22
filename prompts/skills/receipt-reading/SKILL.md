---
name: receipt-reading
description: Odczytuje zdjęcie paragonu do JSON — sklep, data, suma, sposób płatności i pozycje z cenami. Używana nocą przez model nocny z obsługą obrazu (Qwen3.8-27B z mmproj), z najniższym priorytetem.
metadata:
  model: night
  system: local-tasks
  output: json
  schema: schema.json
  inputs: []
  max_tokens: 1500
  temperature: 0
  status: draft
  design: DESIGN.md pkt 3.3.J (paragony i faktury), 4.2 (receipts, receipt_items), DESIGN-wydatki.md
---

# Odczyt paragonu

## Kiedy

Dla zdjęć paragonów z `expense_documents` w stanie `queued`, nocą albo gdy model jest wolny. Bocian nie ma pliku `mmproj`, więc obrazy czyta model nocny.

## Wejście

- Zdjęcie paragonu (obraz w wiadomości). Innych danych model nie dostaje.

## Prompt

```text
Na zdjęciu jest paragon. Odczytaj go i zwróć wyłącznie JSON: {"merchant": nazwa sklepu, "purchased_at": "RRRR-MM-DDTGG:MM" albo null, "total": suma, "payment_method": "card", "cash" albo null, "items": [{"raw_name": nazwa jak na paragonie, "quantity": ilość, "unit_price": cena jednostkowa albo null, "discount": rabat albo 0, "amount": kwota po rabacie, "vat_rate": litera stawki VAT albo null}]}.
Kwoty zapisuj jako liczby z kropką dziesiętną. Jeśli czegoś nie da się odczytać, wpisz null i niczego nie zgaduj.
```

## Wynik

JSON według [schema.json](schema.json) → `receipts` i `receipt_items`. Kod sprawdza, czy suma pozycji zgadza się z `total`; przy różnicy dokument dostaje stan `needs_review`.

## Uwagi

- Kategorie pozycji i zakres (wspólne albo sejf) nadaje kod według słownika produktów i zasad z DESIGN-wydatki.md, nie model.
- Oryginał zdjęcia zostaje lokalnie; do chmury nie trafia.
