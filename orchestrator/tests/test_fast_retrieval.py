"""Unit & live tests for hierarchical fast retrieval (Redis -> KG -> L3 -> L2 -> L1/Archive),
KG privacy/scope enforcement, cross-process version invalidation, and Bocian KV slot pinning."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest.mock import patch

from orchestrator.apartment import build_default_safety_policy
from orchestrator.egress import EgressGuard
from orchestrator.fast_retrieval import FastMemoryRetriever
from orchestrator.llm_client import LocalLLMClient
from orchestrator.memory_cache import HotMemoryCache, KGIndex, L3HotIndex
from orchestrator.persons import default_household_registry
from orchestrator.privacy import L3Fact, PresentPerson, resolve_privacy_state
from orchestrator.router import RouteDecision, RouteTarget
from orchestrator.storage import PostgresStore
from orchestrator.streaming import GeminiClient
from orchestrator.turn_handler import TurnHandler

LIVE = os.environ.get("ALFRED_LIVE_TESTS", "") == "1"


class _FakeRedis:
    """Minimal in-memory Redis mock supporting mget/get/setex/delete/incr/keys/pipeline."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def mget(self, keys: list[str]) -> list[str | None]:
        return [self.kv.get(k) for k in keys]

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def setex(self, key: str, _ttl: int, val: str) -> bool:
        self.kv[key] = str(val)
        return True

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    def incr(self, key: str) -> int:
        v = int(self.kv.get(key) or "0") + 1
        self.kv[key] = str(v)
        return v

    def keys(self, pattern: str) -> list[str]:
        pfx = pattern.rstrip("*")
        return [k for k in self.kv if k.startswith(pfx)]

    def pipeline(self):
        parent = self

        class _Pipe:
            def __init__(self) -> None:
                self._ops: list[tuple[str, tuple[Any, ...]]] = []

            def incr(self, k: str):
                self._ops.append(("incr", (k,)))
                return self

            def delete(self, *ks: str):
                self._ops.append(("delete", ks))
                return self

            def execute(self):
                out = []
                for op, args in self._ops:
                    out.append(getattr(parent, op)(*args))
                return out

        return _Pipe()


class _BrokenRedis:
    def mget(self, _keys):
        raise ConnectionError("redis down")

    def get(self, _k):
        raise ConnectionError("redis down")

    def setex(self, *_a):
        raise ConnectionError("redis down")

    def pipeline(self):
        raise ConnectionError("redis down")


class _CountingEmbedder:
    is_semantic = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        t = text.lower()
        if "ing" in t or "pełnomocnictw" in t or "wodomierz" in t:
            return [1.0, 0.0, 0.0, 0.0]
        if "maple" in t or "przedszkol" in t or "zebran" in t:
            return [0.0, 1.0, 0.0, 0.0]
        return [0.0, 0.0, 0.0, 1.0]


