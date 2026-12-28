"""Unit tests for Alfred Memory MCP Server and Workspace Admin Features.

Zero live Gemini calls, zero network calls, zero DB mutations (uses temporary dirs & mocks).
"""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.mcp_server import (
    MCP_RESOURCES_SCHEMA,
    MCP_TOOLS_SCHEMA,
    AlfredMemoryMCPServer,
    generate_mcp_token,
    normalize_mcp_config,
)
from orchestrator.sentiment import normalize_sentiment_model_config


class _FakeCursor:
    def __init__(self, pg: "_FakePg") -> None:
        self.pg = pg
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def execute(self, sql: str, params: Any = None) -> None:
        s = " ".join(sql.split())
        self.pg.executed.append((s, params))
        self.rowcount = 0
        if "SELECT label, COUNT(*) FROM router_training_examples" in s:
            counts: dict[str, int] = {}
            for r in self.pg.router_examples:
                counts[r["label"]] = counts.get(r["label"], 0) + 1
            self._rows = list(counts.items())
        elif "FROM router_training_examples" in s and s.startswith("SELECT id, query_text, label, source, ts"):
            self._rows = [
                (r["id"], r["query_text"], r["label"], r["source"], r["created_at"])
                for r in self.pg.router_examples
            ]
        elif s.startswith("DELETE FROM router_training_examples WHERE id = %s"):
            eid = int(params[0])
            hit = next((r for r in self.pg.router_examples if r["id"] == eid), None)
            if hit:
                self.pg.router_examples = [r for r in self.pg.router_examples if r["id"] != eid]
                self._rows = [(hit["query_text"], hit["label"])]
            else:
                self._rows = []
        elif "FROM kb_jobs" in s:
            self._rows = [
                ("hourly", "completed", dt.datetime.now(dt.timezone.utc), dt.datetime.now(dt.timezone.utc), {"l3": 2}),
            ]
        elif "FROM memory_l3 f" in s and "WHERE f.confirmed = FALSE" in s:
            self._rows = [
                (
                    f["fact_id"],
                    f["scope"],
                    f["category"],
                    f["confidence"],
                    f["content"],
                    f["fact_date"],
                )
                for f in self.pg.l3_facts
                if not f["confirmed"]
            ]
        elif s.startswith("INSERT INTO memory_l3"):
            self.pg.restored_l3.append(params)
            self.rowcount = 1
            self._rows = [(777,)]
        elif s.startswith("UPDATE memory_l3 SET confirmed = %s, confidence = %s WHERE fact_id = %s"):
            self.pg.unconfirmed_ids.append(int(params[2]))
            self.rowcount = 1
            self._rows = []
        elif "FROM messages_archive" in s and s.startswith("SELECT msg_id"):
            only_hh = "scope = 'HOUSEHOLD'" in s
            now_dt = dt.datetime(2026, 12, 26, 10, 0, tzinfo=dt.timezone.utc)
            all_msgs = [
                (1, "whatsapp", "Dom", "Marta", "marta", "HOUSEHOLD", "text", "Kup mleko", now_dt),
                (2, "whatsapp", "Praca", "Szef", None, "PRIVATE:przemek", "text", "Poufny projekt", now_dt),
            ]
            self._rows = [m for m in all_msgs if (not only_hh or m[5] == "HOUSEHOLD")]
        elif s.startswith("UPDATE messages_archive SET sender_person_id = %s"):
            self.pg.reassigned_msgs.append(params)
            self.rowcount = len(params[1])
            self._rows = []
        else:
            self._rows = []

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _FakePg:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.saved_l3: list[dict[str, Any]] = []
        self.restored_l3: list[Any] = []
        self.unconfirmed_ids: list[int] = []
        self.reassigned_msgs: list[Any] = []
        now = dt.datetime.now(dt.timezone.utc)
        self.router_examples = [
            {"id": 11, "query_text": "Włącz światło", "label": "LOCAL_HA", "source": "admin", "created_at": now},
            {"id": 12, "query_text": "Ile waży słoń", "label": "GEMINI_GENERAL", "source": "admin", "created_at": now},
        ]
        self.l3_facts = [
            {
                "fact_id": 101,
                "category": "events",
                "content": "Stara wizyta u mechanika sprzed dwóch miesięcy",
                "confidence": 0.65,
                "scope": "HOUSEHOLD",
                "flags": [],
                "confirmed": False,
                "fact_date": (now - dt.timedelta(days=75)).date(),
            },
            {
                "fact_id": 102,
                "category": "fact",
                "content": "👍",
                "confidence": 0.6,
                "scope": "HOUSEHOLD",
                "flags": [],
                "confirmed": False,
                "fact_date": now.date(),
            },
            {
                "fact_id": 103,
                "category": "fact",
                "content": "Romek lubi klocki drewniane i kolejki",
                "confidence": 0.98,
                "scope": "HOUSEHOLD",
                "flags": [],
                "confirmed": False,
                "fact_date": now.date(),
            },
            {
                "fact_id": 104,
                "category": "fact",
                "content": "Niskiej pewności szum z tła",
                "confidence": 0.30,
                "scope": "HOUSEHOLD",
                "flags": [],
                "confirmed": False,
                "fact_date": now.date(),
            },
        ]

    @contextmanager
    def _tx(self):
        yield _FakeCursor(self)

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        return [(r["query_text"], r["label"], r["source"]) for r in self.router_examples]

    def save_l3_fact_candidate(self, **kwargs: Any) -> int:
        self.saved_l3.append(kwargs)
        return 777

    def admin_kg_graph(self, *, include_vaults: bool = False, limit: int = 400) -> dict[str, Any]:
        nodes = [
            {"entity_id": 1, "name": "Przemek", "kind": "person", "scope": "HOUSEHOLD", "aliases": ["Przemysław"]},
            {"entity_id": 2, "name": "Romek", "kind": "person", "scope": "HOUSEHOLD", "aliases": []},
        ]
        edges = [
            {"relation_id": 10, "subject_name": "Przemek", "predicate": "ojciec", "object_name": "Romek", "scope": "HOUSEHOLD"},
        ]
        if include_vaults:
            nodes.append({"entity_id": 3, "name": "TajnyNotatnik", "kind": "object", "scope": "PRIVATE:przemek", "aliases": []})
        return {"nodes": nodes, "edges": edges}

    def admin_kg_entity_facts(self, entity_id: int, *, include_vaults: bool = False, limit: int = 12) -> list[dict[str, Any]]:
        facts = [{"id": 103, "content": "Romek lubi klocki drewniane", "category": "fact", "scope": "HOUSEHOLD", "flags": []}]
        if include_vaults:
            facts.append({"id": 999, "content": "Sekret Przemka", "category": "fact", "scope": "PRIVATE:przemek", "flags": ["SECRET"]})
        return facts

    def admin_browse_messages(self, **kwargs: Any) -> list[dict[str, Any]]:
        inc_v = bool(kwargs.get("include_vaults"))
        rows = [
            {
                "msg_id": 1,
                "platform": "whatsapp",
                "chat_name": "Dom",
                "sender_name": "Marta",
                "content": "Kup mleko",
                "scope": "HOUSEHOLD",
                "sent_at": "2026-12-26T10:00:00+00:00",
            },
        ]
        if inc_v:
            rows.append(
                {
                    "msg_id": 2,
                    "platform": "whatsapp",
                    "chat_name": "Praca",
                    "sender_name": "Szef",
                    "content": "Poufny projekt",
                    "scope": "PRIVATE:przemek",
                    "sent_at": "2026-12-26T11:00:00+00:00",
                }
            )
        return rows


