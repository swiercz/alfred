"""Unit tests for ignoring 1:1 and group chats across WhatsApp, Messenger, and Signal
(including optional purge from DB & derived L2/L3 memory with Safety Undo).
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from contextlib import contextmanager
from typing import Any

from orchestrator.message_bridges import (
    MatrixReadOnlyIngestor,
    import_messenger_export,
    import_whatsapp_export,
)
from orchestrator.storage import PostgresStore


class _FakeIgnorableStore:
    """In-memory MessageArchiveStore with ignore-list support matching PostgresStore behavior."""

    def __init__(self, ignored: set[tuple[str, str]] | None = None) -> None:
        self.ignored: set[tuple[str, str]] = set(ignored or set())
        self.saved: list[dict[str, Any]] = []
        self.digests: list[dict[str, Any]] = []

    def is_chat_ignored(
        self,
        platform: str,
        *,
        chat_id: str = "",
        canonical_chat_id: str | None = None,
        room_id: str | None = None,
        remote_id: str | None = None,
        chat_name: str = "",
    ) -> bool:
        pl = platform.lower()
        cands = {
            str(x or "").strip().lower()
            for x in (chat_id, canonical_chat_id, room_id, remote_id, chat_name)
            if str(x or "").strip()
        }
        return any((pl, c) in self.ignored for c in cands)

    def save_archived_message(self, **kwargs: Any) -> int | None:
        if self.is_chat_ignored(
            kwargs["platform"],
            chat_id=kwargs.get("chat_id", ""),
            canonical_chat_id=kwargs.get("canonical_chat_id"),
            chat_name=kwargs.get("chat_name", ""),
        ):
            return None
        self.saved.append(kwargs)
        return len(self.saved)

    def save_message_digest(self, **kwargs: Any) -> int:
        self.digests.append(kwargs)
        return len(self.digests)


class _FakeMatrixClient:
    def __init__(self) -> None:
        self.messages_fetched_rooms: list[str] = []

    def get_joined_rooms(self, *, token: str) -> list[str]:
        return ["!ignored_grp:alfred.local", "!active_dm:alfred.local"]

    def get_room_state(self, room_id: str, *, token: str) -> list[dict[str, Any]]:
        if room_id == "!ignored_grp:alfred.local":
            return [
                {"type": "m.room.name", "content": {"name": "Spam Reklamowy"}},
                {"type": "m.room.member", "state_key": "@przemek:alfred.local", "content": {"membership": "join", "displayname": "Przemek"}},
                {"type": "m.room.member", "state_key": "@whatsapp_111:alfred.local", "content": {"membership": "join", "displayname": "Bot1"}},
                {"type": "m.room.member", "state_key": "@whatsapp_222:alfred.local", "content": {"membership": "join", "displayname": "Bot2"}},
                {"type": "m.bridge", "content": {"protocol": {"id": "whatsapp"}}},
            ]
        return [
            {"type": "m.room.name", "content": {"name": "Marta"}},
            {"type": "m.room.member", "state_key": "@przemek:alfred.local", "content": {"membership": "join", "displayname": "Przemek"}},
            {"type": "m.room.member", "state_key": "@whatsapp_48517459221:alfred.local", "content": {"membership": "join", "displayname": "Marta"}},
            {"type": "m.bridge", "content": {"protocol": {"id": "whatsapp"}}},
        ]

    def get_room_messages(self, room_id: str, *, token: str, from_token: str | None = None, direction: str = "b", limit: int = 100) -> dict[str, Any]:
        self.messages_fetched_rooms.append(room_id)
        return {
            "chunk": [
                {
                    "type": "m.room.message",
                    "event_id": f"$ev_{room_id}_1",
                    "sender": "@whatsapp_48517459221:alfred.local",
                    "origin_server_ts": int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000),
                    "content": {"msgtype": "m.text", "body": "Cześć, kup mleko"},
                }
            ],
            "end": None,
        }


class _FakePurgeCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def execute(self, sql: str, params: Any = None) -> None:
        s = " ".join(sql.split())
        self.rowcount = 0
        self._rows = []
        if "FROM ignored_chats" in s and s.startswith("SELECT chat_id, canonical_chat_id"):
            self._rows = []
        elif "FROM messages_archive" in s and s.startswith("SELECT msg_id, chat_id"):
            self._rows = [(m["msg_id"], m["chat_id"], m["canon"], m["l2_sid"]) for m in self.state["messages"]]
        elif "FROM message_digests" in s and s.startswith("SELECT digest_id"):
            self._rows = [(d,) for d in self.state["digests"]]
        elif "FROM sentiment_records" in s and s.startswith("SELECT sentiment_id"):
            self._rows = [(r,) for r in self.state["sent_records"]]
        elif "FROM sentiment_threads" in s and s.startswith("SELECT thread_id"):
            self._rows = [(t,) for t in self.state["sent_threads"]]
        elif "FROM memory_l2 m" in s and s.startswith("SELECT m.session_id"):
            # Only return sessions that are exclusive to this chat
            self._rows = [(sid,) for sid in self.state["exclusive_l2"]]
        elif "FROM memory_l3 f" in s and s.startswith("SELECT f.fact_id"):
            self._rows = [
                (
                    f["fact_id"],
                    f["scope"],
                    f["flags"],
                    [],
                    [],
                    "przemek",
                    f["category"],
                    f["content"],
                    "chat",
                    0.9,
                    False,
                    dt.date(2026, 12, 20),
                    "source",
                    dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc),
                )
                for f in self.state["exclusive_l3"]
            ]
        elif s.startswith("DELETE FROM sentiment_records"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("sentiment_records", list(params[0])))
        elif s.startswith("DELETE FROM sentiment_threads"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("sentiment_threads", list(params[0])))
        elif s.startswith("DELETE FROM messages_archive"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("messages_archive", list(params[0])))
        elif s.startswith("DELETE FROM message_digests"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("message_digests", list(params[0])))
        elif s.startswith("DELETE FROM memory_l3"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("memory_l3", list(params[0])))
        elif s.startswith("DELETE FROM memory_l2"):
            self.rowcount = len(params[0])
            self.state["deleted"].append(("memory_l2", list(params[0])))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class TestIgnoredChats(unittest.TestCase):
    def test_normalize_ignored_chat_name(self) -> None:
        self.assertEqual(PostgresStore._normalize_ignored_chat_name("Signal: Jan Kowalski"), "jan kowalski")
        self.assertEqual(PostgresStore._normalize_ignored_chat_name("Grupa Praca (WA)"), "grupa praca")
        self.assertEqual(PostgresStore._normalize_ignored_chat_name("  Promo  (FB) "), "promo")

    def test_matrix_sync_and_backfill_skip_ignored_rooms_with_zero_stt(self) -> None:
        store = _FakeIgnorableStore(ignored={("whatsapp", "!ignored_grp:alfred.local")})
        client = _FakeMatrixClient()
        stt_called = []

        syncer = MatrixReadOnlyIngestor(
            client=client,  # type: ignore[arg-type]
            accounts=[("przemek", "tok_p")],
            store=store,
        )
        syncer._transcribe_voice_note = lambda *a, **kw: (stt_called.append(a) or ("x", 0.9))  # type: ignore[method-assign]

        # Backfill MUST skip ignored room before even calling get_room_messages
        res = syncer.backfill_all_rooms(lookback_days=30, platforms=["whatsapp"])
        self.assertEqual(client.messages_fetched_rooms, ["!active_dm:alfred.local"])
        self.assertEqual(syncer.stats["skipped_ignored"], 1)
        self.assertEqual(res["by_platform"]["whatsapp"]["archived_new"], 1)

        # Live voice note event in ignored room MUST be skipped BEFORE calling STT
        meta = syncer._rooms["!ignored_grp:alfred.local"]
        ev_audio = {
            "type": "m.room.message",
            "event_id": "$audio_ignored_1",
            "sender": "@whatsapp_111:alfred.local",
            "origin_server_ts": 1798300000000,
            "content": {"msgtype": "m.audio", "url": "mxc://alfred.local/voice123"},
        }
        mid, msg = syncer._archive_single_event(
            owner="przemek", token="tok_p", room_id="!ignored_grp:alfred.local", meta=meta, ev=ev_audio
        )
        self.assertIsNone(mid)
        self.assertIsNone(msg)
        self.assertEqual(stt_called, [])
        self.assertEqual(syncer.stats["skipped_ignored"], 2)

    def test_whatsapp_and_messenger_offline_exports_respect_ignored_chats(self) -> None:
        store = _FakeIgnorableStore(
            ignored={
                ("whatsapp", "spam reklamy"),
                ("messenger", "grupa wyciszona"),
            }
        )

        wa_txt = "25.12.2026, 10:00 - Promocje: Super rabat -50%!\n".encode("utf-8")
        wa_res = import_whatsapp_export(
            raw_bytes=wa_txt,
            filename="Czat WhatsApp z Spam Reklamy.txt",
            owner_user_id="przemek",
            store=store,
        )
        self.assertEqual(wa_res["saved_new"], 0)
        self.assertEqual(wa_res["skipped_ignored_chats"], ["Spam Reklamy"])

        fb_payload = json.dumps(
            {
                "title": "Grupa Wyciszona",
                "participants": [{"name": "Przemek"}, {"name": "Ktoś"}, {"name": "Inny"}],
                "messages": [{"sender_name": "Ktoś", "timestamp_ms": 1798200000000, "content": "Hej wszystkim"}],
            }
        ).encode("utf-8")
        fb_res = import_messenger_export(
            raw_bytes=fb_payload,
            filename="message_1.json",
            owner_user_id="przemek",
            store=store,
        )
        self.assertEqual(fb_res["saved_new"], 0)
        self.assertEqual(len(store.saved), 0)

    def test_purge_chat_data_dry_run_and_execute_db_plus_exclusive_memory(self) -> None:
        state: dict[str, Any] = {
            "messages": [
                {"msg_id": 10, "chat_id": "!spam:alfred.local", "canon": "whatsapp:spam@g.us", "l2_sid": "l2_chat_1"},
                {"msg_id": 11, "chat_id": "!spam:alfred.local", "canon": "whatsapp:spam@g.us", "l2_sid": "l2_shared_voice"},
            ],
            "digests": [55],
            "sent_records": [201, 202],
            "sent_threads": [301],
            "exclusive_l2": ["l2_chat_1"],  # l2_shared_voice NOT exclusive -> preserved!
            "exclusive_l3": [
                {"fact_id": 901, "scope": "PRIVATE:przemek", "flags": [], "category": "fact", "content": "Spamowy fakt wyłącznie z tego czatu"}
            ],
            "deleted": [],
        }

        pg = object.__new__(PostgresStore)

        @contextmanager
        def _fake_tx():
            yield _FakePurgeCursor(state)

        pg._tx = _fake_tx  # type: ignore[method-assign]

        # Dry-run returns exact counts without deleting anything
        prev = pg.purge_chat_data(
            platform="whatsapp",
            chat_id="!spam:alfred.local",
            include_vaults=True,
            dry_run=True,
        )
        self.assertTrue(prev["dry_run"])
        self.assertEqual(prev["messages"], 2)
        self.assertEqual(prev["digests"], 1)
        self.assertEqual(prev["sentiment_records"], 2)
        self.assertEqual(prev["sentiment_threads"], 1)
        self.assertEqual(prev["l2_sessions"], 1)
        self.assertEqual(prev["l3_facts"], 1)
        self.assertEqual(state["deleted"], [])

        # Execute purge DB + Memory
        exec_res = pg.purge_chat_data(
            platform="whatsapp",
            chat_id="!spam:alfred.local",
            delete_db=True,
            delete_memory=True,
            include_vaults=True,
            dry_run=False,
        )
        self.assertFalse(exec_res["dry_run"])
        self.assertEqual(exec_res["messages"], 2)
        self.assertEqual(exec_res["l2_sessions"], 1)
        self.assertEqual(exec_res["l3_facts"], 1)
        self.assertEqual(len(exec_res["deleted_l3_facts"]), 1)
        deleted_tables = {t for t, _ in state["deleted"]}
        self.assertEqual(
            deleted_tables,
            {"sentiment_records", "sentiment_threads", "messages_archive", "message_digests", "memory_l3", "memory_l2"},
        )


if __name__ == "__main__":
    unittest.main()
