# rossmann-pl-client

Niezależny, bez-zależnościowy (100% Python stdlib) klient API do pobierania historii zakupów z konta **Rossmann PL / Klub Rossmann** (`rossmann.pl`):
- zakupy **stacjonarne** (paragony offline z kodem Klubu Rossmann),
- zakupy **online** (`rossmann.pl`),
- zakupy **Rossmann GO** oraz **karty podarunkowe**,
- opcjonalne pobieranie **e-faktur PDF** dla zamówień online.

Biblioteka została zaprojektowana jako w pełni samodzielny pakiet (`src/` layout + `pyproject.toml`), gotowy do wydzielenia do osobnego repozytorium Git (np. przez `git subtree split --prefix=libs/rossmann-client`) i łatwego użycia zarówno jako narzędzie CLI, jak i moduł w innych projektach (np. Alfred, Home Assistant, skrypty budżetowe).

---

## Możliwości

- **Zero zewnętrznych zależności** — czysty Python 3.10+ (`urllib`, `dataclasses`, `decimal`, `typing`).
- **Uwierzytelnianie Auth V5 (`POST /auth/token`) oraz automatyczne odświeżanie JWT (`POST /auth/tokens/refreshment`)**:
  - logowanie przez `email + hasło` **albo** uruchomienie z już posiadanym tokenem JWT (`RossmannClient.from_token(...)`),
  - automatyczne odświeżanie tokena przed wygaśnięciem oraz jednorazowy retry po HTTP `401`,
  - zapis i odczyt pliku sesji (wyłącznie token + data wygaśnięcia, nigdy hasło, uprawnienia `0600`).
- **Pełna historia zakupów z paginacją kursorową (`startIndex` + `lastDate`)**:
  - filtrowanie po typie (`OrderType.SHOPPING_OFFLINE`, `SHOPPING_ONLINE`, `ROSSMANN_GO`, `GIFT_CARDS`, `ALL`),
  - filtrowanie po zakresie dat (`since`, `until`) i limicie wyników.
- **Szczegóły pojedynczych zakupów**:
  - stacjonarne (`GET /orders/order/offline/{transactionId}`): lista produktów z marką, nazwą, opisem, pojemnością/jednostką, ilością, ceną jednostkową i łączną, rabatami, metodami płatności, numerem drogerii, kasy i paragonu oraz adresem drogerii,
  - internetowe / Rossmann GO (`GET /orders/order/online/{orderId}`): produkty (z uwzględnieniem zmian przy kompletacji `orderPickingDetails`), dostawa, rabaty, płatności i e-faktura PDF (`GET /scanandgo/api/Orders/einvoices/{orderId}`).
- **Ujednolicony model paragonu (`NormalizedReceipt`)**:
  - spójna struktura gotowa do zapisu w bazach wydatków, księgowości domowej lub JSON/CSV.
- **Wstrzykiwalny transport HTTP (`HTTPTransport`)**:
  - domyślny `UrllibTransport` (z obsługą gzip, timeoutów i backoffem przy HTTP 429 / 5xx) można podmienić na własny (np. `httpx`, `requests`, proxy lub mock w testach).

---

## Instalacja

### Lokalnie (editable / z katalogu)

```bash
pip install -e libs/rossmann-client
```

### Po wydzieleniu do osobnego repozytorium

```bash
git subtree split --prefix=libs/rossmann-client -b rossmann-client-standalone
```

---

## Szybki start (Python)

