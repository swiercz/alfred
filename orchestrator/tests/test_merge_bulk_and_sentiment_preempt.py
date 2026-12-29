"""Unit tests for:
1. Manual contact merge in Person Directory (`merge_persons` + voiceprint transfer + guards)
2. Filtered bulk approve/reject for L3 facts (`get_knowledge_inbox` + `bulk_inbox_facts_action`)
3. Sentiment model config (primary / fallback / policy) + true mid-flight preemption by critical path & dreaming
"""

from __future__ import annotations

import contextlib
import datetime as dt
import http.server
import json
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.llm_client import LocalLLMClient
from orchestrator.persons import PersonProfile, PersonRegistry
from orchestrator.priority_guard import PriorityGuard, SentimentPreemptedError
from orchestrator.sentiment import (
    SentimentEngine,
    generate_gemma_narrative_summary,
    load_sentiment_model_config,
    normalize_sentiment_model_config,
    resolve_sentiment_model_chain,
)
from orchestrator.storage import PostgresStore


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def set(self, k: str, v: str) -> None:
        self.kv[k] = str(v)

    def setex(self, k: str, _ttl: int, v: str) -> None:
        self.kv[k] = str(v)

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    def keys(self, pattern: str) -> list[str]:
        pref = pattern.rstrip("*")
        return [k for k in self.kv if k.startswith(pref)]

    def mget(self, keys: list[str]) -> list[str | None]:
        return [self.kv.get(k) for k in keys]


