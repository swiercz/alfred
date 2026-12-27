"""Tests for unified admin panel lists, date-range filters, presets, and bulk actions."""

from __future__ import annotations

import pathlib
import unittest
from unittest.mock import MagicMock

from orchestrator.admin_server import AlfredAdminContext
from orchestrator.storage import PostgresStore

STATIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "admin_static"


class _DummyCursor:
    def __init__(self, rows: list | None = None) -> None:
        self.queries: list[tuple[str, tuple | list | None]] = []
        self._rows = rows or []

    def __enter__(self) -> "_DummyCursor":
        return self

    def __exit__(self, *args) -> None:
        return None

    def execute(self, sql: str, params=None) -> None:
        self.queries.append((str(sql), params))

    def fetchall(self) -> list:
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _DummyConn:
    def __init__(self, cur: _DummyCursor) -> None:
        self._cur = cur

    def __enter__(self) -> "_DummyConn":
        return self

    def __exit__(self, *args) -> None:
        return None

    def cursor(self) -> _DummyCursor:
        return self._cur


class TestStorageDateRangeFilters(unittest.TestCase):
    def _make_store(self) -> tuple[PostgresStore, _DummyCursor]:
        from contextlib import contextmanager

        store = PostgresStore.__new__(PostgresStore)
        cur = _DummyCursor()

        @contextmanager
        def _fake_tx():
            yield cur

        store._tx = _fake_tx  # type: ignore[method-assign]
        return store, cur

    def test_admin_browse_memory_date_filters_all_layers(self) -> None:
        for layer, expected_expr in (
            ("l1", "(ts)::date"),
            ("l2", "(m.updated_at)::date"),
            ("l3", "(COALESCE(f.fact_date, f.source_occurred_at::date, f.created_at::date))::date"),
            ("kg", "(created_at)::date"),
            ("router", "(ts)::date"),
            ("messages", "(sent_at)::date"),
            ("digests", "(COALESCE(source_latest_at, created_at))::date"),
        ):
            store, cur = self._make_store()
            rows = store.admin_browse_memory(
                layer=layer,
                date_from="2026-10-01",
                date_to="2026-12-27",
                include_vaults=True,
                limit=25,
            )
            self.assertEqual(rows, [])
            self.assertTrue(cur.queries, f"Expected SQL query for layer={layer}")
            sql, params = cur.queries[0]
            self.assertIn(f"{expected_expr} >= %s::date", sql, f"Missing date_from for {layer}")
            self.assertIn(f"{expected_expr} <= %s::date", sql, f"Missing date_to for {layer}")
            self.assertIn("2026-10-01", params)
            self.assertIn("2026-12-27", params)

    def test_admin_browse_memory_ignores_invalid_date_strings(self) -> None:
        store, cur = self._make_store()
        store.admin_browse_memory(
            layer="messages",
            date_from="not-a-date",
            date_to="2026/99/99",
            include_vaults=True,
        )
        sql, params = cur.queries[0]
        self.assertNotIn("sent_at::date >=", sql)
        self.assertNotIn("sent_at::date <=", sql)
        self.assertNotIn("not-a-date", params)

    def test_admin_list_l1_for_speaker_attribution_date_filters(self) -> None:
        store, cur = self._make_store()
        rows = store.admin_list_l1_for_speaker_attribution(
            speaker_filter="unknown",
            query="obiad",
            date_from="2026-11-01",
            date_to="2026-12-01",
            limit=50,
        )
        self.assertEqual(rows, [])
        sql, params = cur.queries[0]
        self.assertIn("ts::date >= %s::date", sql)
        self.assertIn("ts::date <= %s::date", sql)
        self.assertIn("2026-11-01", params)
        self.assertIn("2026-12-01", params)


