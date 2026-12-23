"""Live integration tests against Docker PostgreSQL, Redis-L1, Bocian (:8443), and Gemma (:8445).

Skipped unless ALFRED_LIVE_TESTS=1 is set in the environment.
"""

from __future__ import annotations

import json
import os
import unittest

from orchestrator.egress import EgressBlockedError, EgressGuard
from orchestrator.llm_client import LocalLLMClient
from orchestrator.storage import PostgresStore, RedisL1Buffer


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "set ALFRED_LIVE_TESTS=1 to run live tests")
class TestLiveStack(unittest.TestCase):
    def test_postgres_persons_and_egress_log(self) -> None:
        store = PostgresStore()
        reg = store.load_persons()
        self.assertEqual(reg.get("przemek").voice_access, "full")
        self.assertEqual(reg.get("marta").form("D"), "Marty")
        self.assertEqual(reg.get("romek").voice_access, "none")

        guard = EgressGuard(log_sink=store.log_egress)
        rec = guard.check_and_log(
            destination="gemini", model="gemini-flash", purpose="live_integration_test",
            payload_bytes=256, data_classes={"l2_summary"},
        )
        self.assertFalse(rec.blocked)
        with self.assertRaises(EgressBlockedError):
            guard.check_and_log(
                destination="gemini", model="gemini-flash", purpose="live_integration_test",
                payload_bytes=512, data_classes={"raw_l1_transcript"},
            )

    def test_redis_l1_ram_buffer_and_forget(self) -> None:
        buf = RedisL1Buffer()
        self.assertTrue(buf.ping())
        zone = "test_integration_zone"
        buf.clear_zone(zone)
        buf.append_utterance(zone, "Przemek", "Testowa wypowiedź do usunięcia.")
        self.assertEqual(len(buf.recent_utterances(zone)), 1)
        removed = buf.forget_last(zone, seconds=60)
        self.assertGreaterEqual(removed, 1)
        self.assertEqual(buf.recent_utterances(zone), [])
        buf.clear_zone(zone)

    def test_live_bocian_and_gemma_routing(self) -> None:
        client = LocalLLMClient()
        # Interactive skill -> Bocian (:8443)
        resp_b = client.run_skill(
            "needs-action-today",
            {"today": "wtorek, 12 stycznia 2027", "source": "e-mail: administracja",
             "message": "Nowy numer gazetki osiedlowej jest dostępny na stronie."},
        )
        ans_b = resp_b["choices"][0]["message"]["content"].strip()
        self.assertEqual(ans_b, "NIE")

        # L1->L2 skill -> Gemma-4-12B (:8445)
        resp_g = client.run_skill(
            "l2-topic-change",
            {"summary": "Przemek i Marta planują ferie zimowe w górach.",
             "transcript": "[Marta] Zmywarka znowu nie odpompowuje wody, zadzwoń jutro do serwisu."},
        )
        obj_g = json.loads(resp_g["choices"][0]["message"]["content"])
        self.assertTrue(obj_g["topic_changed"])


if __name__ == "__main__":
    unittest.main()
