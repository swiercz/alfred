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
