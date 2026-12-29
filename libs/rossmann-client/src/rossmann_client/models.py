"""Typed domain models and parsers for Rossmann PL API payloads."""

from __future__ import annotations

import base64
import datetime as dt
import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import IntEnum
from typing import Any, Mapping


class OrderType(IntEnum):
    """Rossmann PL grouped-history order type identifiers."""

    SHOPPING_ONLINE = 1
    ROSSMANN_GO = 5
    GIFT_CARDS = 6
    SHOPPING_OFFLINE = 7

    @classmethod
    def from_raw(cls, value: Any) -> "OrderType | None":
        if value is None or value == "":
            return None
        if isinstance(value, cls):
            return value
        try:
            return cls(int(value))
        except (TypeError, ValueError):
            name_map = {
                "online": cls.SHOPPING_ONLINE,
                "shopping_online": cls.SHOPPING_ONLINE,
                "rossmann_go": cls.ROSSMANN_GO,
                "go": cls.ROSSMANN_GO,
                "gift_cards": cls.GIFT_CARDS,
                "gift_card": cls.GIFT_CARDS,
                "offline": cls.SHOPPING_OFFLINE,
                "shopping_offline": cls.SHOPPING_OFFLINE,
                "instore": cls.SHOPPING_OFFLINE,
                "in_store": cls.SHOPPING_OFFLINE,
            }
            return name_map.get(str(value).strip().lower())