class _SpyPG:
    """In-memory spy PG implementing snapshot & guided lookup methods to verify early-stop behavior."""

    def __init__(self) -> None:
        self.kg_loads = 0
        self.l3_loads = 0
        self.l2_pk_calls: list[list[str]] = []
        self.l2_vec_calls: list[str] = []
        self.archive_calls: list[str] = []
        self.digest_calls = 0

        self.kg_snapshot: dict[str, Any] = {
            "entities": [
                {"id": 15, "kind": "person", "name": "Przemek", "aliases": ["przemek"], "scope": "HOUSEHOLD"},
                {"id": 16, "kind": "organization", "name": "ING", "aliases": ["ING Bank"], "scope": "PRIVATE:przemek"},
                {"id": 18, "kind": "object", "name": "uchwała o wodomierzach", "aliases": [], "scope": "PRIVATE:przemek"},
                {"id": 24, "kind": "topic", "name": "czyszczenie rynien", "aliases": ["rynny"], "scope": "PRIVATE:przemek"},
                {"id": 30, "kind": "organization", "name": "Maple Bear", "aliases": ["przedszkole"], "scope": "HOUSEHOLD"},
            ],
            "relations": [
                {
                    "id": 12,
                    "subject": "Przemek",
                    "predicate": "ma dostarczyć pełnomocnictwo do",
                    "object": "ING",
                    "scope": "PRIVATE:przemek",
                    "confirmed": False,
                },
                {
                    "id": 31,
                    "subject": "Romek",
                    "predicate": "chodzi do przedszkola",
                    "object": "Maple Bear",
                    "scope": "HOUSEHOLD",
                    "confirmed": True,
                },
            ],
            "links": {
                "16": {
                    "l3": [{"id": 18, "scope": "PRIVATE:przemek"}],
                    "l2": [{"id": "l2:chat:wa:ing:1", "scope": "PRIVATE:przemek"}],
                },
                "18": {
                    "l3": [{"id": 18, "scope": "PRIVATE:przemek"}],
                    "l2": [{"id": "l2:chat:wa:ing:1", "scope": "PRIVATE:przemek"}],
                },
                "24": {
                    "l3": [],  # No L3 yet -> should escalate cleanly to T3 via l2 PK lookup!
                    "l2": [{"id": "l2:chat:wa:rynny:1", "scope": "PRIVATE:przemek"}],
                },
                "30": {
                    "l3": [{"id": 30, "scope": "HOUSEHOLD"}],
                    "l2": [],
                },
            },
        }
        self.l3_snapshot: dict[str, Any] = {
            "total_active": 2,
            "complete": True,
            "facts": [
                {
                    "fact_id": 18,
                    "scope": "PRIVATE:przemek",
                    "content": "Przemek ma zadania: podpisanie uchwały o wodomierzach oraz dostarczenie pełnomocnictwa do ING.",
                    "owner_id": "przemek",
                    "category": "preferences",
                    "flags": [],
                    "known_to": [],
                    "hidden_from": [],
                    "confirmed": False,
                    "embedding": [1.0, 0.0, 0.0, 0.0],
                    "source_date": "2026-07-20",
                },
                {
                    "fact_id": 30,
                    "scope": "HOUSEHOLD",
                    "content": "Zebranie w przedszkolu Maple Bear odbywa się raz w miesiącu.",
                    "owner_id": "marta",
                    "category": "events",
                    "flags": [],
                    "known_to": [],
                    "hidden_from": [],
                    "confirmed": True,
                    "embedding": [0.0, 1.0, 0.0, 0.0],
                    "source_date": "2026-12-20",
                },
            ],
        }
        self.l2_rows: dict[str, dict[str, Any]] = {
            "l2:chat:wa:rynny:1": {
                "session_id": "l2:chat:wa:rynny:1",
                "zone": "chat:whatsapp",
                "topic": "Czyszczenie rynien",
                "summary": "Ustalono wycenę czyszczenia rynien na obie strony kamienicy.",
                "updated_at": "2026-08-26T10:00:00+00:00",
                "scope": "PRIVATE:przemek",
            },
        }

    def load_kg_cache_snapshot(self) -> dict[str, Any]:
        self.kg_loads += 1
        return self.kg_snapshot

    def load_l3_cache_snapshot(self, **_kw: Any) -> dict[str, Any]:
        self.l3_loads += 1
        return self.l3_snapshot

    def recent_l2_summaries(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    def fetch_l2_ids_for_l3_facts(self, _fids) -> list[str]:
        return []

    def fetch_l2_by_session_ids(self, session_ids, *, allowed_scopes, **_kw) -> list[dict[str, Any]]:
        self.l2_pk_calls.append(list(session_ids))
        scopes = set(allowed_scopes)
        return [
            self.l2_rows[sid]
            for sid in session_ids
            if sid in self.l2_rows and self.l2_rows[sid]["scope"] in scopes
        ]

    def search_memory_l2(self, q: str, **_kw: Any) -> list[dict[str, Any]]:
        self.l2_vec_calls.append(q)
        return []

    def search_messages_archive(self, q: str, **_kw: Any) -> list[dict[str, Any]]:
        self.archive_calls.append(q)
        return [
            {
                "msg_id": 1135,
                "platform": "whatsapp",
                "chat_name": "Maple Bear - PreK",
                "sender_name": "Paulina",
                "scope": "HOUSEHOLD",
                "sent_at": "2026-11-10T09:00:00+00:00",
                "content": "Romek mówił, że ma uczulenie na orzechy.",
            }
        ]

    def recent_message_digests(self, **_kw: Any) -> list[dict[str, Any]]:
        self.digest_calls += 1
        return []

    def fetch_upcoming_reminders(self, **_kw: Any) -> list[dict[str, Any]]:
        return []


class TestFastHierarchicalRetrieval(unittest.TestCase):
    def setUp(self) -> None:
        self.solo_p = resolve_privacy_state([PresentPerson("przemek", "owner")])
        self.family = resolve_privacy_state([PresentPerson("przemek", "owner"), PresentPerson("marta", "owner")])
        self.guests = resolve_privacy_state([PresentPerson("przemek", "owner"), PresentPerson("ania", "guest")])
        self.reg = default_household_registry()

    def test_t0_fast_ha_bypass_skips_onnx_redis_and_pg(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        b = ret.retrieve(
            question="Zgaś światło w kuchni.",
            zone="kuchnia",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b.pre_decision.target, RouteTarget.LOCAL_HA)
        self.assertEqual(b.max_tier_reached, "T0_FAST_HA")
        self.assertTrue(b.stopped_early)
        self.assertEqual(emb.calls, [])  # 0 ONNX calls!
        self.assertEqual(pg.kg_loads, 0)
        self.assertEqual(pg.l3_loads, 0)
        self.assertEqual(pg.archive_calls, [])

    def test_t1_kg_to_t2_l3_early_stop_zero_l2_and_zero_archive(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        fake_r = _FakeRedis()
        cache = HotMemoryCache(pg=pg, redis_client=fake_r)
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        b = ret.retrieve(
            question="Co z pełnomocnictwem dla ING i uchwałą o wodomierzach?",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b.max_tier_reached, "T2_L3_CACHE")
        self.assertTrue(b.stopped_early)
        self.assertEqual(b.stop_reason, "kg_and_l3_sufficient")
        # T1 KG matched ING + uchwała o wodomierzach and returned exact relation & L3 pointer #18
        ent_names = {e["name"] for e in b.kg_entities}
        self.assertIn("ING", ent_names)
        self.assertEqual([r["id"] for r in b.kg_relations], [12])
        self.assertIn(18, b.kg_linked_l3_ids)
        # T2 L3 fetched #18 from RAM cache
        self.assertEqual([f.fact_id for f in b.eff_allowed_l3], [18])
        # ZERO T3 L2 or T4 archive calls!
        self.assertEqual(pg.l2_pk_calls, [])
        self.assertEqual(pg.l2_vec_calls, [])
        self.assertEqual(pg.archive_calls, [])

        # Repeat same query -> hits Redis qemb + RAM KG + RAM L3: 0 ONNX calls, 0 PG loads!
        b2 = ret.retrieve(
            question="Co z pełnomocnictwem dla ING i uchwałą o wodomierzach?",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertTrue(b2.cache_hits["qemb"])
        self.assertTrue(b2.cache_hits["kg"])
        self.assertTrue(b2.cache_hits["l3"])
        self.assertEqual(len(emb.calls), 1)  # Still only 1 embed call total!
        self.assertEqual(pg.kg_loads, 1)
        self.assertEqual(pg.l3_loads, 1)

    def test_kg_privacy_isolation_blocks_private_relations_in_family_and_gemini(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        # In FAMILY mode (Marta present): PRIVATE:przemek KG entities/relations MUST be completely invisible!
        b_fam = ret.retrieve(
            question="Co z pełnomocnictwem dla ING?",
            zone="salon",
            requester_id="przemek",
            channel="public",
            privacy=self.family,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b_fam.kg_entities, [])
        self.assertEqual(b_fam.kg_relations, [])
        self.assertEqual(b_fam.kg_linked_l3_ids, [])
        self.assertEqual(b_fam.eff_allowed_l3, [])

        # In SOLO_PRZEMEK: PRIVATE:przemek KG relation IS visible -> TurnHandler MUST force local Bocian (0 Gemini egress!)
        class _GuardGemini(GeminiClient):
            def __init__(self) -> None:
                super().__init__(egress=EgressGuard(), api_key="test-key")
                self.calls = 0

            def stream_answer(self, **_kw):
                self.calls += 1
                yield "should not happen"

        gem = _GuardGemini()
        handler = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gem)
        captured_bodies: list[dict[str, Any]] = []

        def _fake_stream(_url, body, **_kw):
            captured_bodies.append(body)
            return iter(["Masz dostarczyć pełnomocnictwo do ING."])

        with patch("orchestrator.turn_handler.stream_openai_sse", side_effect=_fake_stream):
            res = handler.handle_turn(
                question="Co z ING?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="biuro",
                channel="public",
                privacy=self.solo_p,
                kg_relations=[pg.kg_snapshot["relations"][0]],  # PRIVATE:przemek relation
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(gem.calls, 0)  # ZERO cloud egress!
        # Also verify Bocian KV Slot 0 pinning + cache_prompt=True!
        self.assertTrue(captured_bodies[0].get("cache_prompt"))
        self.assertEqual(captured_bodies[0].get("id_slot"), 0)
        self.assertIn("Powiązania (graf wiedzy):", captured_bodies[0]["messages"][1]["content"])

    def test_kg_guided_t3_l2_escalation_uses_pk_lookup_not_vector_scan(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        # Entity #24 ("czyszczenie rynien") has 0 L3 links and 1 L2 link -> escalates directly via PK lookup!
        b = ret.retrieve(
            question="Co z czyszczeniem rynien?",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b.max_tier_reached, "T3_L2")
        self.assertTrue(b.stopped_early)
        self.assertEqual(pg.l2_pk_calls, [["l2:chat:wa:rynny:1"]])
        self.assertEqual(pg.l2_vec_calls, [])  # Avoided full pgvector scan!
        self.assertEqual(len(b.historical_l2), 1)
        self.assertEqual(pg.archive_calls, [])  # Stopped at T3 L2 without hitting raw archive!

    def test_t4_escalation_only_on_explicit_chat_or_empty_upper_tiers(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        # Topical LOCAL_PRIVATE query ("Na co Romek ma uczulenie?") has 0 hits in T1/T2/T3 -> escalates to T4!
        b = ret.retrieve(
            question="Na co Romek ma uczulenie?",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b.max_tier_reached, "T4_ARCHIVE")
        self.assertFalse(b.stopped_early)
        self.assertEqual(len(pg.archive_calls), 1)
        self.assertEqual(len(b.chat_messages), 1)

    def test_cross_process_redis_version_invalidation_and_redis_outage_fallback(self) -> None:
        shared_r = _FakeRedis()
        pg_admin = _SpyPG()
        pg_orch = _SpyPG()
        cache_admin = HotMemoryCache(pg=pg_admin, redis_client=shared_r)
        cache_orch = HotMemoryCache(pg=pg_orch, redis_client=shared_r)

        # Process 1 warms KG in Redis + local RAM
        peek1 = cache_admin.peek_turn(zone="biuro", query_key="q1")
        idx1, _ = cache_admin.get_kg_index(version_hint=peek1.versions["kg"])
        self.assertEqual(len(idx1.entities), 5)

        # Process 2 reads shared Redis snapshot (0 PG queries!)
        peek2 = cache_orch.peek_turn(zone="biuro", query_key="q1")
        idx2, hit2 = cache_orch.get_kg_index(version_hint=peek2.versions["kg"])
        self.assertTrue(hit2)
        self.assertEqual(pg_orch.kg_loads, 0)
        self.assertEqual(len(idx2.entities), 5)

        # Process 1 mutates KG -> invalidates -> bumps Redis version counter
        pg_orch.kg_snapshot = dict(pg_orch.kg_snapshot, entities=[*pg_orch.kg_snapshot["entities"], {"id": 99, "kind": "topic", "name": "nowy temat", "aliases": [], "scope": "HOUSEHOLD"}])
        cache_admin.invalidate({"kg"})

        # Process 2 sees new Redis version on next peek and reloads fresh data automatically!
        peek3 = cache_orch.peek_turn(zone="biuro", query_key="q1")
        self.assertNotEqual(peek3.versions["kg"], peek2.versions["kg"])
        idx3, hit3 = cache_orch.get_kg_index(version_hint=peek3.versions["kg"])
        self.assertFalse(hit3)
        self.assertEqual(pg_orch.kg_loads, 1)
        self.assertEqual(len(idx3.entities), 6)

        # Redis outage: degrades gracefully to PG without raising
        cache_down = HotMemoryCache(pg=pg_admin, redis_client=_BrokenRedis())
        p_down = cache_down.peek_turn(zone="biuro", query_key="q2")
        self.assertFalse(p_down.redis_ok)
        idx_down, _ = cache_down.get_kg_index()
        self.assertEqual(len(idx_down.entities), 5)

    def test_bocian_ha_turn_pins_slot_1_with_cache_prompt(self) -> None:
        captured: list[dict[str, Any]] = []

        class _SpyLLM(LocalLLMClient):
            def run_skill(self, skill_name, inputs, **kw):
                captured.append({"skill": skill_name, **kw})
                return {"choices": [{"message": {"content": "Zrobione.", "tool_calls": []}}]}

        handler = TurnHandler(local_llm=_SpyLLM(), safety=build_default_safety_policy())
        handler.handle_turn(
            question="Zgaś światło w kuchni.",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="kuchnia",
            channel="public",
            privacy=self.solo_p,
        )
        self.assertEqual(captured[0]["skill"], "house-control")
        self.assertEqual(captured[0]["extra_body"], {"cache_prompt": True, "id_slot": 1})

    def test_t0_pure_math_bypass_skips_onnx_and_never_pulls_l3(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        b = ret.retrieve(
            question="To jest 1234 razy 4565.",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertEqual(b.pre_decision.target, RouteTarget.GEMINI_GENERAL)
        self.assertEqual(b.max_tier_reached, "T0_FAST_MATH")
        self.assertEqual(b.stop_reason, "pure_math_bypass")
        self.assertEqual(emb.calls, [])
        self.assertEqual(b.eff_allowed_l3, [])
        self.assertEqual(pg.l3_loads, 0)
        self.assertEqual(pg.archive_calls, [])

    def test_kg_guard_overrides_low_conf_semantic_ha_and_fetches_l2_for_elaboration(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        # Simulate the exact live log bug: "- Opowiedz coś o o czyszczeniu rynien." scored LOCAL_HA=0.499!
        low_ha = RouteDecision(
            target=RouteTarget.LOCAL_HA,
            reason="semantic+lexical (LOCAL_HA=0.50)",
            needs_house_context=False,
            allow_cloud=False,
            confidence=0.499,
            probabilities={"LOCAL_HA": 0.499, "LOCAL_PRIVATE": 0.216, "GEMINI_GENERAL": 0.125, "GEMINI_WITH_CONTEXT": 0.16},
        )
        with patch("orchestrator.fast_retrieval.classify_query", return_value=low_ha):
            b = ret.retrieve(
                question="- Opowiedz coś o o czyszczeniu rynien.",
                zone="biuro",
                requester_id="przemek",
                channel="public",
                privacy=self.solo_p,
                cloud_available=True,
                person_registry=self.reg,
            )
        self.assertEqual(b.pre_decision.target, RouteTarget.LOCAL_PRIVATE)
        self.assertIn("kg_override_low_conf_ha", b.pre_decision.reason)
        self.assertTrue(any("czyszczenie rynien" in e["name"] for e in b.kg_entities))
        self.assertEqual(b.max_tier_reached, "T3_L2")
        self.assertEqual(len(b.historical_l2), 1)
        self.assertIn("obie strony kamienicy", b.historical_l2[0]["summary"])

    def test_bare_na_dzisiaj_triggers_daily_agenda_and_filters_stale_l3(self) -> None:
        pg = _SpyPG()
        emb = _CountingEmbedder()
        cache = HotMemoryCache(pg=pg, redis_client=_FakeRedis())
        ret = FastMemoryRetriever(pg=pg, cache=cache, embedder=emb)

        b = ret.retrieve(
            question="Na dzisiaj",
            zone="biuro",
            requester_id="przemek",
            channel="public",
            privacy=self.solo_p,
            cloud_available=True,
            person_registry=self.reg,
        )
        self.assertTrue(b.daily_agenda_query)
        # Old July fact #18 (source_date=2026-07-20) must be filtered out on daily agenda queries!
        self.assertFalse(any(f.fact_id == 18 for f in b.eff_allowed_l3))


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL pool + KG links test")
class TestFastRetrievalLivePostgres(unittest.TestCase):
    def test_live_pooled_pg_kg_links_and_post_commit_invalidation(self) -> None:
        invalidated: list[set[str]] = []
        pg = PostgresStore(cache_invalidator=lambda layers: invalidated.append(set(layers)))
        try:
            pg.ensure_kg_links_schema()
            snap_kg = pg.load_kg_cache_snapshot()
            snap_l3 = pg.load_l3_cache_snapshot()
            self.assertIn("entities", snap_kg)
            self.assertIn("facts", snap_l3)
            # Trigger harmless upsert/delete of a test KG entity and verify automatic post-commit invalidation
            eid = pg.upsert_kg_entity(kind="topic", name="__TEST_CACHE_INV_TOPIC__", scope="PRIVATE:przemek")
            self.assertTrue(any("kg" in s for s in invalidated))
            with pg._tx() as cur:
                cur.execute("DELETE FROM kg_entities WHERE entity_id = %s", (eid,))
        finally:
            pg.close()


if __name__ == "__main__":
    unittest.main()
