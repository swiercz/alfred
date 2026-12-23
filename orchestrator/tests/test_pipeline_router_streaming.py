"""Unit tests for fast Router, SentenceChunker, GeminiClient EgressGuard, and MemoryPipeline."""

from __future__ import annotations

import json
import unittest

from orchestrator.egress import EgressBlockedError, EgressGuard
from orchestrator.memory_pipeline import MemoryPipeline
from orchestrator.privacy import CallSignals, PresentPerson, resolve_privacy_state
from orchestrator.router import RouteTarget, classify_query
from orchestrator.streaming import GeminiClient, SentenceChunker, stream_sentences


class _FakeLLM:
    def run_skill(self, skill_name, inputs, **_kw):
        if skill_name == "l2-topic-change":
            return {"choices": [{"message": {"content": json.dumps({"topic_changed": True, "new_topic": "serwis zmywarki"})}}]}
        if skill_name == "l2-update":
            st = json.loads(inputs["l2_state"])
            st["topic"] = st["topic"] or "urodziny babci"
            st["decisions"].append("przyjęcie w sobotę")
            return {"choices": [{"message": {"content": json.dumps(st, ensure_ascii=False)}}]}
        if skill_name == "l3-facts":
            return {"choices": [{"message": {"content": json.dumps({
                "facts": [{
                    "source": "[Przemek] Kupiłem Marcie kolczyki, tylko nic jej nie mów.",
                    "content": "Przemek kupił Marcie kolczyki.",
                    "about": "Marta",
                    "category": "family",
                    "scope": "PRIVATE:marta",  # wrong scope on purpose -> must be fixed to PRIVATE:przemek
                    "secret_cue": "tylko nic jej nie mów",
                }]
            }, ensure_ascii=False)}}]}
        raise AssertionError(f"unexpected skill {skill_name}")


class TestRouterAndStreaming(unittest.TestCase):
    def test_fast_router_classifications(self) -> None:
        self.assertEqual(classify_query("Zgaś światło w kuchni.").target, RouteTarget.LOCAL_HA)
        self.assertEqual(classify_query("Dopisz mleko do listy zakupów.").target, RouteTarget.LOCAL_HA)
        self.assertEqual(classify_query("Czy Romek ma uczulenie na orzechy?").target, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(classify_query("Ile wyniosła faktura za prąd?").target, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(classify_query("Co mam jutro w kalendarzu?").target, RouteTarget.GEMINI_WITH_CONTEXT)
        self.assertEqual(classify_query("Dlaczego niebo jest niebieskie?").target, RouteTarget.GEMINI_GENERAL)
        # Private mode or offline forces LOCAL_PRIVATE even for general questions
        self.assertEqual(
            classify_query("Dlaczego niebo jest niebieskie?", private_mode=True).target,
            RouteTarget.LOCAL_PRIVATE,
        )
        self.assertEqual(
            classify_query("Dlaczego niebo jest niebieskie?", cloud_available=False).target,
            RouteTarget.LOCAL_PRIVATE,
        )

    def test_sentence_chunker_streaming_and_limits(self) -> None:
        tokens = ["Pierwsze ", "zdanie. ", "Drugie ", "zdanie! ", "Trzecie ", "zdanie? ", "Czwarte ", "zdanie."]
        sents = list(stream_sentences(iter(tokens), max_sentences=3))
        self.assertEqual(sents, ["Pierwsze zdanie.", "Drugie zdanie!", "Trzecie zdanie?"])

        ch = SentenceChunker(max_sentences=3)
        emitted = []
        for t in ["Jutro o 17:30 ", "masz zebranie. ", "[MORE]"]:
            emitted.extend(ch.feed(t))
        emitted.extend(ch.flush())
        self.assertEqual(emitted, ["Jutro o 17:30 masz zebranie."])
        self.assertTrue(ch.has_more)

    def test_gemini_client_blocks_strict_local_before_network(self) -> None:
        guard = EgressGuard()
        client = GeminiClient(egress=guard, api_key="dummy-key")
        with self.assertRaises(EgressBlockedError):
            list(
                client.stream_answer(
                    system_prompt="sys",
                    user_prompt="raw L1 transcript",
                    data_classes={"raw_l1_transcript"},
                )
            )
        self.assertEqual(len(guard.records), 1)
        self.assertTrue(guard.records[0].blocked)

    def test_memory_pipeline_topic_switch_and_remote_audience_block(self) -> None:
        pipe = MemoryPipeline(llm=_FakeLLM())
        przemek = PresentPerson("przemek", "owner", zone="salon")
        marta = PresentPerson("marta", "owner", zone="salon")
        fam = resolve_privacy_state([przemek, marta])

        r1 = pipe.process_chunk(
            zone="salon",
            utterances=[{"speaker": "Przemek", "text": "Kupiłem Marcie kolczyki, tylko nic jej nie mów."}],
            privacy=fam,
        )
        self.assertTrue(r1["recorded"])
        self.assertFalse(r1["topic_changed"])

        # Second chunk triggers topic change -> extracts L3 candidate & fixes scope to PRIVATE:przemek
        r2 = pipe.process_chunk(
            zone="salon",
            utterances=[{"speaker": "Marta", "text": "Zmywarka znowu nie działa."}],
            privacy=fam,
        )
        self.assertTrue(r2["topic_changed"])
        self.assertEqual(len(r2["l3_candidates"]), 1)
        self.assertEqual(r2["l3_candidates"][0]["scope"], "PRIVATE:przemek")

        # REMOTE_AUDIENCE blocks recording completely
        call_state = resolve_privacy_state([przemek], call_signals=CallSignals(one_sided_speech=True))
        r3 = pipe.process_chunk(
            zone="salon",
            utterances=[{"speaker": "Przemek", "text": "Tak, omówmy ofertę z klientem."}],
            privacy=call_state,
        )
        self.assertFalse(r3["recorded"])


if __name__ == "__main__":
    unittest.main()