class _FakeL3Cursor:
    """In-memory SQL interpreter for the specific L3 inbox & bulk queries in `AdminExtensions`."""

    def __init__(self, facts: list[dict[str, Any]]) -> None:
        self.facts = facts
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount: int = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        s = " ".join(sql.split())
        self._rows = []
        self.rowcount = 0

        if s.startswith("SELECT COUNT(*) FROM memory_l3 WHERE confirmed = FALSE"):
            allow_v = "AND scope = 'HOUSEHOLD'" not in s
            cnt = sum(1 for f in self.facts if not f["confirmed"] and (allow_v or (f["scope"] == "HOUSEHOLD" and "SECRET" not in f["flags"])))
            self._rows = [(cnt,)]
            return

        if s.startswith("SELECT DISTINCT LOWER(category) FROM memory_l3"):
            allow_v = "AND scope = 'HOUSEHOLD'" not in s
            cats = sorted({f["category"].lower() for f in self.facts if not f["confirmed"] and (allow_v or (f["scope"] == "HOUSEHOLD" and "SECRET" not in f["flags"]))})
            self._rows = [(c,) for c in cats]
            return

        if s.startswith("SELECT COUNT(*) FROM memory_l3 f WHERE "):
            matched = self._filter_facts(s, params)
            self._rows = [(len(matched),)]
            return

        if s.startswith("SELECT f.fact_id, f.scope, f.flags"):
            lim = int(params[-1])
            matched = self._filter_facts(s, params[:-1])[:lim]
            self._rows = [
                (
                    f["fact_id"], f["scope"], f["flags"], f["owner_id"], f["category"],
                    f["content"], f["source"], f["confidence"], f["created_at"], True,
                    f["fact_date"], f["fact_date_source"], f["source_occurred_at"],
                )
                for f in matched
            ]
            return

        if s.startswith("SELECT f.fact_id, f.scope, f.category, f.confidence, f.content"):
            matched = self._filter_facts(s, params)
            self._rows = [
                (
                    f["fact_id"], f["scope"], f["category"], f["confidence"],
                    f["content"], f["fact_date"], f["fact_date_source"],
                )
                for f in matched
            ]
            return

        if s.startswith("UPDATE memory_l3 SET confirmed = TRUE"):
            ids = set(params[0])
            n = 0
            for f in self.facts:
                if f["fact_id"] in ids:
                    f["confirmed"] = True
                    f["confidence"] = max(float(f["confidence"]), 0.95)
                    n += 1
            self.rowcount = n
            return

        if s.startswith("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)"):
            ids = set(params[0])
            before = len(self.facts)
            self.facts[:] = [f for f in self.facts if f["fact_id"] not in ids]
            self.rowcount = before - len(self.facts)
            return

        if s.startswith("SELECT COUNT(*), COUNT(*) FILTER"):
            self._rows = [(0, 0)]
            return

        self._rows = []

    def _filter_facts(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        where_part = sql.split("WHERE ", 1)[1].split(" ORDER BY ", 1)[0]
        p_idx = 0
        out = list(self.facts)

        if "f.scope = 'HOUSEHOLD' AND NOT ('SECRET' = ANY(f.flags))" in where_part:
            out = [f for f in out if f["scope"] == "HOUSEHOLD" and "SECRET" not in f["flags"]]
        if "f.confirmed = FALSE" in where_part:
            out = [f for f in out if not f["confirmed"]]
        elif "f.confirmed = TRUE" in where_part:
            out = [f for f in out if f["confirmed"]]
        if "FALSE" in where_part and "f.confirmed = FALSE" not in where_part:
            return []

        if "f.fact_id = ANY(%s)" in where_part:
            ids = set(params[p_idx]); p_idx += 1
            out = [f for f in out if f["fact_id"] in ids]
        else:
            if "f.scope = %s" in where_part:
                sc = params[p_idx]; p_idx += 1
                out = [f for f in out if f["scope"] == sc]
            if "LOWER(f.category) = %s" in where_part:
                cat = params[p_idx]; p_idx += 1
                out = [f for f in out if f["category"].lower() == cat]
            if "LOWER(COALESCE(f.fact_date_source, 'created')) = %s" in where_part:
                ds = params[p_idx]; p_idx += 1
                out = [f for f in out if f["fact_date_source"].lower() == ds]
            if ") >= %s" in where_part:
                d0 = params[p_idx]; p_idx += 1
                out = [f for f in out if f["fact_date"] >= d0]
            if ") <= %s" in where_part:
                d1 = params[p_idx]; p_idx += 1
                out = [f for f in out if f["fact_date"] <= d1]
            if "f.confidence >= %s" in where_part:
                mc = float(params[p_idx]); p_idx += 1
                out = [f for f in out if float(f["confidence"]) >= mc]
            if "f.confidence <= %s" in where_part:
                xc = float(params[p_idx]); p_idx += 1
                out = [f for f in out if float(f["confidence"]) <= xc]
            if "f.content ILIKE %s" in where_part:
                like = str(params[p_idx]).strip("%").lower(); p_idx += 3
                out = [f for f in out if like in f["content"].lower() or like in f["source"].lower()]

        out.sort(key=lambda x: (x["fact_date"], x["created_at"]), reverse=True)
        return out

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakePgForBulk:
    def __init__(self, facts: list[dict[str, Any]]) -> None:
        self.facts = facts

    @contextlib.contextmanager
    def _tx(self):
        yield _FakeL3Cursor(self.facts)


class _FakeCtxForBulk:
    def __init__(self, facts: list[dict[str, Any]], *, debug_mode: bool = False) -> None:
        self.pg = _FakePgForBulk(facts)
        self.debug_mode = debug_mode
        self.hot_cache = None


class BulkL3FactsTests(unittest.TestCase):
    def _sample_facts(self) -> list[dict[str, Any]]:
        now = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)
        return [
            {
                "fact_id": 1, "scope": "HOUSEHOLD", "flags": [], "owner_id": "przemek", "category": "event",
                "content": "Stare zebranie w przedszkolu z zeszłego roku", "source": "wa",
                "confidence": 0.60, "confirmed": False, "created_at": now,
                "fact_date": dt.date(2025, 9, 10), "fact_date_source": "source", "source_occurred_at": now,
            },
            {
                "fact_id": 2, "scope": "HOUSEHOLD", "flags": [], "owner_id": "marta", "category": "health",
                "content": "Romek ma alergię na orzechy", "source": "voice",
                "confidence": 0.92, "confirmed": False, "created_at": now,
                "fact_date": dt.date(2026, 12, 20), "fact_date_source": "semantic", "source_occurred_at": now,
            },
            {
                "fact_id": 3, "scope": "PRIVATE:przemek", "flags": ["SECRET"], "owner_id": "przemek", "category": "event",
                "content": "Prezent niespodzianka dla Marty", "source": "wa",
                "confidence": 0.55, "confirmed": False, "created_at": now,
                "fact_date": dt.date(2025, 11, 1), "fact_date_source": "source", "source_occurred_at": now,
            },
            {
                "fact_id": 4, "scope": "HOUSEHOLD", "flags": [], "owner_id": "przemek", "category": "fact",
                "content": "Auto ma przegląd w styczniu", "source": "voice",
                "confidence": 0.88, "confirmed": False, "created_at": now,
                "fact_date": dt.date(2026, 12, 25), "fact_date_source": "source", "source_occurred_at": now,
            },
        ]

    def test_filtered_bulk_approve_and_reject_by_effective_date_respects_vaults(self) -> None:
        import tempfile
        from pathlib import Path

        facts = self._sample_facts()
        ctx_norm = _FakeCtxForBulk(facts, debug_mode=False)
        with tempfile.TemporaryDirectory() as td:
            ext = AdminExtensions(ctx_norm)
            ext._safety_snapshots_dir = lambda: Path(td) / "_safety_snapshots"  # type: ignore[method-assign]

            # Filter by effective date <= 2025-12-31 in normal mode: only fact #1 (fact #3 is PRIVATE:przemek!)
            inb = ext.get_knowledge_inbox(fact_date_to="2025-12-31")
            self.assertEqual(inb["unconfirmed_total_all"], 3)
            self.assertEqual(inb["unconfirmed_total_matching"], 1)
            self.assertEqual([f["fact_id"] for f in inb["unconfirmed_l3"]], [1])

            # Dry-run reject older than 2025-12-31
            dry = ext.bulk_inbox_facts_action(action="delete", dry_run=True, filters={"fact_date_to": "2025-12-31"})
            self.assertEqual(dry["matched_count"], 1)
            self.assertEqual(dry["date_min"], "2025-09-10")
            self.assertEqual(len(facts), 4)  # untouched!

            # Execute reject -> deletes ONLY #1, vault #3 remains untouched!
            res_del = ext.bulk_inbox_facts_action(action="delete", dry_run=False, filters={"fact_date_to": "2025-12-31"})
            self.assertEqual(res_del["affected_count"], 1)
            self.assertEqual([f["fact_id"] for f in facts], [2, 3, 4])

            # Bulk confirm high-confidence (>= 0.85) recent facts (>= 2026-12-01)
            res_ok = ext.bulk_inbox_facts_action(
                action="confirm",
                dry_run=False,
                filters={"fact_date_from": "2026-12-01", "min_confidence": 0.85},
            )
            self.assertEqual(res_ok["affected_count"], 2)
            by_id = {f["fact_id"]: f for f in facts}
            self.assertTrue(by_id[2]["confirmed"])
            self.assertTrue(by_id[4]["confirmed"])
            self.assertFalse(by_id[3]["confirmed"])


