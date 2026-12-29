"""Zero-dependency Python API client for eBOK myORLEN (ebok.myorlen.pl)."""

from .client import API_VERSION, DEFAULT_BASE_URL, MyOrlenClient, stable_device_id
from .exceptions import (
    MyOrlenAPIError,
    MyOrlenAuthError,
    MyOrlenError,
    MyOrlenMfaRequired,
    MyOrlenNetworkError,
)
from .models import MyOrlenAgreement, MyOrlenInvoice, MyOrlenSession

__version__ = "0.1.0"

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
]
