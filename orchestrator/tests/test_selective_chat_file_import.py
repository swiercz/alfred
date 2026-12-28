"""Unit tests for Selective Chat & Date-Range File Import (Messenger .zip/.json & WhatsApp .txt/.zip)."""

from __future__ import annotations

import datetime as dt
import io
import json
import unittest
import zipfile
from pathlib import Path
from typing import Any

from orchestrator.message_bridges import (
    import_messenger_export,
    import_whatsapp_export,
    preview_messenger_export,
    preview_whatsapp_export,
)


class _MemArchiveStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.seen_ids: set[str] = set()

    def save_archived_message(self, **kw: Any) -> int | None:
        eid = str(kw.get("external_event_id") or "")
        if eid and eid in self.seen_ids:
            return None
        self.seen_ids.add(eid)
        self.rows.append(kw)
        return len(self.rows)

    def save_message_digest(self, **kw: Any) -> int:
        return 1


def _ms(iso_dt: str) -> int:
    return int(dt.datetime.fromisoformat(iso_dt).timestamp() * 1000)


def _build_multi_chat_messenger_zip() -> bytes:
    buf = io.BytesIO()
    marta_doc = {
        "participants": [{"name": "Przemek"}, {"name": "Marta"}],
        "title": "Marta",
        "thread_path": "inbox/marta_1",
        "messages": [
            {"sender_name": "Marta", "timestamp_ms": _ms("2025-01-10T10:00:00+00:00"), "content": "Stara wiadomość ze stycznia 2025"},
            {"sender_name": "Przemek", "timestamp_ms": _ms("2026-06-15T12:00:00+00:00"), "content": "Wiadomość z czerwca 2026"},
            {"sender_name": "Marta", "timestamp_ms": _ms("2026-12-20T18:00:00+00:00"), "content": "Świeża wiadomość z grudnia 2026"},
        ],
    }
    kolega_doc = {
        "participants": [{"name": "Przemek"}, {"name": "Jan Kowalski"}],
        "title": "Jan Kowalski",
        "thread_path": "inbox/jan_2",
        "messages": [
            {"sender_name": "Jan Kowalski", "timestamp_ms": _ms("2026-03-01T09:00:00+00:00"), "content": "Cześć w marcu"},
            {"sender_name": "Jan Kowalski", "timestamp_ms": _ms("2026-11-05T15:00:00+00:00"), "content": "Cześć w listopadzie"},
        ],
    }
    grupa_doc = {
        "participants": [{"name": "Przemek"}, {"name": "Marta"}, {"name": "Kasia"}],
        "title": "Przedszkole Maple Bear",
        "thread_path": "inbox/prek_3",
        "thread_type": "RegularGroup",
        "messages": [
            {"sender_name": "Kasia", "timestamp_ms": _ms("2026-09-02T08:00:00+00:00"), "content": "Start roku w przedszkolu"},
            {"sender_name": "Marta", "timestamp_ms": _ms("2026-12-10T10:00:00+00:00"), "content": "Jasełka w piątek"},
        ],
    }
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("messages/inbox/marta_1/message_1.json", json.dumps(marta_doc))
        zf.writestr("messages/inbox/jan_2/message_1.json", json.dumps(kolega_doc))
        zf.writestr("messages/inbox/prek_3/message_1.json", json.dumps(grupa_doc))
    return buf.getvalue()


