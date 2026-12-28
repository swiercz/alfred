"""Unit tests for Option A (Offline Facebook/Messenger JSON/ZIP Importer) and Option B (mautrix-meta E2EE PIN backfill)."""

from __future__ import annotations

import datetime as dt
import io
import json
import pathlib
import unittest
import zipfile
from typing import Any

from orchestrator.admin_server import BridgePairingController
from orchestrator.message_bridges import (
    fix_meta_mojibake,
    import_messenger_export,
    import_whatsapp_export,
    preview_messenger_export,
    preview_whatsapp_export,
    resolve_explicit_chat_target,
)
from orchestrator.persons import PersonProfile, PersonRegistry


class _FakeArchiveStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._seen_eids: set[tuple[str, str]] = set()
        self._next_id = 1

    def save_archived_message(self, **kw: Any) -> int | None:
        key = (str(kw.get("platform") or ""), str(kw.get("external_event_id") or ""))
        if key in self._seen_eids:
            return None
        self._seen_eids.add(key)
        mid = self._next_id
        self._next_id += 1
        self.rows.append({"msg_id": mid, **kw})
        return mid


def _meta_mojibake(s: str) -> str:
    """Encode a UTF-8 string into Meta's infamous Latin-1 JSON mojibake format."""
    return s.encode("utf-8").decode("latin-1")