```python
import datetime as dt
import os
from rossmann_client import OrderType, RossmannClient

with RossmannClient() as client:
    # 1. Logowanie (lub: RossmannClient.from_token(access_token="..."))
    session = client.login(
        username=os.environ["ROSSMANN_USERNAME"],
        password=os.environ["ROSSMANN_PASSWORD"],
    )
    client.save_session("~/.config/rossmann-client/session.json")

    # 2. Podgląd profilu
    user = client.get_user()
    print("Zalogowano jako:", user.email or user.user_id)

    # 3. Pobranie znormalizowanych paragonów z bieżącego roku (stacjonarne + online)
    for receipt in client.iter_receipts(
        since=dt.date(2026, 1, 1),
        order_type=OrderType.ALL,
        include_details=True,
    ):
        print(f"{receipt.purchase_date} | {receipt.merchant} | {receipt.total_amount} {receipt.currency}")
        for item in receipt.items:
            print(f"  - {item.full_name} x{item.quantity} = {item.total_price} zł")
```

### Praca z zapisaną sesją (bez przechowywania hasła)

```python
from rossmann_client import RossmannClient

with RossmannClient.from_session_file("~/.config/rossmann-client/session.json") as client:
    # Jeśli token wygasł lub wygasa wkrótce, klient odświeży go automatycznie
    page = client.get_history_page(rows_count=10, start_index=0)
    print(f"Pobrano {len(page.orders)} wpisów, oszczędności klienta: {page.customer_savings}")
    client.save_session("~/.config/rossmann-client/session.json")
```

---

## Szybki start (CLI)

Pakiet instaluje narzędzie `rossmann-client` (można też uruchomić przez `python -m rossmann_client`).

```bash
# 1. Zaloguj się interaktywnie (hasło wczytywane przez getpass, token zapisany z chmod 600)
rossmann-client login --session ~/.rossmann_session.json

# 2. Pokaż ostatnie zakupy
rossmann-client history --session ~/.rossmann_session.json --limit 20

# 3. Pokaż szczegóły konkretnego zakupu (offline lub online)
rossmann-client detail --session ~/.rossmann_session.json --kind offline --id 123456789

# 4. Wyeksportuj całą historię ze szczegółami pozycji do JSON
rossmann-client export --session ~/.rossmann_session.json --since 2026-01-01 --out rossmann_2026.json

# 5. Diagnostyka schematu (anonimizuje dane osobowe, ułatwia zgłaszanie zmian w API Rossmanna)
rossmann-client probe --session ~/.rossmann_session.json --anonymize
```

---

## Używane endpointy Rossmann PL

| Obszar | Metoda i ścieżka |
|---|---|
| Logowanie (JWT) | `POST https://www.rossmann.pl/auth/token` |
| Odświeżanie JWT | `POST https://www.rossmann.pl/auth/tokens/refreshment` |
| Profil użytkownika | `GET https://www.rossmann.pl/usr/api/user` |
| Dane CRM / Klub Rossmann | `GET https://www.rossmann.pl/usr/api/users/crm` |
| Filtry historii | `GET https://www.rossmann.pl/orders/order/grouped-history/filters` |
| Historia zakupów (paginacja) | `GET https://www.rossmann.pl/orders/order/grouped-history` |
| Szczegóły zakupu stacjonarnego | `GET https://www.rossmann.pl/orders/order/offline/{transactionId}` |
| Szczegóły zamówienia online / GO | `GET https://www.rossmann.pl/orders/order/online/{orderId}` |
| E-faktura PDF | `GET https://www.rossmann.pl/scanandgo/api/Orders/einvoices/{orderId}` |

---

## Bezpieczeństwo i zastrzeżenia

- To jest nieoficjalny klient oparty na prywatnym API aplikacji webowej `rossmann.pl` — Rossmann może zmienić strukturę endpointów lub politykę zabezpieczeń bez zapowiedzi.
- Klient **nie obchodzi** żadnych mechanizmów CAPTCHA ani WAF; jeśli API zwróci HTTP `403` z ochroną anty-botową lub `429` (limit zapytań), zgłasza czytelny wyjątek (`RossmannAuthError` / `RossmannRateLimitError`).
- Nigdy nie commituj plików sesji ani danych logowania do repozytorium.

## Testy

```bash
PYTHONPATH=libs/rossmann-client/src python3 -m unittest discover -s libs/rossmann-client/tests -v
```