def parse_decimal(value: Any, default: Decimal = Decimal("0.00")) -> Decimal:
    """Safely parse numeric/string monetary or quantity values into Decimal."""
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    try:
        cleaned = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        return Decimal(cleaned)
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_datetime(value: Any) -> dt.datetime | None:
    """Parse ISO-8601 strings or Unix timestamps (seconds or milliseconds) into UTC-aware or naive datetimes."""
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if not s:
        return None
    if s.isdigit():
        return parse_datetime(int(s))
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        return dt.datetime.fromisoformat(iso)
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y",
    ):
        try:
            return dt.datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decode the unverified JSON payload of a JWT token (for expiry & subject inspection)."""
    parts = (token or "").split(".")
    if len(parts) < 2:
        return {}
    payload_b64 = parts[1]
    pad = "=" * ((4 - len(payload_b64) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + pad)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _str_or_empty(value: Any) -> str:
    return str(value).strip() if value is not None else ""


@dataclass
class AuthSession:
    """Bearer JWT session returned by Rossmann Auth V5 (`/auth/token` and `/auth/tokens/refreshment`)."""

    access_token: str
    expires_at: dt.datetime | None = None
    username: str = ""

    def __post_init__(self) -> None:
        self.access_token = self.access_token.strip()
        if self.access_token.lower().startswith("bearer "):
            self.access_token = self.access_token[7:].strip()
        claims = decode_jwt_payload(self.access_token)
        if self.expires_at is None and claims.get("exp") is not None:
            self.expires_at = parse_datetime(claims["exp"])
        if not self.username and claims.get("unique_name"):
            self.username = str(claims["unique_name"]).strip()

    @property
    def jwt_claims(self) -> dict[str, Any]:
        return decode_jwt_payload(self.access_token)

    def is_expired(self, *, leeway_seconds: int = 60, now: dt.datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        ref = now or dt.datetime.now(dt.timezone.utc)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=dt.timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=dt.timezone.utc)
        return ref + dt.timedelta(seconds=max(0, int(leeway_seconds))) >= exp

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "username": self.username,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AuthSession":
        token = _str_or_empty(data.get("access_token") or data.get("token"))
        exp_raw = data.get("expires_at") if data.get("expires_at") is not None else data.get("expiry")
        return cls(
            access_token=token,
            expires_at=parse_datetime(exp_raw),
            username=_str_or_empty(data.get("username") or data.get("userName")),
        )


@dataclass(frozen=True)
class UserProfile:
    """User account profile from `GET /usr/api/user`."""

    user_id: str
    email: str = ""
    nick: str = ""
    first_name: str = ""
    last_name: str = ""
    phone: str = ""
    phone_confirmed: bool = False
    loyalty_card_number: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> "UserProfile":
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
        return cls(
            user_id=_str_or_empty(data.get("id") or data.get("userId")),
            email=_str_or_empty(data.get("email") or data.get("Email") or data.get("userName")),
            nick=_str_or_empty(data.get("nick")),
            first_name=_str_or_empty(data.get("firstName") or data.get("name")),
            last_name=_str_or_empty(data.get("lastName") or data.get("surname")),
            phone=_str_or_empty(data.get("mobilePhone") or data.get("phoneNumber") or data.get("phone")),
            phone_confirmed=bool(data.get("phoneConfirmed", False)),
            loyalty_card_number=_str_or_empty(data.get("cardNumber") or data.get("loyaltyCardNumber")),
            raw=dict(data),
        )


@dataclass(frozen=True)
class HistoryFilter:
    """Order history filter entry from `GET /orders/order/grouped-history/filters`."""

    order_type: OrderType | None
    raw_value: Any
    name: str
    count: int | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "HistoryFilter":
        raw_val = data.get("orderType") if "orderType" in data else data.get("id", data.get("value"))
        return cls(
            order_type=OrderType.from_raw(raw_val),
            raw_value=raw_val,
            name=_str_or_empty(data.get("name") or data.get("label") or data.get("orderTypeName")),
            count=parse_int(data.get("count")),
            raw=dict(data),
        )


@dataclass(frozen=True)
class ProductThumbnail:
    """Lightweight product preview returned inside `grouped-history` entries."""

    evo_id: str
    caption: str = ""
    picture_url: str = ""

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "ProductThumbnail":
        return cls(
            evo_id=_str_or_empty(data.get("evoId") or data.get("id")),
            caption=_str_or_empty(data.get("caption") or data.get("name")),
            picture_url=_str_or_empty(data.get("pictureUrl") or data.get("picture")),
        )


@dataclass(frozen=True)
class OrderSummary:
    """Single entry from `GET /orders/order/grouped-history`."""

    order_id: str
    transaction_id: str
    order_date_raw: str
    order_date: dt.datetime | None
    order_type: OrderType | None
    order_type_raw: Any
    order_type_name: str
    status: str
    price: Decimal
    other_items: int = 0
    products_preview: tuple[ProductThumbnail, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_offline(self) -> bool:
        return self.order_type == OrderType.SHOPPING_OFFLINE

    @property
    def detail_id(self) -> str:
        """Identifier required to fetch full details (`transactionId` for offline, `orderId` for online/GO)."""
        if self.is_offline:
            return self.transaction_id or self.order_id
        return self.order_id or self.transaction_id

    @property
    def purchase_date(self) -> dt.date | None:
        return self.order_date.date() if self.order_date else None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "OrderSummary":
        raw_type = data.get("orderType")
        date_raw = _str_or_empty(data.get("orderDate") or data.get("dateAdd"))
        thumbs_raw = data.get("productsInfosHistory") or []
        thumbs = tuple(ProductThumbnail.from_api(x) for x in thumbs_raw if isinstance(x, Mapping))
        return cls(
            order_id=_str_or_empty(data.get("orderId")),
            transaction_id=_str_or_empty(data.get("transactionId")),
            order_date_raw=date_raw,
            order_date=parse_datetime(date_raw),
            order_type=OrderType.from_raw(raw_type),
            order_type_raw=raw_type,
            order_type_name=_str_or_empty(data.get("orderTypeName")),
            status=_str_or_empty(data.get("status")),
            price=parse_decimal(data.get("price")),
            other_items=parse_int(data.get("otherItems"), 0) or 0,
            products_preview=thumbs,
            raw=dict(data),
        )


@dataclass(frozen=True)
class HistoryPage:
    """Single paginated response from `GET /orders/order/grouped-history`."""

    orders: tuple[OrderSummary, ...]
    customer_savings: Decimal | None
    start_index: int
    rows_count: int
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def has_more(self) -> bool:
        return len(self.orders) >= self.rows_count and len(self.orders) > 0

    @property
    def next_start_index(self) -> int:
        return self.start_index + len(self.orders)

    @property
    def next_last_date(self) -> str | None:
        if not self.orders:
            return None
        return self.orders[-1].order_date_raw or None


@dataclass(frozen=True)
class PickingAdjustment:
    """Online order picking differences (out-of-stock / adjusted quantity or price)."""

    quantity: Decimal | None
    new_quantity: Decimal | None
    price: Decimal | None
    new_price: Decimal | None

    @classmethod
    def from_api(cls, data: Mapping[str, Any] | None) -> "PickingAdjustment | None":
        if not isinstance(data, Mapping):
            return None
        return cls(
            quantity=parse_decimal(data["quantity"]) if data.get("quantity") is not None else None,
            new_quantity=parse_decimal(data["newQuantity"]) if data.get("newQuantity") is not None else None,
            price=parse_decimal(data["price"]) if data.get("price") is not None else None,
            new_price=parse_decimal(data["newPrice"]) if data.get("newPrice") is not None else None,
        )


def extract_category_slug(navigate_url: str) -> str:
    """Extract Rossmann product category slug from `navigateUrl` (e.g. `.../Produkt/Szampony-w-plynie/...`)."""
    url = (navigate_url or "").strip()
    if not url:
        return ""
    lower = url.lower()
    marker = "/produkt/"
    pos = lower.find(marker)
    if pos < 0:
        return ""
    rest = url[pos + len(marker) :].strip("/")
    parts = rest.split("/")
    if len(parts) >= 2 and parts[0]:
        return parts[0].strip()
    return ""


@dataclass(frozen=True)
class OrderProduct:
    """Single line item inside `productsSummary.products` (both offline and online orders)."""

    product_id: str
    brand: str
    name: str
    caption: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    total_price: Decimal
    navigate_url: str = ""
    picture: str = ""
    is_food: bool | None = None
    category_slug: str = ""
    picking_details: PickingAdjustment | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def effective_quantity(self) -> Decimal:
        if self.picking_details and self.picking_details.new_quantity is not None:
            return self.picking_details.new_quantity
        return self.quantity

    @property
    def effective_total_price(self) -> Decimal:
        if self.picking_details and self.picking_details.new_price is not None:
            return self.picking_details.new_price
        return self.total_price

    @property
    def full_name(self) -> str:
        parts: list[str] = []
        if self.brand:
            parts.append(self.brand)
        if self.name and (not self.brand or self.name.lower() != self.brand.lower()):
            parts.append(self.name)
        if self.caption and self.caption.lower() not in " ".join(parts).lower():
            parts.append(self.caption)
        if self.unit and self.unit.lower() not in " ".join(parts).lower():
            parts.append(self.unit)
        return " ".join(parts).strip() or f"Produkt #{self.product_id}"

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "OrderProduct":
        qty = parse_decimal(data.get("quantity"), Decimal("1"))
        unit_price = parse_decimal(data.get("unitPrice"))
        total_price_raw = data.get("totalPrice")
        total_price = parse_decimal(total_price_raw) if total_price_raw is not None else (unit_price * qty)
        pic = data.get("picture")
        pic_url = _str_or_empty(pic.get("url") if isinstance(pic, Mapping) else pic)
        nav_url = _str_or_empty(data.get("navigateUrl"))
        is_food_raw = data.get("isFood")
        return cls(
            product_id=_str_or_empty(data.get("id") or data.get("rossmannId") or data.get("evoId")),
            brand=_str_or_empty(data.get("brand")),
            name=_str_or_empty(data.get("name")),
            caption=_str_or_empty(data.get("caption")),
            unit=_str_or_empty(data.get("unit")),
            quantity=qty,
            unit_price=unit_price,
            total_price=total_price,
            navigate_url=nav_url,
            picture=pic_url,
            is_food=bool(is_food_raw) if is_food_raw is not None else None,
            category_slug=extract_category_slug(nav_url),
            picking_details=PickingAdjustment.from_api(data.get("orderPickingDetails")),
            raw=dict(data),
        )


@dataclass(frozen=True)
class Discount:
    """Discount entry in `paymentSummary.discounts`."""

    name: str
    value: Decimal

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "Discount":
        return cls(
            name=_str_or_empty(data.get("name") or "Rabat"),
            value=parse_decimal(data.get("value")),
        )


@dataclass(frozen=True)
class PaymentEntry:
    """Single payment record inside `paymentSummary.payments`."""

    name: str
    value: Decimal
    is_success: bool = True
    payment_type_id: int | None = None
    card_mask: str = ""

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "PaymentEntry":
        return cls(
            name=_str_or_empty(data.get("name")),
            value=parse_decimal(data.get("value")),
            is_success=bool(data.get("isSuccessPayment", True)),
            payment_type_id=parse_int(data.get("paymentTypeId")),
            card_mask=_str_or_empty(data.get("paymentCardMask")),
        )


@dataclass(frozen=True)
class PaymentSummary:
    """Totals, discounts, and payment methods for an order or offline transaction."""

    products_cost: Decimal = Decimal("0.00")
    delivery_cost: Decimal = Decimal("0.00")
    payment_cost: Decimal = Decimal("0.00")
    sum_of_discount: Decimal = Decimal("0.00")
    total_price: Decimal = Decimal("0.00")
    to_pay: Decimal = Decimal("0.00")
    discounts: tuple[Discount, ...] = ()
    payments: tuple[PaymentEntry, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any] | None) -> "PaymentSummary":
        if not isinstance(data, Mapping):
            return cls()
        discounts = tuple(Discount.from_api(d) for d in (data.get("discounts") or []) if isinstance(d, Mapping))
        payments = tuple(PaymentEntry.from_api(p) for p in (data.get("payments") or []) if isinstance(p, Mapping))
        return cls(
            products_cost=parse_decimal(data.get("productsCost")),
            delivery_cost=parse_decimal(data.get("deliveryCost")),
            payment_cost=parse_decimal(data.get("paymentCost")),
            sum_of_discount=parse_decimal(data.get("sumOfDiscount")),
            total_price=parse_decimal(data.get("totalPrice")),
            to_pay=parse_decimal(data.get("toPay")),
            discounts=discounts,
            payments=payments,
            raw=dict(data),
        )


@dataclass(frozen=True)
class StoreAddress:
    """Physical Rossmann drugstore address."""

    name: str = ""
    street: str = ""
    street_number: str = ""
    local_number: str = ""
    zip_code: str = ""
    city: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def formatted(self) -> str:
        line1 = self.street
        if self.street_number:
            line1 = f"{line1} {self.street_number}".strip()
        if self.local_number:
            line1 = f"{line1} lok. {self.local_number}".strip()
        line2 = f"{self.zip_code} {self.city}".strip()
        parts = [p for p in (line1, line2) if p]
        return ", ".join(parts)

    @classmethod
    def from_api(cls, data: Mapping[str, Any] | None) -> "StoreAddress | None":
        if not isinstance(data, Mapping):
            return None
        addr = cls(
            name=_str_or_empty(data.get("name")),
            street=_str_or_empty(data.get("street")),
            street_number=_str_or_empty(data.get("streetNumber")),
            local_number=_str_or_empty(data.get("localNumber")),
            zip_code=_str_or_empty(data.get("zipCode")),
            city=_str_or_empty(data.get("city")),
            raw=dict(data),
        )
        if not any((addr.name, addr.street, addr.city, addr.zip_code)):
            return None
        return addr


@dataclass(frozen=True)
class OfflineOrderDetail:
    """Full in-store receipt detail from `GET /orders/order/offline/{transactionId}`."""

    transaction_id: str
    date_add_raw: str
    date_add: dt.datetime | None
    cash_register_number: str = ""
    cash_register_machine_number: str = ""
    ticket_number: str = ""
    shop_number: str = ""
    store_address: StoreAddress | None = None
    products: tuple[OrderProduct, ...] = ()
    products_amount: int = 0
    payment_summary: PaymentSummary = field(default_factory=PaymentSummary)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> "OfflineOrderDetail":
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) and "transactionId" not in payload else payload
        ps = data.get("productsSummary") if isinstance(data.get("productsSummary"), Mapping) else {}
        prods = tuple(OrderProduct.from_api(p) for p in (ps.get("products") or []) if isinstance(p, Mapping))
        date_raw = _str_or_empty(data.get("dateAdd") or data.get("orderDate"))
        return cls(
            transaction_id=_str_or_empty(data.get("transactionId")),
            date_add_raw=date_raw,
            date_add=parse_datetime(date_raw),
            cash_register_number=_str_or_empty(data.get("cashRegisterNumber")),
            cash_register_machine_number=_str_or_empty(data.get("cashRegisterMachineNumber")),
            ticket_number=_str_or_empty(data.get("ticketNumber")),
            shop_number=_str_or_empty(data.get("shopNumber")),
            store_address=StoreAddress.from_api(data.get("storeAddress")),
            products=prods,
            products_amount=parse_int(ps.get("productsAmount"), len(prods)) or len(prods),
            payment_summary=PaymentSummary.from_api(data.get("paymentSummary")),
            raw=dict(data),
        )


@dataclass(frozen=True)
class OnlineOrderDetail:
    """Full online or Rossmann GO order detail from `GET /orders/order/online/{orderId}`."""

    order_id: str
    order_type: OrderType | None
    order_token: str = ""
    date_add_raw: str = ""
    date_add: dt.datetime | None = None
    status: str = ""
    is_paid: bool = False
    can_get_invoice: bool = False
    online_payment_amount: Decimal = Decimal("0.00")
    gift_card_amount: Decimal = Decimal("0.00")
    delivery_type: str = ""
    store_address: StoreAddress | None = None
    products: tuple[OrderProduct, ...] = ()
    products_amount: int = 0
    payment_summary: PaymentSummary = field(default_factory=PaymentSummary)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, payload: Mapping[str, Any]) -> "OnlineOrderDetail":
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) and "orderDetails" not in payload else payload
        od = data.get("orderDetails") if isinstance(data.get("orderDetails"), Mapping) else {}
        ps = data.get("productsSummary") if isinstance(data.get("productsSummary"), Mapping) else {}
        da = data.get("deliveryAddress") if isinstance(data.get("deliveryAddress"), Mapping) else {}
        prods = tuple(OrderProduct.from_api(p) for p in (ps.get("products") or []) if isinstance(p, Mapping))
        date_raw = _str_or_empty(od.get("dateAdd") or data.get("dateAdd") or od.get("orderDate"))
        return cls(
            order_id=_str_or_empty(od.get("orderId") or data.get("orderId")),
            order_type=OrderType.from_raw(od.get("orderType") if "orderType" in od else data.get("orderType")),
            order_token=_str_or_empty(od.get("orderToken")),
            date_add_raw=date_raw,
            date_add=parse_datetime(date_raw),
            status=_str_or_empty(od.get("status") or data.get("status")),
            is_paid=bool(od.get("isPaidOrder", False)),
            can_get_invoice=bool(od.get("canUserGetInvoice", False)),
            online_payment_amount=parse_decimal(od.get("onlinePaymentAmount")),
            gift_card_amount=parse_decimal(od.get("giftCardAmount")),
            delivery_type=_str_or_empty(da.get("deliveryType")),
            store_address=StoreAddress.from_api(da.get("storeAddress")),
            products=prods,
            products_amount=parse_int(ps.get("productsAmount"), len(prods)) or len(prods),
            payment_summary=PaymentSummary.from_api(data.get("paymentSummary")),
            raw=dict(data),
        )


@dataclass(frozen=True)
class NormalizedReceiptItem:
    """Normalized line item suitable for accounting/budgeting imports and JSON/CSV export."""

    product_id: str
    brand: str
    name: str
    caption: str
    full_name: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    total_price: Decimal
    url: str = ""
    picture_url: str = ""
    is_food: bool | None = None
    category_slug: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "product_id": self.product_id,
            "brand": self.brand,
            "name": self.name,
            "caption": self.caption,
            "full_name": self.full_name,
            "quantity": float(self.quantity),
            "unit": self.unit,
            "unit_price": float(self.unit_price),
            "total_price": float(self.total_price),
            "url": self.url,
            "picture_url": self.picture_url,
            "is_food": self.is_food,
            "category_slug": self.category_slug,
        }


@dataclass(frozen=True)
class NormalizedReceipt:
    """Unified, provider-normalized purchase record (in-store receipt or online order)."""

    provider: str
    kind: str  # 'offline' | 'online' | 'rossmann_go' | 'gift_card'
    external_id: str
    external_key: str
    merchant: str
    purchase_date: dt.date | None
    purchase_datetime: str
    total_amount: Decimal
    currency: str = "PLN"
    products_cost: Decimal = Decimal("0.00")
    delivery_cost: Decimal = Decimal("0.00")
    discount_total: Decimal = Decimal("0.00")
    status: str = ""
    shop_number: str = ""
    ticket_number: str = ""
    cash_register_number: str = ""
    can_download_invoice: bool = False
    items: tuple[NormalizedReceiptItem, ...] = ()
    discounts: tuple[Discount, ...] = ()
    payments: tuple[PaymentEntry, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self, *, include_raw: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "provider": self.provider,
            "kind": self.kind,
            "external_id": self.external_id,
            "external_key": self.external_key,
            "merchant": self.merchant,
            "purchase_date": self.purchase_date.isoformat() if self.purchase_date else None,
            "purchase_datetime": self.purchase_datetime,
            "total_amount": float(self.total_amount),
            "currency": self.currency,
            "products_cost": float(self.products_cost),
            "delivery_cost": float(self.delivery_cost),
            "discount_total": float(self.discount_total),
            "status": self.status,
            "shop_number": self.shop_number,
            "ticket_number": self.ticket_number,
            "cash_register_number": self.cash_register_number,
            "can_download_invoice": self.can_download_invoice,
            "items": [it.to_dict() for it in self.items],
            "discounts": [{"name": d.name, "value": float(d.value)} for d in self.discounts],
            "payments": [
                {
                    "name": p.name,
                    "value": float(p.value),
                    "is_success": p.is_success,
                    "card_mask": p.card_mask,
                }
                for p in self.payments
            ],
        }
        if include_raw:
            out["raw"] = self.raw
        return out
