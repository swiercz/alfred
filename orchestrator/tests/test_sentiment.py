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
    merge_speaker_bursts,
    mood_index_from_score,
    segment_channel_into_threads,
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


class ConversationThreadSentimentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.analyzer = PolishSentimentAnalyzer(embedder=None)

    def test_playful_banter_laughter_is_not_scored_negative(self) -> None:
        res = self.analyzer.score_text("Ale dramat, zapomniałem mleka 😂 haha")
        self.assertNotEqual(res.label, "negative")
        self.assertGreaterEqual(res.score, -0.05)
        self.assertIn("humor/luz", res.emotions)

    def test_same_speaker_burst_and_thread_context_correct_isolated_fragment(self) -> None:
        t0 = dt.datetime(2026, 12, 20, 18, 0, tzinfo=dt.timezone.utc)
        items = [
            {"source_id": 1, "speaker_id": "przemek", "speaker_name": "Przemek", "text": "Nie no bez sensu", "occurred_at": t0},
            {"source_id": 2, "speaker_id": "przemek", "speaker_name": "Przemek", "text": "ta stara oferta była słaba, ale ta nowa jest super! Dziękuję bardzo! ❤️", "occurred_at": t0 + dt.timedelta(seconds=20)},
            {"source_id": 3, "speaker_id": "marta", "speaker_name": "Marta", "text": "Super! Bardzo się cieszę! 🥰", "occurred_at": t0 + dt.timedelta(seconds=60)},
        ]
        turns = merge_speaker_bursts(items)
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]["item_indices"], [0, 1])

        th = self.analyzer.score_thread(items)
        self.assertEqual(th["label"], "positive")
        self.assertGreater(th["score"], 0.25)
        first_item = th["item_results"][0]
        # Alone, "Nie no bez sensu" was strongly negative; in thread context it is corrected upward!
        self.assertLess(first_item["raw_score"], -0.3)
        self.assertGreater(first_item["score"], first_item["raw_score"] + 0.35)
        self.assertTrue(first_item["context_adjusted"])

    def test_resolved_tension_arc_is_not_flagged_as_negative_thread(self) -> None:
        t0 = dt.datetime(2026, 12, 21, 17, 10, tzinfo=dt.timezone.utc)
        items = [
            {"source_id": 11, "speaker_id": "marta", "speaker_name": "Marta", "text": "Przepraszam, znowu koszmarny korek, straszny stres i masakra!", "occurred_at": t0},
            {"source_id": 12, "speaker_id": "przemek", "speaker_name": "Przemek", "text": "Spokojnie, nie martw się, Romek już wykąpany, czekamy z kolacją ❤️", "occurred_at": t0 + dt.timedelta(minutes=2)},
            {"source_id": 13, "speaker_id": "marta", "speaker_name": "Marta", "text": "Dzięki skarbie, jesteś najlepszy, bardzo mi pomogłeś! 🥰", "occurred_at": t0 + dt.timedelta(minutes=4)},
        ]
        th = self.analyzer.score_thread(items)
        self.assertEqual(th["arc"], "resolution_positive")
        self.assertLess(th["opening_score"], -0.14)
        self.assertGreater(th["closing_score"], 0.20)
        self.assertNotEqual(th["label"], "negative")
        self.assertGreater(th["score"], 0.05)

    def test_escalation_arc_flags_unresolved_tense_ending(self) -> None:
        t0 = dt.datetime(2026, 12, 22, 19, 0, tzinfo=dt.timezone.utc)
        items = [
            {"source_id": 21, "speaker_id": "marta", "speaker_name": "Marta", "text": "O której dzisiaj wracasz do domu?", "occurred_at": t0},
            {"source_id": 22, "speaker_id": "przemek", "speaker_name": "Przemek", "text": "Dopiero po dwudziestej, przedłużyło się spotkanie.", "occurred_at": t0 + dt.timedelta(minutes=2)},
            {"source_id": 23, "speaker_id": "marta", "speaker_name": "Marta", "text": "Ile razy mam prosić żebyś pisał wcześniej?! Mam już dość, to jest totalna masakra! 😡", "occurred_at": t0 + dt.timedelta(minutes=4)},
        ]
        th = self.analyzer.score_thread(items)
        self.assertEqual(th["arc"], "escalation")
        self.assertEqual(th["label"], "negative")
        self.assertLess(th["closing_score"], th["opening_score"] - 0.25)

    def test_short_reply_inherits_positive_dialogue_context(self) -> None:
        t0 = dt.datetime(2026, 12, 23, 12, 0, tzinfo=dt.timezone.utc)
        items = [
            {"source_id": 31, "speaker_id": "marta", "speaker_name": "Marta", "text": "Wspaniała wiadomość! Wszystko się udało, bardzo się cieszę! 🎉❤️", "occurred_at": t0},
            {"source_id": 32, "speaker_id": "przemek", "speaker_name": "Przemek", "text": "No właśnie! W końcu!", "occurred_at": t0 + dt.timedelta(minutes=1)},
        ]
        th = self.analyzer.score_thread(items)
        reply = th["item_results"][1]
        self.assertEqual(reply["raw_score"], 0.0)
        self.assertGreater(reply["score"], 0.20)
        self.assertEqual(reply["label"], "positive")
        self.assertTrue(reply["context_adjusted"])

    def test_thread_segmentation_respects_time_gaps_and_l2_sessions(self) -> None:
        t0 = dt.datetime(2026, 12, 20, 10, 0, tzinfo=dt.timezone.utc)
        msgs = [
            {"source_kind": "message", "source_id": 1, "occurred_at": t0, "l2_session_id": "s1"},
            {"source_kind": "message", "source_id": 2, "occurred_at": t0 + dt.timedelta(minutes=5), "l2_session_id": "s1"},
            # Same L2 session still splits if gap > 90 min (2x chat_gap)
            {"source_kind": "message", "source_id": 3, "occurred_at": t0 + dt.timedelta(minutes=120), "l2_session_id": "s1"},
            # Distinct L2 session splits immediately
            {"source_kind": "message", "source_id": 4, "occurred_at": t0 + dt.timedelta(minutes=125), "l2_session_id": "s2"},
            # Without L2, gap > 45 min splits cleanly
            {"source_kind": "message", "source_id": 5, "occurred_at": t0 + dt.timedelta(minutes=135), "l2_session_id": None},
            {"source_kind": "message", "source_id": 6, "occurred_at": t0 + dt.timedelta(minutes=200), "l2_session_id": None},
        ]
        segs = segment_channel_into_threads(msgs)
        self.assertEqual([[m["source_id"] for m in s] for s in segs], [[1, 2], [3], [4, 5], [6]])

    def test_channel_thread_engine_backfill_and_incremental_thread_key_stability(self) -> None:
        t0 = dt.datetime(2026, 12, 24, 18, 0, tzinfo=dt.timezone.utc)
        channel_msgs = [
            {
                "source_kind": "message",
                "source_id": 501,
                "platform": "messenger",
                "chat_id": "!dm",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "marta",
                "speaker_name": "Marta",
                "text": "Koszmarny korek dzisiaj, strasznie się stresuję!",
                "scope": "HOUSEHOLD",
                "occurred_at": t0,
                "l2_session_id": "l2_dm_1",
                "l2_topic": "Powrót do domu",
                "l2_summary": "Marta stała w korku, Przemek ją uspokoił i czekał z kolacją.",
                "existing_thread_key": None,
            },
            {
                "source_kind": "message",
                "source_id": 502,
                "platform": "messenger",
                "chat_id": "!dm",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "przemek",
                "speaker_name": "Przemek",
                "text": "Spokojnie skarbie, nie martw się, wszystko ogarnięte, kocham Cię! ❤️",
                "scope": "HOUSEHOLD",
                "occurred_at": t0 + dt.timedelta(minutes=3),
                "l2_session_id": "l2_dm_1",
                "l2_topic": "Powrót do domu",
                "l2_summary": "Marta stała w korku, Przemek ją uspokoił i czekał z kolacją.",
                "existing_thread_key": None,
            },
        ]

        class _FakeThreadPG:
            def __init__(self) -> None:
                self.threads: dict[str, dict[str, Any]] = {}
                self.records: dict[tuple[str, int], dict[str, Any]] = {}

            def fetch_pending_sentiment_channels(self, **_kw: Any):
                return [
                    {
                        "source_kind": "message",
                        "platform": "messenger",
                        "channel_key": "dm:messenger:marta+przemek",
                        "min_ts": channel_msgs[0]["occurred_at"],
                        "max_ts": channel_msgs[-1]["occurred_at"],
                        "pending_cnt": len(channel_msgs),
                    }
                ]

            def fetch_sentiment_channel_items(self, **_kw: Any):
                # Attach persisted existing_thread_key to simulate real DB join!
                out = []
                for m in channel_msgs:
                    cp = dict(m)
                    prev = self.records.get((m["source_kind"], m["source_id"]))
                    if prev:
                        cp["existing_thread_key"] = prev.get("thread_key")
                    out.append(cp)
                return out

            def upsert_sentiment_threads(self, threads, **_kw: Any):
                for th in threads:
                    self.threads[th["thread_key"]] = dict(th)
                return len(threads)

            def upsert_sentiment_records(self, records):
                for r in records:
                    self.records[(r["source_kind"], r["source_id"])] = dict(r)
                return len(records)

        pg = _FakeThreadPG()
        engine = SentimentEngine(pg=pg, embedder=None)
        res1 = engine.run_backfill(force_recompute=True)
        self.assertEqual(res1["threads_scored"], 1)
        self.assertEqual(res1["scored"], 2)
        tkey1 = next(iter(pg.threads.keys()))
        self.assertEqual(pg.threads[tkey1]["category"], "residents_dm")
        self.assertEqual(pg.threads[tkey1]["topic"], "Powrót do domu")
        self.assertEqual(pg.threads[tkey1]["arc"], "resolution_positive")

        # Now a 3rd message arrives 2 minutes later -> incremental score_pending MUST keep the same thread_key!
        channel_msgs.append(
            {
                "source_kind": "message",
                "source_id": 503,
                "platform": "messenger",
                "chat_id": "!dm",
                "canonical_chat_id": "dm:messenger:marta+przemek",
                "chat_name": "Marta",
                "is_group": False,
                "owner_user_id": "przemek",
                "speaker_id": "marta",
                "speaker_name": "Marta",
                "text": "Dziękuję bardzo, już jestem pod domem! 🥰",
                "scope": "HOUSEHOLD",
                "occurred_at": t0 + dt.timedelta(minutes=5),
                "l2_session_id": "l2_dm_1",
                "l2_topic": "Powrót do domu",
                "l2_summary": "",
                "existing_thread_key": None,
            }
        )
        res2 = engine.score_pending(limit=40)
        self.assertEqual(res2["threads_scored"], 1)
        self.assertEqual(len(pg.threads), 1)
        self.assertIn(tkey1, pg.threads)
        self.assertEqual(pg.threads[tkey1]["message_count"], 3)
        self.assertEqual(pg.threads[tkey1]["label"], "positive")

    def test_thread_descriptive_summary_mentions_threads_and_resolutions(self) -> None:
        inst = build_descriptive_summary(
            category="residents_dm",
            days=30,
            summary={
                "unit": "threads",
                "total": 12,
                "threads_total": 12,
                "messages_total": 84,
                "context_adjusted_count": 14,
                "context_adjusted_pct": 16.7,
                "avg_score": 0.24,
                "positive_pct": 50.0,
                "neutral_pct": 41.7,
                "negative_pct": 8.3,
                "arc_counts": {"resolution_positive": 3, "sustained_positive": 4},
                "top_emotions": [{"emotion": "ciepło/radość", "count": 6}],
            },
            by_category=[],
            by_speaker=[],
            by_chat=[],
            timeline=[],
        )
        self.assertIn("12 wątków", inst["headline"])
        self.assertIn("84 wypowiedzi", inst["narrative"])
        self.assertIn("Kontekst rozmowy skorygował", inst["narrative"])
        self.assertTrue(any("3 wątkach" in h for h in inst["highlights_positive"]))


