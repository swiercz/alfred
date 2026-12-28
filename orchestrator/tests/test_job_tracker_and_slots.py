"""Tests for enriched BackgroundJobTracker, live llama.cpp /slots probing, and model-to-job assignment."""

from __future__ import annotations

import http.server
import io
import json
import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from orchestrator.admin_extensions import AdminExtensions
from orchestrator.admin_server import AlfredAdminContext
from orchestrator.dreaming import DreamingJob
from orchestrator.job_tracker import (
    RECENT_MAX_ITEMS,
    RECENT_WINDOW_S,
    BackgroundJobTracker,
    JobCancelledError,
    bind_job_cancel_check,
    clear_stale_schedule_locks,
    compute_progress_metrics,
    get_schedule_lock_owner,
    infer_model_info,
    normalize_schedule_job_type,
    refresh_schedule_lock,
    release_schedule_lock,
    schedule_single_flight,
    try_acquire_schedule_lock,
)
from orchestrator.llm_client import LocalLLMClient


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

    def test_cooperative_cancel_marks_cancelling_and_records_cancelled_status(self) -> None:
        trk = BackgroundJobTracker(redis_client=None, source="admin-ui")
        with self.assertRaises(JobCancelledError):
            with trk.track(
                kind="assets_sync",
                label="Buforowanie mediów",
                done=0,
                total=10,
                unit="zdjęć",
            ) as jh:
                jh.update("3/10", done=3, total=10)
                res_c = trk.request_cancel(jh.job_id)
                self.assertTrue(res_c["ok"])
                self.assertTrue(res_c["found_active"])
                active = trk.list_active()
                self.assertEqual(len(active), 1)
                self.assertEqual(active[0]["status"], "cancelling")
                self.assertTrue(active[0]["cancel_requested"])
                self.assertTrue(jh.is_cancelled())
                jh.check_cancelled()

        self.assertEqual(trk.list_active(), [])
        rec = trk.list_recent(limit=5)
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["status"], "cancelled")
        self.assertEqual(rec[0]["severity"], "warn")
        self.assertEqual(rec[0]["done"], 3)
        self.assertEqual(rec[0]["total"], 10)
        self.assertAlmostEqual(rec[0]["progress_pct"], 30.0)

    def test_cross_container_redis_cancel_signalling(self) -> None:
        kv: dict[str, bytes] = {}
        recent_l: list[bytes] = []

        class _SharedRedis:
            def setex(self, k, ttl, v):
                kv[k] = v.encode("utf-8") if isinstance(v, str) else bytes(v)

            def get(self, k):
                return kv.get(k)

            def exists(self, k):
                return 1 if k in kv else 0

            def delete(self, k):
                return 1 if kv.pop(k, None) is not None else 0

            def scan_iter(self, match="*", count=50):
                pfx = match.rstrip("*")
                return [k for k in list(kv.keys()) if k.startswith(pfx)]

            def mget(self, keys):
                return [kv.get(k) for k in keys]

            def lpush(self, k, v):
                recent_l.insert(0, v.encode("utf-8") if isinstance(v, str) else bytes(v))

            def ltrim(self, k, s, e):
                del recent_l[e + 1 :]

            def lrange(self, k, s, e):
                return recent_l[s : e + 1]

            def expire(self, k, ttl):
                return True

        r = _SharedRedis()
        orch_trk = BackgroundJobTracker(redis_client=r, source="orchestrator")
        admin_trk = BackgroundJobTracker(redis_client=r, source="admin-ui")

        with self.assertRaises(JobCancelledError):
            with orch_trk.track(kind="sched_hourly_l3", label="Harmonogram L3", total=4, unit="L2") as jh:
                # Admin UI sees orchestrator job and cancels it via shared Redis
                active_from_admin = admin_trk.list_active()
                self.assertEqual(len(active_from_admin), 1)
                self.assertTrue(active_from_admin[0]["cancellable"])

                res = admin_trk.request_cancel(jh.job_id)
                self.assertTrue(res["cross_container"])
                self.assertTrue(res["found_active"])

                # Admin UI immediately sees `cancelling`
                self.assertEqual(admin_trk.list_active()[0]["status"], "cancelling")
                # Orchestrator detects cross-container cancel and raises JobCancelledError
                self.assertTrue(jh.is_cancelled())
                jh.check_cancelled()

        rec_from_admin = admin_trk.list_recent(limit=5)
        self.assertEqual(rec_from_admin[0]["status"], "cancelled")

    def test_llm_post_chat_aborts_immediately_on_job_cancel(self) -> None:
        release_srv = threading.Event()

        class _SlowHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                release_srv.wait(timeout=4.0)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"choices":[{"message":{"content":"ok"}}]}')
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
        port = srv.server_address[1]
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()

        try:
            trk = BackgroundJobTracker(redis_client=None, source="admin-ui")
            llm = LocalLLMClient(continuous_url=f"http://127.0.0.1:{port}", vision_url=f"http://127.0.0.1:{port}", timeout=30)
            t0 = time.monotonic()

            with self.assertRaises(JobCancelledError):
                with trk.track(kind="bridges_compress", label="Test abort LLM", model_key="gemma") as jh:
                    threading.Timer(0.12, lambda: trk.request_cancel(jh.job_id)).start()
                    llm._post_chat(f"http://127.0.0.1:{port}", {"messages": [{"role": "user", "content": "hi"}]}, lock_key="night")

            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5)
            self.assertEqual(trk.list_recent(limit=5)[0]["status"], "cancelled")
        finally:
            release_srv.set()
            srv.shutdown()
            srv.server_close()

    def test_admin_extensions_cancel_job_dispatch_and_cancel_all(self) -> None:
        trk = BackgroundJobTracker(redis_client=None, source="admin-ui")
        jid_tracked = trk.start_job(kind="ereceipts_sync", label="E-Paragony sync")

        called = {"dream": 0, "bf": 0, "sent": 0, "hps": 0}
        stt_q: queue.Queue = queue.Queue()
        stt_q.put("item1")
        stt_q.put("item2")

        ctx = SimpleNamespace(
            _dreaming_lock=threading.Lock(),
            _dreaming_state={"running": True, "job_id": "dream-1", "action": "l2_to_l3", "engine": "gemma", "phase": "x", "started_mono": time.monotonic()},
            _backfill_lock=threading.Lock(),
            _backfill_state={"running": True, "job_id": "bf-1", "platforms": ["whatsapp"], "phase": "x", "started_mono": time.monotonic()},
            _sentiment_lock=threading.Lock(),
            _sentiment_state={"running": True, "job_id": "sent-1", "phase": "x", "started_mono": time.monotonic()},
            _stt_refine_q=stt_q,
            _stt_refine_busy=False,
            cancel_dreaming_job=lambda: called.__setitem__("dream", called["dream"] + 1),
            cancel_backfill_job=lambda: called.__setitem__("bf", called["bf"] + 1),
            cancel_sentiment_backfill=lambda: called.__setitem__("sent", called["sent"] + 1),
            jobs=trk,
            embedder=object(),
            probe_llm_slots=lambda llms=None, force=False: [],
            privacy_store=SimpleNamespace(_r=None),
        )
        ext = AdminExtensions(ctx)
        ext._fetch_audio_gateway_status = lambda: {"ok": True, "refine_queue_depth": 0}
        ext.get_presence_override = lambda: {"mode": "GUESTS", "remaining_s": 1200}
        ext.set_presence_override = lambda clear=False: called.__setitem__("hps", called["hps"] + 1)

        out = ext.cancel_job(cancel_all=True)
        self.assertTrue(out["ok"])
        self.assertTrue(out["cancelled"])
        self.assertEqual(called["dream"], 1)
        self.assertEqual(called["bf"], 1)
        self.assertEqual(called["sent"], 1)
        self.assertEqual(called["hps"], 1)
        self.assertEqual(stt_q.qsize(), 0)
        self.assertTrue(trk.is_cancelled(jid_tracked))

    def test_dreaming_consolidation_respects_cancel_mid_queue(self) -> None:
        calls = {"llm": 0, "kb_status": None}
        cancel_ev = threading.Event()

        class _StubPg:
            def fetch_l2_for_consolidation(self, **kw):
                return [
                    {"session_id": "s1", "zone": "salon", "scope": "HOUSEHOLD", "topic": "T1", "summary": "S1", "updated_at": "2026-12-27T10:00:00Z"},
                    {"session_id": "s2", "zone": "biuro", "scope": "HOUSEHOLD", "topic": "T2", "summary": "S2", "updated_at": "2026-12-27T11:00:00Z"},
                ]

            def recent_l3_facts(self, **kw):
                return []

            def record_kb_job(self, *, kind, lookback_days, stats, status):
                calls["kb_status"] = status

            def mark_l2_consolidated(self, sids, deep=False):
                pass

        class _StubLlm:
            def run_skill(self, skill, inputs, **kw):
                calls["llm"] += 1
                cancel_ev.set()  # Cancel after batch 1 completes
                return {"choices": [{"message": {"content": '{"new_facts":[],"updates":[],"entities":[],"relations":[]}'}}]}

        dj = DreamingJob(llm=_StubLlm(), pg=_StubPg())
        with self.assertRaises(JobCancelledError):
            with bind_job_cancel_check(cancel_ev.is_set):
                dj.run_consolidation(kind="manual", lookback_days=7, batch_size=1, only_pending=True)

        # Batch 1 ran; batch 2 was skipped cleanly on cancel!
        self.assertEqual(calls["llm"], 1)

    def test_schedule_single_flight_blocks_same_type_but_allows_different_types(self) -> None:
        kv: dict[str, bytes] = {}
        ttls: dict[str, int] = {}

        class _LockRedis:
            def set(self, k, v, nx=False, ex=None):
                if nx and k in kv:
                    return False
                kv[k] = v.encode("utf-8") if isinstance(v, str) else bytes(v)
                if ex is not None:
                    ttls[k] = int(ex)
                return True

            def get(self, k):
                return kv.get(k)

            def expire(self, k, ex):
                if k in kv:
                    ttls[k] = int(ex)
                    return True
                return False

            def delete(self, k):
                return 1 if kv.pop(k, None) is not None else 0

            def scan_iter(self, match="*", count=50):
                pfx = match.rstrip("*")
                return [k for k in list(kv.keys()) if k.startswith(pfx)]

        r = _LockRedis()
        self.assertEqual(normalize_schedule_job_type("l2_to_l3"), "hourly_l3")
        self.assertEqual(normalize_schedule_job_type("l1_to_l2"), "nightly")
        self.assertEqual(normalize_schedule_job_type("proactive_once"), "proactive_monitor")

        # Acquire hourly_l3 -> second attempt via alias `l2_to_l3` MUST be blocked, while `nightly` succeeds!
        self.assertTrue(try_acquire_schedule_lock(r, "hourly_l3", "orchestrator:hourly_l3:1", ttl_s=600))
        self.assertFalse(try_acquire_schedule_lock(r, "l2_to_l3", "admin-ui:hourly_l3:2", ttl_s=600))
        self.assertEqual(get_schedule_lock_owner(r, "hourly_l3"), "orchestrator:hourly_l3:1")
        self.assertTrue(refresh_schedule_lock(r, "hourly_l3", "orchestrator:hourly_l3:1", ttl_s=1200))
        self.assertEqual(ttls["alfred:sched:lock:hourly_l3"], 1200)

        # Different type (`nightly`) CAN acquire concurrently
        with schedule_single_flight(r, "nightly", "orchestrator:nightly:1", ttl_s=600) as acq_n:
            self.assertTrue(acq_n)
            self.assertFalse(try_acquire_schedule_lock(r, "l1_to_l2", "admin-ui:nightly:2"))
        # Released cleanly after context exit
        self.assertIsNone(get_schedule_lock_owner(r, "nightly"))

        # Wrong owner CANNOT release hourly_l3
        release_schedule_lock(r, "hourly_l3", "admin-ui:wrong")
        self.assertEqual(get_schedule_lock_owner(r, "hourly_l3"), "orchestrator:hourly_l3:1")

        # Clean release by real owner
        release_schedule_lock(r, "hourly_l3", "orchestrator:hourly_l3:1")
        self.assertIsNone(get_schedule_lock_owner(r, "hourly_l3"))

        # Stale lock cleanup only clears keys matching source prefix
        kv["alfred:sched:lock:weekly"] = b"orchestrator:weekly:crashed"
        kv["alfred:sched:lock:proactive_monitor"] = b"admin-ui:proactive:live"
        self.assertEqual(clear_stale_schedule_locks(r, "orchestrator"), 1)
        self.assertNotIn("alfred:sched:lock:weekly", kv)
        self.assertIn("alfred:sched:lock:proactive_monitor", kv)

    def test_trigger_scheduled_job_skips_every_type_when_previous_run_still_active(self) -> None:
        kv: dict[str, bytes] = {}

        class _LockRedis:
            def set(self, k, v, nx=False, ex=None):
                if nx and k in kv:
                    return False
                kv[k] = v.encode("utf-8") if isinstance(v, str) else bytes(v)
                return True

            def get(self, k):
                return kv.get(k)

            def delete(self, k):
                return 1 if kv.pop(k, None) is not None else 0

        r = _LockRedis()
        called = {"dream": 0, "proactive": 0}
        ctx = SimpleNamespace(
            pg=SimpleNamespace(),
            privacy_store=SimpleNamespace(_r=r),
            debug_mode=True,
            _dreaming_lock=threading.Lock(),
            _dreaming_state={"running": False},
            _backfill_lock=threading.Lock(),
            _backfill_state={"running": False},
            _sentiment_lock=threading.Lock(),
            _sentiment_state={"running": False},
            jobs=BackgroundJobTracker(redis_client=r, source="admin-ui"),
            embedder=None,
            start_dreaming_job=lambda *a, **kw: called.__setitem__("dream", called["dream"] + 1) or {"ok": True},
            proactive_monitor=SimpleNamespace(run_once=lambda **kw: called.__setitem__("proactive", called["proactive"] + 1) or {"ok": True}),
        )
        ext = AdminExtensions(ctx)
        ext._fetch_audio_gateway_status = lambda: {"ok": True, "refine_queue_depth": 0}
        ext.get_presence_override = lambda: None

        # Simulate active locks in Redis held by orchestrator for every job type
        kv["alfred:sched:lock:hourly_l3"] = b"orchestrator:hourly_l3:99"
        kv["alfred:sched:lock:nightly"] = b"orchestrator:nightly:99"
        kv["alfred:sched:lock:weekly"] = b"orchestrator:weekly:99"
        kv["alfred:sched:lock:proactive_monitor"] = b"orchestrator:proactive_monitor:99"

        for trig in ("l2_to_l3", "l1_to_l2", "weekly", "proactive_once"):
            out = ext.trigger_scheduled_job(trig)
            self.assertFalse(out["ok"], trig)
            self.assertTrue(out["skipped"], trig)
            self.assertEqual(out["reason"], "already_running", trig)

        self.assertEqual(called["dream"], 0)
        self.assertEqual(called["proactive"], 0)

        # Schedule overview reports `running=True` for every locked job type!
        ov = ext.get_schedule_overview()
        by_id = {s["id"]: s for s in ov["schedules"]}
        self.assertTrue(by_id["hourly_l3"]["running"])
        self.assertTrue(by_id["nightly"]["running"])
        self.assertTrue(by_id["weekly"]["running"])
        self.assertTrue(by_id["proactive_monitor"]["running"])
        self.assertFalse(by_id["sentiment_weekly_digest"]["running"])


if __name__ == "__main__":
    unittest.main()
