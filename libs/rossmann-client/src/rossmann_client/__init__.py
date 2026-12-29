"""Standalone Python API client for Rossmann PL purchase history & receipts."""

from .client import DEFAULT_BASE_URL, RossmannClient
from .exceptions import (
    RossmannAPIError,
    RossmannAuthError,
    RossmannError,
    RossmannNetworkError,
    RossmannNotFoundError,
    RossmannRateLimitError,
)
from .models import (
    AuthSession,
    Discount,
    HistoryFilter,
    HistoryPage,
    NormalizedReceipt,
    NormalizedReceiptItem,
    OfflineOrderDetail,
    OnlineOrderDetail,
    OrderProduct,
    OrderSummary,
    OrderType,
    PaymentEntry,
    PaymentSummary,
    PickingAdjustment,
    ProductThumbnail,
    StoreAddress,
    UserProfile,
)
from .transport import HTTPResponse, HTTPTransport, UrllibTransport

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_BASE_URL",
    "RossmannClient",
    "HTTPTransport",
    "HTTPResponse",
    "UrllibTransport",
    "RossmannError",
    "RossmannNetworkError",
    "RossmannAPIError",
    "RossmannAuthError",
    "RossmannRateLimitError",
    "RossmannNotFoundError",
    "AuthSession",
    "UserProfile",
    "HistoryFilter",
    "HistoryPage",
    "OrderType",
    "OrderSummary",
    "ProductThumbnail",
    "PickingAdjustment",
    "OrderProduct",
    "Discount",
    "PaymentEntry",
    "PaymentSummary",
    "StoreAddress",
    "OfflineOrderDetail",
    "OnlineOrderDetail",
    "NormalizedReceipt",
    "NormalizedReceiptItem",
]
