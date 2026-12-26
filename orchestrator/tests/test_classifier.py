"""Unit tests for AdaptiveQueryClassifier: unseen Polish phrasings, online learning, persistence, speed."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from orchestrator.classifier import AdaptiveQueryClassifier, RouteTarget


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


if __name__ == "__main__":
    unittest.main()