class ManualPersonMergeTests(unittest.TestCase):
    def test_merge_persons_guards_and_lossless_profile_combine(self) -> None:
        reg = PersonRegistry()
        reg.add(
            PersonProfile(
                person_id="przemek", display_name="Przemek", voice_access="full", relation="domownik",
                grammatical_gender="m", name_forms={"W": "Przemku"}, phone_number="+48665763670",
                messenger_names=("Przemysław Świercz",),
            )
        )
        reg.add(
            PersonProfile(
                person_id="michal_wa", display_name="Michał (WA)", voice_access="none", relation="znajomy",
                grammatical_gender="m", name_forms={}, phone_number="+48500111222",
                whatsapp_ids=("lid-999111",), notes="z WhatsAppa",
            )
        )
        reg.add(
            PersonProfile(
                person_id="michal", display_name="Michał Stańczyk", voice_access="basic", relation="znajomy",
                grammatical_gender="m", name_forms={"W": "Michale"},
                messenger_ids=("100000685786816",), messenger_names=("Michał Stańczyk",), notes="kolega",
            )
        )

        executed_sql: list[tuple[str, tuple[Any, ...]]] = []

        class _Cur:
            def __init__(self) -> None:
                self.rowcount = 0
                self._rows: list[tuple[Any, ...]] = []

            def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
                s = " ".join(sql.split())
                executed_sql.append((s, params))
                self._rows = []
                self.rowcount = 0
                if s.startswith("SELECT COUNT(*) FROM messages_archive"):
                    self._rows = [(7,)]
                elif s.startswith("SELECT COUNT(*) FROM memory_l1"):
                    self._rows = [(2,)]
                elif s.startswith("SELECT COUNT(*) FROM memory_l2"):
                    self._rows = [(1,)]
                elif s.startswith("SELECT COUNT(*) FROM memory_l3"):
                    self._rows = [(1,)]
                elif s.startswith("SELECT COUNT(*) FROM sentiment_records"):
                    self._rows = [(5,)]
                elif s.startswith("SELECT COUNT(*) FROM sentiment_threads"):
                    self._rows = [(2,)]
                elif s.startswith("UPDATE messages_archive"):
                    self.rowcount = 7
                elif s.startswith("UPDATE memory_l1"):
                    self._rows = [("l2:biuro:abc",), ("l2:biuro:abc",)]
                elif s.startswith("UPDATE sentiment_records"):
                    self.rowcount = 5
                elif s.startswith("DELETE FROM persons"):
                    self.rowcount = 1

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

        pg = object.__new__(PostgresStore)
        pg.load_persons = lambda: reg  # type: ignore[method-assign]

        @contextlib.contextmanager
        def _fake_tx():
            yield _Cur()

        pg._tx = _fake_tx  # type: ignore[method-assign]

        # Guard: primary owner cannot be the deleted source
        with self.assertRaises(PermissionError):
            pg.merge_persons(source_person_id="przemek", target_person_id="michal", dry_run=True)

        # Guard: cannot merge same person
        with self.assertRaises(ValueError):
            pg.merge_persons(source_person_id="michal", target_person_id="michal", dry_run=True)

        # Dry run preview
        dry = pg.merge_persons(source_person_id="michal_wa", target_person_id="michal", dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["counts"]["messages_archive"], 7)
        self.assertEqual(dry["counts"]["sentiment_records"], 5)
        self.assertEqual(dry["merged_preview"]["phone_number"], "+48500111222")
        self.assertIn("lid-999111", dry["merged_preview"]["whatsapp_ids"])
        self.assertIn("100000685786816", dry["merged_preview"]["messenger_ids"])
        # PersonProfile automatically strips "(WA)" bridge suffix when normalizing aliases
        self.assertIn("Michał", dry["merged_preview"]["aliases"])

        # Real execution
        res = pg.merge_persons(source_person_id="michal_wa", target_person_id="michal", dry_run=False, merge_kg=False)
        self.assertFalse(res["dry_run"])
        self.assertEqual(res["updated"]["messages_archive"], 7)
        self.assertEqual(res["updated"]["memory_l1"], 2)
        self.assertEqual(res["updated"]["sentiment_records"], 5)
        self.assertIn("z WhatsAppa", res["person"]["notes"])
        self.assertTrue(any(s.startswith("DELETE FROM persons") and p == ("michal_wa",) for s, p in executed_sql))