class TestBulkAdminEndpoints(unittest.TestCase):
    def _make_ctx(self) -> AlfredAdminContext:
        ctx = AlfredAdminContext.__new__(AlfredAdminContext)
        ctx.pg = MagicMock()
        ctx.redis = MagicMock()
        ctx.hot_cache = MagicMock()
        ctx.sentiment = MagicMock()
        ctx.sentiment.reload_learned_examples.return_value = 5
        ctx.debug_mode = True
        ctx.ignore_chat = MagicMock(
            return_value={
                "ok": True,
                "undo_snapshot_id": "snap-1",
                "purged": {
                    "messages_deleted": 10,
                    "l2_deleted": 2,
                    "l3_deleted": 1,
                    "digests_deleted": 1,
                    "sentiment_records_deleted": 5,
                    "sentiment_threads_deleted": 2,
                },
            }
        )
        ctx.unignore_chat = MagicMock(return_value={"ok": True})
        ctx.purge_ignored_chat = MagicMock(
            return_value={
                "ok": True,
                "undo_snapshot_id": "snap-2",
                "purged": {
                    "messages_deleted": 4,
                    "l2_deleted": 1,
                    "l3_deleted": 0,
                    "digests_deleted": 0,
                    "sentiment_records_deleted": 0,
                    "sentiment_threads_deleted": 0,
                },
            }
        )
        ctx._rescore_sentiment_thread = MagicMock(return_value={"rescored": 1})
        return ctx

    def test_bulk_override_sentiment_threads_reloads_once(self) -> None:
        ctx = self._make_ctx()
        ctx.pg.override_sentiment_thread.return_value = {"thread_key": "t1"}
        res = ctx.bulk_override_sentiment({
            "target": "thread",
            "thread_keys": ["wa:1", "wa:2", "wa:1"],
            "label": "positive",
            "note": "Masowa korekta",
        })
        self.assertTrue(res["ok"])
        self.assertEqual(res["updated"], 2)
        self.assertEqual(ctx.pg.override_sentiment_thread.call_count, 2)
        ctx.sentiment.reload_learned_examples.assert_called_once_with(bump_redis=True)

    def test_bulk_override_sentiment_records_reset_rescores_threads(self) -> None:
        ctx = self._make_ctx()
        ctx.pg.override_sentiment_record.side_effect = [
            {"sentiment_id": 11, "thread_key": "th:a", "reset": True},
            {"sentiment_id": 12, "thread_key": "th:a", "reset": True},
        ]
        res = ctx.bulk_override_sentiment({
            "target": "record",
            "sentiment_ids": [11, 12],
            "reset": True,
        })
        self.assertEqual(res["updated"], 2)
        self.assertTrue(res["reset"])
        self.assertEqual(ctx.pg.override_sentiment_record.call_count, 2)
        ctx._rescore_sentiment_thread.assert_called_once_with("th:a")
        ctx.sentiment.reload_learned_examples.assert_called_once_with(bump_redis=True)

    def test_bulk_override_sentiment_validation(self) -> None:
        ctx = self._make_ctx()
        with self.assertRaises(ValueError):
            ctx.bulk_override_sentiment({"target": "thread", "thread_keys": [], "label": "positive"})
        with self.assertRaises(ValueError):
            ctx.bulk_override_sentiment({"target": "record", "sentiment_ids": [1], "label": "invalid"})

    def test_bulk_chats_action_set_scope_ignore_and_unignore(self) -> None:
        ctx = self._make_ctx()
        chats = [
            {"platform": "whatsapp", "chat_id": "123@g.us", "chat_name": "Grupa A"},
            {"platform": "messenger", "chat_id": "456", "chat_name": "Jan"},
            {"platform": "whatsapp", "chat_id": "123@g.us", "chat_name": "Grupa A"},  # deduped
        ]

        r_scope = ctx.bulk_chats_action({"action": "set_scope", "scope": "HOUSEHOLD", "chats": chats})
        self.assertEqual(r_scope["affected"], 2)
        self.assertEqual(ctx.pg.set_chat_scope_override.call_count, 2)
        ctx.hot_cache.invalidate.assert_called_once_with({"l2", "l3", "kg", "agenda"})

        r_ign = ctx.bulk_chats_action({
            "action": "ignore",
            "delete_db": True,
            "delete_memory": True,
            "reason": "Spam",
            "chats": chats,
        })
        self.assertEqual(r_ign["affected"], 2)
        self.assertEqual(r_ign["purged"]["messages_deleted"], 20)
        self.assertEqual(r_ign["purged"]["l2_deleted"], 4)
        self.assertEqual(len(r_ign["undo_snapshot_ids"]), 2)

        r_purge = ctx.bulk_chats_action({"action": "purge_ignored", "chats": chats})
        self.assertEqual(r_purge["affected"], 2)
        self.assertEqual(r_purge["purged"]["messages_deleted"], 8)

        r_un = ctx.bulk_chats_action({"action": "unignore", "chats": chats})
        self.assertEqual(r_un["affected"], 2)
        self.assertEqual(ctx.unignore_chat.call_count, 2)

    def test_bulk_chats_action_validation(self) -> None:
        ctx = self._make_ctx()
        with self.assertRaises(ValueError):
            ctx.bulk_chats_action({"action": "set_scope", "scope": "HOUSEHOLD", "chats": []})
        with self.assertRaises(ValueError):
            ctx.bulk_chats_action({"action": "bogus", "chats": [{"platform": "whatsapp", "chat_id": "1"}]})
        with self.assertRaises(ValueError):
            ctx.bulk_chats_action({"action": "set_scope", "scope": "BAD", "chats": [{"platform": "whatsapp", "chat_id": "1"}]})


