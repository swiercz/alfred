"""Unit tests for orchestrator/admin_extensions.py (all 20 Admin UI power-user features).

Strictly hermetic: ZERO live Gemini API calls, temporary .env and voiceprints dir,
fake Redis/PG/SpeakerIdentifier where needed.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from audio.speaker_id import SpeakerIdentifier
from orchestrator.admin_extensions import (
    HPS_OVERRIDE_REDIS_KEY,
    IGNORED_L2_SENTINEL,
    LATENCY_TELEMETRY_KEY,
    AdminExtensions,
    classify_kg_duplicate_pair,
    find_kg_duplicate_entities,
)
from orchestrator.admin_server import EnvConfigManager
from orchestrator.apartment import build_default_safety_policy
from orchestrator.classifier import AdaptiveQueryClassifier
from orchestrator.pii import PolishPiiScrubber
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.proactive import TravelTimeEstimator
from orchestrator.router import RouteTarget


class _FakeRedisClient:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.lists: dict[str, list[str]] = {}

    def ping(self) -> bool:
        return True

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def set(self, k: str, v: str, ex: int | None = None) -> bool:
        self.kv[k] = v
        if ex is not None:
            self.ttls[k] = int(ex)
        return True

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                self.ttls.pop(k, None)
                n += 1
        return n

    def ttl(self, k: str) -> int:
        return self.ttls.get(k, -2)

    def keys(self, pattern: str = "*") -> list[str]:
        pref = pattern.rstrip("*")
        return [k for k in self.kv if k.startswith(pref)]

    def lpush(self, k: str, v: str) -> int:
        self.lists.setdefault(k, []).insert(0, v)
        return len(self.lists[k])

    def ltrim(self, k: str, start: int, end: int) -> bool:
        if k in self.lists:
            self.lists[k] = self.lists[k][start : end + 1]
        return True

    def lrange(self, k: str, start: int, end: int) -> list[str]:
        return list(self.lists.get(k, []))[start : end + 1]

    def llen(self, k: str) -> int:
        return len(self.lists.get(k, []))


class _FakeCtx:
    def __init__(self, tmpdir: str, *, debug_mode: bool = False) -> None:
        self.debug_mode = debug_mode
        self.audio_gateway_url = ""
        self.audio_gateway_token = ""
        self._dreaming_lock = threading.Lock()
        self._dreaming_state = {"running": False}
        self._backfill_lock = threading.Lock()
        self._backfill_state = {"running": False}
        self._r = _FakeRedisClient()
        self.privacy_store = types.SimpleNamespace(
            _r=self._r,
            list_private_zones=lambda: ["biuro"],
            get_house_mode=lambda: "day",
        )
        self.redis_l1 = types.SimpleNamespace(_r=_FakeRedisClient())
        self.tts_bus = types.SimpleNamespace(published=[], publish_audio=lambda z, pcm, sample_rate=22050: None)
        self.env_path = Path(tmpdir) / ".env"
        self.env_path.write_text(
            "GEMINI_API_KEY=SECRET_KEY_NEVER_EXPORT\n"
            "HA_TOKEN=SECRET_HA_TOKEN\n"
            "ALFRED_KNOWN_PLACES_TRAVEL=przedszkole=12,biuro=25\n"
            "ALFRED_DEFAULT_TRAVEL_MINUTES=20\n"
            "ALFRED_DEPARTURE_BUFFER_MINUTES=10\n",
            encoding="utf-8",
        )
        self.env_mgr = EnvConfigManager(self.env_path)
        self.travel = TravelTimeEstimator(known_places={"przedszkole": 12, "biuro": 25})
        self.scrubber = PolishPiiScrubber(use_presidio=False)
        self.safety = build_default_safety_policy()
        self.classifier = AdaptiveQueryClassifier()
        self.embedder = types.SimpleNamespace(
            embed_query=lambda q: [0.01] * 1024,
            embed_passage=lambda q: [0.02] * 1024,
        )
        self.gemini = types.SimpleNamespace(api_key="mock_key")
        self.gemini_router = types.SimpleNamespace(
            profiles={
                "voice_fast": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"),
                "research": ("gemini-3-flash-preview",),
                "deep_async": ("gemini-3.8-flash",),
            }
        )
        self.docker = types.SimpleNamespace(available=lambda: False, list_alfred_containers=lambda: [])
        self.proactive_monitor = types.SimpleNamespace(calendar=types.SimpleNamespace(ics_urls=()))
        self.hps = types.SimpleNamespace(
            registry=types.SimpleNamespace(
                get=lambda pid: types.SimpleNamespace(person_id=pid, display_name=pid.capitalize(), aliases=())
            )
        )
        self.saved_router_examples: list[tuple[str, str, str]] = []
        self.saved_l3: list[dict] = []
        self.saved_l3_embeddings: dict[int, list[float]] = {}
        self.deleted_items: list[tuple[str, list, bool]] = []
        self.saved_overrides: list[tuple[str, str, str]] = []
        self.saved_persons: list[dict] = []

        self.pg = types.SimpleNamespace(
            save_router_example=lambda q, lbl, source="gemma": self.saved_router_examples.append((q, lbl, source)),
            save_l3_fact_candidate=self._save_l3,
            set_l3_embedding=lambda fact_id, embedding: self.saved_l3_embeddings.__setitem__(int(fact_id), list(embedding)),
            admin_delete_memory_items=self._delete_memory_items,
            list_persons_with_stats=lambda: [
                {
                    "person_id": "przemek",
                    "display_name": "Przemek",
                    "relation": "domownik",
                    "voice_access": "full",
                    "grammatical_gender": "m",
                    "address_form": "ty",
                    "phone_number": "+48665763670",
                    "phone_numbers": ["+48665763670"],
                    "aliases": ["Tata"],
                    "messenger_names": ["Przemek Świercz"],
                },
                {
                    "person_id": "marta",
                    "display_name": "Marta",
                    "relation": "domownik",
                    "voice_access": "full",
                    "grammatical_gender": "f",
                    "address_form": "ty",
                    "phone_number": "+48517459221",
                    "phone_numbers": ["+48517459221"],
                    "aliases": ["Mama"],
                    "messenger_names": ["Marta Świercz"],
                },
            ],
            discover_bridge_contacts=lambda only_unmapped=True, limit=120: [
                {
                    "platform": "messenger",
                    "sender_id": "fb_999",
                    "display_name": "Marta Swiercz",
                    "phone": "",
                    "messages_count": 42,
                },
                {
                    "platform": "whatsapp",
                    "sender_id": "wa_777",
                    "display_name": "Nieznany",
                    "phone": "+48665763670",
                    "messages_count": 5,
                },
            ],
            set_chat_scope_override=lambda *, platform, chat_id, scope: self.saved_overrides.append((platform, chat_id, scope)),
        )
        self.hot_cache = types.SimpleNamespace(invalidated=[], invalidate=lambda n: None)
        self._speaker = SpeakerIdentifier(
            extractor=lambda pcm: [1.0, 0.0, 0.0],
            profiles={"przemek": [1.0, 0.0, 0.0], "marta": [0.0, 1.0, 0.0]},
            sample_counts={"przemek": 3, "marta": 2},
            threshold=0.58,
            min_margin=0.06,
            enable_unknown_clustering=False,
        )

    def _save_l3(
        self,
        *,
        scope: str,
        owner_id: str,
        category: str,
        content: str,
        source: str,
        flags=None,
        known_to=None,
        hidden_from=None,
        confidence=None,
        confirmed: bool = False,
    ):
        self.saved_l3.append(
            {
                "scope": scope,
                "owner_id": owner_id,
                "category": category,
                "content": content,
                "source": source,
                "flags": flags,
                "known_to": known_to,
                "hidden_from": hidden_from,
                "confidence": confidence,
                "confirmed": confirmed,
            }
        )
        return len(self.saved_l3)

    def _delete_memory_items(self, *, layer: str, item_ids, allow_vaults: bool = False):
        ids = list(item_ids)
        self.deleted_items.append((layer, ids, allow_vaults))
        return {"deleted": len(ids), "layer": layer}

    def _person_display_name(self, pid: str) -> str:
        return pid.capitalize()

    def get_speaker_identifier(self):
        return self._speaker

    def _voiceprint_samples_root(self):
        return None

    def _get_unknown_cluster_store(self):
        return None

    def biometrics_storage_summary(self):
        return {"size_bytes": 12345, "wav_samples": 5}

    def save_person_from_payload(self, p: dict):
        self.saved_persons.append(p)
        return {"person": p}

    def _live_occupied_zones(self):
        return {"biuro": {"przemek"}}

    def _live_privacy_state_for(self, zone=None):
        return PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}))

    def probe_llms(self, containers=None):
        return {"bocian": {"ok": True, "busy": False}, "gemma": {"ok": True, "busy": True, "slots_processing": 1}}

    def get_tts_config(self):
        return {"engine": "wilga", "voice": "kuba", "speed": 1.15}

    def run_full_flow_chat(self, **kwargs):
        if kwargs.get("speaker") == "romek":
            return {"denied": True, "route": "WAKE_DENIED"}
        return {"denied": False, "route": "LOCAL_HA"}


class TestAdminExtensions(unittest.TestCase):
    def test_router_feedback_persists_and_learns_live(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            res = ext.submit_router_feedback(
                query="Ile kilometrów jest do Księżyca?",
                expected_label="GEMINI_GENERAL",
                previous_label="LOCAL_PRIVATE",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["expected_label"], "GEMINI_GENERAL")
            self.assertEqual(len(ctx.saved_router_examples), 1)
            self.assertEqual(ctx.saved_router_examples[0][2], "admin_feedback")
            with self.assertRaises(ValueError):
                ext.submit_router_feedback(query="test", expected_label="INVALID_ROUTE")

    def test_presence_timed_override_set_get_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            self.assertIsNone(ext.get_presence_override())
            set_res = ext.set_presence_override(mode="GUESTS", duration_minutes=180, remote_audience=False, reason="Kolacja")
            self.assertTrue(set_res["active"])
            self.assertEqual(set_res["override"]["mode"], "GUESTS")
            self.assertEqual(ctx._r.ttl(HPS_OVERRIDE_REDIS_KEY), 180 * 60)

            got = ext.get_presence_override()
            self.assertIsNotNone(got)
            self.assertEqual(got["mode"], "GUESTS")

            # Active jobs tray must surface timed presence override + busy Gemma
            jobs = ext.get_active_jobs(llms=ctx.probe_llms())
            kinds = {j["kind"] for j in jobs["items"]}
            self.assertIn("presence_override", kinds)
            self.assertIn("llm_busy", kinds)

            clr = ext.set_presence_override(clear=True)
            self.assertFalse(clr["active"])
            self.assertIsNone(ext.get_presence_override())

    def test_manual_permanent_l3_fact_creation_and_embedding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            res = ext.create_permanent_l3_fact(
                content="Romek ma uczulenie na orzechy włoskie.",
                category="health",
                scope="HOUSEHOLD",
                owner_id="romek",
                flags=["RELATIVES", "INVALID_IGNORED"],
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["has_embedding"])
            self.assertEqual(res["flags"], ["RELATIVES"])
            self.assertEqual(len(ctx.saved_l3), 1)
            self.assertIn(1, ctx.saved_l3_embeddings)
            self.assertEqual(len(ctx.saved_l3_embeddings[1]), 1024)

            # Inbox reject/delete uses admin_delete_memory_items with strict keyword-only signature
            del_res = ext.handle_inbox_fact_action(1, "delete")
            self.assertTrue(del_res["ok"])
            self.assertEqual(del_res["deleted"], 1)
            self.assertEqual(ctx.deleted_items, [("l3", [1], False)])
            self.assertTrue(ctx.saved_l3[0]["confirmed"])

    def test_pii_scrubber_tester_and_latency_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            pii = ext.test_pii_scrubber("Zadzwoń pod +48 601-234-567 albo napisz jan@example.com")
            self.assertTrue(pii["changed"])
            self.assertGreaterEqual(pii["masked_count"], 2)
            self.assertNotIn("601-234-567", pii["scrubbed"])

            ext.record_latency("chat", backend="bocian", ttft_ms=820.5, total_ms=1450.2)
            ext.record_latency("chat", backend="bocian", ttft_ms=910.0, total_ms=1600.0)
            ext.record_latency("tts", backend="wilga", total_ms=180.0)
            summary = ext._compute_latency_summary()
            self.assertEqual(summary["bocian_ttft"]["count"], 2)
            self.assertEqual(summary["tts"]["count"], 1)
            self.assertGreater(ctx._r.llen(LATENCY_TELEMETRY_KEY), 0)

    def test_places_calendars_editor_and_backup_excludes_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            pc = ext.get_places_and_calendars()
            self.assertEqual(len(pc["known_places"]), 2)

            saved = ext.save_known_places(
                places=[{"name": "Maple Bear", "minutes": 14}, {"name": "Dentysta", "minutes": 22}],
                default_travel_minutes=18,
                departure_buffer_minutes=8,
            )
            self.assertEqual(saved["default_travel_minutes"], 18)
            self.assertEqual(len(saved["known_places"]), 2)

            # Backup export MUST NEVER include GEMINI_API_KEY or HA_TOKEN!
            snap = ext.export_config_snapshot()
            self.assertEqual(snap["schema"], "alfred-config-snapshot-v1")
            self.assertFalse(snap["secrets_included"])
            self.assertNotIn("GEMINI_API_KEY", snap["config"])
            self.assertNotIn("HA_TOKEN", snap["config"])
            self.assertNotIn("SECRET_KEY_NEVER_EXPORT", json.dumps(snap))

            # Dry-run import -> confirm import
            prev = ext.import_config_snapshot(snap, dry_run=True)
            self.assertTrue(prev["dry_run"])
            self.assertEqual(prev["persons_count"], 2)

            imp = ext.import_config_snapshot(
                {**snap, "chat_scope_overrides": [{"platform": "whatsapp", "chat_id": "!abc", "scope": "HOUSEHOLD"}]},
                dry_run=False,
            )
            self.assertFalse(imp["dry_run"])
            self.assertEqual(imp["persons_applied"], 2)
            self.assertEqual(imp["overrides_applied"], 1)

    def test_biometrics_matrix_and_person_match_suggestions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            mat = ext.get_biometrics_matrix()
            self.assertTrue(mat["available"])
            self.assertEqual(len(mat["persons"]), 2)
            self.assertEqual(mat["risky_pairs"], [])
            by_pid = {r["person_id"]: r["scores"] for r in mat["matrix"]}
            self.assertEqual(by_pid["przemek"]["przemek"], 1.0)
            self.assertEqual(by_pid["przemek"]["marta"], 0.0)

            sugs = ext.get_person_match_suggestions()
            self.assertEqual(len(sugs["suggestions"]), 2)
            # Phone match must score 0.99 for Przemek, fuzzy name match for Marta
            by_sid = {s["sender_id"]: s for s in sugs["suggestions"]}
            self.assertEqual(by_sid["wa_777"]["suggested_person_id"], "przemek")
            self.assertGreaterEqual(by_sid["wa_777"]["confidence"], 0.95)
            self.assertEqual(by_sid["fb_999"]["suggested_person_id"], "marta")
            self.assertGreaterEqual(by_sid["fb_999"]["confidence"], 0.85)

    def test_smoke_suite_uses_zero_gemini_quota(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ext = AdminExtensions(ctx)
            res = ext.run_smoke_tests()
            self.assertEqual(res["gemini_quota_used"], 0)
            self.assertEqual(res["total"], 8)
            by_id = {c["id"]: c for c in res["checks"]}
            self.assertEqual(by_id["wake_guard"]["status"], "ok")
            self.assertEqual(by_id["u19_hardblock"]["status"], "ok")
            self.assertEqual(by_id["vault_iso"]["status"], "ok")
            self.assertEqual(by_id["pii_scrub"]["status"], "ok")
            self.assertEqual(by_id["embed_tts"]["status"], "ok")

    def test_home_summary_aggregates_all_sections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td)
            ctx.header_status = lambda: {
                "containers_running": 15,
                "containers_total": 16,
                "llms": ctx.probe_llms(),
                "active_jobs": {"count": 1, "items": [{"id": "llm:gemma", "kind": "llm_busy", "label": "Gemma pracuje", "detail": "1", "tab": "overview", "severity": "blue"}]},
            }
            ctx.proactive_overview = lambda force_refresh_calendar=False: {
                "policy": {"allow_voice": True, "house_mode": "SOLO_PRZEMEK"},
                "upcoming": [],
                "action_digests": [],
            }
            ctx.bridge_monitor = types.SimpleNamespace(check_all=lambda: {"whatsapp": {"status": "ok"}, "signal": {"status": "down"}})
            ctx.pg.admin_memory_stats = lambda include_vaults=False: {
                "l1": {"total": 10, "last_24h": 2},
                "l2": {"total": 5},
                "l3": {"total": 12, "total_household": 9},
                "kg": {"entities": 8, "relations": 14},
                "messages": {"total_public": 2100, "digests_total": 8},
                "chat_apps": {},
            }
            ext = AdminExtensions(ctx)
            home = ext.get_home_summary()
            self.assertEqual(home["memory"]["l2_total"], 5)
            self.assertEqual(home["memory"]["l3_total"], 9)
            self.assertEqual(home["biometrics"]["enrolled_count"], 2)
            self.assertEqual(home["tts"]["engine"], "wilga")
            self.assertEqual(len(home["zones"]), 4)
            # Attention list should flag busy Gemma + down Signal bridge
            titles = " ".join(a["title"] for a in home["attention"])
            self.assertIn("Gemma", titles)
            self.assertIn("signal", titles)
            self.assertEqual(home["sidebar_badges"]["bridges_down"], 1)

            # Sidebar badges should detect down bridge container cleanly
            badges = ext.get_sidebar_badges(
                containers=[
                    {"service": "mautrix-whatsapp", "state": "running", "health": "healthy"},
                    {"service": "mautrix-meta", "state": "exited", "health": ""},
                    {"service": "signal-api", "state": "running", "health": "unhealthy"},
                ]
            )
            self.assertEqual(badges["bridges_down"], 2)

    def test_kg_duplicate_detection_rejects_first_name_only_and_supports_ignore_unignore(self) -> None:
        """Shared first name alone MUST NOT suggest merging person entities, while genuine duplicates & Ignore work."""
        # 1. Bare first name vs full name (EVEN when full name has first name in aliases!) -> NOT suggested!
        e_ola_bare = (113, "person", "Aleksandra", [], "HOUSEHOLD")
        e_ola_full = (116, "person", "Aleksandra Stańczyk", ["Aleksandra"], "HOUSEHOLD")
        self.assertIsNone(classify_kg_duplicate_pair(e_ola_bare, e_ola_full))

        # 2. Same first name, different surnames or initials -> NOT suggested!
        self.assertIsNone(
            classify_kg_duplicate_pair(
                (1, "person", "Anna Kowalska", ["Anna"], "HOUSEHOLD"),
                (2, "person", "Anna Nowak", ["Anna"], "HOUSEHOLD"),
            )
        )
        self.assertIsNone(
            classify_kg_duplicate_pair(
                (3, "person", "Anna K.", [], "HOUSEHOLD"),
                (4, "person", "Anna P.", [], "HOUSEHOLD"),
            )
        )

        # 3. Distinct single first names with high SequenceMatcher ratio -> NOT suggested!
        self.assertIsNone(classify_kg_duplicate_pair((5, "person", "Tomek", [], "HOUSEHOLD"), (6, "person", "Romek", [], "HOUSEHOLD")))
        self.assertIsNone(classify_kg_duplicate_pair((7, "person", "Anna", [], "HOUSEHOLD"), (8, "person", "Hanna", [], "HOUSEHOLD")))
        self.assertIsNone(classify_kg_duplicate_pair((9, "person", "Kasia", [], "HOUSEHOLD"), (10, "person", "Basia", [], "HOUSEHOLD")))
        self.assertIsNone(classify_kg_duplicate_pair((11, "person", "Bartek", [], "HOUSEHOLD"), (12, "person", "Bartosz Nitecki", [], "HOUSEHOLD")))

        # 4. Same surname but unrelated first names (spouses) -> NOT suggested!
        self.assertIsNone(
            classify_kg_duplicate_pair(
                (13, "person", "Przemek Świercz", [], "HOUSEHOLD"),
                (14, "person", "Marta Świercz", [], "HOUSEHOLD"),
            )
        )

        # 5. Genuine person duplicates -> MUST be suggested!
        # 5a. Bridge tag copy ('Bogdan Misiek' vs 'Bogdan Misiek (WA)')
        hit_wa = classify_kg_duplicate_pair(
            (20, "person", "Bogdan Misiek", [], "PRIVATE:przemek"),
            (21, "person", "Bogdan Misiek (WA)", [], "PRIVATE:przemek"),
        )
        self.assertIsNotNone(hit_wa)
        # 5b. Same surname + related first name ('Bartek Nitecki' vs 'Bartosz Nitecki')
        hit_dim = classify_kg_duplicate_pair(
            (22, "person", "Bartek Nitecki", [], "PRIVATE:przemek"),
            (23, "person", "Bartosz Nitecki", [], "PRIVATE:przemek"),
        )
        self.assertIsNotNone(hit_dim)
        # 5c. Shared strong identifier alias (phone/email)
        hit_phone = classify_kg_duplicate_pair(
            (24, "person", "Aleksandra", ["+48500111222"], "HOUSEHOLD"),
            (25, "person", "Aleksandra Stańczyk", ["+48500111222"], "HOUSEHOLD"),
        )
        self.assertIsNotNone(hit_phone)
        # 5d. Same first name + shared specific non-household KG relation neighbor ('maple bear')
        hit_rel = classify_kg_duplicate_pair(
            e_ola_bare,
            e_ola_full,
            rel_neighbors={
                "aleksandra": {"maple bear", "romek"},
                "aleksandra stanczyk": {"maple bear", "przemek"},
            },
        )
        self.assertIsNotNone(hit_rel)
        self.assertIn("maple bear", hit_rel[0])

        # 5e. Household-only shared relation neighbor ('romek'/'przemek') is NOT enough by itself!
        self.assertIsNone(
            classify_kg_duplicate_pair(
                e_ola_bare,
                e_ola_full,
                rel_neighbors={
                    "aleksandra": {"romek", "przemek"},
                    "aleksandra stanczyk": {"romek", "przemek"},
                },
            )
        )

        # 6. Non-person entities ('organization') still match partial names cleanly
        org_a = (30, "organization", "Maple Bear", [], "HOUSEHOLD")
        org_b = (31, "organization", "Przedszkole Maple Bear", [], "HOUSEHOLD")
        self.assertIsNotNone(classify_kg_duplicate_pair(org_a, org_b))

        # 7. Ignored pairs are suppressed by find_kg_duplicate_entities & restored when removed
        ents = [e_ola_bare, e_ola_full, org_a, org_b]
        found_before = find_kg_duplicate_entities(ents, ignored_pairs=set())
        self.assertEqual(len(found_before), 1)
        self.assertEqual(found_before[0]["entity_a"]["entity_id"], 30)

        found_after = find_kg_duplicate_entities(ents, ignored_pairs={(30, 31)})
        self.assertEqual(found_after, [])

        # 8. AdminExtensions ignore / unignore delegation
        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td, debug_mode=True)
            ignored_store: set[tuple[int, int]] = set()

            def _ign(*, entity_a_id: int, entity_b_id: int, reason: str = "", allow_vaults: bool = False):
                lo, hi = sorted((int(entity_a_id), int(entity_b_id)))
                ignored_store.add((lo, hi))
                return {"ok": True, "entity_a_id": lo, "entity_b_id": hi}

            def _unign(*, entity_a_id: int, entity_b_id: int):
                lo, hi = sorted((int(entity_a_id), int(entity_b_id)))
                ignored_store.discard((lo, hi))
                return {"ok": True, "removed": 1, "entity_a_id": lo, "entity_b_id": hi}

            ctx.pg.admin_ignore_kg_duplicate = _ign
            ctx.pg.admin_unignore_kg_duplicate = _unign
            ext = AdminExtensions(ctx)
            r_ig = ext.ignore_kg_duplicate(entity_a_id=31, entity_b_id=30, reason="część nazwy")
            self.assertTrue(r_ig["ok"])
            self.assertIn((30, 31), ignored_store)
            r_un = ext.unignore_kg_duplicate(entity_a_id=30, entity_b_id=31)
            self.assertTrue(r_un["ok"])
            self.assertNotIn((30, 31), ignored_store)

    def test_unified_background_jobs_tracker_cross_container_and_sentiment_ai_summary(self) -> None:
        from orchestrator.admin_server import AlfredAdminContext
        from orchestrator.job_tracker import BackgroundJobTracker
        from orchestrator.sentiment import SentimentEngine

        class _SharedFakeRedis:
            def __init__(self) -> None:
                self.kv: dict[str, str] = {}
                self.lists: dict[str, list[str]] = {}

            def setex(self, k: str, _ttl: int, v: str) -> None:
                self.kv[k] = v

            def delete(self, k: str) -> None:
                self.kv.pop(k, None)

            def keys(self, pattern: str) -> list[str]:
                prefix = pattern.rstrip("*")
                return [k for k in self.kv if k.startswith(prefix)]

            def mget(self, keys: list[str]) -> list[str | None]:
                return [self.kv.get(k) for k in keys]

            def lpush(self, k: str, v: str) -> None:
                self.lists.setdefault(k, []).insert(0, v)

            def ltrim(self, k: str, start: int, end: int) -> None:
                self.lists[k] = self.lists.get(k, [])[start : end + 1]

            def expire(self, _k: str, _ttl: int) -> None:
                pass

            def lrange(self, k: str, start: int, end: int) -> list[str]:
                return self.lists.get(k, [])[start : end + 1]

        shared_r = _SharedFakeRedis()
        admin_tracker = BackgroundJobTracker(redis_client=shared_r, source="admin-ui")
        orch_tracker = BackgroundJobTracker(redis_client=shared_r, source="orchestrator")

        with tempfile.TemporaryDirectory() as td:
            ctx = _FakeCtx(td, debug_mode=True)
            ctx.jobs = admin_tracker
            ctx._job_tracker = lambda: admin_tracker
            ext = AdminExtensions(ctx)

            # 1. Cross-container job started in orchestrator MUST appear live in admin-ui get_active_jobs()
            with orch_tracker.track(
                kind="sched_hourly_l3",
                label="Harmonogram: L2 → L3 + KG (Gemma)",
                detail="Cogodzinna konsolidacja",
                tab="memory",
                subtab="dreaming",
                severity="warn",
            ):
                # 2. Simultaneous in-process job in admin-ui (e.g. sentiment AI report)
                with admin_tracker.track(
                    kind="sentiment_summary",
                    label="Raport opisowy sentymentu (AI)",
                    detail="Gemma-4-12B analizuje wątki…",
                    tab="sentiment",
                    severity="purple",
                ) as jh:
                    aj = ext.get_active_jobs()
                    kinds = {j["kind"] for j in aj["items"]}
                    self.assertIn("sched_hourly_l3", kinds)
                    self.assertIn("sentiment_summary", kinds)
                    self.assertGreaterEqual(aj["count"], 2)
                    jh.finish_detail = "Przemek ↔ Marta • gemma-4-12b"

            # After both finish, active count returns to 0 and BOTH appear in recent!
            aj_after = ext.get_active_jobs()
            self.assertEqual(aj_after["count"], 0)
            recent_kinds = [r["kind"] for r in aj_after["recent"]]
            self.assertIn("sentiment_summary", recent_kinds)
            self.assertIn("sched_hourly_l3", recent_kinds)

        # 3. Real AlfredAdminContext.generate_sentiment_narrative tracks active job while LLM runs
        import threading

        seen_during_llm: list[str] = []
        actx = object.__new__(AlfredAdminContext)
        actx.debug_mode = True
        actx._sentiment_lock = threading.Lock()
        actx._sentiment_state = {"running": False, "status": "idle"}
        actx.jobs = BackgroundJobTracker(redis_client=None, source="admin-ui")
        actx.pg = types.SimpleNamespace(
            query_sentiment_overview=lambda **_kw: {
                "filters": {
                    "category": "residents_dm",
                    "days": 30,
                    "date_from": "",
                    "date_to": "",
                    "platform": "",
                    "chat_id": "",
                    "zone": "",
                    "speaker": "",
                    "arc": "",
                    "override_filter": "",
                },
                "summary": {"total": 2, "threads_total": 1, "avg_score": 0.4, "positive_pct": 100, "neutral_pct": 0, "negative_pct": 0},
                "by_category": [],
                "by_speaker": [],
                "by_chat": [],
                "timeline": [],
                "samples_for_report": {"positive_threads": [], "negative_threads": [], "resolved_threads": [], "recent_threads": []},
                "filters_meta": {"chats": [], "speakers": []},
            },
            load_latest_sentiment_report=lambda _k: None,
        )
        actx.sentiment = SentimentEngine(pg=actx.pg, embedder=None)

        class _SpyLLM:
            def run_skill(self, _skill: str, _vars: dict[str, Any], **_kw: Any):
                # Inspect active jobs WHILE the LLM is generating the summary!
                for j in actx.jobs.list_active():
                    seen_during_llm.append(j["kind"])
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "headline": "Ciepła komunikacja.",
                                        "atmosphere_label": "Pogodny",
                                        "summary_narrative": "Rozmowy są bardzo serdeczne.",
                                        "highlights_positive": ["Wsparcie"],
                                        "tension_sources": [],
                                        "communication_dynamics": "Stabilna.",
                                        "recommendations": [],
                                    }
                                )
                            }
                        }
                    ]
                }

        actx.llm = _SpyLLM()
        out = actx.generate_sentiment_narrative(category="residents_dm", days=30)
        self.assertTrue(out["ok"])
        self.assertIn("sentiment_summary", seen_during_llm)
        self.assertEqual(actx.jobs.list_active(), [])
        self.assertEqual(actx.jobs.list_recent()[0]["kind"], "sentiment_summary")


if __name__ == "__main__":
    unittest.main()
