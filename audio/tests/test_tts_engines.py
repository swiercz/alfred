"""Unit & HTTP API tests for multi-engine offline Polish TTS (Piper, Wilga, Supertonic-3, Pokka) and global config."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from audio.tts import (
    MockTTSBackend,
    SynthesisResult,
    create_tts_backend,
    default_tts_config,
    discover_tts_engines,
    float32_to_pcm16,
    normalize_tts_engine,
    normalize_tts_speed,
)
from orchestrator.admin_server import AlfredAdminContext, create_server
from orchestrator.tests.test_admin_console import _FakeBridges, _FakeGemini, _FakePG, _FakeRedis


class TestMultiEngineTTSUnit(unittest.TestCase):
    def test_normalize_engine_and_float32_to_pcm16(self) -> None:
        self.assertEqual(normalize_tts_engine("piper"), "piper")
        self.assertEqual(normalize_tts_engine("supertonic"), "supertonic-3")
        self.assertEqual(normalize_tts_engine("Supertonic_3"), "supertonic-3")
        self.assertEqual(normalize_tts_engine("pokka-tts"), "pokka")
        self.assertEqual(normalize_tts_engine("WILGA"), "wilga")
        with self.assertRaises(ValueError):
            normalize_tts_engine("unknown-engine")

        # 2D (1, N) waveform with out-of-range spikes must clip safely to int16 [-32767, +32767]
        pcm = float32_to_pcm16([[0.0, 0.5, -1.5, 1.5]])
        samples = struct.unpack("<4h", pcm)
        self.assertEqual(samples[0], 0)
        self.assertAlmostEqual(samples[1], 16383, delta=2)
        self.assertEqual(samples[2], -32767)
        self.assertEqual(samples[3], 32767)

    def test_discover_tts_engines_from_local_models_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Piper
            (root / "pl_PL-darkman-medium.onnx").write_bytes(b"fake-onnx")
            (root / "pl_PL-gosia-medium.onnx").write_bytes(b"fake-onnx")
            # 2. Wilga
            (root / "wilga" / "pl").mkdir(parents=True)
            (root / "wilga" / "pl" / "model.onnx").write_bytes(b"fake-wilga")
            (root / "wilga" / "pl" / "config.json").write_text(
                json.dumps({"voices": ["dorota", "marta", "tomasz", "kuba"], "sample_rate": 24000}),
                encoding="utf-8",
            )
            # 3. Supertonic-3
            (root / "supertonic-3" / "onnx").mkdir(parents=True)
            (root / "supertonic-3" / "voice_styles").mkdir(parents=True)
            (root / "supertonic-3" / "onnx" / "vocoder.onnx").write_bytes(b"fake-voc")
            for v in ("M1", "M2", "F1"):
                (root / "supertonic-3" / "voice_styles" / f"{v}.json").write_text("{}", encoding="utf-8")
            # 4. Pokka
            (root / "pokka" / "voices").mkdir(parents=True)
            (root / "pokka" / "model.safetensors").write_bytes(b"fake-pokka")
            (root / "pokka" / "voices" / "voices.json").write_text(
                json.dumps({"voices": [{"id": "pl", "name": "Polish"}, {"id": "en-gb-m2", "name": "UK Male 2"}]}),
                encoding="utf-8",
            )

            with patch("audio.tts._pkg_installed", return_value=True):
                engines = discover_tts_engines(root)
            by_id = {e["id"]: e for e in engines}
            self.assertEqual(set(by_id.keys()), {"piper", "wilga", "supertonic-3", "pokka"})
            self.assertTrue(all(e["installed"] for e in engines))
            self.assertEqual([v["id"] for v in by_id["piper"]["voices"]], ["pl_PL-darkman-medium", "pl_PL-gosia-medium"])
            self.assertEqual([v["id"] for v in by_id["wilga"]["voices"]], ["tomasz", "kuba", "dorota", "marta"])
            self.assertEqual([v["id"] for v in by_id["supertonic-3"]["voices"]], ["M1", "M2", "F1"])
            self.assertEqual([v["id"] for v in by_id["pokka"]["voices"]], ["pl", "en-gb-m2"])

    def test_create_tts_backend_fallback_and_strict_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Missing weights: allow_fallback=True returns MockTTSBackend cleanly; allow_fallback=False raises
            fb = create_tts_backend(engine="wilga", voice="tomasz", models_dir=td, allow_fallback=True)
            self.assertIsInstance(fb, MockTTSBackend)
            with self.assertRaises(Exception):
                create_tts_backend(engine="wilga", voice="tomasz", models_dir=td, allow_fallback=False)

    def test_default_tts_config_reads_global_env_vars(self) -> None:
        self.assertEqual(normalize_tts_speed("1.25"), 1.25)
        self.assertEqual(normalize_tts_speed("0,85"), 0.85)
        self.assertEqual(normalize_tts_speed(5.0), 2.0)
        self.assertEqual(normalize_tts_speed(0.1), 0.5)
        with self.assertRaises(ValueError):
            normalize_tts_speed(3.5, strict=True)
        with self.assertRaises(ValueError):
            normalize_tts_speed("invalid", strict=True)

        with patch.dict(
            os.environ,
            {
                "ALFRED_TTS_ENGINE": "supertonic-3",
                "ALFRED_TTS_VOICE": "M2",
                "ALFRED_TTS_SPEED": "1.20",
                "ALFRED_SUPERTONIC_STEPS": "12",
            },
            clear=False,
        ):
            cfg = default_tts_config()
            self.assertEqual(cfg["engine"], "supertonic-3")
            self.assertEqual(cfg["voice"], "M2")
            self.assertEqual(cfg["speed"], 1.2)
            self.assertEqual(cfg["supertonic_steps"], 12)

    def test_admin_http_api_global_tts_config_switch_preview_and_orchestrator_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "tts"
            (root / "wilga" / "pl").mkdir(parents=True)
            (root / "wilga" / "pl" / "model.onnx").write_bytes(b"fake")
            (root / "wilga" / "pl" / "config.json").write_text(json.dumps({"voices": ["tomasz", "dorota"]}), encoding="utf-8")
            (root / "supertonic-3" / "onnx").mkdir(parents=True)
            (root / "supertonic-3" / "voice_styles").mkdir(parents=True)
            (root / "supertonic-3" / "onnx" / "vocoder.onnx").write_bytes(b"fake")
            (root / "supertonic-3" / "voice_styles" / "M1.json").write_text("{}", encoding="utf-8")
            (root / "pokka" / "voices").mkdir(parents=True)
            (root / "pokka" / "model.safetensors").write_bytes(b"fake")
            (root / "pokka" / "voices" / "voices.json").write_text(json.dumps({"voices": [{"id": "pl", "name": "Polish"}]}), encoding="utf-8")
            (root / "pl_PL-darkman-medium.onnx").write_bytes(b"fake")

            env_path = Path(td) / ".env"
            env_path.write_text("ALFRED_TTS_ENGINE=piper\nALFRED_TTS_VOICE=pl_PL-darkman-medium\n", encoding="utf-8")

            restarts: list[str] = []
            created_calls: list[dict[str, Any]] = []

            class _FakeDocker:
                def available(self) -> bool:
                    return True

                def list_alfred_containers(self) -> list[dict[str, Any]]:
                    return []

                def restart_service(self, svc: str) -> dict[str, Any]:
                    restarts.append(svc)
                    return {"service": svc, "restarted": True}

            def _fake_create_backend(**kwargs: Any) -> MockTTSBackend:
                created_calls.append(kwargs)
                eng = kwargs.get("engine") or "piper"
                v = kwargs.get("voice") or "default"
                sr = 44100 if eng == "supertonic-3" else (24000 if eng in ("wilga", "pokka") else 22050)
                return MockTTSBackend(sample_rate=sr, model_name=f"{eng}:{v}")

            class _FakeRedisKV(_FakeRedis):
                def set(self, key: str, value: str, **_kw: Any) -> bool:
                    self.kv[key] = value
                    return True

            fake_r = _FakeRedisKV()
            with (
                patch.dict(os.environ, {"ALFRED_TTS_MODELS_DIR": str(root)}, clear=False),
                patch("audio.tts._pkg_installed", return_value=True),
                patch("orchestrator.admin_server.create_tts_backend", side_effect=_fake_create_backend),
            ):
                ctx = AlfredAdminContext(
                    pg=_FakePG(),  # type: ignore[arg-type]
                    env_path=env_path,
                    docker=_FakeDocker(),  # type: ignore[arg-type]
                    gemini=_FakeGemini(),  # type: ignore[arg-type]
                    bridges=_FakeBridges(),  # type: ignore[arg-type]
                    enable_embedder=False,
                )
                ctx.privacy_store._r = fake_r
                ctx.redis_l1._r = fake_r

                srv = create_server(ctx, host="127.0.0.1", port=0)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    def req_json(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
                        data = json.dumps(payload).encode("utf-8") if payload is not None else None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=data,
                            headers={"Content-Type": "application/json"} if data is not None else {},
                            method=method,
                        )
                        try:
                            with urllib.request.urlopen(req, timeout=5) as resp:
                                return resp.status, json.loads(resp.read().decode("utf-8"))
                        except urllib.error.HTTPError as exc:
                            return exc.code, json.loads(exc.read().decode("utf-8"))

                    # 1. GET /api/audio/tts/config exposes all 4 engines
                    st, cfg = req_json("GET", "/api/audio/tts/config")
                    self.assertEqual(st, 200)
                    self.assertEqual(cfg["engine"], "piper")
                    self.assertEqual(len(cfg["engines"]), 4)
                    self.assertTrue(all(e["installed"] for e in cfg["engines"]))

                    # 2. Preview synthesis on supertonic-3 WITH custom speed WITHOUT changing global config
                    st_p, prev = req_json(
                        "POST",
                        "/api/audio/tts",
                        {"text": "Test głosu Supertonic", "engine": "supertonic-3", "voice": "M1", "speed": 1.25, "supertonic_steps": 6},
                    )
                    self.assertEqual(st_p, 200)
                    self.assertEqual(prev["model"], "supertonic-3:M1")
                    self.assertEqual(prev["sample_rate"], 44100)
                    self.assertEqual(prev["speed"], 1.25)
                    self.assertEqual(created_calls[-1]["speed"], 1.25)
                    self.assertIn("wav_b64", prev)

                    # 3. Invalid engine, voice, or out-of-range speed MUST be rejected with HTTP 400
                    st_bad1, _ = req_json("POST", "/api/audio/tts/config", {"engine": "fake-engine", "voice": "x"})
                    self.assertEqual(st_bad1, 400)
                    st_bad2, _ = req_json("POST", "/api/audio/tts/config", {"engine": "wilga", "voice": "nieistniejacy"})
                    self.assertEqual(st_bad2, 400)
                    st_bad3, _ = req_json("POST", "/api/audio/tts/config", {"engine": "wilga", "voice": "tomasz", "speed": 4.0})
                    self.assertEqual(st_bad3, 400)

                    # 4. Save global TTS = wilga:tomasz @ 1.15x -> persists .env, updates Redis, restarts orchestrator!
                    st_sv, saved = req_json(
                        "POST",
                        "/api/audio/tts/config",
                        {"engine": "wilga", "voice": "tomasz", "speed": 1.15, "restart_orchestrator": True},
                    )
                    self.assertEqual(st_sv, 200)
                    self.assertTrue(saved["ok"])
                    self.assertEqual(saved["engine"], "wilga")
                    self.assertEqual(saved["voice"], "tomasz")
                    self.assertEqual(saved["speed"], 1.15)
                    self.assertTrue(saved["orchestrator_restarted"])
                    self.assertEqual(restarts, ["orchestrator"])

                    env_txt = env_path.read_text(encoding="utf-8")
                    self.assertIn("ALFRED_TTS_ENGINE=wilga", env_txt)
                    self.assertIn("ALFRED_TTS_VOICE=tomasz", env_txt)
                    self.assertIn("ALFRED_TTS_SPEED=1.15", env_txt)
                    self.assertIn("alfred:config:tts", fake_r.kv)
                    self.assertEqual(json.loads(fake_r.kv["alfred:config:tts"])["speed"], 1.15)

                    # 5. Subsequent default TTS call (no engine/voice/speed arg) automatically uses wilga:tomasz @ 1.15x!
                    st_d, default_wav = req_json("POST", "/api/audio/tts", {"text": "Cześć, tu Alfred!"})
                    self.assertEqual(st_d, 200)
                    self.assertEqual(default_wav["model"], "wilga:tomasz")
                    self.assertEqual(default_wav["speed"], 1.15)
                    self.assertEqual(default_wav["sample_rate"], 24000)
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()
