"""Standalone Python client for Mój TAURON (moj.tauron.pl)."""

from .client import (
    DEFAULT_LOGIN_URL,
    DEFAULT_PORTAL_URL,
    MojTauronClient,
    discover_archive_accounts,
    discover_history_accounts_and_ppes,
    parse_energy_consumption_payload,
    parse_keycloak_login_page,
)
from .exceptions import (
    MojTauronAuthError,
    MojTauronCaptchaError,
    MojTauronError,
    MojTauronMfaRequired,
    MojTauronPortalError,
)
from .models import (
    MojTauronInvoice,
    MojTauronSession,
    TauronAccount,
    TauronEnergyReading,
    TauronHistoryAccount,
    compute_attributed_period_date,
    extract_invoice_details_from_pdf_bytes,
    match_consumption_to_invoices,
    parse_tauron_date,
    parse_tauron_decimal,
    reconcile_tauron_bundles,
    split_tauron_bundle_signature,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "DEFAULT_LOGIN_URL",
    "DEFAULT_PORTAL_URL",
    "MojTauronClient",
    "MojTauronSession",
    "MojTauronInvoice",
    "TauronAccount",
    "TauronHistoryAccount",
    "TauronEnergyReading",
    "MojTauronError",
    "MojTauronAuthError",
    "MojTauronMfaRequired",
    "MojTauronCaptchaError",
    "MojTauronPortalError",
    "compute_attributed_period_date",
    "discover_archive_accounts",
    "discover_history_accounts_and_ppes",
    "extract_invoice_details_from_pdf_bytes",
    "match_consumption_to_invoices",
    "parse_energy_consumption_payload",
    "parse_keycloak_login_page",
    "parse_tauron_date",
    "parse_tauron_decimal",
    "reconcile_tauron_bundles",
    "split_tauron_bundle_signature",
]