class SentimentModelConfigAndPreemptionTests(unittest.TestCase):
    def test_model_config_policies_and_redis_roundtrip(self) -> None:
        r = _FakeRedis()
        cfg_both = normalize_sentiment_model_config(
            {"primary_model": "gemma", "fallback_model": "bocian", "model_policy": "primary_with_fallback"}
        )
        self.assertEqual(resolve_sentiment_model_chain(cfg_both), ["gemma", "bocian"])

        cfg_prim = normalize_sentiment_model_config(
            {"primary_model": "bocian", "fallback_model": "gemma", "model_policy": "primary_only"}
        )
        self.assertEqual(resolve_sentiment_model_chain(cfg_prim), ["bocian"])

        cfg_fb = normalize_sentiment_model_config(
            {"primary_model": "gemma", "fallback_model": "e5_lexicon", "model_policy": "fallback_only"}
        )
        self.assertEqual(resolve_sentiment_model_chain(cfg_fb), ["e5_lexicon"])

        r.set("alfred:config:sentiment", json.dumps(cfg_prim))
        loaded = load_sentiment_model_config(r)
        self.assertEqual(loaded["primary_model"], "bocian")
        self.assertEqual(loaded["model_policy"], "primary_only")

    def test_priority_guard_cross_container_redis_and_midflight_http_abort(self) -> None:
        r = _FakeRedis()
        guard_orch = PriorityGuard(redis_client=r, source="orchestrator")
        guard_admin = PriorityGuard(redis_client=r, source="admin-ui")

        # Slow mock llama-server that sleeps 4s before replying
        started_ev = threading.Event()

        class _SlowHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                started_ev.set()
                time.sleep(4.0)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"choices":[{"message":{"content":"{}"}}]}')
                except OSError:
                    pass

            def log_message(self, format: str, *args: Any) -> None:
                pass

        srv = socketserver.TCPServer(("127.0.0.1", 0), _SlowHandler)
        port = srv.server_address[1]
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()

        try:
            client = LocalLLMClient(continuous_url=f"http://127.0.0.1:{port}", vision_url=f"http://127.0.0.1:{port}")

            # Trigger critical lease from "orchestrator" container 0.25s after HTTP request begins
            def _trigger_critical() -> None:
                started_ev.wait(timeout=2.0)
                time.sleep(0.15)
                with guard_orch.critical_lease("voice:salon"):
                    time.sleep(0.6)

            t_crit = threading.Thread(target=_trigger_critical, daemon=True)
            t_crit.start()

            t0 = time.monotonic()
            with self.assertRaises(SentimentPreemptedError) as ctx:
                client.post_chat_interruptible(
                    f"http://127.0.0.1:{port}",
                    {"messages": [{"role": "user", "content": "test"}]},
                    should_abort=lambda: guard_admin.is_preempted(),
                    abort_reason_fn=lambda: (guard_admin.status().reason or "critical_path", "głos"),
                    poll_interval=0.05,
                )
            elapsed = time.monotonic() - t0
            self.assertEqual(ctx.exception.reason, "critical_path")
            self.assertLess(elapsed, 1.5, f"Expected immediate mid-flight abort <1.5s, took {elapsed:.2f}s")
            t_crit.join(timeout=2.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_narrative_fallback_and_backfill_yield_resume_on_dreaming(self) -> None:
        guard = PriorityGuard(source="test")
        calls: list[str] = []

        class _MockLLM:
            def run_skill_interruptible(self, skill_name, inputs, *, slot_override=None, should_abort=None, abort_reason_fn=None, **kw):
                calls.append(str(slot_override))
                if should_abort and should_abort():
                    raise SentimentPreemptedError("dreaming", "L2->L3")
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "headline": "Spokojny tydzień",
                                        "atmosphere_label": "Pogodny",
                                        "summary_narrative": "W większości ciepłe rozmowy.",
                                        "highlights_positive": ["Wsparcie"],
                                        "tension_sources": [],
                                        "communication_dynamics": "Stabilna",
                                        "recommendations": [],
                                    }
                                )
                            }
                        }
                    ]
                }

        overview = {
            "summary": {
                "total": 4, "threads_total": 4, "messages_total": 12, "unit": "threads",
                "avg_score": 0.35, "mood_index_0_100": 68, "positive_cnt": 3, "neutral_cnt": 1, "negative_cnt": 0,
                "positive_pct": 75.0, "neutral_pct": 25.0, "negative_pct": 0.0,
            },
            "by_category": [], "by_speaker": [], "by_chat": [], "timeline": [],
            "samples_for_report": {"positive_threads": [], "negative_threads": [], "recent_threads": []},
        }

        # While dreaming is active, Gemma (primary) is blocked -> fallback_model policy seamlessly uses Bocian!
        cfg_fb = {
            "primary_model": "gemma",
            "fallback_model": "bocian",
            "model_policy": "primary_with_fallback",
            "preempt_on_critical": True,
            "preempt_on_dreaming": True,
            "preempt_action": "fallback_model",
        }
        with guard.dreaming_lease("hourly_l3"):
            rep = generate_gemma_narrative_summary(
                llm=_MockLLM(),
                category="all",
                days=30,
                overview=overview,
                model_config=cfg_fb,
                priority_guard=guard,
            )
        self.assertEqual(calls, ["continuous"])  # skipped night/gemma, ran continuous/bocian!
        self.assertTrue(rep["preempted"])
        self.assertEqual(rep["preempted_by"], "dreaming")
        self.assertTrue(rep["fallback_used"])
        self.assertIn("bocian", rep["model_used"].lower())

        # Live score_pending yields immediately while dreaming is active
        class _MinPg:
            def fetch_pending_sentiment_channels(self, **kw):
                return [{"source_kind": "message", "platform": "whatsapp", "channel_key": "c1", "chat_name": "Test"}]

            def fetch_sentiment_channel_items(self, **kw):
                return [
                    {
                        "source_kind": "message", "source_id": 1, "platform": "whatsapp",
                        "chat_id": "c1", "canonical_chat_id": "c1", "chat_name": "Test",
                        "is_group": False, "speaker_id": "przemek", "speaker_name": "Przemek",
                        "scope": "HOUSEHOLD", "occurred_at": dt.datetime.now(dt.timezone.utc),
                        "text": "Super dzień, dziękuję bardzo!",
                    }
                ]

            def upsert_sentiment_threads(self, rows, **kw):
                return len(rows)

            def upsert_sentiment_records(self, rows):
                return len(rows)

        eng = SentimentEngine(pg=_MinPg(), priority_guard=guard)
        with guard.dreaming_lease("nightly"):
            live_res = eng.score_pending(limit=20)
        self.assertTrue(live_res["preempted"])
        self.assertEqual(live_res["preempted_by"], "dreaming")
        self.assertEqual(live_res["scored"], 0)

        # Backfill with yield_and_resume pauses during dreaming and resumes cleanly once dreaming ends!
        pauses_seen: list[str] = []

        def _brief_dreaming() -> None:
            with guard.dreaming_lease("l1_to_l2"):
                time.sleep(0.35)

        t_drm = threading.Thread(target=_brief_dreaming, daemon=True)
        t_drm.start()
        time.sleep(0.05)  # ensure lease is active when run_backfill starts
        bf_res = eng.run_backfill(
            model_config={"preempt_action": "yield_and_resume", "preempt_on_dreaming": True},
            progress_cb=lambda p: pauses_seen.append(str(p.get("paused_by"))) if p.get("paused_by") else None,
        )
        t_drm.join(timeout=2.0)
        self.assertGreaterEqual(bf_res["preempt_pauses"], 1)
        self.assertEqual(bf_res["scored"], 1)
        self.assertFalse(bf_res["preempted"])
        self.assertIn("dreaming", pauses_seen)

    def test_score_pending_honors_fallback_model_during_dreaming_and_commits_chunks_incrementally(self) -> None:
        guard = PriorityGuard()
        base_ts = dt.datetime(2026, 6, 1, 10, 0, tzinfo=dt.timezone.utc)
        # 25 distinct threads spaced 3 hours apart (> 16-thread chunk size)
        items = [
            {
                "source_kind": "message",
                "source_id": 1000 + i,
                "platform": "messenger",
                "chat_id": "!dm",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "marta" if i % 2 else "przemek",
                "speaker_name": "Marta" if i % 2 else "Przemek",
                "scope": "HOUSEHOLD",
                "occurred_at": base_ts + dt.timedelta(hours=3 * i),
                "text": f"Cześć, super pomysł numer {i}!",
                "existing_thread_key": None,
            }
            for i in range(25)
        ]

        class _ChunkPg:
            def __init__(self) -> None:
                self.thread_commits: list[int] = []
                self.record_commits: list[int] = []

            def fetch_pending_sentiment_channels(self, **kw):
                return [
                    {
                        "source_kind": "message",
                        "platform": "messenger",
                        "channel_key": "dm:messenger:marta+przemek",
                        "chat_name": "Marta",
                        "is_group": False,
                        "min_ts": base_ts,
                        "max_ts": base_ts + dt.timedelta(hours=75),
                        "pending_cnt": len(items),
                    }
                ]

            def fetch_sentiment_channel_items(self, **kw):
                return list(items)

            def upsert_sentiment_threads(self, rows, **kw):
                self.thread_commits.append(len(rows))
                return len(rows)

            def upsert_sentiment_records(self, rows):
                self.record_commits.append(len(rows))
                return len(rows)

        # 1. With preempt_action="fallback_model", Dreaming does NOT abort score_pending — all 25 threads score & commit in 2 chunks (16 + 9)!
        pg1 = _ChunkPg()
        eng1 = SentimentEngine(
            pg=pg1,
            priority_guard=guard,
            model_config_provider=lambda: {
                "primary_model": "gemma",
                "fallback_model": "e5_lexicon",
                "model_policy": "primary_with_fallback",
                "llm_scope": "summary_and_uncertain",
                "preempt_on_dreaming": True,
                "preempt_action": "fallback_model",
            },
        )
        with guard.dreaming_lease("hourly_l3"):
            res1 = eng1.score_pending(limit=60)
        self.assertFalse(res1["preempted"])
        self.assertEqual(res1["threads_scored"], 25)
        self.assertEqual(res1["scored"], 25)
        self.assertEqual(pg1.thread_commits, [16, 9])

        # 2. If cancelled right after chunk #1 commits (16 threads), those 16 threads stay persisted in DB (NOT lost!)
        pg2 = _ChunkPg()
        cancel_ev = threading.Event()
        eng2 = SentimentEngine(pg=pg2, priority_guard=guard)
        orig_upsert = pg2.upsert_sentiment_records

        def _cancel_after_first_chunk(rows):
            n = orig_upsert(rows)
            cancel_ev.set()
            return n

        pg2.upsert_sentiment_records = _cancel_after_first_chunk  # type: ignore[method-assign]
        res2 = eng2.run_backfill(cancel_event=cancel_ev)
        self.assertTrue(res2["cancelled"])
        self.assertEqual(pg2.thread_commits, [16])
        self.assertEqual(res2["threads_scored"], 16)
        self.assertEqual(res2["scored"], 16)


if __name__ == "__main__":
    unittest.main()