class SentimentManualOverrideAndSearchTests(unittest.TestCase):
    def test_date_bounds_parser_and_safe_sort_mapping(self) -> None:
        from orchestrator.storage import PostgresStore

        # Explicit YYYY-MM-DD range in Europe/Warsaw -> UTC bounds + matching previous window
        st, en, prev = PostgresStore._parse_sentiment_time_bounds(90, "2026-12-01", "2026-12-10")
        self.assertIsNotNone(st)
        self.assertIsNotNone(en)
        self.assertIsNotNone(prev)
        self.assertLess(prev, st)
        self.assertLess(st, en)
        self.assertEqual(st.year, 2026)

        # All-time (days=0, no explicit dates)
        st0, en0, prev0 = PostgresStore._parse_sentiment_time_bounds(0, "", "")
        self.assertIsNone(st0)
        self.assertIsNone(en0)
        self.assertIsNone(prev0)

        # Safe sort SQL mapping (rejects arbitrary/injected sort values)
        self.assertIn("st.score ASC", PostgresStore._sentiment_order_sql("threads", "score_asc"))
        self.assertIn("st.message_count DESC", PostgresStore._sentiment_order_sql("threads", "msgs_desc"))
        self.assertIn("st.platform", PostgresStore._sentiment_order_sql("threads", "platform_asc"))
        self.assertIn("st.participants", PostgresStore._sentiment_order_sql("threads", "speaker_desc"))
        self.assertIn("st.topic", PostgresStore._sentiment_order_sql("threads", "topic_asc"))
        self.assertIn("st.ended_at DESC", PostgresStore._sentiment_order_sql("threads", "DROP TABLE; --"))
        self.assertIn("sr.score DESC", PostgresStore._sentiment_order_sql("messages", "score_desc"))
        self.assertIn("sr.speaker_name", PostgresStore._sentiment_order_sql("messages", "speaker_asc"))

    def test_admin_context_search_and_override_endpoints_flow(self) -> None:
        from orchestrator.admin_server import AlfredAdminContext

        calls: dict[str, Any] = {}

        class _FakePG:
            def search_sentiment(self, **kw: Any) -> dict[str, Any]:
                calls["search"] = kw
                return {
                    "view": kw["view"],
                    "total_matched": 2,
                    "total_messages": 10,
                    "limit": kw["limit"],
                    "offset": kw["offset"],
                    "has_more": False,
                    "elapsed_ms": 4.2,
                    "threads": [{"thread_key": "thr:message:abc", "label": "neutral", "score": 0.0}],
                    "items": [],
                }

            def override_sentiment_thread(self, thread_key: str, **kw: Any) -> dict[str, Any]:
                calls["override_thread"] = (thread_key, kw)
                if kw.get("reset"):
                    return {
                        "ok": True,
                        "reset": True,
                        "thread_key": thread_key,
                        "source_kind": "message",
                        "platform": "whatsapp",
                        "canonical_chat_id": "whatsapp:123@g.us",
                        "started_at": dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc),
                    }
                return {"ok": True, "reset": False, "thread_key": thread_key, "label": kw["label"], "score": kw["score"], "manual_override": True}

            def override_sentiment_record(self, sentiment_id: int, **kw: Any) -> dict[str, Any]:
                calls["override_record"] = (sentiment_id, kw)
                return {"ok": True, "reset": False, "sentiment_id": sentiment_id, "label": kw["label"], "score": kw["score"], "parent_recomputed": True}

        ctx = object.__new__(AlfredAdminContext)
        ctx.pg = _FakePG()
        ctx.debug_mode = True
        ctx.sentiment = SentimentEngine(pg=ctx.pg, embedder=None)

        sres = ctx.search_sentiment(
            category="residents_dm",
            days=30,
            date_from="2026-12-01",
            date_to="2026-12-27",
            platform="whatsapp",
            speaker="marta",
            label="negative",
            arc="escalation",
            override_filter="manual",
            sort="score_asc",
            q="korek",
            view="threads",
            limit=25,
            offset=0,
        )
        self.assertEqual(sres["total_matched"], 2)
        self.assertEqual(calls["search"]["speaker"], "marta")
        self.assertEqual(calls["search"]["date_from"], "2026-12-01")
        self.assertEqual(calls["search"]["override_filter"], "manual")
        self.assertEqual(calls["search"]["sort"], "score_asc")

        ot = ctx.override_sentiment_thread(
            thread_key="thr:message:abc",
            label="positive",
            score=0.65,
            arc="resolution_positive",
            emotions=["humor/luz"],
            manual_note="Żart między nami",
            propagate_to_turns=True,
        )
        self.assertTrue(ot["ok"])
        self.assertTrue(ot["manual_override"])
        self.assertEqual(calls["override_thread"][0], "thr:message:abc")
        self.assertTrue(calls["override_thread"][1]["propagate_to_turns"])

        or_res = ctx.override_sentiment_record(
            sentiment_id=77,
            label="neutral",
            score=0.0,
            emotions=["logistyka/sprawy"],
            manual_note="Zwykła logistyka",
            recompute_parent_thread=True,
        )
        self.assertTrue(or_res["ok"])
        self.assertTrue(or_res["parent_recomputed"])
        self.assertEqual(calls["override_record"][0], 77)