def _build_multi_chat_whatsapp_zip() -> bytes:
    buf = io.BytesIO()
    chat_a = "\n".join(
        [
            "10.01.2025, 09:15 - Marta: Stary wpis WA ze stycznia 2025",
            "15.08.2026, 14:20 - Przemek: Wakacje sierpień 2026",
            "20.12.2026, 19:00 - Marta: Święta grudzień 2026",
        ]
    )
    chat_b = "\n".join(
        [
            "05.05.2026, 10:00 - Tomek: Majówka w maju 2026",
            "01.12.2026, 11:30 - Przemek: Spotkanie w grudniu 2026",
        ]
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Czat WhatsApp z Marta.txt", chat_a)
        zf.writestr("Czat WhatsApp z Tomek.txt", chat_b)
    return buf.getvalue()


class TestSelectiveChatFileImport(unittest.TestCase):
    def test_messenger_preview_and_selective_chats_with_per_chat_date_ranges(self) -> None:
        raw_zip = _build_multi_chat_messenger_zip()

        # 1. Preview inspects all 3 chats without writing anything
        prev = preview_messenger_export(
            raw_bytes=raw_zip,
            filename="fb_export.zip",
            owner_user_id="przemek",
            resident_identifiers={"przemek": {"przemek"}, "marta": {"marta"}},
        )
        self.assertEqual(prev["platform"], "messenger")
        self.assertEqual(prev["chats_total"], 3)
        self.assertEqual(prev["total_messages"], 7)
        by_key = {c["chat_key"]: c for c in prev["chats"]}
        self.assertEqual(by_key["inbox/marta_1"]["auto_scope"], "HOUSEHOLD")
        self.assertEqual(by_key["inbox/jan_2"]["auto_scope"], "PRIVATE:przemek")
        self.assertTrue(by_key["inbox/prek_3"]["is_group"])
        self.assertEqual(by_key["inbox/prek_3"]["auto_scope"], "HOUSEHOLD")

        # 2. Import ONLY Marta (custom range: 2026-01-01..2026-07-01) & Przedszkole (global range: 2026-10-01..2026-12-31)
        #    Jan Kowalski is NOT selected -> must be completely skipped!
        store = _MemArchiveStore()
        res = import_messenger_export(
            raw_bytes=raw_zip,
            filename="fb_export.zip",
            owner_user_id="przemek",
            selected_chat_keys=["inbox/marta_1", "inbox/prek_3"],
            date_from="2026-10-01",
            date_to="2026-12-31",
            chat_date_ranges={"inbox/marta_1": {"date_from": "2026-01-01", "date_to": "2026-07-01"}},
            store=store,
            resident_identifiers={"przemek": {"przemek"}, "marta": {"marta"}},
        )
        self.assertEqual(res["chats_matched"], 2)
        self.assertEqual(res["chats_skipped_by_filter"], 1)  # Jan Kowalski skipped
        self.assertEqual(res["saved_new"], 2)
        contents = {r["content"] for r in store.rows}
        self.assertEqual(contents, {"Wiadomość z czerwca 2026", "Jasełka w piątek"})

    def test_whatsapp_preview_and_selective_chats_with_date_ranges(self) -> None:
        raw_zip = _build_multi_chat_whatsapp_zip()

        # 1. Preview returns both chats inside ZIP with date spans
        prev = preview_whatsapp_export(raw_bytes=raw_zip, filename="wa_all.zip", owner_user_id="przemek")
        self.assertEqual(prev["platform"], "whatsapp")
        self.assertEqual(prev["chats_total"], 2)
        self.assertEqual(prev["total_messages"], 5)
        by_key = {c["chat_key"]: c for c in prev["chats"]}
        self.assertEqual(by_key["Czat WhatsApp z Marta.txt"]["messages_count"], 3)
        self.assertEqual(by_key["Czat WhatsApp z Tomek.txt"]["messages_count"], 2)

        # 2. Import ONLY Marta within 2026-08-01..2026-12-31 (excludes Jan 2025 AND excludes Tomek completely!)
        store = _MemArchiveStore()
        res = import_whatsapp_export(
            raw_bytes=raw_zip,
            filename="wa_all.zip",
            owner_user_id="przemek",
            selected_chat_keys=["Czat WhatsApp z Marta.txt"],
            date_from="2026-08-01",
            date_to="2026-12-31",
            store=store,
        )
        self.assertEqual(res["chats"], ["Marta"])
        self.assertEqual(res["chats_skipped_by_selection"], 1)
        self.assertEqual(res["saved_new"], 2)
        self.assertEqual(res["filtered_by_date"], 1)
        self.assertEqual({r["content"] for r in store.rows}, {"Wakacje sierpień 2026", "Święta grudzień 2026"})

    def test_ui_wiring_present_for_both_importers(self) -> None:
        repo = Path(__file__).resolve().parent.parent.parent
        html = (repo / "orchestrator" / "admin_static" / "index.html").read_text(encoding="utf-8")
        app_js = (repo / "orchestrator" / "admin_static" / "app.js").read_text(encoding="utf-8")
        for tok in (
            "fb-import-preview",
            "wa-import-preview",
            "btn-fb-preview",
            "btn-wa-preview",
            "wa-import-days",
            "wa-import-date-from",
            "wa-import-date-to",
        ):
            self.assertIn(tok, html)
            self.assertIn(tok, app_js)


if __name__ == "__main__":
    unittest.main()
