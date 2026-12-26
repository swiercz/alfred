"""Tests for Alfred Web Admin Console, Vault Isolation, Date-Range Purge, Config Masking, and Full-Flow Web Chat."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from orchestrator.admin_server import (
    AlfredAdminContext,
    DockerUnixClient,
    EnvConfigManager,
    create_server,
    mask_secret,
)
from orchestrator.privacy import L3Fact
from orchestrator.storage import PostgresStore

LIVE = os.environ.get("ALFRED_LIVE_TESTS") == "1"


class _FakeRedis:
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.kv: dict[str, str] = {"alfred:gemini:cooldown:gemini-3-flash-preview": "daily_quota"}
        self.zsets: dict[str, list[tuple[float, str]]] = {
            "l1:biuro": [
                (1700000001.0, json.dumps({"ts": 1700000001.0, "speaker": "przemek", "text": "Sprawdź kalendarz na jutro"})),
            ]
        }
        self.stream_entries: list[tuple[str, dict[str, str]]] = []
        self.flushed = False

    def sadd(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).add(v)

    def srem(self, k: str, v: str) -> None:
        self.sets.setdefault(k, set()).discard(v)

    def sismember(self, k: str, v: str) -> bool:
        return v in self.sets.get(k, set())

    def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))

    def keys(self, pat: str) -> list[str]:
        pfx = pat.rstrip("*")
        all_keys = set(self.kv) | set(self.zsets)
        return sorted(k for k in all_keys if k.startswith(pfx))

    def zrevrange(self, k: str, start: int, end: int) -> list[str]:
        items = sorted(self.zsets.get(k, []), key=lambda x: x[0], reverse=True)
        slice_end = None if end < 0 else end + 1
        return [val for _score, val in items[start:slice_end]]

    def zremrangebyscore(self, k: str, min_s: float, _max_s: Any) -> int:
        before = self.zsets.get(k, [])
        after = [(sc, v) for sc, v in before if sc < float(min_s)]
        self.zsets[k] = after
        return len(before) - len(after)

    def ttl(self, k: str) -> int:
        return 120 if k in self.kv else -2

    def get(self, k: str) -> str | None:
        return self.kv.get(k)

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                n += 1
        return n

    def xlen(self, _k: str) -> int:
        return len(self.stream_entries)

    def xadd(self, k: str, fields: dict[str, str], **_kw: Any) -> str:
        self.stream_entries.append((k, dict(fields)))
        return f"1700000000-{len(self.stream_entries)}"

    def info(self, _section: str) -> dict[str, Any]:
        return {"used_memory_human": "1.2M"}

    def dbsize(self) -> int:
        return 3

    def flushdb(self) -> None:
        self.flushed = True


class _FakePG:
    def __init__(self) -> None:
        self.purge_calls: list[dict[str, Any]] = []
        self.saved_l1: list[dict[str, Any]] = []
        self.l3_rows = [
            L3Fact(fact_id=1, scope="HOUSEHOLD", content="Romek chodzi do przedszkola Motylki.", owner_id="przemek", category="family"),
            L3Fact(fact_id=2, scope="PRIVATE:przemek", content="TAJNY prezent urodzinowy dla Marty: zegarek.", owner_id="przemek", category="gift"),
            L3Fact(fact_id=3, scope="HOUSEHOLD", content="Sekretna notatka z flagą SECRET.", owner_id="marta", category="general", flags=frozenset({"SECRET"})),
        ]

    def load_router_examples(self) -> list[tuple[str, str, str]]:
        return []

    def search_memory_l3(self, _q: str, **_kw: Any) -> list[L3Fact]:
        return list(self.l3_rows)

    def recent_l2_summaries(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    def delete_recent_l1(self, **_kw: Any) -> int:
        return 2

    def save_l1_utterance(self, **kwargs: Any) -> int:
        self.saved_l1.append(kwargs)
        return len(self.saved_l1)

    def log_egress(self, _rec: Any) -> None:
        pass

    def log_action(self, **_kw: Any) -> None:
        pass

    def enqueue_router_sample(self, *_a: Any, **_kw: Any) -> None:
        pass

    def admin_memory_stats(self) -> dict[str, Any]:
        return {
            "vaults_accessible": False,
            "l1": {"total": 12, "last_24h": 4, "refined": 10, "earliest": None, "latest": None, "by_zone": []},
            "l2": {"total": 3, "earliest": None, "latest": None, "by_zone": []},
            "l3": {"total_public": 1, "confirmed": 1, "with_embeddings": 1, "earliest": None, "latest": None, "by_category": []},
            "kg": {"entities": 2, "relations": 1},
            "messages": {"total_public": 0, "by_platform_kind": [], "digests_total": 0, "digests_action_today": 0},
            "router_training": {"pending_queue": 0, "examples": 0},
        }

    def admin_browse_memory(self, layer: str, **_kw: Any) -> list[dict[str, Any]]:
        if layer == "l3":
            return [{"id": 1, "scope": "HOUSEHOLD", "category": "family", "content": "Romek chodzi do przedszkola Motylki."}]
        return []

    def admin_purge_time_range(self, **kwargs: Any) -> dict[str, int]:
        self.purge_calls.append(kwargs)
        return {"l1": 5, "l2": 2, "total": 7}

    def admin_recent_audit(self, **_kw: Any) -> dict[str, list[dict[str, Any]]]:
        return {"egress_log": [], "actions_log": [], "kb_jobs": [], "bridge_health": []}


class _FakeGemini:
    api_key = "fake-test-key"
    thinking_level = "MINIMAL"
    use_google_search = False
    last_used_model = "gemini-3.1-flash-lite"

    def __init__(self) -> None:
        self.received_prompts: list[str] = []

    def stream_skill(self, skill_name: str, inputs: dict[str, Any], **_kw: Any):
        self.received_prompts.append(json.dumps(inputs, ensure_ascii=False))
        yield "Stolicą Australii jest Canberra. "
        yield "Leży między Sydney a Melbourne."


class TestAdminConsoleUnit(unittest.TestCase):
    def test_env_config_manager_masks_secrets_and_preserves_untouched_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text(
                "# Comment preserved\n"
                "GEMINI_API_KEY=AIzaSySecret123456789\n"
                "HA_URL=http://172.23.0.10:8123\n"
                "HA_TOKEN=\n"
                "MATRIX_SYNC_ACCOUNTS=przemek:super_secret_matrix_token\n"
                "POSTGRES_PASSWORD=never_touch_me\n",
                encoding="utf-8",
            )
            mgr = EnvConfigManager(env_p)
            view = {x["key"]: x for x in mgr.get_public_view()}
            self.assertEqual(view["GEMINI_API_KEY"]["value"], mask_secret("AIzaSySecret123456789"))
            self.assertNotIn("Secret123456789", view["GEMINI_API_KEY"]["value"])
            self.assertTrue(view["GEMINI_API_KEY"]["is_set"])
            self.assertFalse(view["MATRIX_SYNC_ACCOUNTS"]["editable"])

            # Submitting masked GEMINI_API_KEY must NOT overwrite real key; updating HA_URL + HA_TOKEN must work
            updated = mgr.update(
                {
                    "GEMINI_API_KEY": view["GEMINI_API_KEY"]["value"],
                    "HA_URL": "http://172.23.0.11:8123",
                    "HA_TOKEN": "new_ha_token_xyz",
                    "MATRIX_SYNC_ACCOUNTS": "hacked",  # read-only -> ignored
                }
            )
            self.assertEqual(updated, ["HA_TOKEN", "HA_URL"])
            raw = env_p.read_text(encoding="utf-8")
            self.assertIn("GEMINI_API_KEY=AIzaSySecret123456789", raw)
            self.assertIn("HA_URL=http://172.23.0.11:8123", raw)
            self.assertIn("HA_TOKEN=new_ha_token_xyz", raw)
            self.assertIn("MATRIX_SYNC_ACCOUNTS=przemek:super_secret_matrix_token", raw)
            self.assertIn("# Comment preserved", raw)

            with self.assertRaises(ValueError):
                mgr.update({"HA_URL": "http://bad\nINJECT=1"})

    def test_docker_client_blocks_non_whitelisted_restarts(self) -> None:
        dc = DockerUnixClient("/nonexistent/docker.sock")
        for protected in ("postgres", "redis", "bocian", "webui", "admin-ui"):
            with self.assertRaises(PermissionError):
                dc.restart_service(protected)

    def test_admin_http_api_vault_isolation_purge_and_full_flow_chat_mocked_gemini(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            env_p.write_text("GEMINI_API_KEY=test_key_1234567890\n", encoding="utf-8")
            fake_pg = _FakePG()
            fake_gem = _FakeGemini()
            fake_r = _FakeRedis()

            ctx = AlfredAdminContext(
                pg=fake_pg,  # type: ignore[arg-type]
                env_path=env_p,
                docker=DockerUnixClient("/nonexistent/docker.sock"),
                gemini=fake_gem,  # type: ignore[arg-type]
                enable_embedder=False,
            )
            ctx.privacy_store._r = fake_r
            ctx.redis_l1._r = fake_r
            ctx.l1_stream._r = fake_r

            srv = create_server(ctx, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get_json(path: str) -> dict[str, Any]:
                    with urllib.request.urlopen(base + path, timeout=5) as r:
                        return json.loads(r.read().decode("utf-8"))

                def post_json(path: str, body: dict[str, Any]) -> dict[str, Any]:
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return json.loads(r.read().decode("utf-8"))

                # 1. Health & Memory stats report vaults_accessible=False, debug_mode=False
                h = get_json("/health")
                self.assertFalse(h["vaults_accessible"])
                self.assertFalse(h["debug_mode"])
                self.assertFalse(get_json("/api/memory/stats")["vaults_accessible"])

                # 1b. In normal mode (debug_mode=False), raw memory browsing MUST be blocked (HTTP 403)
                for dbg_path in ("/api/memory/browse?layer=l1", "/api/debug/memory/browse?layer=l3", "/api/debug/redis-l1"):
                    with self.assertRaises(urllib.error.HTTPError) as dbg_err:
                        get_json(dbg_path)
                    self.assertEqual(dbg_err.exception.code, 403)

                # 1c. Enabling debug_mode unlocks L1/L2/public-L3/Redis-L1 browsing while keeping vaults excluded!
                ctx.debug_mode = True
                self.assertTrue(get_json("/health")["debug_mode"])
                l3_dbg = get_json("/api/debug/memory/browse?layer=l3")
                self.assertTrue(l3_dbg["debug_mode"])
                self.assertTrue(l3_dbg["vaults_excluded"])
                self.assertEqual(len(l3_dbg["rows"]), 1)
                self.assertNotIn("TAJNY", json.dumps(l3_dbg))
                rl1_dbg = get_json("/api/debug/redis-l1")
                self.assertTrue(rl1_dbg["debug_mode"])
                self.assertEqual(len(rl1_dbg["rows"]), 1)
                self.assertEqual(rl1_dbg["rows"][0]["zone"], "biuro")
                self.assertIn("kalendarz", rl1_dbg["rows"][0]["text"])
                rl1_via_browse = get_json("/api/debug/memory/browse?layer=redis_l1&q=kalendarz")
                self.assertEqual(len(rl1_via_browse["rows"]), 1)
                ctx.debug_mode = False

                # 2. Full-Flow Chat through mocked Gemini: vault PRIVATE:przemek & SECRET MUST NEVER leak!
                ctx.debug_mode = True
                chat_res = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii? Mój numer +48 601-234-567",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "house_mode": "SOLO_PRZEMEK",
                    },
                )
                self.assertEqual(chat_res["backend"], "gemini")
                self.assertEqual(chat_res["model_used"], "gemini-3.1-flash-lite")
                self.assertTrue(chat_res["vaults_excluded"])
                self.assertEqual(chat_res["l3_used"], 1)  # ONLY the 1 HOUSEHOLD fact, NEVER PRIVATE:* or SECRET!
                self.assertIn("debug_context", chat_res)
                self.assertEqual(len(chat_res["debug_context"]["l3_facts"]), 1)
                self.assertFalse(chat_res["saved_to_memory"])
                self.assertEqual(chat_res["memory_save"]["reason"], "disabled")
                self.assertEqual(len(fake_pg.saved_l1), 0)
                self.assertEqual(len(fake_r.stream_entries), 0)
                ctx.debug_mode = False
                self.assertIn("<PHONE_1>", chat_res["pii_masked"])
                self.assertIn("Canberra", chat_res["text"])
                for sent_payload in fake_gem.received_prompts:
                    self.assertNotIn("TAJNY prezent", sent_payload)
                    self.assertNotIn("Sekretna notatka", sent_payload)

                # 2b. Optional chat memory persistence: save_to_memory=True writes L1 PG + stream:l1_transcripts
                mem_on = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "house_mode": "SOLO_PRZEMEK",
                        "save_to_memory": True,
                    },
                )
                self.assertTrue(mem_on["saved_to_memory"])
                self.assertEqual(mem_on["memory_save"]["reason"], "saved_to_l1_pipeline")
                self.assertEqual(len(fake_pg.saved_l1), 1)
                self.assertEqual(fake_pg.saved_l1[0]["node_id"], "admin-web-chat")
                self.assertEqual(fake_pg.saved_l1[0]["speaker"], "przemek")
                self.assertEqual(len(fake_r.stream_entries), 1)
                self.assertEqual(fake_r.stream_entries[0][0], "stream:l1_transcripts")

                # 2c. save_to_memory=True MUST still respect PRIVATE_MODE / REMOTE_AUDIENCE & F16 privacy_cmd!
                mem_priv = post_json(
                    "/api/chat",
                    {
                        "question": "Alfred, zapomnij ostatnią minutę",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "save_to_memory": True,
                    },
                )
                self.assertFalse(mem_priv["saved_to_memory"])
                self.assertEqual(mem_priv["memory_save"]["reason"], "privacy_cmd_skipped")
                self.assertEqual(len(fake_pg.saved_l1), 1)

                mem_remote = post_json(
                    "/api/chat",
                    {
                        "question": "Jaka jest stolica Australii?",
                        "speaker": "przemek",
                        "zone": "biuro",
                        "remote_audience": True,
                        "save_to_memory": True,
                    },
                )
                self.assertFalse(mem_remote["saved_to_memory"])
                self.assertEqual(mem_remote["memory_save"]["reason"], "privacy_blocked")
                self.assertEqual(len(fake_pg.saved_l1), 1)

                # 3. Resident-Only Wake denied for romek
                denied = post_json("/api/chat", {"question": "Włącz światło", "speaker": "romek", "zone": "salon"})
                self.assertTrue(denied["denied"])
                self.assertEqual(denied["route"], "WAKE_DENIED")

                # 4. Date-Range Purge: preview -> reject without confirm -> execute with confirm
                now = dt.datetime.now(dt.timezone.utc)
                start_iso = (now - dt.timedelta(hours=1)).isoformat()
                end_iso = now.isoformat()
                prev = post_json("/api/memory/purge/preview", {"start": start_iso, "end": end_iso, "layers": ["l1", "l2"]})
                self.assertTrue(prev["dry_run"])
                self.assertTrue(prev["vaults_untouched"])
                self.assertEqual(prev["counts"]["total"], 7)

                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    post_json("/api/memory/purge", {"start": start_iso, "end": end_iso, "layers": ["l1"]})
                self.assertEqual(ctx_err.exception.code, 400)

                done = post_json(
                    "/api/memory/purge",
                    {"start": start_iso, "end": end_iso, "layers": ["l1", "l2"], "confirm": True},
                )
                self.assertFalse(done["dry_run"])
                self.assertTrue(done["vaults_untouched"])
                self.assertTrue(done["redis_l1_flushed"])
                self.assertTrue(fake_r.flushed)

                # 5. Cooldown reset
                cd_res = post_json("/api/gemini/reset-cooldowns", {})
                self.assertEqual(cd_res["cleared"], 1)
            finally:
                srv.shutdown()
                srv.server_close()


@unittest.skipUnless(LIVE, "Set ALFRED_LIVE_TESTS=1 for live PostgreSQL vault-isolation & purge E2E")
class TestAdminConsoleLivePostgres(unittest.TestCase):
    def test_live_vault_isolation_and_date_range_purge(self) -> None:
        pg = PostgresStore()
        tag = "ADMIN_PURGE_TEST_TOKEN_987123"
        vault_tag = "ADMIN_VAULT_SECRET_NEVER_VISIBLE_987123"
        t_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=2)

        l1_id = pg.save_l1_utterance(zone="biuro", speaker="przemek", text=f"Test rozmowy {tag}")
        pub_l3_id = pg.save_l3_fact_candidate(
            scope="HOUSEHOLD",
            owner_id="przemek",
            category="home",
            content=f"Jawny fakt testowy {tag}",
            source="[Przemek] test",
            confirmed=True,
        )
        vault_l3_id = pg.save_l3_fact_candidate(
            scope="PRIVATE:przemek",
            owner_id="przemek",
            category="gift",
            content=f"Sejf Przemka {vault_tag}",
            source="[Przemek] tajny prezent",
            flags=["SECRET"],
            confirmed=True,
        )
        t_end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)

        try:
            # 1. Admin browse MUST see public L3 & L1, NEVER PRIVATE:przemek vault!
            l3_rows = pg.admin_browse_memory("l3", limit=50, query="987123")
            contents = [r["content"] for r in l3_rows]
            self.assertTrue(any(tag in c for c in contents))
            self.assertFalse(any(vault_tag in c for c in contents))

            # 2. Date-range purge MUST delete L1 + public L3, leaving PRIVATE:przemek vault 100% intact!
            prev = pg.admin_purge_time_range(start_ts=t_start, end_ts=t_end, layers=["l1", "l3"], zone="biuro", dry_run=True)
            self.assertGreaterEqual(prev["l1"], 1)
            self.assertGreaterEqual(prev["l3"], 1)

            deleted = pg.admin_purge_time_range(start_ts=t_start, end_ts=t_end, layers=["l1", "l3"], zone="biuro", dry_run=False)
            self.assertGreaterEqual(deleted["l1"], 1)
            self.assertGreaterEqual(deleted["l3"], 1)

            # Confirm vault row still exists in PostgreSQL untouched!
            with pg._tx() as cur:
                cur.execute("SELECT COUNT(*) FROM memory_l3 WHERE fact_id = %s", (vault_l3_id,))
                self.assertEqual(int(cur.fetchone()[0]), 1)
                cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                self.assertEqual(int(cur.fetchone()[0]), 0)
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM memory_l1 WHERE utterance_id = %s", (l1_id,))
                cur.execute("DELETE FROM memory_l3 WHERE fact_id IN (%s, %s)", (pub_l3_id, vault_l3_id))


if __name__ == "__main__":
    unittest.main()