class ScopedSentimentBackfillTests(unittest.TestCase):
    def test_parse_sentiment_channel_targets_formats(self) -> None:
        from orchestrator.storage import PostgresStore

        has, vz, pairs, plain = PostgresStore._parse_sentiment_channel_targets(
            chat_id="whatsapp::wa:1203630@g.us",
            chat_ids=["voice::biuro", "messenger::dm:marta", "!plain_room"],
            zone="salon",
        )
        self.assertTrue(has)
        self.assertEqual(vz, ["salon", "biuro", "!plain_room"])
        self.assertEqual(pairs, [("whatsapp", "wa:1203630@g.us"), ("messenger", "dm:marta")])
        self.assertEqual(plain, ["!plain_room"])

        has0, vz0, pairs0, plain0 = PostgresStore._parse_sentiment_channel_targets()
        self.assertFalse(has0)
        self.assertEqual((vz0, pairs0, plain0), ([], [], []))

    def test_scoped_backfill_targets_forwarding_and_date_window_safety(self) -> None:
        import threading
        from orchestrator.admin_server import AlfredAdminContext

        t0 = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)
        recorded_calls: dict[str, Any] = {}

        class _FakeScopedPG:
            def list_sentiment_backfill_targets(self, *, include_vaults: bool = True, limit: int = 250):
                return [
                    {
                        "source_kind": "message",
                        "platform": "whatsapp",
                        "chat_id": "!grp1",
                        "channel_key": "wa:grp1",
                        "canonical_chat_id": "wa:grp1",
                        "chat_name": "Maple Bear - PreK",
                        "is_group": True,
                        "owner_user_id": "przemek",
                        "sample_sender_ids": ["marta", "paulina"],
                        "total_count": 20,
                        "scored_count": 20,
                        "pending_count": 0,
                        "latest_at": "2026-12-27T10:00:00+00:00",
                    },
                    {
                        "source_kind": "message",
                        "platform": "messenger",
                        "chat_id": "!dm_marta",
                        "channel_key": "dm:marta",
                        "canonical_chat_id": "dm:marta",
                        "chat_name": "Marta",
                        "is_group": False,
                        "owner_user_id": "przemek",
                        "sample_sender_ids": ["marta", "przemek"],
                        "total_count": 15,
                        "scored_count": 10,
                        "pending_count": 5,
                        "latest_at": "2026-12-26T10:00:00+00:00",
                    },
                    {
                        "source_kind": "l1",
                        "platform": "voice",
                        "chat_id": "biuro",
                        "channel_key": "biuro",
                        "canonical_chat_id": "voice:biuro",
                        "chat_name": "Dom: biuro",
                        "is_group": False,
                        "owner_user_id": "przemek",
                        "sample_sender_ids": ["przemek"],
                        "total_count": 4,
                        "scored_count": 4,
                        "pending_count": 0,
                        "latest_at": "2026-12-27T11:00:00+00:00",
                    },
                ]

            def fetch_pending_sentiment_channels(self, **kw: Any):
                recorded_calls["channels_kw"] = dict(kw)
                return [
                    {
                        "source_kind": "message",
                        "platform": "whatsapp",
                        "channel_key": "wa:grp1",
                        "chat_name": "Maple Bear - PreK",
                        "is_group": True,
                        "min_ts": t0,
                        "max_ts": t0,
                        "pending_cnt": 1,
                    }
                ]

            def fetch_sentiment_channel_items(self, **kw: Any):
                recorded_calls["items_kw"] = dict(kw)
                return [
                    {
                        "source_kind": "message",
                        "source_id": 901,
                        "platform": "whatsapp",
                        "chat_id": "!grp1",
                        "canonical_chat_id": "wa:grp1",
                        "chat_name": "Maple Bear - PreK",
                        "is_group": True,
                        "owner_user_id": "przemek",
                        "speaker_id": "marta",
                        "speaker_name": "Marta",
                        "text": "Świetna organizacja przedstawienia, dziękujemy bardzo!",
                        "scope": "HOUSEHOLD",
                        "occurred_at": t0,
                        "l2_session_id": None,
                        "l2_topic": "",
                        "l2_summary": "",
                        "existing_thread_key": None,
                    }
                ]

            def upsert_sentiment_threads(self, threads, *, replace_channel=None):
                recorded_calls["replace_channel"] = replace_channel
                return len(threads)

            def upsert_sentiment_records(self, records):
                return len(records)

        ctx = object.__new__(AlfredAdminContext)
        ctx.pg = _FakeScopedPG()
        ctx.debug_mode = True
        ctx.sentiment = SentimentEngine(pg=ctx.pg, embedder=None)
        ctx._sentiment_lock = threading.Lock()
        ctx._sentiment_state = {"running": False, "status": "idle"}

        # 1. Target catalog: pending channels float first & residents_dm gets normalized label
        tgts = ctx.get_sentiment_backfill_targets()["targets"]
        self.assertEqual(len(tgts), 3)
        self.assertEqual(tgts[0]["target_key"], "messenger::dm:marta")
        self.assertEqual(tgts[0]["category"], "residents_dm")
        self.assertEqual(tgts[0]["chat_name"], "Przemek ↔ Marta")
        self.assertEqual(tgts[0]["pending_count"], 5)

        # 2. Scoped backfill with specific chat + explicit date window MUST NOT replace whole channel
        st = ctx.start_sentiment_backfill(
            platform="whatsapp",
            chat_id="whatsapp::wa:grp1",
            date_from="2026-12-01",
            date_to="2026-12-27",
            speaker="marta",
            force_recompute=True,
            sync=True,
        )
        job = st["job"]
        self.assertEqual(job["status"], "done")
        self.assertIn("Maple Bear - PreK", job["scope_label"])
        self.assertIn("2026-12-01", job["scope_label"])
        self.assertEqual(recorded_calls["channels_kw"]["chat_id"], "whatsapp::wa:grp1")
        self.assertEqual(recorded_calls["channels_kw"]["date_from"], "2026-12-01")
        self.assertEqual(recorded_calls["channels_kw"]["speaker"], "marta")
        self.assertEqual(recorded_calls["items_kw"]["date_from"], "2026-12-01")
        self.assertIsNone(recorded_calls["replace_channel"])

        # 3. Contradictory category + platform returns 0 safely without hitting DB
        empty = ctx.sentiment.run_backfill(category="home_voice", platform="whatsapp", force_recompute=True)
        self.assertEqual(empty["scored"], 0)
        self.assertEqual(empty["channels_total"], 0)


if __name__ == "__main__":
    unittest.main()
