# myorlen-ebok-client

Zero-dependency Python 3.10+ API client for **eBOK myORLEN** (`https://ebok.myorlen.pl`, formerly PGNiG eBOK).

Supports:
- Classic eBOK login (`/auth/login-v3` & `/auth/login`) + automatic token refresh (`/auth/login-automatic-token`),
- OrlenID (Keycloak) SSO login with optional SMS/OTP 2FA step + persistent session cookies (`/auth/oid/init-login` + `/auth/get-auth-token-v2`),
- Direct `AuthToken` authentication,
- Paginated gas invoice history (`/crm/get-invoices-v2`) with date-range backfill, billing period, usage (`m³` / `kWh`), payment state, and PDF download (`/crm/get-invoice-pdf`).
