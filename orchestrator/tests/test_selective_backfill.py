"""Unit tests for per-chat selective backfill across WhatsApp, Messenger, and Signal.

Verifies:
- Exact Matrix `room_ids` targeting skips unrelated rooms completely (zero wasted calls)
- `chat_type` filtering (`group` vs `dm`) on both Matrix and Signal
- `SignalConnector.list_contacts()` parsing & caching
- `AdminContext.list_backfill_chats()` filtering by messenger, group, 1:1 person, owner, search query, and vault privacy
- Signal queue backfill preserves non-matching messages (no data loss from destructive receive queue) while reporting targeted counts
- Zero live Gemini calls, zero network/DB side effects
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from typing import Any
from unittest.mock import patch

from orchestrator.admin_server import AlfredAdminContext
from orchestrator.connectors import SignalConnector
from orchestrator.message_bridges import MatrixReadOnlyIngestor


class _FakeMatrixClient:
    def __init__(self, rooms_by_token: dict[str, list[str]], state_by_room: dict[str, list[dict[str, Any]]], msgs_by_room: dict[str, list[dict[str, Any]]]) -> None:
        self.rooms_by_token = rooms_by_token
        self.state_by_room = state_by_room
        self.msgs_by_room = msgs_by_room
        self.state_calls: list[str] = []
        self.msg_calls: list[str] = []

    def get_joined_rooms(self, *, token: str) -> list[str]:
        return list(self.rooms_by_token.get(token, []))

    def get_room_state(self, room_id: str, *, token: str) -> list[dict[str, Any]]:
        self.state_calls.append(room_id)
        return list(self.state_by_room.get(room_id, []))

    def get_room_messages(
        self,
        room_id: str,
        *,
        token: str,
        from_token: str | None = None,
        limit: int = 100,
        direction: str = "b",
    ) -> dict[str, Any]:
        self.msg_calls.append(room_id)
        if from_token:
            return {"chunk": [], "end": ""}
        return {"chunk": list(self.msgs_by_room.get(room_id, [])), "end": ""}


class _FakeArchiveStore:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def save_archived_message(self, **kw: Any) -> int | None:
        eid = str(kw.get("external_event_id") or "")
        if eid in self._seen:
            return None
        self._seen.add(eid)
        self.saved.append(kw)
        return len(self.saved)


def _room_state(name: str, protocol: str, members: dict[str, str]) -> list[dict[str, Any]]:
    evs: list[dict[str, Any]] = [
        {"type": "m.room.name", "content": {"name": name}},
        {"type": "m.bridge", "content": {"protocol": {"id": protocol}}},
    ]
    for uid, dn in members.items():
        evs.append({"type": "m.room.member", "state_key": uid, "content": {"membership": "join", "displayname": dn}})
    return evs


def _msg_event(eid: str, sender: str, body: str, ts_ms: int) -> dict[str, Any]:
    return {
        "event_id": eid,
        "type": "m.room.message",
        "sender": sender,
        "origin_server_ts": ts_ms,
        "content": {"msgtype": "m.text", "body": body},
    }


class SelectiveMatrixBackfillTests(unittest.TestCase):
    def setUp(self) -> None:
        now_ms = int(dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.client = _FakeMatrixClient(
            rooms_by_token={"tok_p": ["!wa_grp", "!wa_dm", "!fb_grp", "!fb_dm"]},
            state_by_room={
                "!wa_grp": _room_state(
                    "Maple Bear - PreK",
                    "whatsapp",
                    {
                        "@przemek:alfred.local": "Przemek",
                        "@whatsapp_1:alfred.local": "Marta (WA)",
                        "@whatsapp_2:alfred.local": "Paulina (WA)",
                        "@whatsappbot:alfred.local": "WA Bot",
                    },
                ),
                "!wa_dm": _room_state(
                    "Jarek (WA)",
                    "whatsapp",
                    {
                        "@przemek:alfred.local": "Przemek",
                        "@whatsapp_99:alfred.local": "Jarek (WA)",
                        "@whatsappbot:alfred.local": "WA Bot",
                    },
                ),
                "!fb_grp": _room_state(
                    "Roman's Team",
                    "meta",
                    {
                        "@przemek:alfred.local": "Przemek",
                        "@meta_1:alfred.local": "Marta",
                        "@meta_2:alfred.local": "Michał",
                        "@facebookbot:alfred.local": "FB Bot",
                    },
                ),
                "!fb_dm": _room_state(
                    "Artur Bombola",
                    "meta",
                    {
                        "@przemek:alfred.local": "Przemek",
                        "@meta_77:alfred.local": "Artur Bombola",
                        "@facebookbot:alfred.local": "FB Bot",
                    },
                ),
            },
            msgs_by_room={
                "!wa_grp": [_msg_event("$e1", "@whatsapp_2:alfred.local", "Zebranie w piątek", now_ms)],
                "!wa_dm": [_msg_event("$e2", "@whatsapp_99:alfred.local", "Cześć, kawa jutro?", now_ms)],
                "!fb_grp": [_msg_event("$e3", "@meta_2:alfred.local", "Jedziemy w góry!", now_ms)],
                "!fb_dm": [_msg_event("$e4", "@meta_77:alfred.local", "Link do projektu", now_ms)],
            },
        )
        self.store = _FakeArchiveStore()
        self.ingestor = MatrixReadOnlyIngestor(
            client=self.client,
            accounts=[("przemek", "tok_p")],
            store=self.store,
            llm=None,
        )

    def test_exact_room_ids_targets_only_selected_chat_without_scanning_others(self) -> None:
        res = self.ingestor.backfill_all_rooms(
            room_ids=["!fb_dm"],
            platforms=["messenger"],
            force=True,
            lookback_days=90,
            now=dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(res["total_rooms"], 1)
        self.assertEqual(res["total_archived_new"], 1)
        # Unrelated rooms MUST NOT even have state/messages fetched
        self.assertEqual(self.client.state_calls, ["!fb_dm"])
        self.assertEqual(self.client.msg_calls, ["!fb_dm"])
        self.assertEqual(len(self.store.saved), 1)
        self.assertEqual(self.store.saved[0]["chat_id"], "!fb_dm")
        self.assertEqual(res["scanned_chats"][0]["chat_name"], "Artur Bombola")
        self.assertFalse(res["scanned_chats"][0]["is_group"])

        # Re-running same chat guarantees 0 duplicates
        res2 = self.ingestor.backfill_all_rooms(
            room_ids=["!fb_dm"],
            platforms=["messenger"],
            force=True,
            lookback_days=90,
            now=dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(res2["total_archived_new"], 0)
        self.assertEqual(res2["total_duplicates_skipped"], 1)

    def test_chat_type_group_and_dm_filters(self) -> None:
        res_grp = self.ingestor.backfill_all_rooms(
            chat_type="group",
            platforms=["whatsapp", "messenger"],
            force=True,
            now=dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(res_grp["total_rooms"], 2)
        self.assertEqual({m["chat_id"] for m in self.store.saved}, {"!wa_grp", "!fb_grp"})

        self.store = _FakeArchiveStore()
        self.ingestor.store = self.store
        res_dm = self.ingestor.backfill_all_rooms(
            chat_type="dm",
            platforms=["whatsapp", "messenger"],
            force=True,
            now=dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(res_dm["total_rooms"], 2)
        self.assertEqual({m["chat_id"] for m in self.store.saved}, {"!wa_dm", "!fb_dm"})


class SignalContactsAndCatalogFilterTests(unittest.TestCase):
    def test_signal_connector_list_contacts_parses_profile_and_caches(self) -> None:
        conn = SignalConnector(base_url="http://signal-api:8080", sender_number="+48665763670", auto_discover=False)
        sample = [
            {
                "number": "+48517459221",
                "uuid": "uuid-marta",
                "name": "",
                "profile_name": "",
                "profile": {"given_name": "Marta", "family_name": "Świercz"},
                "blocked": False,
            },
            {
                "number": "+48600111222",
                "uuid": "uuid-jarek",
                "name": "Jarek",
                "profile_name": "Jarek K",
                "blocked": False,
            },
        ]

        class _Resp:
            def read(self) -> bytes:
                return json.dumps(sample).encode("utf-8")

            def __enter__(self) -> "_Resp":
                return self

            def __exit__(self, *a: Any) -> None:
                pass

        with patch("urllib.request.urlopen", return_value=_Resp()) as m_open:
            contacts1 = conn.list_contacts()
            contacts2 = conn.list_contacts()
            self.assertEqual(m_open.call_count, 1)  # cached
            self.assertEqual(len(contacts1), 2)
            self.assertEqual(len(contacts2), 2)
            self.assertEqual(contacts1[0]["name"], "Marta Świercz")
            self.assertEqual(contacts1[1]["name"], "Jarek")

    def test_list_backfill_chats_filters_by_messenger_group_person_and_vaults(self) -> None:
        class _FakePG:
            def list_bridge_backfill_targets(self, resident_phones=None, *, include_vaults: bool = False):
                rows = [
                    {
                        "platform": "whatsapp",
                        "chat_id": "!wa_grp",
                        "room_id": "!wa_grp",
                        "remote_id": "123@g.us",
                        "chat_name": "Maple Bear - PreK",
                        "raw_name": "Maple Bear - PreK",
                        "is_group": True,
                        "chat_type": "group",
                        "owner": "przemek",
                        "owners": ["przemek"],
                        "scope": "HOUSEHOLD",
                        "person_id": None,
                        "person_name": None,
                        "peer_phone": None,
                        "peer_remote_id": None,
                        "participants_preview": "Marta, Paulina",
                        "bridge_msg_count": 440,
                        "archived_msg_count": 400,
                        "missing_estimate": 40,
                    },
                    {
                        "platform": "whatsapp",
                        "chat_id": "!wa_dm_jarek",
                        "room_id": "!wa_dm_jarek",
                        "remote_id": "767@lid",
                        "chat_name": "Jarek",
                        "raw_name": "Jarek (WA)",
                        "is_group": False,
                        "chat_type": "dm",
                        "owner": "przemek",
                        "owners": ["przemek"],
                        "scope": "PRIVATE:przemek",
                        "person_id": "jarek",
                        "person_name": "Jarek",
                        "peer_phone": "+48600111222",
                        "peer_remote_id": "lid-767",
                        "participants_preview": "",
                        "bridge_msg_count": 30,
                        "archived_msg_count": 10,
                        "missing_estimate": 20,
                    },
                    {
                        "platform": "messenger",
                        "chat_id": "!fb_dm_marta",
                        "room_id": "!fb_dm_marta",
                        "remote_id": "999",
                        "chat_name": "Marta",
                        "raw_name": "Marta Świercz",
                        "is_group": False,
                        "chat_type": "dm",
                        "owner": "przemek",
                        "owners": ["przemek"],
                        "scope": "HOUSEHOLD",
                        "person_id": "marta",
                        "person_name": "Marta",
                        "peer_phone": "+48517459221",
                        "peer_remote_id": "999",
                        "participants_preview": "",
                        "bridge_msg_count": 17,
                        "archived_msg_count": 17,
                        "missing_estimate": 0,
                    },
                ]
                return [r for r in rows if include_vaults or not r["scope"].startswith("PRIVATE:")]

        class _FakeBridges:
            signal_api_url = "http://signal-api:8080"

            def signal_status(self) -> dict[str, Any]:
                return {"ok": False, "accounts": []}

        class _FakeHps:
            from orchestrator.persons import default_household_registry

            registry = default_household_registry()

        # Construct lightweight AlfredAdminContext-like instance calling the real method
        ctx = object.__new__(AlfredAdminContext)
        ctx.pg = _FakePG()
        ctx.bridges = _FakeBridges()
        ctx.hps = _FakeHps()
        ctx._resident_phones = lambda: {"przemek": "+48665763670", "marta": "+48517459221"}

        # Normal mode (debug_mode=False) hides PRIVATE:przemek chats
        ctx.debug_mode = False
        norm = ctx.list_backfill_chats()
        self.assertEqual(norm["total"], 2)
        self.assertTrue(all(not c["scope"].startswith("PRIVATE:") for c in norm["chats"]))

        # Debug mode shows all 3 chats + filters cleanly by platform, chat_type, and person_id
        ctx.debug_mode = True
        all_dbg = ctx.list_backfill_chats()
        self.assertEqual(all_dbg["total"], 3)
        self.assertEqual(len(all_dbg["groups_options"]), 1)
        self.assertEqual(len(all_dbg["persons_options"]), 2)

        only_wa_dm = ctx.list_backfill_chats(platform="whatsapp", chat_type="dm")
        self.assertEqual([c["chat_id"] for c in only_wa_dm["chats"]], ["!wa_dm_jarek"])

        only_marta = ctx.list_backfill_chats(person_id="marta")
        self.assertEqual([c["chat_id"] for c in only_marta["chats"]], ["!fb_dm_marta"])

        only_grp = ctx.list_backfill_chats(chat_type="group")
        self.assertEqual([c["chat_id"] for c in only_grp["chats"]], ["!wa_grp"])

    def test_signal_targeted_backfill_archives_all_queue_msgs_without_data_loss(self) -> None:
        class _FakeSigPG(_FakeArchiveStore):
            def load_persons(self):
                from orchestrator.persons import default_household_registry

                return default_household_registry()

            def load_resident_bridge_identifiers(self, _phones):
                return {"przemek": {"+48665763670"}, "marta": {"+48517459221"}}

        class _FakeBridges:
            signal_api_url = "http://signal-api:8080"

            def signal_status(self) -> dict[str, Any]:
                return {"ok": True, "accounts": ["+48665763670"]}

        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        fake_msgs = [
            {"source": "+48517459221", "text": "Cześć na 1:1", "timestamp": now_ms - 5000},
            {"source": "+48517459221", "text": "Wiadomość na grupie", "group_id": "grp_dom_1", "group_name": "Dom (Alfred)", "timestamp": now_ms - 2000},
        ]
        ctx = object.__new__(AlfredAdminContext)
        ctx.pg = _FakeSigPG()
        ctx.bridges = _FakeBridges()
        ctx._resident_phones = lambda: {"przemek": "+48665763670", "marta": "+48517459221"}

        with patch("orchestrator.admin_server.SignalConnector.receive_messages", return_value=fake_msgs):
            res = ctx._backfill_signal_queue(
                lookback_days=30,
                chat_ids=["grp_dom_1"],
                chat_type="group",
            )
        # Both messages saved (0 queue loss), targeted count reports exact match = 1
        self.assertTrue(res["ok"])
        self.assertEqual(res["archived_new"], 2)
        self.assertEqual(res["matched_archived_new"], 1)
        self.assertTrue(res["targeted"])
        self.assertIn("note", res)


if __name__ == "__main__":
    unittest.main()
