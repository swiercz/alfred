# mojtauron-client

Standalone, zero-dependency Python client for the **Mój TAURON** customer portal (`https://moj.tauron.pl` + Keycloak CAS SSO `https://logowanie.tauron.pl`).

## Capabilities
- Keycloak CAS login (`username` + `password`) with optional 2FA/OTP support and explicit fail-closed CAPTCHA detection (never bypasses anti-bot challenges).
- Persists ONLY session cookies (`MojTauronSession.to_dict()`), never plaintext passwords; silently refreshes expired `moj.tauron.pl` ASP.NET sessions via persisted Keycloak SSO cookies.
- Discovers active billing accounts from `/Home/Pages/archiwum-dokumentow` (and fallback `/Home/Pages/faktury`).
- Paginates invoices via `/api/sitecore/EbokArchiveDocuments/GetDocuments` (up to 72 months / 6 years back).
- Downloads invoice PDFs (base64 JSON or raw PDF) and extracts billing period (`period_start`–`period_end`) and `kWh` consumption when absent from JSON metadata.
- Fetches monthly/reading kWh consumption via `/api/sitecore/EnergyConsumption/ByPoint` (handling `AggregatedZone` cleanly without double-counting multi-zone tariffs).
- Attributes each invoice to its dominant consumption billing month (`attributed_period_date`), while keeping `issue_date`, `due_date`, and `paid_date` separate.
