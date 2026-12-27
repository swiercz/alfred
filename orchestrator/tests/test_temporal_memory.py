"""Unit tests for bi-temporal memory dates (original event/source time vs ingestion time).

Zero live Gemini calls, zero network/DB requirements.
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from typing import Any

from orchestrator.dreaming import DreamingJob
from orchestrator.memory_pipeline import MemoryPipeline
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
from orchestrator.temporal import coerce_utc_datetime, extract_semantic_fact_date, parse_iso_date, resolve_l3_fact_dates
from orchestrator.turn_handler import TurnHandler


class TemporalParserTests(unittest.TestCase):
    def test_last_christmas_anchored_to_utterance_date(self) -> None:
        # User's exact example: spoken in Feb 2026 -> Christmas 2025 (2025-12-24)
        res = extract_semantic_fact_date(
            "W zeszłe święta Romek dostał sanki od dziadka.",
            anchor_date=dt.date(2026, 2, 10),
        )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res[0], dt.date(2025, 12, 24))

        # Spoken in January 2025 -> Christmas 2024
        f_date, f_src, src_dt = resolve_l3_fact_dates(
            content="W zeszłe święta Romek dostał sanki",
            source_occurred_at="2025-01-15T18:30:00+00:00",
            created_at="2026-12-27T12:00:00+00:00",
            today=dt.date(2026, 12, 27),
        )
        self.assertEqual(f_date, dt.date(2024, 12, 24))
        self.assertEqual(f_src, "semantic")
        self.assertEqual(src_dt, dt.datetime(2025, 1, 15, 18, 30, tzinfo=dt.timezone.utc))

    def test_explicit_future_trip_date_overrides_source_date_semantically(self) -> None:
        # Real live L3 #131 example from July 2026 chat about Jan 2027 trip
        f_date, f_src, src_dt = resolve_l3_fact_dates(
            content="Termin wyjazdu zimowego: 06.01.2027 - 10.01.2027.",
            source_occurred_at="2026-07-28T10:15:00+00:00",
            created_at="2026-12-27T11:00:00+00:00",
            today=dt.date(2026, 12, 27),
        )
        self.assertEqual(f_date, dt.date(2027, 1, 6))
        self.assertEqual(f_src, "semantic")
        self.assertEqual(src_dt, dt.datetime(2026, 7, 28, 10, 15, tzinfo=dt.timezone.utc))

    def test_prices_and_numbers_never_trigger_false_dates(self) -> None:
        # Real live L3 #130 example: prices 3700 / 2700 / od 2000 zł must NOT become a year!
        for txt in (
            "Koszt klimatyzacji wynosi 3700; faktura na 2700 wystawiona teraz.",
            "Zakres cenowy od 2000 zł do 2050 zł za usługę.",
            "Zużycie w 2000 ml wody.",
        ):
            f_date, f_src, _ = resolve_l3_fact_dates(
                content=txt,
                source_occurred_at="2026-07-21T14:00:00+00:00",
                created_at="2026-12-27T11:00:00+00:00",
                today=dt.date(2026, 12, 27),
            )
            self.assertEqual(f_date, dt.date(2026, 7, 21), msg=f"False date on: {txt}")
            self.assertEqual(f_src, "source")

    def test_polish_relative_and_explicit_dates(self) -> None:
        anchor = dt.date(2026, 6, 15)
        self.assertEqual(extract_semantic_fact_date("Dwa lata temu kupiliśmy rower", anchor_date=anchor)[0], dt.date(2024, 6, 15))
        self.assertEqual(extract_semantic_fact_date("W grudniu 2025 zmieniliśmy piec", anchor_date=anchor)[0], dt.date(2025, 12, 1))
        self.assertEqual(extract_semantic_fact_date("15 marca 2025 była wizyta u alergologa", anchor_date=anchor)[0], dt.date(2025, 3, 15))
        self.assertEqual(extract_semantic_fact_date("Wczoraj odebraliśmy klucze", anchor_date=anchor)[0], dt.date(2026, 6, 14))
        self.assertEqual(extract_semantic_fact_date("W zeszłą Wielkanoc byliśmy w górach", anchor_date=anchor)[0], dt.date(2026, 4, 5))
        self.assertEqual(extract_semantic_fact_date("W zeszłą Wielkanoc byliśmy w górach", anchor_date=dt.date(2026, 2, 1))[0], dt.date(2025, 4, 20))
        self.assertEqual(extract_semantic_fact_date("Od 2022 roku mieszkamy tutaj", anchor_date=anchor)[0], dt.date(2022, 1, 1))

    def test_guard_against_llm_copying_today_onto_historical_chat(self) -> None:
        # LLM mistakenly emitted today (2026-12-27) for a message from 2024-08-12 with no date in text
        f_date, f_src, _ = resolve_l3_fact_dates(
            content="Romek lubi lody truskawkowe.",
            source_occurred_at="2024-08-12T16:20:00+00:00",
            llm_fact_date="2026-12-27",
            created_at="2026-12-27T13:00:00+00:00",
            today=dt.date(2026, 12, 27),
        )
        self.assertEqual(f_date, dt.date(2024, 8, 12))
        self.assertEqual(f_src, "source")

    def test_manual_date_has_highest_precedence(self) -> None:
        f_date, f_src, _ = resolve_l3_fact_dates(
            content="W zeszłe święta Romek dostał sanki",
            source_occurred_at="2026-02-10T10:00:00+00:00",
            llm_fact_date="2025-12-24",
            manual_fact_date="2025-12-25",
        )
        self.assertEqual(f_date, dt.date(2025, 12, 25))
        self.assertEqual(f_src, "manual")

    def test_coerce_utc_datetime_handles_epoch_and_iso(self) -> None:
        d1 = coerce_utc_datetime(1700000000.0)
        self.assertEqual(d1, dt.datetime(2023, 11, 14, 22, 13, 20, tzinfo=dt.timezone.utc))
        d2 = coerce_utc_datetime("2026-07-21T08:00:00Z")
        self.assertEqual(d2, dt.datetime(2026, 7, 21, 8, 0, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(parse_iso_date("06.01.2027"), dt.date(2027, 1, 6))


class _TemporalMockPG:
    def __init__(self) -> None:
        self.l2_upserts: list[dict[str, Any]] = []
        self.l3_saved: list[dict[str, Any]] = []
        self.l3_links: list[tuple[int, list[str], str]] = []
        self.consolidated_sids: list[str] = []
        self._l2_rows: list[dict[str, Any]] = []
        self._chat_msgs: list[dict[str, Any]] = []

    def fetch_uncompressed_chat_batches(self, *, max_batches: int = 12, max_msgs_per_batch: int = 30, platform: str | None = None):
        if not self._chat_msgs:
            return []
        first = self._chat_msgs[0]
        return [
            {
                "platform": first["platform"],
                "chat_id": first["chat_id"],
                "chat_name": first["chat_name"],
                "scope": first["scope"],
                "messages": list(self._chat_msgs),
            }
        ]

    def mark_messages_compressed_to_l2(self, msg_ids: list[int], session_id: str) -> int:
        return len(msg_ids)

    def fetch_l2_for_consolidation(self, **_kw: Any):
        return list(self._l2_rows)

    def upsert_l2_state(
        self,
        *,
        session_id: str,
        zone: str,
        state: dict[str, Any],
        embedding: Any = None,
        scope: str = "HOUSEHOLD",
        started_at: Any = None,
        updated_at: Any = None,
    ) -> None:
        self.l2_upserts.append(
            {
                "session_id": session_id,
                "zone": zone,
                "state": state,
                "scope": scope,
                "started_at": started_at,
                "updated_at": updated_at,
            }
        )

    def link_chat_messages_to_l2(self, session_id: str, msg_ids: list[int]) -> int:
        return len(msg_ids)

    def load_recent_l2(self, *, days: int = 1, only_unconsolidated: bool = False, include_vaults: bool = True, limit: int = 50):
        return list(self._l2_rows)

    def recent_l3_facts(self, **_kw: Any):
        return []

    def save_l3_fact_candidate(self, **kw: Any) -> int:
        fid = len(self.l3_saved) + 1
        self.l3_saved.append({"fact_id": fid, **kw})
        return fid

    def set_l3_embedding(self, fact_id: int, vec: Any) -> None:
        pass

    def link_l3_to_l2_sources(self, fact_id: int, session_ids: list[str], *, relation_type: str = "extracted") -> int:
        self.l3_links.append((fact_id, list(session_ids), relation_type))
        return len(session_ids)

    def mark_l2_consolidated(self, session_ids: list[str], *, deep: bool = False) -> int:
        self.consolidated_sids.extend(session_ids)
        return len(session_ids)

    def record_kb_job(self, **_kw: Any) -> int:
        return 1

    def upsert_kg_entity(self, **kw: Any) -> int:
        return 1

    def upsert_kg_relation(self, **kw: Any) -> int:
        return 1

    def save_l1_utterance(self, **kw: Any) -> int:
        return 1

    def delete_l1_recent(self, zone: str, *, seconds: int = 60) -> int:
        return 0


class _TemporalMockLLM:
    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def run_skill(self, skill_name: str, variables: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.calls.append((skill_name, dict(variables)))
        payload = self.responses.get(skill_name, {})
        return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


class BiTemporalFlowTests(unittest.TestCase):
    def test_dreaming_chat_l2_preserves_started_and_updated_span(self) -> None:
        pg = _TemporalMockPG()
        t_start = dt.datetime(2024, 5, 10, 9, 0, tzinfo=dt.timezone.utc)
        t_end = dt.datetime(2024, 5, 10, 11, 30, tzinfo=dt.timezone.utc)
        pg._chat_msgs = [
            {
                "msg_id": 10,
                "platform": "whatsapp",
                "chat_id": "g1",
                "chat_name": "Przedszkole",
                "is_group": True,
                "sender_name": "Marta",
                "owner_user_id": "marta",
                "scope": "HOUSEHOLD",
                "content": "Wycieczka jest 15 maja 2024",
                "sent_at": t_start,
            },
            {
                "msg_id": 11,
                "platform": "whatsapp",
                "chat_id": "g1",
                "chat_name": "Przedszkole",
                "is_group": True,
                "sender_name": "Przemek",
                "owner_user_id": "przemek",
                "scope": "HOUSEHOLD",
                "content": "OK, zapisałem",
                "sent_at": t_end,
            },
        ]
        llm = _TemporalMockLLM(
            {
                "l2-update": {
                    "topic": "Wycieczka w przedszkolu",
                    "participants": ["Marta", "Przemek"],
                    "decisions": ["Wycieczka 15 maja 2024"],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [],
                }
            }
        )
        job = DreamingJob(pg=pg, llm=llm)
        res = job.compress_chat_messages_to_l2(max_batches=4)
        self.assertEqual(res["l2_sessions_created"], 1)
        self.assertEqual(len(pg.l2_upserts), 1)
        self.assertEqual(pg.l2_upserts[0]["started_at"], t_start)
        self.assertEqual(pg.l2_upserts[0]["updated_at"], t_end)

    def test_dreaming_l2_to_l3_resolves_semantic_and_source_dates(self) -> None:
        pg = _TemporalMockPG()
        pg._l2_rows = [
            {
                "session_id": "chat:whatsapp:s1",
                "zone": "chat:whatsapp",
                "scope": "HOUSEHOLD",
                "topic": "Prezenty i klimatyzacja",
                "summary": "Marta mówiła w lutym 2026 że w zeszłe święta Romek dostał sanki; koszt serwisu klimatyzacji 3700 zł.",
                "updated_at": dt.datetime(2026, 2, 10, 14, 0, tzinfo=dt.timezone.utc),
            }
        ]
        llm = _TemporalMockLLM(
            {
                "knowledge-consolidation": {
                    "new_facts": [
                        {
                            "content": "W zeszłe święta Romek dostał sanki.",
                            "category": "family",
                            "scope": "HOUSEHOLD",
                            "owner_id": "romek",
                            "confidence": 0.9,
                            "source_l2_refs": [1],
                            "fact_date": None,
                        },
                        {
                            "content": "Koszt serwisu klimatyzacji wynosi 3700 zł.",
                            "category": "finance",
                            "scope": "HOUSEHOLD",
                            "owner_id": "przemek",
                            "confidence": 0.85,
                            "source_l2_refs": [1],
                            "fact_date": "2026-02-10",
                        },
                    ],
                    "entities": [],
                    "relations": [],
                    "fact_updates": [],
                }
            }
        )
        job = DreamingJob(pg=pg, llm=llm)
        res = job.run_consolidation(kind="nightly", lookback_days=30)
        self.assertEqual(res["new_facts"], 2)
        f1, f2 = pg.l3_saved[0], pg.l3_saved[1]
        self.assertEqual(f1["fact_date"], dt.date(2025, 12, 24))
        self.assertEqual(f1["fact_date_source"], "semantic")
        self.assertEqual(f1["source_occurred_at"], dt.datetime(2026, 2, 10, 14, 0, tzinfo=dt.timezone.utc))

        self.assertEqual(f2["fact_date"], dt.date(2026, 2, 10))
        self.assertEqual(f2["fact_date_source"], "source")
        self.assertEqual(f2["source_occurred_at"], dt.datetime(2026, 2, 10, 14, 0, tzinfo=dt.timezone.utc))

    def test_memory_pipeline_preserves_utterance_timestamps_into_l2_and_l3(self) -> None:
        pg = _TemporalMockPG()
        llm = _TemporalMockLLM(
            {
                "l2-topic-change": {"topic_changed": True, "new_topic": "Nowy temat"},
                "l2-update": {
                    "zone": "salon",
                    "participants": ["przemek"],
                    "topic": "Prezent dla Romka",
                    "decisions": [],
                    "tasks": [],
                    "open_questions": [],
                    "positions": [],
                },
                "l3-facts": {
                    "facts": [
                        {
                            "content": "W zeszłe święta Romek dostał sanki.",
                            "category": "family",
                            "scope": "HOUSEHOLD",
                            "source": "przemek @ salon",
                        }
                    ]
                },
            }
        )
        pipe = MemoryPipeline(llm=llm, pg=pg)
        priv = PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"}))
        ts_feb = dt.datetime(2026, 2, 10, 18, 0, tzinfo=dt.timezone.utc).timestamp()
        pipe.process_chunk(
            zone="salon",
            utterances=[{"speaker": "przemek", "text": "W zeszłe święta Romek dostał sanki.", "ts": ts_feb}],
            privacy=priv,
        )
        self.assertEqual(len(pg.l2_upserts), 1)
        self.assertEqual(pg.l2_upserts[0]["started_at"], dt.datetime(2026, 2, 10, 18, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(pg.l2_upserts[0]["updated_at"], dt.datetime(2026, 2, 10, 18, 0, tzinfo=dt.timezone.utc))

        # Trigger topic switch -> L3 extracted with source_occurred_at = Feb 10, 2026 -> semantic 2025-12-24
        ts_next = dt.datetime(2026, 2, 10, 18, 5, tzinfo=dt.timezone.utc).timestamp()
        pipe.process_chunk(
            zone="salon",
            utterances=[{"speaker": "przemek", "text": "A jutro kupimy chleb.", "ts": ts_next}],
            privacy=priv,
        )
        self.assertEqual(len(pg.l3_saved), 1)
        self.assertEqual(pg.l3_saved[0]["fact_date"], dt.date(2025, 12, 24))
        self.assertEqual(pg.l3_saved[0]["fact_date_source"], "semantic")
        self.assertEqual(pg.l3_saved[0]["source_occurred_at"], dt.datetime(2026, 2, 10, 18, 0, tzinfo=dt.timezone.utc))

    def test_turn_handler_format_context_includes_original_dates(self) -> None:
        txt = TurnHandler._format_facts(
            [
                L3Fact(
                    fact_id=1,
                    scope="HOUSEHOLD",
                    owner_id="romek",
                    category="family",
                    content="Romek dostał sanki na święta.",
                    source_date="2025-12-24",
                )
            ],
            "",
            None,
            message_digests=[
                {
                    "platform": "whatsapp",
                    "chat_name": "Przedszkole",
                    "urgency": "high",
                    "deadline": "2026-05-15",
                    "source_latest_at": "2026-05-10T09:15:00+00:00",
                    "summary": "Zabrać strój sportowy",
                }
            ],
            chat_messages=[
                {
                    "platform": "whatsapp",
                    "chat_name": "Marta",
                    "sender_name": "Marta",
                    "sent_at": "2026-07-21T14:22:00+00:00",
                    "content": "Faktura za klimę 2700 zł",
                }
            ],
        )
        self.assertIn("- [2025-12-24] Romek dostał sanki na święta.", txt)
        self.assertIn("[2026-05-10 | whatsapp / Przedszkole", txt)
        self.assertIn("[2026-07-21 14:22 | whatsapp / Marta] Marta: Faktura za klimę 2700 zł", txt)


if __name__ == "__main__":
    unittest.main()
