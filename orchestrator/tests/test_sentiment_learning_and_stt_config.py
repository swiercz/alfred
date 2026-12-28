"""Unit tests for Adaptive Sentiment Learning and Global Configurable STT Models."""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from audio.stt import (
    discover_stt_models,
    normalize_stt_config,
)
from orchestrator.admin_server import AlfredAdminContext, EnvConfigManager
from orchestrator.sentiment import PolishSentimentAnalyzer, SentimentEngine


class _DeterministicHashEmbedder:
    """Fast local bag-of-trigrams fake E5 embedder for deterministic semantic k-NN tests."""

    DIM = 64

    def embed_passage(self, text: str) -> list[float]:
        vec = [0.0] * self.DIM
        low = (text or "").lower().strip()
        for tok in low.split():
            for i in range(max(1, len(tok) - 2)):
                gram = tok[i : i + 3]
                h = int(hashlib.md5(gram.encode("utf-8")).hexdigest()[:8], 16)
                vec[h % self.DIM] += 1.0
        n = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / n for x in vec]


class SentimentAdaptiveLearningTests(unittest.TestCase):
    def test_lexicon_mode_learns_ironic_phrase_and_explains_match(self) -> None:
        analyzer = PolishSentimentAnalyzer()
        phrase = "No pięknie, znowu kolejna niespodzianka w grafiku"
        before = analyzer.score_text(phrase)
        self.assertNotEqual(before.label, "negative")
        self.assertNotIn("+learned", before.analyzer)

        cnt = analyzer.learn_example(
            example_id=101,
            text_sample=phrase,
            label="negative",
            score=-0.78,
            emotions=("napięcie/irytacja",),
            source="manual",
        )
        self.assertEqual(cnt, 1)

        after = analyzer.score_text("no pięknie znowu kolejna niespodzianka w grafiku")
        self.assertEqual(after.label, "negative")
        self.assertLess(after.score, -0.25)
        self.assertIn("+learned", after.analyzer)

        expl = analyzer.explain_text("no pięknie, znowu kolejna niespodzianka w grafiku")
        self.assertEqual(expl["label"], "negative")
        self.assertGreater(expl["learned_influence"], 0.5)
        self.assertEqual(len(expl["matched_examples"]), 1)
        self.assertEqual(expl["matched_examples"][0]["example_id"], 101)

    def test_semantic_e5_knn_and_centroid_reset_on_delete(self) -> None:
        emb = _DeterministicHashEmbedder()
        analyzer = PolishSentimentAnalyzer(embedder=emb)
        self.assertTrue(analyzer.semantic_active)

        target = "Złapał nas deszcz w górach ale ubaw był niesamowity"
        analyzer.load_learned_examples(
            [
                {
                    "example_id": 7,
                    "text_sample": target,
                    "label": "positive",
                    "score": 0.85,
                    "emotions": ["ciepło/radość"],
                    "source": "thread_override",
                }
            ]
        )
        expl = analyzer.explain_text("Złapał nas deszcz w górach ale ubaw był niesamowity dzisiaj")
        self.assertEqual(expl["label"], "positive")
        self.assertGreater(expl["score"], 0.25)
        self.assertIn("+learned", expl["analyzer"])
        self.assertGreater(expl["learned_influence"], 0.2)
        self.assertEqual(expl["matched_examples"][0]["mode"], "e5")

        # Removing all examples restores base state cleanly
        self.assertEqual(analyzer.load_learned_examples([]), 0)
        stats = analyzer.learned_stats()
        self.assertEqual(stats["examples_count"], 0)
        expl2 = analyzer.explain_text(target)
        self.assertEqual(expl2["learned_influence"], 0.0)
        self.assertEqual(expl2["matched_examples"], [])

    def test_sentiment_engine_redis_cross_container_reload(self) -> None:
        store_rows: list[dict[str, Any]] = [
            {
                "example_id": 1,
                "text_sample": "Klasyczny poniedziałek u nas w domu",
                "label": "negative",
                "score": -0.65,
                "emotions": ["stres/pośpiech"],
                "source": "manual",
            }
        ]
        pg = MagicMock()
        pg.list_sentiment_training_examples.side_effect = lambda **kw: {"items": list(store_rows), "total": len(store_rows)}

        redis_state: dict[str, str] = {}

        class _FakeRedis:
            def get(self, key: str) -> bytes | None:
                v = redis_state.get(key)
                return v.encode("utf-8") if v is not None else None

            def set(self, key: str, val: Any) -> bool:
                redis_state[key] = str(val)
                return True

        fake_r = _FakeRedis()
        eng_admin = SentimentEngine(pg=pg, redis_client=fake_r)
        eng_orch = SentimentEngine(pg=pg, redis_client=fake_r)
        self.assertEqual(eng_orch.analyzer.learned_stats()["examples_count"], 1)

        # Admin adds another example and bumps Redis version
        store_rows.append(
            {
                "example_id": 2,
                "text_sample": "Niedzielne naleśniki z Romkiem to złoto",
                "label": "positive",
                "score": 0.90,
                "emotions": ["ciepło/radość"],
                "source": "manual",
            }
        )
        loaded = eng_admin.reload_learned_examples(bump_redis=True)
        self.assertEqual(loaded, 2)

        # Orchestrator detects Redis version bump and reloads automatically
        eng_orch._maybe_sync_learned_from_redis()
        self.assertEqual(eng_orch.analyzer.learned_stats()["examples_count"], 2)