class _FakeCtx:
    def __init__(self, tmpdir: Path) -> None:
        self.debug_mode = False
        self.pg = _FakePg()
        self.embedder = None
        self.hot_cache = None
        self.retriever = None
        self.privacy_store = None
        self.proactive_monitor = None
        self.sentiment = None
        self.classifier = None
        self.persons_saved: list[dict[str, Any]] = []
        self._mcp_cfg = normalize_mcp_config(
            {"enabled": True, "read_only": False, "allow_vaults": False, "token": "alfred_mcp_test_secret_123456"}
        )
        self.ext = AdminExtensions(self)
        self.ext._safety_snapshots_dir = lambda: tmpdir / "_safety_snapshots"  # type: ignore[method-assign]
        # Intercept bulk_inbox_facts_action on ext for hygiene execution test
        self._install_fake_bulk()

    def _install_fake_bulk(self) -> None:
        def _fake_bulk(*, action: str, dry_run: bool = False, fact_ids: list[int] | None = None, **kwargs: Any) -> dict[str, Any]:
            id_set = set(fact_ids or [])
            if action == "delete" and id_set:
                deleted = [f for f in self.pg.l3_facts if f["fact_id"] in id_set]
                snap = self.ext.save_safety_snapshot(
                    kind="l3_bulk_delete",
                    label=f"Test delete ({len(deleted)})",
                    payload={"facts": deleted},
                )
                self.pg.l3_facts = [f for f in self.pg.l3_facts if f["fact_id"] not in id_set]
                return {"ok": True, "affected_count": len(deleted), "undo_snapshot_id": snap["snapshot_id"]}
            if action == "confirm" and id_set:
                matched = [f for f in self.pg.l3_facts if f["fact_id"] in id_set]
                snap = self.ext.save_safety_snapshot(
                    kind="l3_bulk_confirm",
                    label=f"Test confirm ({len(matched)})",
                    payload={"facts": [{"fact_id": f["fact_id"], "confirmed": False, "confidence": f["confidence"]} for f in matched]},
                )
                for f in matched:
                    f["confirmed"] = True
                return {"ok": True, "affected_count": len(matched), "undo_snapshot_id": snap["snapshot_id"]}
            return {"ok": True, "affected_count": 0, "undo_snapshot_id": None}

        self.ext.bulk_inbox_facts_action = _fake_bulk  # type: ignore[method-assign]

    def get_effective_mcp_config(self) -> dict[str, Any]:
        return dict(self._mcp_cfg)

    def memory_stats(self) -> dict[str, Any]:
        return {
            "vaults_accessible": self.debug_mode,
            "l1": {"total": 12},
            "l2": {"total": 4},
            "l3": {"total": len(self.pg.l3_facts)},
            "kg": {"entities": 2, "relations": 1},
        }

    def list_persons_overview(self) -> dict[str, Any]:
        return {
            "persons": [
                {
                    "person_id": "przemek",
                    "display_name": "Przemek",
                    "relation": "domownik",
                    "voice_access": "full",
                    "phone_number": "+48665763670",
                    "phone_numbers": ["+48665763670"],
                    "messenger_ids": [],
                    "messenger_names": [],
                    "aliases": ["Przemysław"],
                    "kg_entity_id": 1,
                    "message_counts": {"total": 5, "whatsapp": 5, "messenger": 0, "signal": 0},
                }
            ]
        }

    def biometrics_status(self) -> dict[str, Any]:
        return {
            "profiles_by_id": {"przemek": {"samples_count": 3, "updated_at": "2026-12-26T12:00:00Z"}},
            "wav_samples": [{"person_id": "przemek", "sample_id": "s1", "label": "salon", "duration_s": 4.2}],
        }

    def get_sentiment_overview(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "summary": {"avg_score": 0.42, "total_threads": 3, "positive_pct": 67, "negative_pct": 0},
            "descriptive_summary": {"headline": "Spokojny tydzień", "narrative": "Przeważa dobry nastrój."},
            "threads": [{"chat_name": "Dom", "score": 0.5, "label": "positive", "msg_count": 4}],
        }

    def save_person_from_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        self.persons_saved.append(body)
        return {"ok": True}