class MessengerArchiveImporterTests(unittest.TestCase):
    def _build_registry(self) -> PersonRegistry:
        reg = PersonRegistry()
        for prof in (
            PersonProfile(
                person_id="przemek",
                display_name="Przemysław Świercz",
                relation="mąż",
                grammatical_gender="m",
                name_forms={"nom": "Przemek"},
                aliases=("Przemek",),
                messenger_names=("Przemysław Świercz",),
                voice_access="full",
            ),
            PersonProfile(
                person_id="marta",
                display_name="Marta Świercz",
                relation="żona",
                grammatical_gender="f",
                name_forms={"nom": "Marta"},
                aliases=("Marta",),
                messenger_names=("Marta Świercz",),
                voice_access="full",
            ),
            PersonProfile(
                person_id="michal",
                display_name="Michał Stańczyk",
                relation="znajomy",
                grammatical_gender="m",
                name_forms={"nom": "Michał"},
                messenger_names=("Michał Stańczyk",),
                voice_access="none",
            ),
        ):
            reg.add(prof)
        return reg

    def test_fix_meta_mojibake_decodes_latin1_utf8_and_preserves_clean_utf8(self) -> None:
        encoded = _meta_mojibake("Przemysław Świercz — Cześć Marta! 😊")
        self.assertNotEqual(encoded, "Przemysław Świercz — Cześć Marta! 😊")
        self.assertEqual(fix_meta_mojibake(encoded), "Przemysław Świercz — Cześć Marta! 😊")
        # Already valid UTF-8 (e.g. direct E2EE Messenger export) stays untouched
        self.assertEqual(fix_meta_mojibake("Żółć, gęś i łódź! ❤️"), "Żółć, gęś i łódź! ❤️")

    def test_import_facebook_dyi_zip_multipart_scopes_merging_and_idempotency(self) -> None:
        t1 = int(dt.datetime(2026, 2, 14, 18, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        t2 = int(dt.datetime(2026, 5, 10, 9, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
        t3 = int(dt.datetime(2026, 11, 20, 12, 15, tzinfo=dt.timezone.utc).timestamp() * 1000)

        marta_part1 = {
            "participants": [{"name": _meta_mojibake("Marta Świercz")}, {"name": _meta_mojibake("Przemysław Świercz")}],
            "title": _meta_mojibake("Marta Świercz"),
            "thread_path": "inbox/martaswiercz_100000133249006",
            "messages": [
                {"sender_name": _meta_mojibake("Marta Świercz"), "timestamp_ms": t2, "content": _meta_mojibake("Kupiłam truskawki dla Romka! 🍓")},
                {"sender_name": _meta_mojibake("Przemysław Świercz"), "timestamp_ms": t2 + 1000, "content": _meta_mojibake("Zareagował na Twoją wiadomość ❤️")},
                {"sender_name": _meta_mojibake("Marta Świercz"), "timestamp_ms": t2 + 2000, "is_unsent": True, "content": "deleted"},
            ],
        }
        marta_part2 = {
            "participants": [{"name": _meta_mojibake("Marta Świercz")}, {"name": _meta_mojibake("Przemysław Świercz")}],
            "title": _meta_mojibake("Marta Świercz"),
            "thread_path": "inbox/martaswiercz_100000133249006",
            "messages": [
                {"sender_name": _meta_mojibake("Przemysław Świercz"), "timestamp_ms": t1, "content": _meta_mojibake("Wszystkiego najlepszego Kochanie!"), "photos": [{"uri": "photos/a.jpg"}]},
            ],
        }
        michal_e2ee = {
            "participants": [{"name": _meta_mojibake("Michał Stańczyk")}, {"name": _meta_mojibake("Przemysław Świercz")}],
            "title": _meta_mojibake("Michał Stańczyk"),
            "thread_path": "e2ee_cutover/michalstanczyk_100000685786816",
            "messages": [
                {"sender_name": _meta_mojibake("Michał Stańczyk"), "timestamp_ms": t3, "content": _meta_mojibake("Jedziemy w sobotę na motocykle?")},
            ],
        }

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("your_facebook_activity/messages/inbox/martaswiercz_123/message_1.json", json.dumps(marta_part1))
            zf.writestr("your_facebook_activity/messages/inbox/martaswiercz_123/message_2.json", json.dumps(marta_part2))
            zf.writestr("your_facebook_activity/messages/e2ee_cutover/michal_456/message_1.json", json.dumps(michal_e2ee))
            zf.writestr("your_facebook_activity/profile/autofill.json", json.dumps({"autofill": [1, 2, 3]}))
        zip_bytes = buf.getvalue()

        store = _FakeArchiveStore()
        reg = self._build_registry()
        res_ids = {
            "przemek": {"przemek", "przemyslaw", "przemyslaw swiercz", "przemysław świercz"},
            "marta": {"marta", "marta swiercz", "marta świercz"},
        }
        existing_live = [
            {
                "platform": "messenger",
                "chat_name": "Michał Stańczyk",
                "canonical_chat_id": "dm:messenger:przemek:100000685786816",
                "is_group": False,
            }
        ]

        res1 = import_messenger_export(
            raw_bytes=zip_bytes,
            filename="facebook-export.zip",
            owner_user_id="przemek",
            store=store,
            person_registry=reg,
            resident_identifiers=res_ids,
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(res1["chats_matched"], 2)
        self.assertEqual(res1["saved_new"], 3)
        self.assertEqual(res1["duplicates_skipped"], 0)
        self.assertEqual(res1["merged_into_existing_chats"], 2)

        by_sender = {r["sender_person_id"]: r for r in store.rows}
        # Spouse 1:1 -> HOUSEHOLD + exact mautrix-meta canonical_chat_id
        self.assertEqual(by_sender["marta"]["scope"], "HOUSEHOLD")
        self.assertEqual(by_sender["marta"]["canonical_chat_id"], "dm:messenger:marta+przemek")
        self.assertEqual(by_sender["marta"]["content"], "Kupiłam truskawki dla Romka! 🍓")
        # Photo message decoded + marked as image
        self.assertEqual(by_sender["przemek"]["kind"], "image")
        self.assertIn("[Zdjęcie]", by_sender["przemek"]["content"])
        # Private 1:1 with Michał -> PRIVATE:przemek + merged into live canonical_chat_id
        self.assertEqual(by_sender["michal"]["scope"], "PRIVATE:przemek")
        self.assertEqual(by_sender["michal"]["canonical_chat_id"], "dm:messenger:przemek:100000685786816")

        # Re-importing the exact same ZIP guarantees 0 duplicates
        res2 = import_messenger_export(
            raw_bytes=zip_bytes,
            filename="facebook-export.zip",
            owner_user_id="przemek",
            store=store,
            person_registry=reg,
            resident_identifiers=res_ids,
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(res2["saved_new"], 0)
        self.assertEqual(res2["duplicates_skipped"], 3)

        # Filtering by chat_filter + date range works accurately
        store_f = _FakeArchiveStore()
        res_f = import_messenger_export(
            raw_bytes=zip_bytes,
            filename="facebook-export.zip",
            owner_user_id="przemek",
            chat_filter="Marta",
            date_from="2026-04-01",
            date_to="2026-12-31",
            store=store_f,
            person_registry=reg,
            resident_identifiers=res_ids,
        )
        self.assertEqual(res_f["chats_matched"], 1)
        self.assertEqual(res_f["chats_skipped_by_filter"], 1)
        self.assertEqual(res_f["saved_new"], 1)
        self.assertEqual(res_f["filtered_by_date"], 1)

    def test_import_direct_e2ee_messenger_json_format(self) -> None:
        ts_ms = int(dt.datetime(2026, 3, 15, 14, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        e2ee_doc = {
            "participants": ["Marta Świercz", "Przemysław Świercz"],
            "threadName": "Marta Świercz",
            "messages": [
                {
                    "senderName": "Marta Świercz",
                    "timestamp": ts_ms,
                    "text": "Odebrałam Romka z przedszkola, jesteśmy w parku!",
                    "media": [{"uri": "media/photo_1.jpg"}],
                }
            ],
        }
        store = _FakeArchiveStore()
        res = import_messenger_export(
            raw_bytes=json.dumps(e2ee_doc, ensure_ascii=False).encode("utf-8"),
            filename="marta_e2ee.json",
            owner_user_id="przemek",
            store=store,
            person_registry=self._build_registry(),
            resident_identifiers={"przemek": {"przemysław świercz"}, "marta": {"marta świercz"}},
        )
        self.assertEqual(res["saved_new"], 1)
        self.assertEqual(store.rows[0]["scope"], "HOUSEHOLD")
        self.assertEqual(store.rows[0]["canonical_chat_id"], "dm:messenger:marta+przemek")
        self.assertEqual(store.rows[0]["kind"], "image")
        self.assertIn("Odebrałam Romka", store.rows[0]["content"])

    def test_e2ee_numeric_suffix_stripped_and_merged_into_live_matrix_room_id(self) -> None:
        ts_ms = int(dt.datetime(2026, 6, 15, 11, 20, tzinfo=dt.timezone.utc).timestamp() * 1000)
        e2ee_doc = {
            "participants": ["Przemysław Świercz", "Marta Świercz"],
            "threadName": "Marta Świercz_15",
            "messages": [
                {
                    "senderName": "Marta Świercz",
                    "timestamp": ts_ms,
                    "text": "Hej, o której wracasz?",
                }
            ],
        }
        store = _FakeArchiveStore()
        existing_live = [
            {
                "platform": "messenger",
                "chat_id": "dm:messenger:marta+przemek",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "room_id": "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw",
                "chat_name": "Marta",
                "is_group": False,
            }
        ]
        res = import_messenger_export(
            raw_bytes=json.dumps(e2ee_doc, ensure_ascii=False).encode("utf-8"),
            filename="marta_15.json",
            owner_user_id="przemek",
            store=store,
            person_registry=self._build_registry(),
            resident_identifiers={"przemek": {"przemysław świercz"}, "marta": {"marta świercz"}},
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(res["saved_new"], 1)
        self.assertEqual(res["merged_into_existing_chats"], 1)
        # MUST merge into the live Matrix room_id AND clean live chat_name (NOT fb_export:... / Marta Świercz_15!)
        self.assertEqual(store.rows[0]["chat_id"], "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw")
        self.assertEqual(store.rows[0]["canonical_chat_id"], "dm:messenger:marta+przemek")
        self.assertEqual(store.rows[0]["chat_name"], "Marta")
        self.assertEqual(store.rows[0]["scope"], "HOUSEHOLD")

    def test_explicit_chat_target_picker_existing_single_person_and_multi_person_group(self) -> None:
        reg = self._build_registry()
        existing_live = [
            {
                "platform": "messenger",
                "chat_id": "dm:messenger:marta+przemek",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "room_id": "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw",
                "chat_name": "Marta",
                "is_group": False,
                "scope": "HOUSEHOLD",
            }
        ]
        # 1) Explicit merge into existing live chat
        r_exist = resolve_explicit_chat_target(
            {"mode": "existing", "canonical_chat_id": "dm:messenger:marta+przemek", "room_id": "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw"},
            platform="messenger",
            owner_user_id="przemek",
            default_chat_id="fb_export:abc",
            default_canon_id="fb_export:abc",
            default_name="Marta Świercz_15",
            default_is_group=False,
            default_scope="PRIVATE:przemek",
            person_registry=reg,
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(r_exist["chat_id"], "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw")
        self.assertEqual(r_exist["canonical_chat_id"], "dm:messenger:marta+przemek")
        self.assertEqual(r_exist["chat_name"], "Marta")
        self.assertEqual(r_exist["scope"], "HOUSEHOLD")
        self.assertTrue(r_exist["merged_into_live"])

        # 2) Explicit 1:1 person from Persons Directory (spouse -> HOUSEHOLD + reuses live spouse room)
        r_marta = resolve_explicit_chat_target(
            {"mode": "person", "person_ids": ["marta"]},
            platform="messenger",
            owner_user_id="przemek",
            default_chat_id="fb_export:xyz",
            default_canon_id="fb_export:xyz",
            default_name="Unknown_99",
            default_is_group=False,
            default_scope="PRIVATE:przemek",
            person_registry=reg,
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(r_marta["canonical_chat_id"], "dm:messenger:marta+przemek")
        self.assertEqual(r_marta["chat_id"], "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw")
        self.assertEqual(r_marta["scope"], "HOUSEHOLD")
        self.assertEqual(r_marta["target_person_id"], "marta")

        # 3) Explicit 1:1 non-spouse person -> PRIVATE:przemek
        r_michal = resolve_explicit_chat_target(
            {"mode": "person", "person_ids": ["michal"]},
            platform="whatsapp",
            owner_user_id="przemek",
            default_chat_id="wa_export:1",
            default_canon_id="wa_export:1",
            default_name="Export 1",
            default_is_group=False,
            default_scope="PRIVATE:przemek",
            person_registry=reg,
            existing_chats_lookup=[],
        )
        self.assertEqual(r_michal["canonical_chat_id"], "dm:whatsapp:przemek:michal")
        self.assertEqual(r_michal["chat_name"], "Michał Stańczyk")
        self.assertEqual(r_michal["scope"], "PRIVATE:przemek")
        self.assertFalse(r_michal["is_group"])

        # 4) Multi-person selection -> group chat; owner (przemek) + marta -> HOUSEHOLD
        r_grp = resolve_explicit_chat_target(
            {"mode": "persons", "person_ids": ["marta", "michal"], "chat_name": "Ekipa weekendowa"},
            platform="messenger",
            owner_user_id="przemek",
            default_chat_id="fb_export:g1",
            default_canon_id="fb_export:g1",
            default_name="Chat 1",
            default_is_group=False,
            default_scope="PRIVATE:przemek",
            person_registry=reg,
            existing_chats_lookup=[],
        )
        self.assertTrue(r_grp["is_group"])
        self.assertEqual(r_grp["chat_name"], "Ekipa weekendowa")
        self.assertEqual(r_grp["scope"], "HOUSEHOLD")
        self.assertTrue(r_grp["canonical_chat_id"].startswith("grp:messenger:"))

        # 5) End-to-end preview_messenger_export + import_messenger_export + import_whatsapp_export honoring chat_targets
        ts_ms = int(dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        doc = {
            "participants": ["Ktoś Inny", "Przemysław Świercz"],
            "threadName": "Tajemniczy wątek_42",
            "messages": [{"senderName": "Ktoś Inny", "timestamp": ts_ms, "text": "Cześć, wpadamy jutro!"}],
        }
        doc_bytes = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        prev = preview_messenger_export(
            raw_bytes=doc_bytes,
            filename="tajemniczy.json",
            owner_user_id="przemek",
            person_registry=reg,
            existing_chats_lookup=existing_live,
        )
        self.assertEqual(len(prev["chats"]), 1)
        prev_ckey = prev["chats"][0]["chat_key"]
        store = _FakeArchiveStore()
        res = import_messenger_export(
            raw_bytes=doc_bytes,
            filename="tajemniczy.json",
            owner_user_id="przemek",
            store=store,
            person_registry=reg,
            existing_chats_lookup=existing_live,
            chat_targets={
                prev_ckey: {
                    "mode": "existing",
                    "canonical_chat_id": "dm:messenger:marta+przemek",
                    "room_id": "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw",
                }
            },
        )
        self.assertEqual(res["saved_new"], 1)
        self.assertEqual(store.rows[0]["chat_id"], "!EmzW85s8At2E0unUOQr7KBL0HPD3NM9xT54yg7xPdUw")
        self.assertEqual(store.rows[0]["chat_name"], "Marta")
        self.assertEqual(store.rows[0]["scope"], "HOUSEHOLD")

        wa_txt = "01.07.2026, 14:15 - Michał: Cześć, jedziemy?\n".encode("utf-8")
        wa_prev = preview_whatsapp_export(raw_bytes=wa_txt, filename="WhatsApp Chat - Nieznany.txt", owner_user_id="przemek")
        self.assertEqual(len(wa_prev["chats"]), 1)
        wa_ckey = wa_prev["chats"][0]["chat_key"]
        wa_store = _FakeArchiveStore()
        wa_res = import_whatsapp_export(
            raw_bytes=wa_txt,
            filename="WhatsApp Chat - Nieznany.txt",
            owner_user_id="przemek",
            store=wa_store,
            person_registry=reg,
            chat_targets={wa_ckey: {"mode": "person", "person_ids": ["michal"]}},
        )
        self.assertEqual(wa_res["saved_new"], 1)
        self.assertEqual(wa_store.rows[0]["canonical_chat_id"], "dm:whatsapp:przemek:michal")
        self.assertEqual(wa_store.rows[0]["chat_name"], "Michał Stańczyk")
        self.assertEqual(wa_store.rows[0]["scope"], "PRIVATE:przemek")

    def test_mautrix_meta_e2ee_pin_prompt_detection_and_pin_masking(self) -> None:
        ctrl = object.__new__(BridgePairingController)
        ctrl._bot_meta = lambda _b: ("@facebookbot:alfred.local", "!meta")
        ctrl._token_for = lambda _u: "tok"

        def _fake_syn(path: str, token: str = ""):
            if "joined_rooms" in path:
                return {"joined_rooms": ["!mgmt:alfred.local"]}
            if "joined_members" in path:
                return {"joined": {"@facebookbot:alfred.local": {}, "@przemek:alfred.local": {}}}
            return {
                "chunk": [
                    {
                        "type": "m.room.message",
                        "event_id": "$ev3",
                        "sender": "@przemek:alfred.local",
                        "origin_server_ts": 1798300003000,
                        "content": {"msgtype": "m.text", "body": "123456"},
                    },
                    {
                        "type": "m.room.message",
                        "event_id": "$ev2",
                        "sender": "@facebookbot:alfred.local",
                        "origin_server_ts": 1798300002000,
                        "content": {
                            "msgtype": "m.notice",
                            "body": "Enter your Messenger secure storage PIN to restore encrypted chat history. Leave it empty to continue without restoring history.",
                        },
                    },
                    {
                        "type": "m.room.message",
                        "event_id": "$ev1",
                        "sender": "@przemek:alfred.local",
                        "origin_server_ts": 1798300001000,
                        "content": {"msgtype": "m.text", "body": "!meta login facebook"},
                    },
                ]
            }

        ctrl._synapse_json = _fake_syn
        polled = ctrl.poll_management_room(bridge="messenger", user="przemek")
        self.assertEqual(polled["state"], "pin_required")
        # Sent 6-digit PIN MUST be masked in UI logs
        bodies = [m["body"] for m in polled["messages"]]
        self.assertNotIn("123456", bodies)
        self.assertTrue(any("PIN E2EE" in b for b in bodies))

    def test_bootstrap_script_enables_e2ee_backfill_for_mautrix_meta(self) -> None:
        script = (
            pathlib.Path(__file__).resolve().parent.parent.parent
            / "deploy"
            / "alfred-vm"
            / "tools"
            / "bootstrap_matrix_bridges.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('replace_in_section(text, "network", "e2ee_backfill", "true")', script)


if __name__ == "__main__":
    unittest.main()
