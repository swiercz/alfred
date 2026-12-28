"""Unit tests for DreamingJob (nightly router training + consolidation, weekly 90-day lookback)."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from orchestrator.classifier import AdaptiveQueryClassifier, RouteTarget
from orchestrator.dreaming import DreamingJob
from orchestrator.privacy import L3Fact


class _FakePG:
    def __init__(self) -> None:
        self.queue = [(1, "Ile kosztuje bilet miesięczny we Wrocławiu?")]
        self.processed: list[int] = []
        self.saved_examples: list[tuple[str, str]] = []
        self.saved_l3: list[dict] = []
        self.entities: list[tuple[str, str]] = []
        self.relations: list[tuple[str, str, str]] = []
        self.jobs: list[dict] = []
        self.saved_l2: list[dict] = []
        self.marked_compressed: list[tuple[list[int], str | None]] = []
        self.uncompressed_batches: list[dict] = []
        self.unlinked_l1_batches: list[dict] = []
        self.recompress_l2_items: list[dict] = []
        self.linked_l1: list[tuple[str, list[int]]] = []
        self.cleared_recompress: list[str] = []
        self.consolidated_sids: list[tuple[list[str], bool]] = []
        self.l3_source_links: list[tuple[int, list[str], str]] = []

    def pop_pending_router_samples(self, *, limit: int = 50):
        return self.queue[:limit]

    def mark_router_sample_processed(self, sample_id: int):
        self.processed.append(sample_id)

    def save_router_example(self, query_text: str, label: str, *, source: str = "gemma"):
        self.saved_examples.append((query_text, label))

    def recent_l2_summaries(self, *, days: int = 1, hours: int | None = None, limit: int = 100):
        return [{"session_id": "l2:salon:1", "zone": "salon", "topic": "ferie", "summary": "Wyjazd do Szklarskiej Poręby", "updated_at": "2027-02-01"}]

    def fetch_l2_for_consolidation(self, *, days: int = 1, hours: int | None = None, limit: int = 100, only_pending: bool = True, deep: bool = False):
        return self.recent_l2_summaries(days=days, hours=hours, limit=limit)

    def fetch_uncompressed_l1_batches(self, *, max_batches: int = 12, max_utts_per_batch: int = 30, zone=None, gap_minutes: int = 30):
        return list(self.unlinked_l1_batches[:max_batches])

    def fetch_l2_needing_recompress(self, *, limit: int = 8):
        return list(self.recompress_l2_items[:limit])

    def clear_l2_recompress_flag(self, session_id: str):
        self.cleared_recompress.append(session_id)

    def link_l1_to_l2_session(self, session_id: str, *, utterance_ids=(), external_utterance_ids=()):
        ids = list(utterance_ids)
        self.linked_l1.append((session_id, ids))
        done = set(ids)
        self.unlinked_l1_batches = [
            b for b in self.unlinked_l1_batches if not any(u["utterance_id"] in done for u in b["utterances"])
        ]
        return len(ids)

    def mark_l2_consolidated(self, session_ids, *, deep: bool = False):
        self.consolidated_sids.append((list(session_ids), deep))
        return len(session_ids)

    def link_l3_to_l2_sources(self, fact_id: int, l2_session_ids, *, relation_type: str = "extracted"):
        sids = list(l2_session_ids)
        self.l3_source_links.append((fact_id, sids, relation_type))
        return len(sids)

    def fetch_uncompressed_chat_batches(self, *, max_batches: int = 12, max_msgs_per_batch: int = 30, platform=None, gap_days: int = 7):
        return list(self.uncompressed_batches[:max_batches])

    def upsert_l2_state(self, *, session_id: str, zone: str, state, embedding=None, scope: str = "HOUSEHOLD"):
        self.saved_l2.append({"session_id": session_id, "zone": zone, "scope": scope, "state": dict(state), "embedding": embedding})

    def mark_messages_compressed_to_l2(self, msg_ids, l2_session_id):
        ids = list(msg_ids)
        self.marked_compressed.append((ids, l2_session_id))
        # Remove processed messages so repeated calls are idempotent
        done = set(ids)
        self.uncompressed_batches = [
            b for b in self.uncompressed_batches if not any(m["msg_id"] in done for m in b["messages"])
        ]
        return len(ids)

    def recent_l3_facts(self, *, days: int = 90, limit: int = 200):
        return [L3Fact(101, "HOUSEHOLD", "Romek chodzi na basen we wtorki.", "marta")]

    def save_l3_fact_candidate(self, **kw):
        self.saved_l3.append(kw)
        return len(self.saved_l3)

    def upsert_kg_entity(self, *, kind: str, name: str, aliases=None, scope="HOUSEHOLD"):
        self.entities.append((kind, name))

    def upsert_kg_relation(self, *, subject: str, predicate: str, obj: str, scope="HOUSEHOLD"):
        self.relations.append((subject, predicate, obj))

    def record_kb_job(self, *, kind: str, lookback_days: int, stats, status="done"):
        self.jobs.append({"kind": kind, "lookback_days": lookback_days, "stats": stats, "status": status})
        return len(self.jobs)


class _FakeLLM:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def run_skill(self, skill_name, inputs, **_kw):
        self.calls.append(skill_name)
        if skill_name == "l2-update":
            l2_out = {
                "zone": "chat:whatsapp",
                "participants": ["Tomek", "Przemek"],
                "topic": "OknoPlast — wycena okien",
                "decisions": ["Wybrano firmę OknoPlast z Wrocławia, montaż 15 maja."],
                "tasks": [{"who": "Przemek", "what": "potwierdzić zaliczkę", "when": "piątek"}],
                "open_questions": [],
                "positions": [],
            }
            return {"choices": [{"message": {"content": json.dumps(l2_out, ensure_ascii=False)}}]}
        assert skill_name in ("knowledge-consolidation", "weekly-dreaming")
        payload = {
            "new_facts": [{
                "content": "Ferie w Szklarskiej Porębie.",
                "about": "ferie",
                "category": "events",
                "scope": "HOUSEHOLD",
                "secret_cue": None,
                "source_l2_refs": [1],
            }],
            "updates": [],
            "relations": [{"subject": "Przemek", "predicate": "jedzie do", "object": "Szklarska Poręba"}],
        }
        if skill_name == "weekly-dreaming":
            payload["entity_merges"] = [{"canonical": "Katarzyna Nowak", "alias": "Kasia", "kind": "person"}]
        else:
            payload["entities"] = [{"name": "Szklarska Poręba", "kind": "place", "aliases": []}]
        return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


class TestDreamingJob(unittest.TestCase):
    def test_nightly_trains_classifier_and_consolidates(self) -> None:
        pg = _FakePG()
        clf = AdaptiveQueryClassifier()
        job = DreamingJob(llm=_FakeLLM(), pg=pg, classifier=clf)
        with patch.object(clf, "label_with_gemma", return_value=RouteTarget.GEMINI_GENERAL):
            stats = job.run_nightly()
        self.assertEqual(stats["router_labeled"], 1)
        self.assertEqual(pg.processed, [1])
        self.assertEqual(pg.saved_examples[0][1], "GEMINI_GENERAL")
        self.assertEqual(stats["new_facts"], 1)
        self.assertEqual(stats["entities"], 1)
        self.assertEqual(stats["relations"], 1)
        self.assertEqual(pg.jobs[-1]["kind"], "nightly")
        self.assertEqual(pg.jobs[-1]["lookback_days"], 1)

    def test_weekly_deep_uses_90_day_lookback(self) -> None:
        pg = _FakePG()
        job = DreamingJob(llm=_FakeLLM(), pg=pg)
        stats = job.run_weekly_deep(lookback_days=90)
        self.assertEqual(stats["new_facts"], 1)
        self.assertEqual(pg.jobs[-1]["kind"], "weekly")
        self.assertEqual(pg.jobs[-1]["lookback_days"], 90)

    def test_weekly_url_falls_back_to_gemma_when_qwen_flash_unavailable(self) -> None:
        from orchestrator.llm_client import LocalLLMClient  # noqa: PLC0415

        called_urls: list[str] = []
        client = LocalLLMClient(
            continuous_url="http://bocian:8080",
            vision_url="http://gemma:8080",
            weekly_url="http://qwen-flash:8080",
        )

        def fake_post(url: str, body, *, lock_key: str):
            called_urls.append(url)
            if url == "http://qwen-flash:8080":
                raise ConnectionRefusedError("qwen-flash offline")
            return {"choices": [{"message": {"content": "{}"}}]}

        client._post_chat = fake_post  # type: ignore[method-assign]
        res = client.run_skill(
            "weekly-dreaming",
            {"window": "90d", "l2_history": "brak", "existing_facts": "brak", "existing_entities": "brak"},
        )
        self.assertEqual(called_urls, ["http://qwen-flash:8080", "http://gemma:8080"])
        self.assertIn("choices", res)

    def test_compress_chat_messages_to_l2_and_hourly_l3_idempotent(self) -> None:
        pg = _FakePG()
        pg.uncompressed_batches = [
            {
                "platform": "whatsapp",
                "chat_id": "!room_tomek:alfred.local",
                "chat_name": "Tomek",
                "is_group": False,
                "owner_user_id": "przemek",
                "messages": [
                    {"msg_id": 10, "platform": "whatsapp", "chat_id": "!room_tomek:alfred.local", "chat_name": "Tomek", "sender_name": "Tomek", "content": "Rozmawiałem z OknoPlast z Wrocławia, montaż 15 maja.", "sent_at": "2026-12-20T10:00:00+00:00"},
                    {"msg_id": 11, "platform": "whatsapp", "chat_id": "!room_tomek:alfred.local", "chat_name": "Tomek", "sender_name": "Przemek", "content": "Super, potwierdzę zaliczkę w piątek.", "sent_at": "2026-12-20T10:05:00+00:00"},
                ],
            },
            {
                "platform": "whatsapp",
                "chat_id": "!room_img:alfred.local",
                "chat_name": "Memes",
                "is_group": True,
                "owner_user_id": "przemek",
                "messages": [
                    {"msg_id": 12, "platform": "whatsapp", "chat_id": "!room_img:alfred.local", "chat_name": "Memes", "sender_name": "Kuba", "content": "[obraz]", "sent_at": "2026-12-20T11:00:00+00:00"},
                ],
            },
        ]
        llm = _FakeLLM()
        job = DreamingJob(llm=llm, pg=pg)
        res = job.run_hourly_l3(lookback_hours=1)
        chat_st = res["chat_l2"]
        self.assertEqual(chat_st["batches_processed"], 2)
        self.assertEqual(chat_st["messages_compressed"], 3)
        self.assertEqual(chat_st["l2_sessions_created"], 1)
        self.assertEqual(chat_st["skipped_trivial"], 1)
        # Only substantive chat called Gemma l2-update; trivial [obraz] batch skipped LLM!
        self.assertEqual(llm.calls.count("l2-update"), 1)
        self.assertEqual(llm.calls.count("knowledge-consolidation"), 1)
        self.assertEqual(len(pg.saved_l2), 1)
        self.assertEqual(pg.saved_l2[0]["zone"], "chat:whatsapp")
        self.assertTrue(pg.saved_l2[0]["session_id"].startswith("l2:chat:whatsapp:"))
        self.assertIsNotNone(pg.saved_l2[0]["embedding"])
        self.assertEqual(pg.marked_compressed[0][0], [10, 11])
        self.assertEqual(pg.marked_compressed[1], ([12], None))
        # Second call is 100% idempotent (0 batches left!)
        res2 = job.compress_chat_messages_to_l2()
        self.assertEqual(res2["batches_processed"], 0)

    def test_l1_to_l2_voice_and_whisper_recompress_plus_l2_l3_lineage(self) -> None:
        pg = _FakePG()
        pg.unlinked_l1_batches = [
            {
                "zone": "biuro",
                "utterances": [
                    {"utterance_id": 501, "zone": "biuro", "speaker": "przemek", "text": "Jedziemy na ferie do Szklarskiej Poręby.", "ts": "2027-02-01T10:00:00+00:00"},
                ],
            }
        ]
        pg.recompress_l2_items = [
            {
                "session_id": "l2:salon:refined1",
                "zone": "salon",
                "participants": ["marta"],
                "topic": "Basen",
                "utterances": [
                    {"utterance_id": 490, "speaker": "marta", "text": "Romek ma basen we wtorki o 17:00.", "ts": "2027-02-01T09:00:00+00:00"},
                ],
            }
        ]
        llm = _FakeLLM()
        job = DreamingJob(llm=llm, pg=pg)
        l1_res = job.compress_l1_to_l2(include_chats=False, record_job=True)
        self.assertEqual(l1_res["voice_l2_created"], 1)
        self.assertEqual(l1_res["voice_utterances_compressed"], 1)
        self.assertEqual(l1_res["recompressed_l2"], 1)
        self.assertEqual(pg.cleared_recompress, ["l2:salon:refined1"])
        self.assertEqual(len(pg.linked_l1), 1)
        self.assertEqual(pg.linked_l1[0][1], [501])

        # Consolidation links L3 fact -> L2 source session_id and marks L2 consolidated
        cons = job.run_consolidation(kind="manual", lookback_days=7, only_pending=True)
        self.assertEqual(cons["new_facts"], 1)
        self.assertEqual(cons["l3_links_created"], 1)
        self.assertEqual(pg.l3_source_links[-1], (1, ["l2:salon:1"], "extracted"))
        self.assertEqual(pg.consolidated_sids[-1], (["l2:salon:1"], False))

        # Weekly deep marks L2 deep_consolidated_at
        wk = job.run_weekly_deep(lookback_days=90)
        self.assertEqual(wk["new_facts"], 1)
        self.assertEqual(pg.consolidated_sids[-1], (["l2:salon:1"], True))

    def test_private_chat_vault_scope_propagates_to_l2_and_l3_without_household_leak(self) -> None:
        pg = _FakePG()
        pg.uncompressed_batches = [
            {
                "platform": "whatsapp",
                "chat_id": "!dm_bogdan:alfred.local",
                "chat_name": "Bogdan",
                "is_group": False,
                "owner_user_id": "przemek",
                "scope": "PRIVATE:przemek",
                "messages": [
                    {"msg_id": 91, "platform": "whatsapp", "chat_id": "!dm_bogdan:alfred.local", "chat_name": "Bogdan", "sender_name": "Bogdan", "content": "Potwierdzam wyjazd na delegację do Gdańska 12 marca.", "sent_at": "2026-12-20T10:00:00+00:00"},
                ],
            }
        ]
        llm = _FakeLLM()
        job = DreamingJob(llm=llm, pg=pg)
        chat_st = job.compress_chat_messages_to_l2()
        self.assertEqual(chat_st["l2_sessions_created"], 1)
        self.assertEqual(pg.saved_l2[0]["scope"], "PRIVATE:przemek")

        # Now consolidate that PRIVATE:przemek L2 thread: even though _FakeLLM emits scope="HOUSEHOLD",
        # Fail-Safe Private enforcement MUST force scope="PRIVATE:przemek" and owner_id="przemek"!
        pg.recent_l2_summaries = lambda **_kw: [  # type: ignore[method-assign]
            {
                "session_id": pg.saved_l2[0]["session_id"],
                "zone": "chat:whatsapp",
                "scope": "PRIVATE:przemek",
                "topic": "Delegacja Gdańsk",
                "summary": "Wyjazd służbowy do Gdańska 12 marca.",
                "updated_at": "2026-12-20",
            }
        ]
        cons = job.run_consolidation(kind="manual", lookback_days=7, only_pending=True)
        self.assertEqual(cons["new_facts"], 1)
        self.assertEqual(pg.saved_l3[-1]["scope"], "PRIVATE:przemek")
        self.assertEqual(pg.saved_l3[-1]["owner_id"], "przemek")

    def test_consolidation_chunks_large_l2_backlog_and_commits_incrementally(self) -> None:
        pg = _FakePG()
        many_l2 = [
            {
                "session_id": f"l2:chat:wa:{i}",
                "zone": "chat:whatsapp",
                "scope": "HOUSEHOLD",
                "topic": f"Temat {i}",
                "summary": f"Ustalenie numer {i}: spotkanie w sprawie remontu łazienki.",
                "updated_at": f"2026-12-{(i % 20) + 1:02d}",
            }
            for i in range(1, 16)
        ]
        pg.recent_l2_summaries = lambda **kw: many_l2[: int(kw.get("limit", 100))]  # type: ignore[method-assign]

        class _ChunkCountingLLM:
            def __init__(self, fail_on_call: int | None = None) -> None:
                self.calls = 0
                self.fail_on_call = fail_on_call

            def run_skill(self, skill_name, inputs, **_kw):
                assert skill_name == "knowledge-consolidation"
                self.calls += 1
                if self.fail_on_call is not None and self.calls == self.fail_on_call:
                    raise TimeoutError("timed out")
                payload = {
                    "new_facts": [
                        {
                            "content": f"Fakt z partii {self.calls}.",
                            "about": "remont",
                            "category": "household",
                            "scope": "HOUSEHOLD",
                            "secret_cue": None,
                            "source_l2_refs": [1],
                        }
                    ],
                    "updates": [],
                    "entities": [],
                    "relations": [],
                }
                return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

        # 1. Full success across 15 rows -> 3 chunks (6 + 6 + 3), each marked consolidated independently
        llm_ok = _ChunkCountingLLM()
        job = DreamingJob(llm=llm_ok, pg=pg)
        stats = job.run_consolidation(kind="hourly", lookback_days=1, batch_size=6, max_batch_chars=3200, max_l2=24)
        self.assertEqual(llm_ok.calls, 3)
        self.assertEqual(stats["batches"], 3)
        self.assertEqual(stats["batches_total"], 3)
        self.assertEqual(stats["l2_processed"], 15)
        self.assertEqual(stats["new_facts"], 3)
        self.assertEqual([len(sids) for sids, _deep in pg.consolidated_sids], [6, 6, 3])
        self.assertEqual(pg.jobs[-1]["status"], "done")

        # 2. Persistent timeout from call #2 onward -> chunk #1 already committed & marked consolidated, status == "partial"
        pg2 = _FakePG()
        pg2.recent_l2_summaries = lambda **kw: many_l2[: int(kw.get("limit", 100))]  # type: ignore[method-assign]

        class _FailFromCallLLM(_ChunkCountingLLM):
            def run_skill(self, skill_name, inputs, **_kw):
                assert skill_name == "knowledge-consolidation"
                if self.fail_on_call is not None and (self.calls + 1) >= self.fail_on_call:
                    self.calls += 1
                    raise TimeoutError("timed out")
                return super().run_skill(skill_name, inputs, **_kw)

        llm_fail = _FailFromCallLLM(fail_on_call=2)
        job2 = DreamingJob(llm=llm_fail, pg=pg2)
        p_stats = job2.run_consolidation(kind="hourly", lookback_days=1, batch_size=6, max_batch_chars=3200, max_l2=24)
        self.assertEqual(p_stats["batches"], 1)
        self.assertEqual(p_stats["batches_failed"], 1)
        self.assertGreaterEqual(p_stats["batches_split"], 1)
        self.assertEqual(p_stats["l2_processed"], 6)
        self.assertEqual(len(pg2.consolidated_sids), 1)
        self.assertEqual(len(pg2.consolidated_sids[0][0]), 6)
        self.assertEqual(pg2.jobs[-1]["status"], "partial")

        # 3. Oversized-batch timeout recovers automatically via adaptive bisection!
        pg3 = _FakePG()
        pg3.recent_l2_summaries = lambda **kw: many_l2[:4]  # type: ignore[method-assign]

        class _OversizedTimesOutLLM:
            def __init__(self) -> None:
                self.calls = 0

            def run_skill(self, skill_name, inputs, **_kw):
                self.calls += 1
                # Any batch with > 2 L2 entries simulates a Gemma timeout; <= 2 succeeds!
                if inputs["l2_summaries"].count("[L2#") > 2:
                    raise TimeoutError("timed out")
                payload = {
                    "new_facts": [
                        {
                            "content": f"Fakt po podziale #{self.calls}.",
                            "about": "remont",
                            "category": "home",
                            "scope": "HOUSEHOLD",
                            "secret_cue": None,
                            "source_l2_refs": [1],
                        }
                    ],
                    "updates": [],
                    "entities": [],
                    "relations": [],
                }
                return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

        llm_split = _OversizedTimesOutLLM()
        job3 = DreamingJob(llm=llm_split, pg=pg3)
        s_stats = job3.run_consolidation(kind="hourly", lookback_days=1, batch_size=4, max_batch_chars=3200, max_l2=4)
        self.assertEqual(s_stats["batches_split"], 1)
        self.assertEqual(s_stats["batches_failed"], 0)
        self.assertEqual(s_stats["l2_processed"], 4)
        self.assertEqual(s_stats["new_facts"], 2)
        self.assertEqual(pg3.jobs[-1]["status"], "done")

    def test_resolve_dreaming_date_window_presets_custom_and_validation(self) -> None:
        from orchestrator.dreaming import resolve_dreaming_date_window  # noqa: PLC0415

        w7 = resolve_dreaming_date_window(lookback_days=7)
        self.assertEqual(w7["lookback_days"], 7)
        self.assertFalse(w7["all_time"])
        self.assertIn("7 dni", w7["label"])

        w180 = resolve_dreaming_date_window(lookback_days=180)
        self.assertEqual(w180["lookback_days"], 180)
        self.assertIn("6 miesięcy", w180["label"])

        w365 = resolve_dreaming_date_window(lookback_days=365)
        self.assertEqual(w365["lookback_days"], 365)
        self.assertIn("12 miesięcy", w365["label"])

        w_all = resolve_dreaming_date_window(all_time=True)
        self.assertTrue(w_all["all_time"])
        self.assertEqual(w_all["lookback_days"], 0)
        self.assertIn("Wszystko", w_all["label"])

        w_zero = resolve_dreaming_date_window(lookback_days=0)
        self.assertTrue(w_zero["all_time"])

        w_cust = resolve_dreaming_date_window(date_from="2026-01-10", date_to="2026-03-15")
        self.assertEqual(w_cust["date_from"], "2026-01-10")
        self.assertEqual(w_cust["date_to"], "2026-03-15")
        self.assertFalse(w_cust["all_time"])
        self.assertTrue(w_cust["strict_date_window"])
        self.assertEqual(w_cust["lookback_days"], 65)

        with self.assertRaises(ValueError):
            resolve_dreaming_date_window(date_from="2026-05-01", date_to="2026-04-01")

    def test_manual_model_routing_bocian_qwen_and_gemini_vault_privacy_guard(self) -> None:
        from orchestrator.llm_client import LocalLLMClient  # noqa: PLC0415

        # 1. LocalLLMClient honors explicit slot_override for bocian/gemma/qwen-flash
        called: list[tuple[str, str]] = []
        cli = LocalLLMClient(
            continuous_url="http://bocian:8080",
            vision_url="http://gemma:8080",
            weekly_url="http://qwen-flash:8080",
        )

        def fake_post(url: str, body, *, lock_key: str, timeout=None):
            called.append((url, lock_key))
            return {"choices": [{"message": {"content": "{}"}}]}

        cli._post_chat = fake_post  # type: ignore[method-assign]
        cli.run_skill("knowledge-consolidation", {"date": "2026-12-28", "l2_summaries": "x", "existing_facts": "brak"}, slot_override="continuous")
        cli.run_skill("knowledge-consolidation", {"date": "2026-12-28", "l2_summaries": "x", "existing_facts": "brak"}, slot_override="weekly")
        cli.run_skill("weekly-dreaming", {"window": "30d", "l2_history": "x", "existing_facts": "brak", "existing_entities": "brak"}, slot_override="night")
        self.assertEqual(
            called,
            [
                ("http://bocian:8080", "continuous"),
                ("http://qwen-flash:8080", "weekly"),
                ("http://gemma:8080", "night"),
            ],
        )

        # 2. Gemini engine isolates PRIVATE:* vaults to local Gemma and strips PRIVATE:* from Gemini existing_facts!
        class _SpyLLM:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str | None, dict]] = []

            def run_skill(self, skill_name, inputs, *, slot_override=None, **_kw):
                self.calls.append((skill_name, slot_override, dict(inputs)))
                if skill_name == "l2-update":
                    out = {
                        "zone": "biuro",
                        "participants": ["Przemek"],
                        "topic": "Test",
                        "decisions": ["Zapisano"],
                        "tasks": [],
                        "open_questions": [],
                        "positions": [],
                    }
                    return {"choices": [{"message": {"content": json.dumps(out)}}]}
                payload = {
                    "new_facts": [
                        {
                            "content": "Prywatna notatka z sejfu Przemka.",
                            "about": "przemek",
                            "category": "work",
                            "scope": "PRIVATE:przemek",
                            "secret_cue": None,
                            "source_l2_refs": [1],
                        }
                    ],
                    "updates": [],
                    "entities": [],
                    "relations": [],
                }
                return {"choices": [{"message": {"content": json.dumps(payload)}}]}

        class _SpyGemini:
            api_key = "AIza-test-key"
            last_used_model = "gemini-3.8-flash"

            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def run_skill(self, skill_name, inputs, **_kw):
                self.calls.append((skill_name, dict(inputs)))
                return {
                    "new_facts": [
                        {
                            "content": "Wspólny wyjazd nad morze w lipcu.",
                            "about": "wakacje",
                            "category": "events",
                            "scope": "HOUSEHOLD",
                            "secret_cue": None,
                            "source_l2_refs": [1],
                        }
                    ],
                    "updates": [],
                    "entities": [],
                    "relations": [],
                }

        pg = _FakePG()
        seen_fetch_kwargs: list[dict] = []

        def _fetch_l2(**kw):
            seen_fetch_kwargs.append(dict(kw))
            return [
                {
                    "session_id": "l2:salon:pub1",
                    "zone": "salon",
                    "scope": "HOUSEHOLD",
                    "topic": "Wakacje",
                    "summary": "Planujemy wyjazd nad morze w lipcu.",
                    "updated_at": "2026-06-15T12:00:00+00:00",
                },
                {
                    "session_id": "l2:chat:wa:priv1",
                    "zone": "chat:whatsapp",
                    "scope": "PRIVATE:przemek",
                    "topic": "Tajna niespodzianka",
                    "summary": "Prezent dla Marty — nie mówić nikomu!",
                    "updated_at": "2026-06-16T12:00:00+00:00",
                },
            ]

        pg.fetch_l2_for_consolidation = _fetch_l2  # type: ignore[method-assign]
        pg.recent_l3_facts = lambda **_kw: [  # type: ignore[method-assign]
            L3Fact(101, "HOUSEHOLD", "Romek chodzi na basen we wtorki.", "marta"),
            L3Fact(202, "PRIVATE:przemek", "Sekretny kod do sejfu Przemka.", "przemek"),
        ]

        spy_llm = _SpyLLM()
        spy_gem = _SpyGemini()
        job = DreamingJob(llm=spy_llm, pg=pg, gemini=spy_gem, model_engine="gemini")

        stats = job.run_consolidation(
            kind="manual",
            date_from="2026-06-01",
            date_to="2026-06-30",
            model_engine="gemini",
            only_pending=False,
        )
        self.assertEqual(stats["engine"], "gemini")
        self.assertEqual(stats["gemini_calls"], 1)
        self.assertEqual(stats["local_calls"], 1)
        self.assertEqual(stats["local_vault_calls"], 1)
        self.assertEqual(stats["date_from"], "2026-06-01")
        self.assertEqual(stats["date_to"], "2026-06-30")
        self.assertEqual(seen_fetch_kwargs[-1]["date_from"], "2026-06-01")
        self.assertEqual(seen_fetch_kwargs[-1]["date_to"], "2026-06-30")
        # Gemini saw ONLY HOUSEHOLD thread and ONLY HOUSEHOLD existing_facts — NEVER PRIVATE:przemek!
        self.assertEqual(len(spy_gem.calls), 1)
        gem_inputs = spy_gem.calls[0][1]
        self.assertIn("Wakacje", gem_inputs["l2_summaries"])
        self.assertNotIn("PRIVATE:przemek", gem_inputs["l2_summaries"])
        self.assertNotIn("Tajna niespodzianka", gem_inputs["l2_summaries"])
        self.assertNotIn("Sekretny kod do sejfu", gem_inputs["existing_facts"])
        # Local Gemma handled the PRIVATE:przemek thread on slot "night"
        self.assertEqual(len(spy_llm.calls), 1)
        self.assertEqual(spy_llm.calls[0][1], "night")
        self.assertIn("Tajna niespodzianka", spy_llm.calls[0][2]["l2_summaries"])

        # 3. Raw L1 -> L2 ALWAYS stays local even if engine="gemini"
        pg.unlinked_l1_batches = [
            {
                "zone": "biuro",
                "utterances": [
                    {"utterance_id": 777, "zone": "biuro", "speaker": "przemek", "text": "Prywatna rozmowa L1.", "ts": "2026-06-15T10:00:00+00:00"},
                ],
            }
        ]
        gem_before = len(spy_gem.calls)
        l1_st = job.compress_l1_to_l2(include_chats=False, model_engine="gemini", date_from="2026-06-01", date_to="2026-06-30")
        self.assertEqual(len(spy_gem.calls), gem_before)
        self.assertTrue(l1_st["local_privacy_enforced"])
        self.assertEqual(l1_st["engine"], "gemma")

        # 4. Bocian engine routes L1->L2 and Weekly to slot "continuous"
        pg.unlinked_l1_batches = [
            {
                "zone": "salon",
                "utterances": [
                    {"utterance_id": 778, "zone": "salon", "speaker": "marta", "text": "Kupimy nowy dywan.", "ts": "2026-06-15T11:00:00+00:00"},
                ],
            }
        ]
        job.compress_l1_to_l2(include_chats=False, model_engine="bocian", all_time=True)
        self.assertEqual(spy_llm.calls[-1][0], "l2-update")
        self.assertEqual(spy_llm.calls[-1][1], "continuous")

        wk = job.run_weekly_deep(all_time=True, model_engine="bocian")
        self.assertEqual(wk["engine"], "bocian")
        self.assertTrue(wk["all_time"])
        self.assertEqual(spy_llm.calls[-1][0], "weekly-dreaming")
        self.assertEqual(spy_llm.calls[-1][1], "continuous")


if __name__ == "__main__":
    unittest.main()