class GlobalSttConfigTests(unittest.TestCase):
    def test_discover_stt_models_inspects_disk_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_dir = root / "parakeet-tdt-0.6b-v3"
            p_dir.mkdir()
            for fname in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
                (p_dir / fname).write_bytes(b"x" * 1024)

            c_dir = root / "canary-1b-v2"
            c_dir.mkdir()
            for fname in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"):
                (c_dir / fname).write_bytes(b"y" * 2048)

            w_small = root / "models--Systran--faster-whisper-small"
            w_small.mkdir()
            (w_small / "model.bin").write_bytes(b"z" * 4096)

            ta_dir = root / "tinyasr-pl-cs-sk"
            ta_dir.mkdir()
            (ta_dir / "pl-cs-sk.tzf").write_bytes(b"t" * 4096)
            (ta_dir / "silero_vad.onnx").write_bytes(b"v" * 1024)
            (ta_dir / "libtinyasr.so").write_bytes(b"s" * 2048)

            catalog = discover_stt_models(root)
            by_id = {m["id"]: m for m in catalog}
            self.assertTrue(by_id["parakeet-guarded"]["installed"])
            self.assertTrue(by_id["parakeet-tdt-0.6b-v3"]["installed"])
            self.assertTrue(by_id["canary-1b-v2"]["installed"])
            self.assertTrue(by_id["tinyasr-pl-cs-sk"]["installed"])
            self.assertTrue(by_id["small"]["installed"])
            self.assertFalse(by_id["large-v3-turbo"]["installed"])
            self.assertFalse(by_id["medium"]["installed"])
            self.assertTrue(by_id["none"]["installed"])

            # Removing libtinyasr.so must mark tinyasr-pl-cs-sk as uninstalled
            (ta_dir / "libtinyasr.so").unlink()
            by_id_missing = {m["id"]: m for m in discover_stt_models(root)}
            self.assertFalse(by_id_missing["tinyasr-pl-cs-sk"]["installed"])

    def test_normalize_stt_config_mappings_and_clamping(self) -> None:
        # Backward compatible hybrid + small => parakeet-guarded
        c1 = normalize_stt_config({"backend": "hybrid", "fast_model": "small", "accurate_model": "canary-1b-v2"})
        self.assertEqual(c1["pass1_model"], "parakeet-guarded")
        self.assertEqual(c1["backend"], "hybrid")
        self.assertEqual(c1["pass2_model"], "canary-1b-v2")

        # Explicit canary as Pass 1 and Whisper large-v3-turbo as Pass 2
        c2 = normalize_stt_config(
            {
                "pass1_model": "canary-1b-v2",
                "pass2_model": "large-v3-turbo",
                "refine_mode": "selective",
                "guard_mode": "canary",
                "fast_threads": 99,
                "accurate_threads": 0,
                "accurate_beam": 12,
            }
        )
        self.assertEqual(c2["backend"], "sherpa-onnx")
        self.assertEqual(c2["fast_model"], "canary-1b-v2")
        self.assertEqual(c2["accurate_model"], "large-v3-turbo")
        self.assertEqual(c2["refine_mode"], "selective")
        self.assertEqual(c2["guard_mode"], "canary")
        self.assertEqual(c2["fast_threads"], 8)
        self.assertEqual(c2["accurate_threads"], 1)
        self.assertEqual(c2["accurate_beam"], 5)

        # Whisper Pass 1 + disabled Pass 2
        c3 = normalize_stt_config({"pass1_model": "large-v3-turbo", "pass2_model": "off"})
        self.assertEqual(c3["backend"], "faster-whisper")
        self.assertEqual(c3["fast_model"], "large-v3-turbo")
        self.assertEqual(c3["pass2_model"], "none")
        self.assertEqual(c3["accurate_model"], "none")

        # TinyASR (pl-cs-sk) as Pass 1 + Pass 2 + voice-note guard_mode
        c4 = normalize_stt_config({
            "pass1_model": "tinyasr-pl-cs-sk",
            "pass2_model": "tinyasr-pl-cs-sk",
            "guard_mode": "tinyasr",
        })
        self.assertEqual(c4["backend"], "tinyasr")
        self.assertEqual(c4["pass1_model"], "tinyasr-pl-cs-sk")
        self.assertEqual(c4["fast_model"], "tinyasr-pl-cs-sk")
        self.assertEqual(c4["pass2_model"], "tinyasr-pl-cs-sk")
        self.assertEqual(c4["guard_mode"], "tinyasr")

        # Backward-compatible backend="tinyasr" without explicit pass1_model
        c5 = normalize_stt_config({"backend": "tinyasr", "accurate_model": "tinyasr:tinyasr-pl-cs-sk"})
        self.assertEqual(c5["pass1_model"], "tinyasr-pl-cs-sk")
        self.assertEqual(c5["accurate_model"], "tinyasr-pl-cs-sk")

    def test_admin_context_set_global_stt_config_persists_env_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_path = root / ".env"
            env_path.write_text("ALFRED_STT_BACKEND=hybrid\nALFRED_STT_FAST_MODEL=small\n", encoding="utf-8")
            models_dir = root / "stt"
            models_dir.mkdir()
            c_dir = models_dir / "canary-1b-v2"
            c_dir.mkdir()
            for fname in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"):
                (c_dir / fname).write_bytes(b"ok")

            ctx = object.__new__(AlfredAdminContext)
            ctx.env_mgr = EnvConfigManager(env_path)
            ctx._stt_backend = MagicMock()
            ctx.docker = MagicMock()
            ctx.docker.restart_service.return_value = {"ok": True}

            old_dir = os.environ.get("ALFRED_STT_MODELS_DIR")
            os.environ["ALFRED_STT_MODELS_DIR"] = str(models_dir)
            try:
                # Missing parakeet-tdt-0.6b-v3 must be rejected cleanly
                with self.assertRaises(ValueError):
                    ctx.set_global_stt_config({"pass1_model": "parakeet-tdt-0.6b-v3", "restart_services": False})

                # Installed canary-1b-v2 + Pass 2 none succeeds and updates .env
                res = ctx.set_global_stt_config(
                    {
                        "pass1_model": "canary-1b-v2",
                        "pass2_model": "none",
                        "refine_mode": "selective",
                        "guard_mode": "canary",
                        "fast_threads": 3,
                        "accurate_threads": 4,
                        "accurate_beam": 2,
                        "restart_services": True,
                    }
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["pass1_model"], "canary-1b-v2")
                self.assertEqual(res["pass2_model"], "none")
                self.assertEqual(res["guard_mode"], "canary")
                self.assertIsNone(ctx._stt_backend)
                self.assertEqual(ctx.docker.restart_service.call_count, 2)

                saved_map = ctx.env_mgr._read_raw_map()
                self.assertEqual(saved_map["ALFRED_STT_BACKEND"], "sherpa-onnx")
                self.assertEqual(saved_map["ALFRED_STT_FAST_MODEL"], "canary-1b-v2")
                self.assertEqual(saved_map["ALFRED_STT_ACCURATE_MODEL"], "none")
                self.assertEqual(saved_map["ALFRED_STT_REFINE_MODE"], "selective")
                self.assertEqual(saved_map["ALFRED_STT_GUARD_MODE"], "canary")
                self.assertEqual(saved_map["ALFRED_STT_FAST_THREADS"], "3")
            finally:
                if old_dir is None:
                    os.environ.pop("ALFRED_STT_MODELS_DIR", None)
                else:
                    os.environ["ALFRED_STT_MODELS_DIR"] = old_dir

    def test_admin_context_sentiment_learning_roundtrip(self) -> None:
        stored: list[dict[str, Any]] = []

        pg = MagicMock()

        def _upsert(**kw: Any) -> dict[str, Any]:
            rec = {
                "example_id": len(stored) + 1,
                "text_sample": kw["text_sample"],
                "label": kw["label"],
                "score": kw["score"] if kw.get("score") is not None else (-0.65 if kw["label"] == "negative" else 0.65),
                "emotions": list(kw.get("emotions") or []),
                "category": kw.get("category") or "all",
                "source": kw.get("source") or "manual",
                "note": kw.get("note") or "",
            }
            stored.append(rec)
            return rec

        def _delete(example_id: int) -> dict[str, Any]:
            before = len(stored)
            stored[:] = [r for r in stored if r["example_id"] != example_id]
            return {"deleted": before - len(stored)}

        pg.upsert_sentiment_training_example.side_effect = _upsert
        pg.delete_sentiment_training_example.side_effect = _delete
        pg.list_sentiment_training_examples.side_effect = lambda **kw: {
            "total": len(stored),
            "by_label": {
                "positive": sum(1 for r in stored if r["label"] == "positive"),
                "neutral": sum(1 for r in stored if r["label"] == "neutral"),
                "negative": sum(1 for r in stored if r["label"] == "negative"),
            },
            "items": list(stored),
        }
        pg.sync_sentiment_training_from_overrides.return_value = {"imported": 0, "threads_imported": 0, "records_imported": 0}

        ctx = object.__new__(AlfredAdminContext)
        ctx.pg = pg
        ctx.debug_mode = True
        ctx.sentiment = SentimentEngine(pg=pg)

        added = ctx.add_sentiment_learning_example(
            {
                "text_sample": "Super, dokładnie o takim korku marzyłem w piątek",
                "label": "negative",
                "score": -0.75,
                "note": "sarkazm drogowy",
            }
        )
        self.assertEqual(added["example_id"], 1)
        self.assertEqual(added["loaded_in_memory"], 1)

        tested = ctx.test_sentiment_learning("Super, dokładnie o takim korku marzyłem w piątek")
        self.assertEqual(tested["label"], "negative")
        self.assertIn("+learned", tested["analyzer"])
        self.assertGreater(tested["learned_influence"], 0.5)

        ov = ctx.get_sentiment_learning_overview()
        self.assertEqual(ov["total"], 1)
        self.assertEqual(ov["loaded_in_memory"], 1)

        deleted = ctx.delete_sentiment_learning_example(1)
        self.assertEqual(deleted["deleted"], 1)
        self.assertEqual(deleted["loaded_in_memory"], 0)

    def test_admin_ui_html_and_workspace_js_wire_all_controls(self) -> None:
        base = Path(__file__).resolve().parents[1] / "admin_static"
        html = (base / "index.html").read_text(encoding="utf-8")
        ws_js = (base / "workspace.js").read_text(encoding="utf-8")
        for dom_id in (
            "stt-global-card",
            "stt-models-cards",
            "stt-cfg-pass1",
            "stt-cfg-pass2",
            "stt-cfg-refine",
            "stt-cfg-guard",
            "stt-cfg-fast-threads",
            "stt-cfg-acc-threads",
            "stt-cfg-beam",
            "btn-stt-cfg-save",
            "sent-learn-cnt",
            "sent-learn-text",
            "sent-learn-label",
            "sent-learn-test-q",
            "sent-learn-test-out",
            "sent-learn-tbody",
            "btn-sent-learn-add",
            "btn-sent-learn-sync",
            "btn-sent-learn-test",
        ):
            self.assertIn(f'id="{dom_id}"', html, f"Missing id={dom_id} in index.html")
            self.assertIn(f"#{dom_id}", ws_js, f"Missing #{dom_id} reference in workspace.js")
        self.assertIn('value="tinyasr-pl-cs-sk"', html)
        self.assertIn('value="tinyasr"', html)

    def test_tinyasr_word_joiner_and_config_validation(self) -> None:
        from audio.stt import _join_tinyasr_words

        joined = _join_tinyasr_words([
            {"text": "Cześć", "start": 0.1, "end": 0.4},
            {"text": ",", "join": True},
            {"text": "Alfred", "start": 0.5, "end": 0.9},
            {"text": "\n\n", "join": True},
            {"text": "jaka", "start": 1.0, "end": 1.2},
            {"text": "pogoda?", "start": 1.2, "end": 1.6},
        ])
        self.assertEqual(joined, "Cześć, Alfred jaka pogoda?")


if __name__ == "__main__":
    unittest.main()