class TestUnifiedListKitStaticCoverage(unittest.TestCase):
    def test_list_kit_covers_all_admin_lists_and_presets(self) -> None:
        kit_src = (STATIC_DIR / "list_kit.js").read_text(encoding="utf-8")
        html_src = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        app_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

        # All 6 standardized presets present in list_kit.js and inbox UI
        for preset in ("all", "last_1", "last_7", "last_30", "older_30", "older_90"):
            self.assertIn(f'"{preset}"', kit_src)
            self.assertIn(f'data-inbox-date-preset="{preset}"', html_src)

        # Server date inputs wired across index.html, app.js, and list_kit.js
        for el_id in (
            "browse-date-from",
            "browse-date-to",
            "browse-date-presets",
            "bio-l1-date-from",
            "bio-l1-date-to",
            "bio-l1-date-presets",
            "btn-bio-l1-batch-del",
            "sent-date-presets",
            "btn-browse-batch-snooze",
            "btn-browse-batch-dismiss",
        ):
            self.assertIn(f'id="{el_id}"', html_src, f"Missing #{el_id} in index.html")

        self.assertIn("date_from=${encodeURIComponent(dateFrom)}", app_src)
        self.assertIn("/static/list_kit.js", html_src)

        # Every admin list enhanced by AlfredListKit
        expected_enhanced = (
            "sent-items-tbody",
            "proactive-upcoming-tbody",
            "proactive-digests-tbody",
            "proactive-log-tbody",
            "inbox-dups-list",
            "kg-entities-tbody",
            "kg-relations-tbody",
            "persons-tbody",
            "match-sug-list",
            "contacts-discovery-tbody",
            "bio-samples-tbody",
            "bio-inbox-list",
            "sent-learn-tbody",
            "chat-scopes-tbody",
            "ignored-chats-tbody",
            "bf-sel-tbody",
            "cal-sources-tbody",
            "cal-events-tbody",
            "containers-tbody",
            "router-ex-tbody",
            "audit-vault-tbody",
            "audit-egress-tbody",
            "audit-actions-tbody",
            "audit-jobs-tbody",
        )
        for tid in expected_enhanced:
            self.assertIn(f'id="{tid}"', html_src, f"List #{tid} missing in index.html")
            self.assertIn(f'id: "{tid}"', kit_src, f"List #{tid} not enhanced in list_kit.js")

        # Key bulk API routes wired
        for api_path in (
            "/api/sentiment/bulk-override",
            "/api/bridges/chats/bulk-action",
            "/api/proactive/reminders/status",
            "/api/proactive/digests/status",
            "/api/kg/entity/merge",
            "/api/kg/duplicates/ignore",
            "/api/kg/entity/delete",
            "/api/kg/relation/delete",
            "/api/persons/merge",
            "/api/persons/delete",
            "/api/persons/link-contact",
            "/api/audio/biometrics/sample/reassign",
            "/api/audio/biometrics/sample/delete",
            "/api/audio/biometrics/inbox/assign",
            "/api/audio/biometrics/inbox/delete",
            "/api/calendars/source/test",
            "/api/calendars/source/delete",
            "/api/calendars/events/delete",
            "/api/docker/restart",
            "/api/router/examples/delete",
            "/api/sentiment/learning/delete",
        ):
            self.assertIn(api_path, kit_src, f"Missing bulk action API {api_path} in list_kit.js")


if __name__ == "__main__":
    unittest.main()
