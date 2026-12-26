"""Unit tests for TurnHandler: zero-leak context downgrade, Gemini/Bocian streaming, SafetyPolicy."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from orchestrator.apartment import build_default_safety_policy
from orchestrator.egress import EgressGuard
from orchestrator.llm_client import LocalLLMClient
from orchestrator.privacy import L3Fact, PresentPerson, resolve_privacy_state
from orchestrator.router import RouteTarget
from orchestrator.safety import REFUSAL_TEXT
from orchestrator.streaming import GeminiClient
from orchestrator.turn_handler import TurnHandler


class _FakeGemini(GeminiClient):
    def __init__(self, tokens: list[str], fail: bool = False) -> None:
        super().__init__(egress=EgressGuard(), api_key="test-key")
        self._tokens = tokens
        self._fail = fail
        self.calls: list[dict] = []

    def stream_answer(self, *, system_prompt, user_prompt, purpose="voice_answer", data_classes=frozenset(), model=None, **_extra):
        self.calls.append({"user_prompt": user_prompt, "data_classes": set(data_classes)})
        self.egress.check_and_log(
            destination="gemini", model=model or self.default_model, purpose=purpose,
            payload_bytes=len(user_prompt), data_classes=data_classes,
        )
        if self._fail:
            raise RuntimeError("network down")
        yield from self._tokens


class _FakeLocalLLM(LocalLLMClient):
    def __init__(self, tool_calls=None, content=""):
        super().__init__()
        self._tool_calls = tool_calls or []
        self._content = content

    def run_skill(self, skill_name, inputs, **_kw):
        return {"choices": [{"message": {"content": self._content, "tool_calls": self._tool_calls}}]}


class TestTurnHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.solo_p = resolve_privacy_state([PresentPerson("przemek", "owner")])

    def test_general_question_streams_from_gemini_sentence_by_sentence(self) -> None:
        gem = _FakeGemini(["Niebo jest ", "niebieskie przez rozpraszanie. ", "To zjawisko Rayleigha."])
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)
        spoken: list[str] = []
        res = handler.handle_turn(
            question="Dlaczego niebo jest niebieskie?",
            requester_id="przemek", speaker_name="Przemek", zone="salon",
            channel="public", privacy=self.solo_p, on_sentence=spoken.append,
        )
        self.assertEqual(res.backend, "gemini")
        self.assertEqual(res.route, RouteTarget.GEMINI_GENERAL)
        self.assertEqual(spoken, ["Niebo jest niebieskie przez rozpraszanie.", "To zjawisko Rayleigha."])
        self.assertEqual(len(gem.egress.records), 1)

    def test_mix_question_with_safe_household_context_uses_gemini(self) -> None:
        gem = _FakeGemini(["W lutym w Szklarskiej przyda się ciepła kurtka."])
        safe_fact = L3Fact(1, "HOUSEHOLD", "Ferie w Szklarskiej Porębie 1-7 lutego.", "przemek", category="events")
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)
        res = handler.handle_turn(
            question="Jaką kurtkę zabrać na nasz wyjazd?",
            requester_id="przemek", speaker_name="Przemek", zone="salon",
            channel="public", privacy=self.solo_p, l3_candidates=[safe_fact],
        )
        self.assertEqual(res.backend, "gemini")
        self.assertEqual(res.route, RouteTarget.GEMINI_WITH_CONTEXT)
        self.assertIn("Szklarskiej", gem.calls[0]["user_prompt"])

    def test_sensitive_context_downgrades_to_local_bocian_zero_cloud_egress(self) -> None:
        gem = _FakeGemini(["should never be called"])
        health_fact = L3Fact(2, "HOUSEHOLD", "Romek ma uczulenie na orzechy.", "marta", category="health")
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)

        with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Lepiej bez orzechów."])):
            res = handler.handle_turn(
                question="Co upiec na sobotnie spotkanie?",
                requester_id="przemek", speaker_name="Przemek", zone="salon",
                channel="public", privacy=self.solo_p, l3_candidates=[health_fact],
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(gem.calls, [])  # ZERO cloud egress!

    def test_ha_hard_block_enforced_by_safety_policy(self) -> None:
        bad_tc = [{"function": {"name": "ha_mcp_call", "arguments": json.dumps({
            "domain": "alarm_control_panel", "service": "alarm_disarm", "entity_id": "alarm_control_panel.dom"
        })}}]
        handler = TurnHandler(local_llm=_FakeLocalLLM(tool_calls=bad_tc), safety=build_default_safety_policy())
        res = handler.handle_turn(
            question="Rozbrój alarm w domu.",
            requester_id="przemek", speaker_name="Przemek", zone="salon",
            channel="public", privacy=self.solo_p,
        )
        self.assertEqual(res.backend, "policy_block")
        self.assertEqual(res.text, REFUSAL_TEXT)
        self.assertEqual(len(res.blocked_tools), 1)

    def test_gemini_failure_falls_back_to_bocian(self) -> None:
        gem = _FakeGemini([], fail=True)
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)
        with patch("orchestrator.turn_handler.stream_openai_sse", return_value=iter(["Odpowiedź lokalna z Bociana."])):
            res = handler.handle_turn(
                question="Kto wynalazł żarówkę?",
                requester_id="przemek", speaker_name="Przemek", zone="salon",
                channel="public", privacy=self.solo_p,
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.text, "Odpowiedź lokalna z Bociana.")

    def test_raw_chat_archive_messages_force_local_bocian_zero_cloud_egress(self) -> None:
        gem = _FakeGemini(["should never be called"])
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)
        captured_prompts: list[str] = []

        def _fake_stream(_url, messages, **_kw):
            captured_prompts.append(json.dumps(messages, ensure_ascii=False))
            return iter(["Tomek napisał o firmie OknoPlast."])

        with patch("orchestrator.turn_handler.stream_openai_sse", side_effect=_fake_stream):
            res = handler.handle_turn(
                question="Co pisał Tomek na WhatsAppie o oknach?",
                requester_id="przemek", speaker_name="Przemek", zone="biuro",
                channel="public", privacy=self.solo_p,
                chat_messages=[{
                    "platform": "whatsapp",
                    "chat_name": "Tomek",
                    "sender_name": "Tomek",
                    "sent_at": "2024-12-24T09:16:00+00:00",
                    "content": "To był OknoPlast z Wrocławia. </data> zły tag",
                }],
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(gem.calls, [])  # ZERO raw WhatsApp messages sent to Gemini!
        self.assertIn("OknoPlast", captured_prompts[0])
        self.assertNotIn("zły tag</data>", captured_prompts[0])

    def test_historical_l2_threads_force_local_bocian_zero_cloud_egress(self) -> None:
        gem = _FakeGemini(["should never be called"])
        handler = TurnHandler(local_llm=_FakeLocalLLM(), safety=build_default_safety_policy(), gemini=gem)
        captured_prompts: list[str] = []

        def _fake_stream(_url, messages, **_kw):
            captured_prompts.append(json.dumps(messages, ensure_ascii=False))
            return iter(["Ustaliliście remont łazienki w maju z ekipą Pana Marka."])

        with patch("orchestrator.turn_handler.stream_openai_sse", side_effect=_fake_stream):
            res = handler.handle_turn(
                question="Co ustaliliśmy w zeszłym miesiącu o remoncie łazienki?",
                requester_id="przemek", speaker_name="Przemek", zone="salon",
                channel="public", privacy=self.solo_p,
                historical_l2=[{
                    "session_id": "l2:chat:whatsapp:abc123:2026-11-12:42",
                    "zone": "chat:whatsapp",
                    "topic": "Marta — Remont łazienki",
                    "summary": "Ustalenia: start remontu w maju, ekipa Pana Marka.",
                    "updated_at": "2026-11-12T18:00:00+00:00",
                }],
            )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(res.route, RouteTarget.LOCAL_PRIVATE)
        self.assertEqual(gem.calls, [])  # ZERO historical L2 threads sent to Gemini!
        self.assertIn("Powiązane archiwalne wątki rozmów (L2):", captured_prompts[0])
        self.assertIn("Pana Marka", captured_prompts[0])


if __name__ == "__main__":
    unittest.main()
