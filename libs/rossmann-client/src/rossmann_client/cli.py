"""Interactive CLI for the standalone Rossmann PL API client."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from .client import DEFAULT_BASE_URL, RossmannClient
from .exceptions import RossmannError
from .models import OrderType

DEFAULT_SESSION_PATH = "~/.config/rossmann-client/session.json"

_SENSITIVE_KEYS = {
    "email", "username", "login", "firstname", "lastname", "surname", "name",
    "phone", "phonenumber", "street", "streetnumber", "localnumber", "zipcode",
    "city", "cardnumber", "loyaltycardnumber", "paymentcardmask", "nip", "pesel",
    "token", "accesstoken", "ordertoken", "address", "shippingaddress",
    "parceladdress", "invoiceaddressdetails", "paymentaddress", "userdetails",
}


def anonymize_payload(value: Any, *, _key: str = "") -> Any:
    """Recursively mask PII fields while preserving exact JSON schema & types for diagnostics."""
    kl = _key.lower()
    if isinstance(value, Mapping):
        return {str(k): anonymize_payload(v, _key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [anonymize_payload(v, _key=_key) for v in value[:3]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    s = str(value)
    if kl in _SENSITIVE_KEYS and kl not in ("name",):
        return f"<redacted:{len(s)}>"
    if "@" in s and "." in s:
        return "<redacted:email>"
    if kl == "name" and len(s) > 40:
        return s[:40] + "…"
    return s


def _build_client(args: argparse.Namespace) -> RossmannClient:
    token = getattr(args, "token", None) or os.environ.get("ROSSMANN_ACCESS_TOKEN", "").strip()
    session_path = getattr(args, "session", None) or DEFAULT_SESSION_PATH
    base_url = getattr(args, "base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL
    if token:
        return RossmannClient.from_token(token, base_url=base_url)
    p = Path(session_path).expanduser()
    if p.exists():
        def _auto_save(sess: Any) -> None:
            try:
                client.save_session(p)
            except Exception:
                pass
        client = RossmannClient.from_session_file(p, base_url=base_url)
        client.on_session_update = _auto_save
        return client
    username = os.environ.get("ROSSMANN_USERNAME", "").strip()
    password = os.environ.get("ROSSMANN_PASSWORD", "")
    if username and password:
        client = RossmannClient(base_url=base_url)
        client.login(username, password)
        return client
    raise RossmannError(
        f"Brak sesji ({p}) i tokena (`--token` / `ROSSMANN_ACCESS_TOKEN`). "
        "Najpierw uruchom `rossmann-client login`."
    )


def _cmd_login(args: argparse.Namespace) -> int:
    username = (args.username or os.environ.get("ROSSMANN_USERNAME") or "").strip()
    if not username:
        username = input("Rossmann e-mail / login: ").strip()
    password = os.environ.get("ROSSMANN_PASSWORD") or ""
    if not password:
        password = getpass.getpass("Hasło Rossmann: ")
    with RossmannClient(base_url=args.base_url) as client:
        sess = client.login(username, password)
        saved = client.save_session(args.session)
        exp_s = sess.expires_at.isoformat() if sess.expires_at else "nieznana"
        print(f"Zalogowano pomyślnie ({sess.username or username}). Sesja zapisana w: {saved} (wygasa: {exp_s})")
    return 0


def _cmd_refresh(args: argparse.Namespace) -> int:
    with _build_client(args) as client:
        sess = client.refresh_token()
        saved = client.save_session(args.session)
        exp_s = sess.expires_at.isoformat() if sess.expires_at else "nieznana"
        print(f"Token odświeżony. Zapisano w: {saved} (wygasa: {exp_s})")
    return 0


def _cmd_me(args: argparse.Namespace) -> int:
    with _build_client(args) as client:
        user = client.get_user()
        if args.json:
            print(json.dumps(user.raw, ensure_ascii=False, indent=2))
        else:
            print(f"ID: {user.user_id}")
            print(f"E-mail: {user.email}")
            print(f"Imię i nazwisko: {user.first_name} {user.last_name}".strip())
            if user.loyalty_card_number:
                print(f"Karta Klubu Rossmann: {user.loyalty_card_number}")
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    otype = None if args.type == "all" else OrderType.from_raw(args.type)
    with _build_client(args) as client:
        orders = list(
            client.iter_history(
                order_type=otype,
                since=args.since,
                until=args.until,
                limit=args.limit,
            )
        )
        if args.json:
            print(json.dumps([o.raw for o in orders], ensure_ascii=False, indent=2))
            return 0
        if not orders:
            print("Brak zakupów dla wybranych filtrów.")
            return 0
        for o in orders:
            d_s = o.purchase_date.isoformat() if o.purchase_date else o.order_date_raw
            kind = "offline" if o.is_offline else (o.order_type.name.lower() if o.order_type else str(o.order_type_raw))
            print(f"{d_s:10s} | {kind:16s} | {str(o.price):>8s} zł | id={o.detail_id} | {o.order_type_name or o.status}")
    return 0


def _cmd_detail(args: argparse.Namespace) -> int:
    with _build_client(args) as client:
        if args.kind == "offline":
            det = client.get_offline_order(args.id)
        else:
            det = client.get_online_order(args.id)
        norm = client.normalize_order(detail=det)
        if args.json:
            print(json.dumps(norm.to_dict(include_raw=args.raw), ensure_ascii=False, indent=2))
            return 0
        print(f"{norm.purchase_date} | {norm.merchant} | Razem: {norm.total_amount} {norm.currency} (rabat: {norm.discount_total} {norm.currency})")
        for it in norm.items:
            print(f"  - {it.full_name}  ({it.quantity} {it.unit} x {it.unit_price} zł = {it.total_price} zł)")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    otype = None if args.type == "all" else OrderType.from_raw(args.type)
    with _build_client(args) as client:
        receipts = [
            r.to_dict(include_raw=args.include_raw)
            for r in client.iter_receipts(
                order_type=otype,
                since=args.since,
                until=args.until,
                limit=args.limit,
                include_details=not args.summary_only,
                skip_detail_errors=args.skip_errors,
            )
        ]
    out_text = json.dumps({"provider": "rossmann", "count": len(receipts), "receipts": receipts}, ensure_ascii=False, indent=2)
    if args.out and args.out != "-":
        p = Path(args.out).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(out_text + "\n", encoding="utf-8")
        print(f"Zapisano {len(receipts)} zakupów do {p}")
    else:
        print(out_text)
    return 0


def _cmd_einvoice(args: argparse.Namespace) -> int:
    with _build_client(args) as client:
        pdf = client.download_einvoice_pdf(args.order_id)
    out = Path(args.out or f"rossmann_faktura_{args.order_id}.pdf").expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pdf)
    print(f"Zapisano e-fakturę ({len(pdf)} B) do {out}")
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    """Safe read-only live diagnostic verifying auth, filters, history, offline & online endpoints."""
    report: dict[str, Any] = {}
    with _build_client(args) as client:
        user = client.get_user()
        report["user"] = anonymize_payload(user.raw) if args.anonymize else user.raw
        filters = client.get_history_filters()
        report["filters"] = [f.raw for f in filters]
        page = client.get_history_page(rows_count=5, start_index=0)
        report["history_page_0"] = {
            "count": len(page.orders),
            "customer_savings": float(page.customer_savings) if page.customer_savings is not None else None,
            "sample_keys": sorted(page.orders[0].raw.keys()) if page.orders else [],
            "orders": [anonymize_payload(o.raw) if args.anonymize else o.raw for o in page.orders[:2]],
        }
        sample_offline = next((o for o in page.orders if o.is_offline and o.detail_id), None)
        sample_online = next((o for o in page.orders if not o.is_offline and o.detail_id), None)
        if sample_offline:
            det_off = client.get_offline_order(sample_offline.detail_id)
            report["sample_offline_detail"] = anonymize_payload(det_off.raw) if args.anonymize else det_off.raw
        if sample_online:
            det_on = client.get_online_order(sample_online.detail_id)
            report["sample_online_detail"] = anonymize_payload(det_on.raw) if args.anonymize else det_on.raw
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rossmann-client",
        description="Klient API Rossmann PL — historia zakupów stacjonarnych i online.",
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Bazowy URL API Rossmann (domyślnie https://www.rossmann.pl)")
    parser.add_argument("--session", default=DEFAULT_SESSION_PATH, help=f"Ścieżka pliku sesji JWT (domyślnie {DEFAULT_SESSION_PATH})")
    parser.add_argument("--token", default="", help="Bezpośredni token JWT (alternatywa dla pliku sesji)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="Zaloguj się i zapisz plik sesji JWT")
    p_login.add_argument("--username", "-u", default="", help="Login / e-mail Rossmann")
    p_login.set_defaults(func=_cmd_login)

    p_ref = sub.add_parser("refresh", help="Odśwież zapisany token JWT")
    p_ref.set_defaults(func=_cmd_refresh)

    p_me = sub.add_parser("me", help="Wyświetl profil zalogowanego konta")
    p_me.add_argument("--json", action="store_true", help="Wyjście w formacie JSON")
    p_me.set_defaults(func=_cmd_me)

    p_hist = sub.add_parser("history", help="Wyświetl listę zakupów")
    p_hist.add_argument("--type", choices=("all", "offline", "online", "go", "gift_cards"), default="all")
    p_hist.add_argument("--since", default=None, help="Data początkowa YYYY-MM-DD")
    p_hist.add_argument("--until", default=None, help="Data końcowa YYYY-MM-DD")
    p_hist.add_argument("--limit", type=int, default=20, help="Maks. liczba wpisów")
    p_hist.add_argument("--json", action="store_true")
    p_hist.set_defaults(func=_cmd_history)

    p_det = sub.add_parser("detail", help="Pokaż szczegóły wybranego zakupu")
    p_det.add_argument("--kind", choices=("offline", "online"), required=True)
    p_det.add_argument("--id", required=True, help="transactionId (offline) lub orderId (online)")
    p_det.add_argument("--json", action="store_true")
    p_det.add_argument("--raw", action="store_true", help="Dołącz surowy payload z API Rossmanna")
    p_det.set_defaults(func=_cmd_detail)

    p_exp = sub.add_parser("export", help="Wyeksportuj znormalizowaną historię zakupów do JSON")
    p_exp.add_argument("--type", choices=("all", "offline", "online", "go", "gift_cards"), default="all")
    p_exp.add_argument("--since", default=None, help="Data początkowa YYYY-MM-DD")
    p_exp.add_argument("--until", default=None, help="Data końcowa YYYY-MM-DD")
    p_exp.add_argument("--limit", type=int, default=None, help="Maks. liczba zakupów")
    p_exp.add_argument("--summary-only", action="store_true", help="Nie pobieraj szczegółów pozycji")
    p_exp.add_argument("--include-raw", action="store_true", help="Dołącz surowe JSON-y API")
    p_exp.add_argument("--skip-errors", action="store_true", help="Kontynuuj przy błędzie pojedynczego szczegółu")
    p_exp.add_argument("--out", "-o", default="-", help="Ścieżka wyjściowa JSON (lub `-` dla stdout)")
    p_exp.set_defaults(func=_cmd_export)

    p_inv = sub.add_parser("einvoice", help="Pobierz e-fakturę PDF dla zamówienia online")
    p_inv.add_argument("--order-id", required=True)
    p_inv.add_argument("--out", "-o", default="")
    p_inv.set_defaults(func=_cmd_einvoice)

    p_probe = sub.add_parser("probe", help="Diagnostyka live API (bezpieczny zrzut schematu)")
    p_probe.add_argument("--anonymize", action="store_true", default=True, help="Maskuj dane osobowe (domyślnie włączone)")
    p_probe.add_argument("--no-anonymize", dest="anonymize", action="store_false")
    p_probe.set_defaults(func=_cmd_probe)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except RossmannError as exc:
        print(f"Błąd: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
