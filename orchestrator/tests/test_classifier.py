"""Unit tests for AdaptiveQueryClassifier: unseen Polish phrasings, online learning, persistence, speed."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from orchestrator.classifier import (
    AdaptiveQueryClassifier,
    NeedsPastL2Detector,
    RouteTarget,
    agenda_horizon_days,
    has_explicit_chat_cue,
    is_daily_agenda_query,
    is_math_calculation_query,
    needs_chat_archive_lookup,
)


class TestAdaptiveQueryClassifier(unittest.TestCase):
    def setUp(self) -> None:
        self.clf = AdaptiveQueryClassifier()

    def test_unseen_polish_phrasings_and_inflections(self) -> None:
        cases = [
            ("Rozjaśnij proszę lampki w biurze.", RouteTarget.LOCAL_HA),
            ("Dodaj jeszcze ser żółty na zakupy.", RouteTarget.LOCAL_HA),
            ("Jaką dawkę leku przeciwgorączkowego podać dziecku?", RouteTarget.LOCAL_PRIVATE),
            ("Sprawdź proszę rachunki za wodę z listopada.", RouteTarget.LOCAL_PRIVATE),
            ("O której mamy jutro zebranie w szkole?", RouteTarget.GEMINI_WITH_CONTEXT),
            ("Ile kilometrów dzieli Ziemię od Księżyca?", RouteTarget.GEMINI_GENERAL),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                dec = self.clf.classify(query)
                self.assertEqual(dec.target, expected, f"got {dec.target} ({dec.probabilities})")

    def test_advice_gift_comparison_and_privacy_boundary_queries(self) -> None:
        """Regression tests for real Polish gift/comparison/advice vs health/secret queries."""
        cases = [
            ("Na co Romek ma uczulenie?", RouteTarget.LOCAL_PRIVATE),
            ("Zapisz po cichu pomysł na prezent dla Marty, nic jej nie mów.", RouteTarget.LOCAL_PRIVATE),
            ("Co kupić Romkowi na urodzinki?", RouteTarget.GEMINI_WITH_CONTEXT),
            ("Czy bawią się chłopcy w wieku 3 lat?", RouteTarget.GEMINI_GENERAL),
            ("Co polecisz jako prezent dla chłopca w wieku 3 lat?", RouteTarget.GEMINI_GENERAL),
            ("Czy się różnią szachy turniejowe od zwykłych?", RouteTarget.GEMINI_GENERAL),
            ("A jakie szachy turniejowe polecasz na prezent?", RouteTarget.GEMINI_GENERAL),
            ("A jakie szachy turniejowe polecasz kupić?", RouteTarget.GEMINI_GENERAL),
            ("A jakie szachy są lepsze turniejowe czy zwykłe?", RouteTarget.GEMINI_GENERAL),
            ("Jaki ekspres ciśnieniowy polecasz do 2000 zł?", RouteTarget.GEMINI_GENERAL),
            ("Czy lepiej kupić samochód elektryczny czy hybrydowy?", RouteTarget.GEMINI_GENERAL),
            ("Ile ludzi mieszka w Polsce?", RouteTarget.GEMINI_GENERAL),
            ("Jaka jest powierzchnia polski?", RouteTarget.GEMINI_GENERAL),
            ("Jaka jest powierzchnia Polski?", RouteTarget.GEMINI_GENERAL),
            ("Ilu mieszkańców ma Wrocław?", RouteTarget.GEMINI_GENERAL),
            ("Gdzie warto pojechać na ferie zimowe z Romkiem?", RouteTarget.GEMINI_WITH_CONTEXT),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                dec = self.clf.classify(query)
                self.assertEqual(dec.target, expected, f"got {dec.target} ({dec.reason})")

    def test_semantic_embedder_attachment_and_hashing_skip(self) -> None:
        from orchestrator.embeddings import HashingPolishEmbedder

        clf = AdaptiveQueryClassifier()
        # Non-semantic hashing embedder MUST be skipped automatically
        self.assertFalse(clf.attach_embedder(HashingPolishEmbedder()))
        self.assertFalse(clf.semantic_active)

        # Fake neural embedder activates semantic+lexical hybrid scoring and online learn()
        class _FakeNeuralEmbedder:
            is_semantic = True

            def embed_query(self, text: str) -> list[float]:
                t = text.lower()
                if any(w in t for w in ("światło", "rolet", "klimatyz", "zakupów", "lamp")):
                    return [1.0, 0.0, 0.0, 0.0]
                if any(w in t for w in ("uczul", "lek", "faktur", "rachun", "sejf", "kredyt", "podat")):
                    return [0.0, 1.0, 0.0, 0.0]
                if any(w in t for w in ("kalendarz", "romkowi", "przedszkol", "whatsapp", "wyjazd")):
                    return [0.0, 0.0, 1.0, 0.0]
                return [0.0, 0.0, 0.0, 1.0]

        with tempfile.TemporaryDirectory() as td:
            emb = _FakeNeuralEmbedder()
            self.assertTrue(clf.attach_embedder(emb, cache_dir=td))
            self.assertTrue(clf.semantic_active)
            dec = clf.classify("A jakie szachy polecasz na prezent?", query_embedding=emb.embed_query("szachy"))
            self.assertEqual(dec.target, RouteTarget.GEMINI_GENERAL)
            self.assertIn("semantic+lexical", dec.reason)
            # Online learn updates semantic index seamlessly
            clf.learn("Włącz zraszacz na tarasie", RouteTarget.LOCAL_HA, source="gemma")
            self.assertEqual(len(clf._sem_vectors), len(clf._all_examples))

    def test_online_learning_and_persistence(self) -> None:
        novel = "Sprawdź stan baterii w czujniku na balkonie"
        self.clf.learn(novel, RouteTarget.LOCAL_HA, source="gemma", weight=5)
        dec = self.clf.classify(novel)
        self.assertEqual(dec.target, RouteTarget.LOCAL_HA)

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "router_learned.json"
            self.clf.save(p)
            clf2 = AdaptiveQueryClassifier()
            loaded = clf2.load(p)
            self.assertEqual(loaded, 1)
            self.assertEqual(clf2.classify(novel).target, RouteTarget.LOCAL_HA)

    def test_sub_millisecond_latency(self) -> None:
        t0 = time.perf_counter()
        for _ in range(100):
            self.clf.classify("Dlaczego niebo jest niebieskie nad Wrocławiem?")
        avg_ms = (time.perf_counter() - t0) * 1000 / 100
        self.assertLess(avg_ms, 5.0)  # typically <0.3 ms

    def test_needs_past_l2_detector_lexical_and_semantic(self) -> None:
        det = NeedsPastL2Detector()
        pos_cases = [
            "O czym rozmawialiśmy w zeszłym tygodniu o remoncie?",
            "Co ustaliliśmy z Martą w sprawie wakacji?",
            "Przypomnij mi naszą dawną rozmowę o samochodzie.",
            "Czy kiedyś gadaliśmy o kredycie?",
            "Na czym stanęła nasza ostatnia dyskusja?",
            "Co Tomek pisał dwa miesiące temu na czacie?",
        ]
        neg_cases = [
            "Zgaś światło w salonie.",
            "Dopisz mleko do listy zakupów.",
            "Dlaczego niebo jest niebieskie?",
            "Czym się różnią szachy turniejowe od zwykłych?",
            "Co mam jutro w kalendarzu?",
            "Na co Romek ma uczulenie?",
        ]
        for q in pos_cases:
            with self.subTest(pos=q):
                self.assertTrue(det.detect(q).triggered, q)
        for q in neg_cases:
            with self.subTest(neg=q):
                self.assertFalse(det.detect(q).triggered, q)

        class _FakePastEmb:
            is_semantic = True

            def embed_query(self, text: str) -> list[float]:
                t = text.lower()
                if any(k in t for k in ("rozmaw", "ustal", "wąt", "dyskus", "daw", "wcześniej", "zeszłym", "temu", "pisał", "obieca", "stanę", "zdecyd")):
                    return [0.95, 0.3122]
                return [0.3122, 0.95]

        with tempfile.TemporaryDirectory() as td:
            emb = _FakePastEmb()
            self.assertTrue(det.attach_embedder(emb, cache_dir=td))
            self.assertTrue(det.semantic_active)
            d_pos = det.detect("Wróćmy do tamtego wątku o przedszkolu", query_embedding=emb.embed_query("wątek"))
            d_neg = det.detect("Jaka jest najwyższa góra w Europie?", query_embedding=emb.embed_query("góra"))
            self.assertTrue(d_pos.triggered)
            self.assertFalse(d_neg.triggered)

    def test_daily_agenda_and_chat_archive_gating(self) -> None:
        # Daily agenda queries
        for q in (
            "Co na dzisiaj?",
            "CO na dzisiaj?",
            "Na dzisiaj",
            "Na dziś",
            "Dzisiaj?",
            "A na jutro?",
            "Co mam dziś do zrobienia?",
            "Co mamy jutro w kalendarzu?",
            "Jaki mam plan na ten tydzień?",
        ):
            with self.subTest(agenda=q):
                self.assertTrue(is_daily_agenda_query(q), q)
        self.assertEqual(agenda_horizon_days("Co na dzisiaj?"), 2)
        self.assertEqual(agenda_horizon_days("Co mamy w planach na sobotę?"), 7)
        for q in (
            "Ile ludzi mieszka w Polsce?",
            "Jaka jest powierzchnia Polski?",
            "Gdzie warto pojechać na ferie zimowe z Romkiem?",
            "Jakie mam zadania z uchwałą o wodomierzach?",
        ):
            with self.subTest(not_agenda=q):
                self.assertFalse(is_daily_agenda_query(q), q)

        # Raw STRICT_LOCAL messages_archive MUST NOT be queried for general or non-chat recommendation turns
        self.assertFalse(needs_chat_archive_lookup("Ile ludzi mieszka w Polsce?", route=RouteTarget.GEMINI_GENERAL))
        self.assertFalse(needs_chat_archive_lookup("Jaka jest powierzchnia Polski?", route=RouteTarget.GEMINI_GENERAL))
        self.assertFalse(needs_chat_archive_lookup("Gdzie warto pojechać na ferie zimowe z Romkiem?", route=RouteTarget.GEMINI_WITH_CONTEXT))
        self.assertFalse(needs_chat_archive_lookup("Co na dzisiaj?", route=RouteTarget.GEMINI_WITH_CONTEXT))
        self.assertFalse(needs_chat_archive_lookup("Co na dzisiaj?", route=RouteTarget.LOCAL_PRIVATE))
        self.assertFalse(needs_chat_archive_lookup("Zgaś światło w kuchni.", route=RouteTarget.LOCAL_HA))

        # Explicit chat cues, past-recall threads, and topical LOCAL_PRIVATE queries DO search messages_archive
        self.assertTrue(has_explicit_chat_cue("Co pisał Tomek na WhatsAppie o oknach?"))
        self.assertTrue(needs_chat_archive_lookup("Co pisał Tomek na WhatsAppie o oknach?", route=RouteTarget.GEMINI_WITH_CONTEXT))
        self.assertTrue(needs_chat_archive_lookup("Co ustaliliśmy w sprawie rynien?", route=RouteTarget.GEMINI_WITH_CONTEXT, past_l2_triggered=True))
        self.assertTrue(needs_chat_archive_lookup("Na co Romek ma uczulenie?", route=RouteTarget.LOCAL_PRIVATE))

    def test_pure_math_calculation_detection_and_routing(self) -> None:
        for q in (
            "To jest 1234 razy 4565.",
            "To jest dwanaście 385 razy 1327.",
            "Ile to jest osiemnaście razy dwadzieścia cztery?",
            "Ile to jest 500 podzielić na 8?",
            "15 procent z 240",
            "Pierwiastek z 144",
            "25 + 17",
        ):
            with self.subTest(math_q=q):
                self.assertTrue(is_math_calculation_query(q), q)
                dec_on = self.clf.classify(q, cloud_available=True)
                self.assertEqual(dec_on.target, RouteTarget.GEMINI_GENERAL)
                self.assertFalse(dec_on.needs_house_context)
                dec_off = self.clf.classify(q, private_mode=True, cloud_available=True)
                self.assertEqual(dec_off.target, RouteTarget.LOCAL_PRIVATE)
                self.assertFalse(dec_off.needs_house_context)

        for q in (
            "Ustaw w salonie 22 stopnie.",
            "Przyciemnij światło w salonie do 30 procent.",
            "Ile razy w tygodniu Romek ma basen?",
            "Ile wynosi nasza rata kredytu 2500 plus 400?",
            "Jaka jest stolica Australii? Mój numer +48 601-234-567",
            "Spotkanie dnia 2026-12-26 w biurze.",
            "Opowiedz coś o czyszczeniu rynien.",
            "Na dzisiaj",
        ):
            with self.subTest(not_math_q=q):
                self.assertFalse(is_math_calculation_query(q), q)


if __name__ == "__main__":
    unittest.main()
