"""Tests for enriched BackgroundJobTracker, live llama.cpp /slots probing, and model-to-job assignment."""

from __future__ import annotations

import io
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.admin_server import AlfredAdminContext
from orchestrator.job_tracker import (
    RECENT_MAX_ITEMS,
    RECENT_WINDOW_S,
    BackgroundJobTracker,
    compute_progress_metrics,
    infer_model_info,
)


class _FakeHTTPResp:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestJobTrackerAndSlots(unittest.TestCase):
    def test_progress_metrics_and_eta(self) -> None:
        m = compute_progress_metrics(done=25, total=100, elapsed_s=5.0)
        self.assertEqual(m["done"], 25)
        self.assertEqual(m["total"], 100)
        self.assertAlmostEqual(m["progress_pct"], 25.0)
        self.assertAlmostEqual(m["rate_per_sec"], 5.0)
        self.assertAlmostEqual(m["eta_s"], 15.0)

        m_zero = compute_progress_metrics(done=0, total=10, elapsed_s=2.0)
        self.assertAlmostEqual(m_zero["progress_pct"], 0.0)
        self.assertIsNone(m_zero["rate_per_sec"])
        self.assertIsNone(m_zero["eta_s"])

    def test_infer_model_info(self) -> None:
        self.assertEqual(infer_model_info(kind="sched_hourly_l3"), ("Gemma-4-12B", "gemma"))
        self.assertEqual(infer_model_info(kind="bocian_warmup"), ("Bocian-S-1.01", "bocian"))
        self.assertEqual(infer_model_info(kind="embeddings_backfill"), ("E5-Large (CPU)", "embedder"))
        self.assertEqual(infer_model_info(kind="bio_rebuild"), ("STT / Biometria (CPU)", "stt"))
        self.assertEqual(infer_model_info(model="Qwen3.8-Flash", model_key="qwen"), ("Qwen3.8-Flash", "qwen-flash"))

    def test_tracker_progress_update_and_24h_recent_history(self) -> None:
        self.assertGreaterEqual(RECENT_MAX_ITEMS, 40)
        self.assertGreaterEqual(RECENT_WINDOW_S, 86400)

        trk = BackgroundJobTracker(redis_client=None, source="admin-ui")
        with trk.track(
            kind="embeddings_backfill",
            label="Generowanie wektorów",
            model="E5-Large (ONNX)",
            model_key="embedder",
            done=0,
            total=20,
            unit="wektorów",
            stage="Wektoryzacja",
        ) as jh:
            # Backdate started_ts slightly so elapsed >= 0.5s for deterministic rate_per_sec
            trk._active[jh.job_id]["started_ts"] = time.time() - 2.0
            jh.update("W trakcie 10/20", done=10, total=20)
            active = trk.list_active()
            self.assertEqual(len(active), 1)
            a0 = active[0]
            self.assertEqual(a0["model_key"], "embedder")
            self.assertEqual(a0["model"], "E5-Large (ONNX)")
            self.assertEqual(a0["done"], 10)
            self.assertEqual(a0["total"], 20)
            self.assertEqual(a0["unit"], "wektorów")
            self.assertAlmostEqual(a0["progress_pct"], 50.0)
            self.assertIsNotNone(a0["rate_per_sec"])
            self.assertGreater(a0["rate_per_sec"], 0)
            self.assertIsNotNone(a0["eta_s"])
            jh.finish_done = 20
            jh.finish_total = 20
            jh.finish_detail = "Gotowe 20/20"

        self.assertEqual(trk.list_active(), [])
        rec = trk.list_recent(limit=40)
        self.assertEqual(len(rec), 1)
        r0 = rec[0]
        self.assertEqual(r0["status"], "done")
        self.assertEqual(r0["model_key"], "embedder")
        self.assertEqual(r0["done"], 20)
        self.assertEqual(r0["total"], 20)
        self.assertEqual(r0["unit"], "wektorów")
        self.assertAlmostEqual(r0["progress_pct"], 100.0)
        self.assertGreater(r0["finished_ts"], 0)

    def test_probe_llm_slots_parses_llama_slots_and_live_tok_s(self) -> None:
        ctx = object.__new__(AlfredAdminContext)
        ctx.llm = SimpleNamespace(
            urls={"continuous": "http://bocian:8080", "night": "http://gemma:8080"},
            _ssl_context=lambda _u: None,
        )

        call_num = {"gemma": 0}

        def _fake_urlopen(req, timeout=1.0, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "bocian" in url:
                return _FakeHTTPResp(
                    [
                        {"id": 0, "state": 0, "n_ctx": 32768, "id_task": 10},
                        {"id": 1, "state": 0, "n_ctx": 32768, "id_task": 11},
                    ]
                )
            if "gemma" in url:
                call_num["gemma"] += 1
                dec = 20 if call_num["gemma"] == 1 else 30
                return _FakeHTTPResp(
                    [
                        {
                            "id": 0,
                            "state": 1,
                            "n_ctx": 16384,
                            "id_task": 9001,
                            "max_tokens": 100,
                            "next_token": {"n_decoded": dec, "n_remain": 100 - dec, "has_next_token": True},
                        }
                    ]
                )
            raise AssertionError(f"Unexpected HTTP call for stopped model: {url}")

        llms = {
            "bocian": {"ok": True, "busy": False, "slots_idle": 2, "slots_processing": 0},
            "gemma": {"ok": True, "busy": True, "slots_idle": 0, "slots_processing": 1},
            "qwen-flash": {"ok": False, "status": "stopped", "error": "wyłączony (harmonogram ndz 03:30)"},
        }

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            res1 = ctx.probe_llm_slots(llms=llms, force=True)
            by_k1 = {m["key"]: m for m in res1}
            self.assertEqual(by_k1["bocian"]["slots_total"], 2)
            self.assertEqual(by_k1["bocian"]["slots_busy"], 0)
            self.assertEqual(by_k1["bocian"]["slots_free"], 2)
            self.assertEqual(by_k1["gemma"]["slots_total"], 1)
            self.assertEqual(by_k1["gemma"]["slots_busy"], 1)
            self.assertEqual(by_k1["gemma"]["slots"][0]["n_decoded"], 20)
            self.assertAlmostEqual(by_k1["gemma"]["slots"][0]["progress_pct"], 20.0)
            self.assertEqual(by_k1["qwen-flash"]["status"], "stopped")
            self.assertFalse(by_k1["qwen-flash"]["online"])

            # Simulate 1.0s elapsed for live tok/s delta calculation on second poll
            ctx._slot_tok_samples[("gemma", 0)] = (time.monotonic() - 1.0, 9001, 20)
            res2 = ctx.probe_llm_slots(llms=llms, force=True)
            by_k2 = {m["key"]: m for m in res2}
            self.assertIsNotNone(by_k2["gemma"]["slots"][0]["tok_s"])
            self.assertGreater(by_k2["gemma"]["slots"][0]["tok_s"], 5.0)

    def test_probe_llm_slots_timeout_falls_back_to_prefill_busy(self) -> None:
        ctx = object.__new__(AlfredAdminContext)
        ctx.llm = SimpleNamespace(
            urls={"continuous": "http://bocian:8080", "night": "http://gemma:8080"},
            _ssl_context=lambda _u: None,
        )

        def _fake_urlopen(req, timeout=1.0, context=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "bocian" in url:
                return _FakeHTTPResp([{"id": 0, "state": 0, "n_ctx": 32768}])
            raise TimeoutError("timed out")

        llms = {
            "bocian": {"ok": True, "busy": False, "slots_idle": 1, "slots_processing": 0},
            "gemma": {"ok": True, "busy": True, "slots_idle": 0, "slots_processing": 1},
            "qwen-flash": {"ok": False, "status": "stopped"},
        }
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            res = ctx.probe_llm_slots(llms=llms, force=True)
            gemma = next(m for m in res if m["key"] == "gemma")
            self.assertTrue(gemma["online"])
            self.assertTrue(gemma["busy"])
            self.assertEqual(gemma["status"], "processing")
            self.assertEqual(gemma["slots_busy"], 1)
            self.assertEqual(gemma["slots"][0]["state"], "prefill")

    def test_get_active_jobs_maps_jobs_to_models_and_deduplicates_generic_llm_row(self) -> None:
        trk = BackgroundJobTracker(redis_client=None, source="admin-ui")
        trk.record_completed(
            kind="embeddings_backfill",
            label="Embeddingi test",
            detail="Zrobione",
            elapsed_s=2.0,
            model="E5-Large (ONNX)",
            model_key="embedder",
            done=40,
            total=40,
            unit="wektorów",
        )

        fake_models = [
            {
                "key": "bocian",
                "name": "Bocian-S-1.01",
                "role": "Głos",
                "numa": "NUMA 1",
                "kind": "llm",
                "status": "processing",
                "online": True,
                "busy": True,
                "slots_total": 2,
                "slots_busy": 1,
                "slots_free": 1,
                "n_ctx": 32768,
                "tok_s": 16.5,
                "slots": [
                    {"id": 0, "busy": True, "state": "processing", "n_ctx": 32768, "n_decoded": 33, "max_tokens": 120, "progress_pct": 27.5, "tok_s": 16.5},
                    {"id": 1, "busy": False, "state": "idle", "n_ctx": 32768},
                ],
            },
            {
                "key": "gemma",
                "name": "Gemma-4-12B",
                "role": "Dreaming",
                "numa": "NUMA 0",
                "kind": "llm",
                "status": "processing",
                "online": True,
                "busy": True,
                "slots_total": 1,
                "slots_busy": 1,
                "slots_free": 0,
                "n_ctx": 16384,
                "slots": [{"id": 0, "busy": True, "state": "processing", "n_ctx": 16384, "n_decoded": 50, "max_tokens": 200}],
            },
        ]

        ctx = SimpleNamespace(
            _dreaming_lock=threading.Lock(),
            _dreaming_state={
                "running": True,
                "job_id": "dream-abc",
                "action": "l2_to_l3",
                "engine": "gemma",
                "phase": "Przetwarzanie 4/10 L2",
                "started_mono": time.monotonic() - 10.0,
                "progress": {"done": 4, "total": 10, "unit": "L2", "stage": "L2 → L3"},
            },
            _backfill_lock=threading.Lock(),
            _backfill_state={"running": False},
            _sentiment_lock=threading.Lock(),
            _sentiment_state={"running": False},
            jobs=trk,
            embedder=object(),
            probe_llm_slots=lambda llms=None, force=False: [dict(m, slots=[dict(s) for s in m["slots"]]) for m in fake_models],
            privacy_store=SimpleNamespace(_r=None),
        )
        ext = AdminExtensions(ctx)
        ext._fetch_audio_gateway_status = lambda: {"ok": True, "refine_queue_depth": 0}
        ext.get_presence_override = lambda: None

        out = ext.get_active_jobs(recent_limit=40)
        self.assertIn("server_ts", out)
        self.assertIn("models", out)
        self.assertEqual(len(out["recent"]), 1)

        item_ids = {j["id"] for j in out["items"]}
        # Dreaming is on gemma -> NO duplicate generic llm:gemma item!
        self.assertIn("dream-abc", item_ids)
        self.assertNotIn("llm:gemma", item_ids)
        # Bocian is busy with NO tracked job -> synthetic llm:bocian IS emitted with token metrics!
        self.assertIn("llm:bocian", item_ids)

        dream_job = next(j for j in out["items"] if j["id"] == "dream-abc")
        self.assertEqual(dream_job["model_key"], "gemma")
        self.assertEqual(dream_job["done"], 4)
        self.assertEqual(dream_job["total"], 10)
        self.assertAlmostEqual(dream_job["progress_pct"], 40.0)
        self.assertGreater(dream_job["rate_per_sec"], 0)
        self.assertIsNotNone(dream_job["eta_s"])

        bocian_job = next(j for j in out["items"] if j["id"] == "llm:bocian")
        self.assertEqual(bocian_job["model_key"], "bocian")
        self.assertEqual(bocian_job["done"], 33)
        self.assertEqual(bocian_job["total"], 120)
        self.assertAlmostEqual(bocian_job["rate_per_sec"], 16.5)

        by_mk = {m["key"]: m for m in out["models"]}
        self.assertEqual(len(by_mk["gemma"]["assigned_jobs"]), 1)
        self.assertEqual(by_mk["gemma"]["assigned_jobs"][0]["id"], "dream-abc")
        self.assertEqual(len(by_mk["bocian"]["assigned_jobs"]), 1)
        self.assertEqual(by_mk["bocian"]["assigned_jobs"][0]["id"], "llm:bocian")

    def test_clear_stale_for_source_removes_only_orphans_of_same_source(self) -> None:
        store = {
            "alfred:jobs:active:old-orch": json.dumps({"id": "old-orch", "source": "orchestrator"}).encode(),
            "alfred:jobs:active:live-admin": json.dumps({"id": "live-admin", "source": "admin-ui"}).encode(),
        }

        class _FakeRedis:
            def scan_iter(self, match="*", count=50):
                return list(store.keys())

            def mget(self, keys):
                return [store.get(k) for k in keys]

            def delete(self, k):
                store.pop(k, None)

        trk = BackgroundJobTracker(redis_client=_FakeRedis(), source="orchestrator")
        removed = trk.clear_stale_for_source()
        self.assertEqual(removed, 1)
        self.assertNotIn("alfred:jobs:active:old-orch", store)
        self.assertIn("alfred:jobs:active:live-admin", store)


if __name__ == "__main__":
    unittest.main()
