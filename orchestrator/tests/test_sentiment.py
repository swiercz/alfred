"""Unit tests for 100% local Polish Sentiment Analysis (ongoing + backfill + descriptive summaries).

Zero live Gemini calls, zero network/DB requirements.
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from typing import Any

from orchestrator.llm_client import GEMMA_SKILLS
from orchestrator.sentiment import (
    PolishSentimentAnalyzer,
    SentimentEngine,
    build_descriptive_summary,
    classify_sentiment_category,
    generate_gemma_narrative_summary,
    mood_index_from_score,
)


class PolishSentimentScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.analyzer = PolishSentimentAnalyzer(embedder=None)

    def test_positive_neutral_negative_polish_scoring(self) -> None:
        pos = self.analyzer.score_text("Kocham Cię, dziękuję bardzo za super pomoc i cudowny dzień! ❤️")
        self.assertEqual(pos.label, "positive")
        self.assertGreater(pos.score, 0.5)
        self.assertTrue(any(e in ("ciepło/radość", "wdzięczność/wsparcie") for e in pos.emotions))

        neu = self.analyzer.score_text("Kup proszę mleko i chleb wracając z pracy, paczka czeka w paczkomacie.")
        self.assertEqual(neu.label, "neutral")
        self.assertAlmostEqual(neu.score, 0.0, delta=0.18)

        neg = self.analyzer.score_text("Mam już dość, jestem wykończony i strasznie mnie to wkurza! 😤")
        self.assertEqual(neg.label, "negative")
        self.assertLess(neg.score, -0.5)
        self.assertTrue(any(e in ("napięcie/irytacja", "zmęczenie") for e in neg.emotions))

    def test_polish_negation_and_trivial_messages(self) -> None:
        soft_pos = self.analyzer.score_text("Nie ma problemu, nie jest źle.")
        self.assertGreaterEqual(soft_pos.score, 0.15)

        negated_pos = self.analyzer.score_text("Nie podoba mi się to i nie mam siły.")
        self.assertEqual(negated_pos.label, "negative")
        self.assertLess(negated_pos.score, -0.3)

        triv = self.analyzer.score_text("[Zdjęcie]")
        self.assertEqual(triv.label, "neutral")
        self.assertEqual(triv.score, 0.0)

        self.assertEqual(mood_index_from_score(0.0), 50)
        self.assertEqual(mood_index_from_score(1.0), 100)
        self.assertEqual(mood_index_from_score(-1.0), 0)

    def test_classify_sentiment_category_all_four_buckets(self) -> None:
        self.assertEqual(classify_sentiment_category(source_kind="l1", chat_id="salon"), "home_voice")
        self.assertEqual(
            classify_sentiment_category(source_kind="message", is_group=True, chat_name="Maple Bear - PreK"),
            "group_chats",
        )
        # Resident 1:1 via canonical ID
        self.assertEqual(
            classify_sentiment_category(
                source_kind="message",
                is_group=False,
                canonical_chat_id="dm:messenger:marta+przemek",
                owner_user_id="przemek",
                chat_name="Marta",
            ),
            "residents_dm",
        )
        # Resident 1:1 via chat_name/alias even when canonical ID hasn't been merged yet
        self.assertEqual(
            classify_sentiment_category(
                source_kind="message",
                is_group=False,
                canonical_chat_id="dm:messenger:przemek:100000133249006",
                owner_user_id="przemek",
                chat_name="Marta Świercz",
            ),
            "residents_dm",
        )
        # External 1:1
        self.assertEqual(
            classify_sentiment_category(
                source_kind="message",
                is_group=False,
                canonical_chat_id="dm:whatsapp:przemek:76746787422220",
                owner_user_id="przemek",
                chat_name="Jarek (WA)",
                sender_person_id="jarek",
            ),
            "other_dm",
        )


class SentimentEngineAndSummaryTests(unittest.TestCase):
    def test_backfill_scores_l1_and_chats_and_preserves_occurred_at(self) -> None:
        t1 = dt.datetime(2026, 11, 10, 18, 0, tzinfo=dt.timezone.utc)
        t2 = dt.datetime(2026, 11, 11, 9, 30, tzinfo=dt.timezone.utc)
        t3 = dt.datetime(2026, 11, 12, 14, 15, tzinfo=dt.timezone.utc)

        candidates = [
            {
                "source_kind": "l1",
                "source_id": 10,
                "platform": "voice",
                "chat_id": "salon",
                "canonical_chat_id": "voice:salon",
                "chat_name": "Dom: salon",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "przemek",
                "speaker_name": "Przemek",
                "text": "Świetny obiad, dziękuję bardzo!",
                "scope": "HOUSEHOLD",
                "occurred_at": t1,
            },
            {
                "source_kind": "message",
                "source_id": 201,
                "platform": "messenger",
                "chat_id": "!dm_marta",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "marta",
                "speaker_name": "Marta",
                "text": "Kocham Cię, super że ogarnąłeś wyjazd! 🥰",
                "scope": "HOUSEHOLD",
                "occurred_at": t2,
            },
            {
                "source_kind": "message",
                "source_id": 202,
                "platform": "whatsapp",
                "chat_id": "!grp_pk",
                "canonical_chat_id": "whatsapp:123@g.us",
                "chat_name": "Maple Bear - PreK",
                "is_group": True,
                "owner_user_id": "przemek",
                "speaker_id": "paulina",
                "speaker_name": "Paulina",
                "text": "Straszny chaos i znowu problem z organizacją, wkurza mnie to!",
                "scope": "HOUSEHOLD",
                "occurred_at": t3,
            },
        ]

        class _FakeSentimentPG:
            def __init__(self) -> None:
                self.upserted: list[dict[str, Any]] = []

            def fetch_sentiment_candidates(self, *, limit: int = 80, after_cursor=None, **_kw: Any):
                if after_cursor is None:
                    return candidates[:limit]
                return []

            def upsert_sentiment_records(self, records):
                self.upserted.extend(records)
                return len(records)

        pg = _FakeSentimentPG()
        engine = SentimentEngine(pg=pg, embedder=None)
        res = engine.run_backfill(batch_size=20)
        self.assertEqual(res["scored"], 3)
        self.assertEqual(res["l1_scored"], 1)
        self.assertEqual(res["messages_scored"], 2)

        by_key = {(r["source_kind"], r["source_id"]): r for r in pg.upserted}
        self.assertEqual(by_key[("l1", 10)]["category"], "home_voice")
        self.assertEqual(by_key[("l1", 10)]["label"], "positive")
        self.assertEqual(by_key[("l1", 10)]["occurred_at"], t1)

        self.assertEqual(by_key[("message", 201)]["category"], "residents_dm")
        self.assertEqual(by_key[("message", 201)]["chat_name"], "Przemek ↔ Marta")
        self.assertEqual(by_key[("message", 201)]["label"], "positive")
        self.assertEqual(by_key[("message", 201)]["occurred_at"], t2)

        self.assertEqual(by_key[("message", 202)]["category"], "group_chats")
        self.assertEqual(by_key[("message", 202)]["label"], "negative")
        self.assertEqual(by_key[("message", 202)]["occurred_at"], t3)

    def test_descriptive_and_gemma_narrative_summary_skill_registered(self) -> None:
        self.assertIn("sentiment-summary", GEMMA_SKILLS)

        overview = {
            "summary": {
                "total": 24,
                "avg_score": 0.28,
                "mood_index_0_100": 64,
                "trend_delta": 0.09,
                "positive_cnt": 11,
                "neutral_cnt": 10,
                "negative_cnt": 3,
                "positive_pct": 45.8,
                "neutral_pct": 41.7,
                "negative_pct": 12.5,
                "top_emotions": [
                    {"emotion": "ciepło/radość", "count": 9},
                    {"emotion": "logistyka/sprawy", "count": 10},
                    {"emotion": "zmęczenie", "count": 3},
                ],
            },
            "by_category": [
                {"category": "residents_dm", "total": 24, "avg_score": 0.28, "positive_cnt": 11, "neutral_cnt": 10, "negative_cnt": 3},
            ],
            "by_speaker": [
                {"speaker_id": "marta", "speaker_name": "Marta", "total": 13, "avg_score": 0.31, "positive_cnt": 6, "neutral_cnt": 5, "negative_cnt": 2},
                {"speaker_id": "przemek", "speaker_name": "Przemek", "total": 11, "avg_score": 0.25, "positive_cnt": 5, "neutral_cnt": 5, "negative_cnt": 1},
            ],
            "by_chat": [
                {"chat_id": "!dm", "chat_name": "Przemek ↔ Marta", "platform": "messenger", "total": 24, "avg_score": 0.28, "positive_cnt": 11, "negative_cnt": 3},
            ],
            "timeline": [
                {"day": "2026-12-20", "avg_score": 0.42, "pos": 5, "neu": 3, "neg": 0, "total": 8},
                {"day": "2026-12-22", "avg_score": -0.15, "pos": 1, "neu": 2, "neg": 2, "total": 5},
            ],
            "samples_for_report": {
                "positive": [{"occurred_at": "2026-12-20T12:00:00Z", "speaker_name": "Marta", "chat_name": "Przemek ↔ Marta", "score": 0.82, "excerpt": "Dziękuję bardzo, super!"}],
                "negative": [{"occurred_at": "2026-12-22T20:00:00Z", "speaker_name": "Przemek", "chat_name": "Przemek ↔ Marta", "score": -0.55, "excerpt": "Padam z nóg dzisiaj"}],
                "recent": [],
            },
        }

        inst = build_descriptive_summary(
            category="residents_dm",
            days=30,
            summary=overview["summary"],
            by_category=overview["by_category"],
            by_speaker=overview["by_speaker"],
            by_chat=overview["by_chat"],
            timeline=overview["timeline"],
        )
        self.assertIn("Przemek ↔ Marta", inst["narrative"])
        self.assertIn("64/100", inst["headline"])
        self.assertTrue(len(inst["highlights_positive"]) >= 1)

        class _FakeGemmaLLM:
            def __init__(self) -> None:
                self.called_skill = ""

            def run_skill(self, skill_name: str, variables: dict[str, Any], **_kw: Any):
                self.called_skill = skill_name
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "headline": "Ciepła i wspierająca komunikacja między domownikami.",
                                        "atmosphere_label": "Pogodny i wspierający",
                                        "summary_narrative": "Rozmowy Przemka i Marty mają wyraźnie ciepły ton i pozytywny trend.",
                                        "highlights_positive": ["Wzajemne podziękowania i planowanie wyjazdu"],
                                        "tension_sources": ["Sporadyczne zmęczenie wieczorne"],
                                        "communication_dynamics": "Zrównoważony udział obu stron.",
                                        "recommendations": ["Utrzymać obecny styl wzajemnego wsparcia."],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                }

        fake_llm = _FakeGemmaLLM()
        ai_rep = generate_gemma_narrative_summary(
            llm=fake_llm,
            category="residents_dm",
            days=30,
            overview=overview,
        )
        self.assertEqual(fake_llm.called_skill, "sentiment-summary")
        self.assertIn("gemma-4-12b", ai_rep["model_used"])
        self.assertEqual(ai_rep["atmosphere_label"], "Pogodny i wspierający")


if __name__ == "__main__":
    unittest.main()