class TestMcpServerAndWorkspaceFeatures(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = _FakeCtx(Path(self._tmp.name))
        self.mcp = AlfredMemoryMCPServer(self.ctx, config_provider=self.ctx.get_effective_mcp_config)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mcp_protocol_initialize_tools_resources_and_auth(self) -> None:
        self.assertTrue(generate_mcp_token().startswith("alfred_mcp_"))
        self.assertEqual(len(MCP_TOOLS_SCHEMA), 11)
        self.assertEqual(len(MCP_RESOURCES_SCHEMA), 6)

        # Bearer authentication (constant-time)
        ok, _ = self.mcp.check_auth({"Authorization": "Bearer alfred_mcp_test_secret_123456"})
        self.assertTrue(ok)
        ok_hdr, _ = self.mcp.check_auth({"X-Alfred-MCP-Token": "alfred_mcp_test_secret_123456"})
        self.assertTrue(ok_hdr)
        bad, _ = self.mcp.check_auth({"Authorization": "Bearer wrong-token"})
        self.assertFalse(bad)
        miss, _ = self.mcp.check_auth({})
        self.assertFalse(miss)

        # initialize + tools/list + resources/list + resources/read
        init_res = self.mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "alfred-memory")

        tools_res = self.mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in tools_res["result"]["tools"]]
        self.assertIn("alfred_search_memory", tool_names)
        self.assertIn("alfred_remember_fact", tool_names)
        self.assertIn("alfred_create_calendar_event", tool_names)
        self.assertIn("alfred_shopping_list", tool_names)
        self.assertIn("alfred_expenses", tool_names)
        self.assertEqual(len(tool_names), 11)

        res_list = self.mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        uris = [r["uri"] for r in res_list["result"]["resources"]]
        self.assertIn("alfred://memory/stats", uris)
        self.assertIn("alfred://shopping/list", uris)
        self.assertIn("alfred://expenses/summary", uris)

        read_stats = self.mcp.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "alfred://memory/stats"}}
        )
        self.assertIn("contents", read_stats["result"])
        self.assertIn('"vaults_accessible": false', read_stats["result"]["contents"][0]["text"])

    def test_mcp_vault_isolation_and_read_only_enforcement(self) -> None:
        # Vaults disabled by default -> search_chats MUST NOT leak PRIVATE:* rows
        chat_res = self.mcp.call_tool("alfred_search_chats", {"query": "", "limit": 10})
        self.assertFalse(chat_res["isError"])
        sc = chat_res["structuredContent"]
        self.assertFalse(sc["vaults_included"])
        self.assertEqual(len(sc["messages"]), 1)
        self.assertEqual(sc["messages"][0]["scope"], "HOUSEHOLD")

        # KG neighbors MUST NOT expose PRIVATE:przemek facts when allow_vaults=False
        kg_res = self.mcp.call_tool("alfred_kg_neighbors", {"entity": "Przemek", "depth": 1})
        self.assertFalse(kg_res["isError"])
        kg_sc = kg_res["structuredContent"]
        self.assertEqual(len(kg_sc["linked_facts"]), 1)
        self.assertNotIn("Sekret", kg_sc["linked_facts"][0]["content"])

        # Remember fact works in RW mode & forces HOUSEHOLD scope
        rem_ok = self.mcp.call_tool(
            "alfred_remember_fact",
            {"content": "Wizyty u dentysty robimy na Mokotowie", "category": "health"},
        )
        self.assertFalse(rem_ok["isError"], rem_ok["content"][0]["text"])
        self.assertEqual(rem_ok["structuredContent"]["scope"], "HOUSEHOLD")
        self.assertEqual(self.ctx.pg.saved_l3[-1]["scope"], "HOUSEHOLD")
        self.assertEqual(self.ctx.pg.saved_l3[-1]["source"], "mcp_client")

        # Enable Read-Only -> remember_fact MUST be blocked AND write-only tools hidden from tools/list
        self.ctx._mcp_cfg["read_only"] = True
        ro_tools = [t["name"] for t in self.mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 99, "method": "tools/list"})["result"]["tools"]]
        self.assertNotIn("alfred_remember_fact", ro_tools)
        self.assertNotIn("alfred_create_calendar_event", ro_tools)
        rem_blocked = self.mcp.call_tool("alfred_remember_fact", {"content": "Próba zapisu w trybie RO"})
        self.assertTrue(rem_blocked["isError"])
        self.assertIn("Read-Only", rem_blocked["content"][0]["text"])

        # Disabled MCP server fails auth cleanly
        self.ctx._mcp_cfg["enabled"] = False
        ok_dis, reason_dis = self.mcp.check_auth({"Authorization": "Bearer alfred_mcp_test_secret_123456"})
        self.assertFalse(ok_dis)
        self.assertIn("wyłączony", reason_dis)

        # Audit trail recorded calls
        self.assertGreaterEqual(len(self.mcp.audit_log()), 4)

    def test_person_360_schedule_and_router_examples(self) -> None:
        p360 = self.ctx.ext.get_person_360("przemek")
        self.assertTrue(p360["found"])
        self.assertEqual(p360["person"]["person_id"], "przemek")
        self.assertTrue(p360["biometrics"]["enrolled"])
        self.assertEqual(p360["kg"]["entity"]["name"], "Przemek")
        self.assertEqual(p360["sentiment"]["summary"]["avg_score"], 0.42)

        sched = self.ctx.ext.get_schedule_overview()
        self.assertIn("priority", sched)
        self.assertEqual(len(sched["schedules"]), 7)
        self.assertTrue(any(s["id"] == "sentiment_weekly_digest" for s in sched["schedules"]))
        self.assertTrue(any(s["id"] == "ereceipts_sync" for s in sched["schedules"]))

        ex_before = self.ctx.ext.list_router_examples()
        self.assertEqual(ex_before["total"], 2)
        del_res = self.ctx.ext.delete_router_example(11)
        self.assertTrue(del_res["ok"])
        self.assertEqual(del_res["deleted_id"], 11)
        self.assertEqual(len(self.ctx.pg.router_examples), 1)

    def test_inbox_hygiene_dry_run_execute_and_safety_undo(self) -> None:
        saved = self.ctx.ext.save_inbox_hygiene_rules(
            {
                "reject_stale_events_enabled": True,
                "stale_events_days": 45,
                "stale_events_max_conf": 0.78,
                "reject_low_conf_enabled": True,
                "reject_low_conf_below": 0.45,
                "reject_system_noise_enabled": True,
                "auto_confirm_high_conf_enabled": True,
                "auto_confirm_min_conf": 0.96,
            }
        )
        self.assertTrue(saved["ok"])

        # Dry run matches: #101 (stale event), #102 (noise), #104 (low conf) to delete; #103 (0.98) to confirm
        dry = self.ctx.ext.run_inbox_hygiene(dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["delete_count"], 3)
        self.assertEqual(dry["confirm_count"], 1)

        # Execute creates safety undo snapshots
        exec_res = self.ctx.ext.run_inbox_hygiene(dry_run=False)
        self.assertFalse(exec_res["dry_run"])
        self.assertEqual(exec_res["deleted"], 3)
        self.assertEqual(exec_res["confirmed"], 1)
        self.assertEqual(len(exec_res["undo_snapshot_ids"]), 2)

        snaps = self.ctx.ext.list_safety_snapshots(limit=10)
        self.assertEqual(len(snaps), 2)

        # Undo delete snapshot -> re-inserts 3 deleted L3 facts
        del_snap = next(s for s in snaps if s["kind"] == "l3_bulk_delete")
        undo_del = self.ctx.ext.undo_safety_snapshot(del_snap["snapshot_id"])
        self.assertTrue(undo_del["ok"])
        self.assertEqual(undo_del["restored"], 3)
        self.assertEqual(len(self.ctx.pg.restored_l3), 3)

        # Undo confirm snapshot -> resets confirmed=FALSE
        conf_snap = next(s for s in snaps if s["kind"] == "l3_bulk_confirm")
        undo_conf = self.ctx.ext.undo_safety_snapshot(conf_snap["snapshot_id"])
        self.assertTrue(undo_conf["ok"])
        self.assertIn(103, self.ctx.pg.unconfirmed_ids)

    def test_safety_undo_for_person_merge_and_sentiment_weekly_config(self) -> None:
        snap = self.ctx.ext.save_safety_snapshot(
            kind="person_merge",
            label="Scalenie duplikatu → Przemek",
            payload={
                "source_person": {"person_id": "przemek_dup", "display_name": "Przemek WA", "relation": "znajomy"},
                "target_person": {"person_id": "przemek", "display_name": "Przemek", "relation": "domownik"},
                "moved_msg_ids": [501, 502],
            },
        )
        res = self.ctx.ext.undo_safety_snapshot(snap["snapshot_id"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["restored"], 2)
        self.assertEqual({p["person_id"] for p in self.ctx.persons_saved}, {"przemek_dup", "przemek"})
        self.assertEqual(len(self.ctx.pg.reassigned_msgs), 1)

        cfg = normalize_sentiment_model_config({"weekly_digest_enabled": True})
        self.assertTrue(cfg["weekly_digest_enabled"])
        cfg_def = normalize_sentiment_model_config({})
        self.assertFalse(cfg_def["weekly_digest_enabled"])


if __name__ == "__main__":
    unittest.main()
