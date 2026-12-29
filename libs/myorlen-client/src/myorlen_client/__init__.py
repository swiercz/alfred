"""Zero-dependency Python API client for eBOK myORLEN (ebok.myorlen.pl)."""

from .client import (
    API_VERSION,
    DEFAULT_BASE_URL,
    MyOrlenClient,
    match_payments_to_invoices,
    stable_device_id,
)
from .exceptions import (
    MyOrlenAPIError,
    MyOrlenAuthError,
    MyOrlenError,
    MyOrlenMfaRequired,
    MyOrlenNetworkError,
)
from .models import (
    MyOrlenAgreement,
    MyOrlenInvoice,
    MyOrlenPayment,
    MyOrlenSession,
    compute_attributed_period_date,
)

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "DEFAULT_BASE_URL",
    "API_VERSION",
    "stable_device_id",
    "MyOrlenClient",
    "MyOrlenError",
    "MyOrlenNetworkError",
    "MyOrlenAPIError",
    "MyOrlenAuthError",
    "MyOrlenMfaRequired",
    "MyOrlenSession",
    "MyOrlenAgreement",
    "MyOrlenInvoice",
    "MyOrlenPayment",
    "compute_attributed_period_date",
    "match_payments_to_invoices",
]
